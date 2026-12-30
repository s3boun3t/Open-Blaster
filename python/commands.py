# SPDX-License-Identifier: GPL-2.0-only
"""Serial audio command coordination, independent of GTK widgets.

The controller owns the existing writer, worker, command state and level
intentions. The presentation adapter is supplied for each call and is never
stored here. It provides observations, gesture/page context and presentation
callbacks. GTK keeps the timers associated with widgets, rendering and window
lifetime. Worker completions are delivered through GLib as before.
"""
from concurrent.futures import ThreadPoolExecutor
import logging
import weakref

from gi.repository import GLib

import audio
from audio_writer import AudioWriter
from cards import ae9 as ae9_card
from i18n import gettext_text as tr

LOG = logging.getLogger("open_blaster")
LIVE_SETTINGS = frozenset(("filter", "gain", "eq_preset", "sbx_smart_mode", "acm_auto", "acm_display"))


def command_state(name):
    """Forward legacy window attributes to the single command state owner."""
    def get(window):
        return getattr(window.commands, name)

    def set_value(window, value):
        setattr(window.commands, name, value)

    def delete(window):
        # Also supports temporary attribute substitution by unittest.mock.
        delattr(window.commands, name)

    return property(get, set_value, delete)


def drain_worker(worker, pending, writer, get_application):
    """Drain the detached worker after admission has been stopped by the window."""
    if worker:
        if pending:
            pending.cancel()
        application = get_application()
        if application:
            application.hold()
        drained = worker.submit(writer.close)
        if application:
            def finished(_future):
                application.release()
                return GLib.SOURCE_REMOVE
            drained.add_done_callback(lambda future: GLib.idle_add(finished, future))
        worker.shutdown(wait=False)


class CommandController:
    def __init__(self, demonstrated):
        self.audio_writer = AudioWriter()
        self.worker = ThreadPoolExecutor(max_workers=1) if not demonstrated else None
        self.pending = None
        self.level_intents = {}
        self.active_level = self.request_level = None
        self.level_event_snapshot = self.level_readback = None
        self.request = None
        self.writing = False
        self.switching = False
        self.output_pending = None
        self.output_deadline = 0
        self.processing_request = None
        self.processing_feedback = None
        self.write_message = None
        self.rate_authorization = None

    @staticmethod
    def level_key(change):
        if "application" in change:
            return change["application"]
        if "capture_key" in change:
            key = change["capture_key"]
            return key if key in ("volume", "balance", "mute") or type(change["value"]) is int else None
        if "percent" in change:
            return "volume"
        if "balance" in change or "trims" in change or "channel_volume" in change:
            return "balance"
        if "muted" in change:
            return "mute"
        if "setting" in change and change["setting"] != "stream_layout" and type(change["value"]) is int:
            return change["setting"]

    def submit_level(self, submit, value, observation):
        self.level_event_snapshot = observation
        try:
            submit(value)
        finally:
            self.level_event_snapshot = None

    def invalidate_level_intents(self, snapshot):
        def stale(identity, basis):
            target, key = identity
            current = audio.level_readback(snapshot, target, key)
            active = self.active_level
            own = active and active[0] == target and (key == active[1]
                  or key in ("volume", "balance") and active[1] in ("volume", "balance"))
            return current is None or (not own and current != basis)

        cancelled = False
        if self.request_level and stale(*self.request_level):
            self.request = self.request_level = None
            cancelled = True
        for identity, (_, basis) in tuple(self.level_intents.items()):
            if stale(identity, basis):
                del self.level_intents[identity]
                cancelled = True
        if cancelled:
            self.write_message = tr("Setting canceled: the target or audio value changed.")
            LOG.info("%s", self.write_message)

    def command_busy(self):
        """Level writes are serialized without locking unrelated controls."""
        return bool((self.request and self.request_level is None)
                    or (self.writing and self.active_level is None))

    def start_worker(self, presentation, operation, *args, **kwargs):
        worker = self.worker
        if worker is None:
            return
        writer, writing = self.audio_writer, self.writing

        def execute():
            try:
                if writing:
                    # The serial worker can spend time waiting for a command.
                    # Release the observer's ALSA descriptor and old graph
                    # before entering the independent guarded write path.
                    writer.observer.close()
                    writer.ae9_output_sample = None
                    writer.ae9_follow_pending = False
                result = writer.run(operation, *args, **kwargs)
            except Exception:
                if writing:
                    LOG.exception(tr("Audio result unknown after the command was interrupted."))
                raise
            if writing:
                _, message = result
                if isinstance(message, audio.PlaybackContinued):
                    LOG.info("%s", message)
                elif message:
                    LOG.warning("%s", message)
                else:
                    LOG.info(tr("Command complete."))
            return result

        owner = weakref.ref(presentation)

        def completed(future):
            window = owner()
            if window is not None:
                window.dispatch_result(future)

        self.pending = worker.submit(execute)
        self.pending.add_done_callback(completed)

    def publish_if_open(self, callback, *args):
        closing = self.audio_writer.closing
        if closing.is_set():
            return
        reference = weakref.WeakMethod(callback)

        def dispatch():
            method = reference()
            if method is not None and not closing.is_set():
                method(*args)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(dispatch)

    def refresh(self, presentation, *, force=False):
        if self.output_pending and self.request and GLib.get_monotonic_time() >= self.output_deadline:
            self.cancel_stale_output(presentation, presentation.deferred_snapshot or presentation.snapshot)
            presentation.sync_controls()
        if self.worker and self.pending is None:
            presentation.start_worker(audio.refresh_ae9_output, follow=not (
                self.request or presentation.level_gesture_active() or self.level_intents),
                incremental=not force)
        return GLib.SOURCE_CONTINUE

    def take_result(self, future, test_cancel):
        if not self.worker or future.cancelled():
            return None
        self.pending = None
        processing, self.processing_request = self.processing_request, None
        finished_write = self.writing
        active_level, self.active_level = self.active_level, None
        finished_test = test_cancel if finished_write else None
        self.writing = False
        if self.request is None:
            self.switching = False
            self.output_pending = None
        try:
            result = future.result()
            if finished_write:
                snapshot, self.write_message = result
            else:
                snapshot = result
        except Exception:
            # A failed worker cannot confirm any previous target. Render the
            # unavailable state so queued gestures cannot survive this failure.
            LOG.exception(tr("Could not read the audio state."))
            snapshot = audio.Snapshot(None, tr("Audio state temporarily unavailable."))
            if finished_write:
                self.write_message = snapshot.status
        if finished_write and snapshot.status == audio.CARD_LOST:
            self.write_message = tr("Sound card lost during the command. Result unconfirmed.")
        return snapshot, processing, finished_write, active_level, finished_test

    def reconcile_level(self, snapshot, active_level, previous):
        if active_level and not self.write_message:
            target, key = active_level
            coupled = ("volume", "balance") if key in ("volume", "balance") else (key,)
            # Only an outstanding gesture can still own the old observation.
            basis = weakref.ref(previous)
            readings = {other: audio.level_readback(snapshot, target, other) for other in coupled}
            self.level_readback = basis, target, readings
            for other in coupled:
                if (intent := self.level_intents.get((target, other))) is not None:
                    self.level_intents[target, other] = intent[0], readings[other]

    def refuse_ae9_request(self, presentation, latest, target, change):
        if "channels" in change:
            if (latest and latest.playback_target() == target and presentation.test_cancel
                    and not presentation.test_cancel.is_set() and change.keys() == {"channels", "mint_expected"}
                    and change["mint_expected"] and change["mint_expected"] == audio.channel_test_basis(latest)
                    and change["channels"] and all(c in audio.testable_channels(latest) for c in change["channels"])):
                return False
            if presentation.test_cancel:
                presentation.test_cancel.set()
                presentation.test_cancel = None
            presentation.set_test_notice(tr("Test canceled: output or settings changed."))
            presentation.sync_controls()
            return True
        if not ((latest and latest.card and latest.card.key == "ae9") or getattr(target, "model", None) == "ae9"):
            return False
        if (isinstance(target, audio.OpticalPath) and target.native_model == "ae9"
                and change.keys() == {"destination", "context", "port"} and change["port"] is None
                and target == audio.optical_target(latest) and change["context"] == audio.optical_context(latest)
                and change["destination"] and change["destination"] == audio.optical_destination(latest)):
            return False
        if (latest and change.keys() == {"listen", "listen_expected"} and presentation.listen_cancel
                and not presentation.listen_cancel.is_set() and target == latest.capture_target("mic")
                and change["listen_expected"] == audio.ae9_listen_basis(latest)
                and change["listen"] in audio.ae9_listen_modes(latest)):
            return False
        if latest and audio.ae9_level_request(latest, target, change):
            return False
        if latest and target and getattr(target, "model", None) == "ae9" and latest.playback_target() == target:
            if (change.keys() == {"profile", "mint_expected"}
                    and change["mint_expected"] == audio.ae9_dsp_basis(latest)
                    and audio.profile_changes(latest, change["profile"])):
                return False
            if (change.keys() == {"quantum", "approved_plan"} and change["approved_plan"]
                    and change["approved_plan"] == audio.clock_consent(latest, quantum=change["quantum"])):
                return False
            if (change.keys() == {"rate", "approved_plan"} and change["approved_plan"]
                    and change["approved_plan"].plan and change["approved_plan"] == audio.rate_consent(latest, change["rate"])):
                return False
            if (change.keys() == {"processing", "mint_expected", "approved_mode"} and change["approved_mode"]
                    and change["approved_mode"] == audio.clock_consent(latest, mode=change["processing"])
                    and change["processing"] in audio.processing_choices(latest)
                    and change["mint_expected"] == audio.ae9_processing_basis(latest, change["processing"])):
                return False
            if (change.keys() == {"processing", "mint_expected"}
                    and change["processing"] in audio.processing_choices(latest)
                    and change["mint_expected"] == audio.ae9_processing_basis(latest, change["processing"])):
                return False
        if (latest and change.keys() in ({"setting", "value"}, {"setting", "value", "mint_expected"})
                and audio.ae9_setting_request(latest, target, change["setting"], change["value"])
                and change["setting"] != "direct"
                and ("mint_expected" not in change or change["mint_expected"] ==
                     audio.ae9_setting_basis(change["setting"])(latest))):
            return False
        if "listen" in change and presentation.listen_cancel:
            presentation.listen_cancel.set()
            presentation.listen_cancel = presentation.listen_mode = None
        family = ("capture" if isinstance(target, audio.CaptureTarget) else
                  "profile" if "profile" in change else "clock" if "rate" in change else "playback")
        reason = latest.ae9_command_blocker(presentation.snapshot, family) if latest else "identity"
        LOG.debug("AE-9 · %s · %s", family, reason)
        self.write_message = tr("Control unavailable for this output.")
        presentation.sync_controls()
        return True

    def cancel_stale_output(self, presentation, snapshot):
        """Invalidate a queued route or clock action on the first observed drift."""
        if not self.request:
            return False
        target, change = self.request
        if "routing" in change and (target != presentation.ready_target or change["routing"] != snapshot.zxr_routing):
            self.request = None
            self.write_message = tr("Setting canceled: the audio target changed.")
            return True
        if "quantum" in change or "approved_mode" in change:
            approved = change.get("approved_mode") or change.get("approved_plan")
            mode = change.get("processing", "Direct" if "approved_mode" in change else None)
            valid = (target == presentation.ready_target and approved
                     and approved == audio.clock_consent(snapshot, mode=mode, quantum=change.get("quantum")))
            if valid and not self.output_pending:
                return False
            if not valid:
                self.request = self.output_pending = None
                self.switching = False
                self.write_message = audio.RATE_PREVIEW_CHANGED
                return True
        if not self.output_pending:
            return False
        if "processing" in change:
            valid = (target == presentation.ready_target and audio.direct_pcm1(snapshot)
                     and change.get("mint_expected") == audio.mint_context(snapshot)
                     and change["processing"] in audio.processing_choices(snapshot))
        elif isinstance(target, audio.OpticalPath):
            valid = (target == presentation.ready_optical and
                     change.get("mint_expected", change.get("context")) == audio.optical_context(snapshot))
        else:
            valid = (target == presentation.ready_target and change.get("mint_expected") is not None
                     and change["mint_expected"] == audio.mint_context(snapshot)
                     and change["value"] in audio.choices_for(snapshot, change["setting"]))
        expired = GLib.get_monotonic_time() >= self.output_deadline
        if valid and not expired:
            return False
        self.request = self.output_pending = None
        self.switching = False
        self.write_message = (tr("Switch canceled: the request expired before dispatch.") if expired else
                              tr("Switch canceled: the output or session has changed."))
        return True

    def queue_request(self, presentation, target, **change):
        latest = presentation.deferred_snapshot or presentation.snapshot
        if presentation.refuse_ae9_request(latest, target, change):
            return
        ae9_setting = getattr(target, "model", None) == "ae9" and "setting" in change
        if ae9_setting:
            change.setdefault("mint_expected", audio.ae9_setting_basis(change["setting"])(latest))
        key = None if ae9_setting and change["setting"] not in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_RANGES) else presentation.level_key(change)
        basis = audio.level_readback(latest, target, key) if key else None
        event = self.level_event_snapshot
        if key and event and audio.level_readback(event, target, key) != basis:
            readback = self.level_readback
            if not (readback and event is readback[0]() and target == readback[1]
                    and key in readback[2] and readback[2][key] == basis):
                self.write_message = tr("Setting canceled: the audio value changed before it was sent.")
                presentation.present_stale_level()
                return
        if not self.worker:
            return
        if key and (basis is None or self.switching):
            self.write_message = tr("Setting canceled: the audio target changed.")
            presentation.sync_controls()
            return
        if key:
            # A value waiting behind a refresh can also arrive from another
            # slider. Keep only the latest request for this exact property.
            identity = target, key
            self.level_intents.pop(identity, None)
        if self.request or self.writing:
            if key:
                if self.request_level and self.request_level[0] == identity:
                    self.request = self.request_level = None
                if len(self.level_intents) < 256:
                    self.level_intents[identity] = change, basis
                    LOG.debug("Consigne de niveau en attente · %s", key)
                else:
                    self.write_message = tr("Setting refused: too many commands are pending.")
                    presentation.sync_controls()
                return
            if presentation.command_busy():
                LOG.debug(tr("Request ignored: a command is in progress."))
                return
            # An in-flight level write finishes before the command can start.
        LOG.info("Demande audio · %s", " · ".join(
            f"{key}={value['name'] if key == 'profile' else value}" for key, value in change.items()
            if key not in ("mint_expected", "context")
        ))
        presentation.prepare_command(key)
        self.write_message = self.processing_feedback = None
        self.switching = ("destination" in change or change.get("setting") in ("output", "processed_mode")
                          or change.get("setting") == "stream_layout"
                          or "processing" in change or "rate" in change or "quantum" in change)
        if self.request and self.request_level and not self.switching:
            identity, previous_basis = self.request_level
            self.level_intents = {identity: (self.request[1], previous_basis), **self.level_intents}
        if change.get("setting") == "stream_layout" and target.model == "ae7":
            self.output_pending = "5.1" if change["value"] == 6 else "2.0"
        elif (change.get("setting") == "output" and isinstance(target, audio.PlaybackTarget)
              and target.model == "ae7" and target.route.name == ae9_card.UPSTREAM_OUTPUT_PORT):
            self.output_pending = change["value"]
        elif isinstance(target, audio.OpticalPath) and ("destination" in change or change.get("setting") == "output"):
            self.output_pending = change.get("value") or change.get("port") or change["destination"]
        elif (isinstance(target, audio.PlaybackTarget) and target.model == "zxr"
              and change.get("setting") in ("output", "processed_mode")):
            if change["setting"] == "output" and change["value"] not in audio.DIRECT_PORTS and not audio.direct_pcm1(latest):
                change.setdefault("mint_expected", audio.mint_context(latest))
            self.output_pending = change["value"]
        elif ("processing" in change and target.model == "zxr" and audio.direct_pcm1(latest)):
            self.output_pending = change["processing"]
        if self.output_pending:
            # Bound queue residence only. An emitted write has its own readback deadline.
            self.output_deadline = GLib.get_monotonic_time() + 6_000_000
        self.request = target, change
        self.request_level = ((target, key), basis) if key else None
        if self.switching:
            self.level_intents.clear()
            presentation.present_switching()
        presentation.sync_controls()
        presentation.start_request()

    def start_request(self, presentation):
        if self.pending is not None or self.writing:
            return
        latest = presentation.deferred_snapshot or presentation.snapshot
        if self.request is None:
            while self.level_intents:
                target, key = next(iter(self.level_intents))
                change, basis = self.level_intents.pop((target, key))
                capture_ok = (not isinstance(target, audio.CaptureTarget) or presentation.page == "mixer"
                              or (presentation.page == "recording" and presentation.capture_key == target.source))
                if capture_ok and audio.level_readback(latest, target, key) == basis:
                    presentation.queue_request(target, **change)
                    return
                self.write_message = tr("Setting canceled: the target or audio value changed.")
                LOG.info("%s · %s", self.write_message, key)
                presentation.sync_controls()
        if self.cancel_stale_output(presentation, latest):
            presentation.sync_controls()
            return
        if self.pending is None and self.request:
            target, change = self.request
            self.request = None
            level, self.request_level = self.request_level, None
            if presentation.refuse_ae9_request(latest, target, change):
                self.level_intents.clear()
                self.switching = False
                return
            if level and audio.level_readback(latest, target, level[0][1]) != level[1]:
                self.write_message = tr("Setting canceled: the target or audio value changed.")
                LOG.info("%s · %s", self.write_message, level[0][1])
                presentation.sync_controls()
                presentation.start_request()
                return
            self.active_level = level[0] if level else None
            expected = {"expected_level": level[1]} if level else {}
            self.writing = True
            if isinstance(target, audio.OpticalPath):
                if change.get("setting") == "output":
                    presentation.start_worker(audio.change_optical_rca, target, context=change["mint_expected"])
                else:
                    operation = (audio.change_default if "destination" in change else
                                 audio.change_optical_mute if "muted" in change else audio.change_optical_volume)
                    presentation.start_worker(operation, target, **change, **expected)
            elif "listen" in change:
                cancel = presentation.listen_cancel
                presentation.start_worker(audio.run_ae9_listen, target, change["listen"], cancel,
                                  change["listen_expected"], lambda mode: self.publish_if_open(presentation.listen_started, mode),
                                  progress=lambda snap: self.publish_if_open(presentation.listen_progress, cancel, snap))
            elif isinstance(target, audio.CaptureTarget):
                presentation.start_worker(audio.change_capture, target, key=change["capture_key"], value=change["value"], **expected,
                                  **({"voice_expected": change["voice_expected"]} if "voice_expected" in change else {}))
            elif isinstance(target, audio.StreamTarget):
                presentation.start_worker(audio.change_application, target, **change, **expected)
            elif "routing" in change:
                presentation.start_worker(audio.change_zxr_routing, target, **change)
            elif "profile" in change:
                presentation.start_worker(audio.change_sbx_profile, target, **change)
            elif "processing" in change:
                presentation.invalidate_playback_confirmation()
                self.processing_request = change["processing"]
                presentation.sync_controls()
                presentation.start_worker(audio.change_processing, target, self.processing_request,
                                  report=presentation.report_playback, preference=change.get("preference"),
                                  **{key: change[key] for key in ("mint_expected", "approved_mode") if key in change})
            elif "quantum" in change:
                presentation.start_worker(audio.change_quantum, target, change["quantum"], change["approved_plan"])
            elif "rate" in change:
                if change.get("authorize_rate"):
                    self.rate_authorization = target
                presentation.start_worker(audio.change_playback_rate, target, change["rate"],
                                  replace_forcing=change.get("replace_forcing", False),
                                  approved_clock=change.get("approved_clock"), approved_plan=change.get("approved_plan"),
                                  report=presentation.report_playback, restoring=change.get("restoring", False))
            elif "setting" in change:
                key = change["setting"]
                # These settings leave the route in place. render() still
                # invalidates the target if the next observation differs.
                if (not level and key not in LIVE_SETTINGS and key not in audio.EQ_CONTROLS
                        and key not in ("eq_flat", "sbx_scout")
                        and not (target.model == "ae9" and key in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS))):
                    presentation.invalidate_playback_confirmation()
                if key == "output":
                    presentation.start_worker(audio.change_setting, target, report=presentation.report_playback, **change)
                else:
                    presentation.start_worker(audio.change_setting, target, **change, **expected)
            elif "channels" in change:
                token = presentation.test_cancel
                presentation.start_worker(
                    audio.test_channels, target, change["channels"], token,
                    lambda channel: self.publish_if_open(presentation.show_active_channel, token, channel),
                    expected=change.get("mint_expected"),
                )
            else:
                presentation.start_worker(audio.change_playback, target, **change, **expected)

    def cancel_capture_intents(self):
        for identity in tuple(self.level_intents):
            if isinstance(identity[0], audio.CaptureTarget):
                del self.level_intents[identity]
        if self.request and isinstance(self.request[0], (audio.CaptureTarget, audio.StreamTarget)):
            self.request = self.request_level = None
