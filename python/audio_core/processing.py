# SPDX-License-Identifier: GPL-2.0-only
"""Direct, DSP and SBX transitions on the qualified playback path.

Card-specific policies remain in cards. Shared ALSA admission, fresh
observations and route changes enter through the existing facade.
"""
from dataclasses import replace
import logging
import time

from i18n import gettext_text as tr
import rate_preferences as rates
from audio_types import route_binding
from audio_writer import CURRENT, WriteRefused
from cards import ae7, ae9 as ae9_card, zxr as zxr_card
from cards.ae7 import (
    ae7_reported_path, processing_path_block, processing_sbx_remaining, sbx_master_on_dsp,
)
from cards.common import SBX
from cards.zxr import (
    ZXR_PORTS, zxr_playing_streams, zxr_processed_output, zxr_sbx_master_choices, zxr_speaker_direct,
)
from .rate_control import (
    admit_rate_change, ae9_format_basis, check_clock, clock_consent,
    observed_clock_text, processing_rate_plan, retain_confirmed_clock, prepare_mode_clock, rate_stream_identity,
    RATE_PREVIEW_CHANGED, RATE_AWAITING_PCM, transfer_profile_clock,
)
from .routes import ae9_switch_basis, mint_context
from .targets import processing_mode, direct_pcm1, requested_processing, zxr_processing_clock_block

LOG = logging.getLogger("open_blaster.audio")


class ProcessingReadback(str):
    """An ALSA setting was confirmed without measuring the effective converter path."""


class PlaybackContinued(ProcessingReadback):
    """Confirmed SBX readback with uninterrupted PCM and stream identity."""


def processed_mode_block(snapshot, *, choices_for):
    preparing = bool(clock_consent(snapshot, mode="DSP"))
    outputs = choices_for(snapshot, "output", preparing=preparing) if direct_pcm1(snapshot) else None
    reason = zxr_card.processed_mode_block(snapshot.card, snapshot.session, outputs, preparing=preparing)
    if reason and outputs is not None and snapshot.session.graph_clock:
        clock = snapshot.session.graph_clock
        if ((clock.forced_rate or clock.forced_quantum)
                and zxr_card.processed_clock_block(snapshot.card, snapshot.session, output="Enceintes")):
            reason += " " + tr("On PCM 1, adjust the override from the client that controls it.")
    return reason


def processing_choices(snapshot, *, choices_for):
    card = snapshot.card
    target = snapshot.playback_target()
    if snapshot.generation is None or not card or not target or not route_binding(target):
        return ()
    preparing = bool(clock_consent(snapshot, mode="DSP"))
    if card.key == "ae9":
        return ae9_card.processing_choices(snapshot, choices_for, preparing=preparing)
    if card.key == "zxr":
        direct = direct_pcm1(snapshot)
        outputs = choices_for(snapshot, "output", preparing=preparing) if direct or zxr_speaker_direct(card) else ()
        return zxr_card.processing_choices(snapshot, outputs, direct_pcm1=direct, preparing=preparing)
    if not card.settings.get("direct"):
        return ()
    return ae7.processing_choices(card, choices_for(snapshot, "direct"), choices_for(snapshot, "sbx_master"))


def trace_processing(snapshot, mode):
    card, session = snapshot.card, snapshot.session
    controls = card.settings if card else {}
    route = session.playback_route if session else None
    LOG.debug("Bascule %s · état ALSA=%s · Direct=%s · maître SBX=%s · PCM=%s %s · "
              "PipeWire nœud=%s série=%s format=%s fréquence=%s · génération=%s.",
              mode, card.processing if card else None, controls.get("direct"), controls.get("sbx_master"),
              card.pcm if card else None, card.pcm_format if card else None,
              route.node_id if route else None, route.serial if route else None,
              session.node_format if session else None, session.node_rate if session else None, snapshot.generation)


def change_confirmed_mode(target, mode, approved, *, report, mint_expected, observe,
                          processing_choices, ae9_processing_basis, change_mode, return_to_processed_mode, wait_rate):
    """Use one approval for one clock key and one qualified mode change."""
    before = observe()
    writer = CURRENT.get()
    if (not writer or target != approved.target or approved != clock_consent(before, mode=mode)
            or mode not in processing_choices(before)
            or (target.model == "ae9" and mint_expected != ae9_processing_basis(before, mode))
            or (target.model == "zxr" and mint_expected != mint_context(before))):
        return before, RATE_PREVIEW_CHANGED
    active = bool(before.card.pcm or before.session.playback_active)
    try:
        if mode == "Direct":
            check_clock(target, before, before.clock_observation)
            after, error = change_mode(target, mode, report=report, mint_expected=mint_expected,
                                       expected_clock=before.clock_observation)
            if error and not isinstance(error, ProcessingReadback):
                return after, f"{error} {observed_clock_text(after)}"
            renewed = clock_consent(after, mode=mode)
            # The legacy PCM 0 Direct switch disables the master controls.
            current = after.playback_target()
            same = current == target or (target.model == "zxr" and current
                                        and replace(current, volume=target.volume, mute=target.mute) == target)
            if (not renewed or not same or renewed.plan != approved.plan
                    or requested_processing(after.card) != "Direct"
                    or after.core_generation != before.core_generation or after.rate_policy != before.rate_policy
                    or after.clock_observation != before.clock_observation
                    or after.session.graph_clock != before.session.graph_clock
                    or rate_stream_identity(before) != rate_stream_identity(after)):
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            after, expected, error = prepare_mode_clock(
                after, mode, renewed, observe=observe, wait_rate=wait_rate, report=report)
        else:
            ready, expected, error = prepare_mode_clock(
                before, mode, approved, observe=observe, wait_rate=wait_rate, report=report)
            if error:
                return ready, f"{error} {observed_clock_text(ready)}"
            if direct_pcm1(ready):
                after, error = return_to_processed_mode(ready, target, mode)
            else:
                basis = ae9_processing_basis(ready, mode) if target.model == "ae9" else None
                after, error = change_mode(target, mode, report=report, mint_expected=basis,
                                           expected_clock=expected)
        if error and not isinstance(error, ProcessingReadback):
            return after, f"{error} {observed_clock_text(after)}"
        final = after.playback_target()
        profile_return = target.model == "zxr" and direct_pcm1(before) and mode != "Direct"
        if (not final or not after.session or after.clock_observation != expected
                or after.core_generation != before.core_generation
                or after.rate_policy != before.rate_policy
                or after.session.graph_clock != replace(before.session.graph_clock, forced_rate=approved.plan.rate)):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        path = "DSP" if mode == "SBX" and target.model == "ae9" else mode
        fresh, message = wait_rate(final, expected, approved.plan, mode=path, active=active, report=report)
        observed = requested_processing(fresh.card) if target.model == "zxr" else processing_mode(fresh.card)
        if target.model == "ae9" and not fresh.card.settings.get("sbx_master"):
            observed = fresh.card.processing
        if not message and observed != mode:
            return fresh, tr("The requested processing mode is not confirmed by the PCM.") + " " + observed_clock_text(fresh)
        if message and message != RATE_AWAITING_PCM:
            return fresh, f"{message} {observed_clock_text(fresh)}"
        if profile_return and (not message or message == RATE_AWAITING_PCM and fresh.card.pcm_released):
            if final.route.output != "Enceintes":
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            fresh = transfer_profile_clock(ready, fresh)
        return fresh, message or error
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Switch interrupted; changes may have been partially applied: {error} {clock}").format(
            error=error, clock=observed_clock_text(fresh))


def change_processing(target, mode, *, report=None, preference=None, mint_expected=None, expected_clock=None,
                      observe, processing_choices, ae9_processing_basis, change_ae9_scalar, choices_for,
                      change_zxr_processing, _change_processing):
    if target and target.model == "ae9":
        before = observe()
        if (mint_expected is None or before.playback_target() != target
                or expected_clock is not None and before.clock_observation != expected_clock
                or mode not in processing_choices(before)
                or mint_expected != ae9_processing_basis(before, mode)):
            return before, tr("Control unavailable for this output.")
        want_direct = mode == "Direct"
        if ae9_card.active_value(before.card.settings, "direct") != want_direct:
            after, error = change_ae9_scalar(before, target, "direct", want_direct,
                                             ae9_format_basis(before))
            if error or want_direct:
                return after, error
            if (after.playback_target() != target or ae9_switch_basis(after) != ae9_switch_basis(before)
                    or after.ae9_command_blocker(before, "identity")
                    or expected_clock is not None and after.clock_observation != expected_clock):
                return after, tr("The output changed during the switch.")
            before = after
            if report:
                report(before)
        if want_direct or before.card.settings.get("sbx_master") is None:
            return before, None
        want_sbx = mode == "SBX"
        if ae9_card.active_value(before.card.settings, "sbx_master") == want_sbx:
            return before, None
        if want_sbx not in choices_for(before, "sbx_master"):
            return before, tr("Control unavailable for this output.")
        return change_ae9_scalar(before, target, "sbx_master", want_sbx,
                                 ae9_switch_basis(before))
    if target and target.model == "zxr":
        before = observe() if expected_clock else None
        if before and before.clock_observation != expected_clock:
            return before, RATE_PREVIEW_CHANGED
        return change_zxr_processing(target, mode, report, before=before)
    try:
        return _change_processing(target, mode, report, preference, expected_clock=expected_clock)
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Switch interrupted; changes may have been partially applied: {error} {clock}").format(error=error, clock=observed_clock_text(fresh))


def change_zxr_processing(target, mode, report, *, before=None,
                          observe, processing_choices, write_zxr_control, zxr_setting_reader,
                          zxr_same_playback_route):
    initial = before = observe() if before is None else before
    if direct_pcm1(before):
        return before, tr("Return to Speakers on PCM 0 needs confirmation.")
    # A processing request has no approval for a Mint profile change.
    if mode == "Direct" and zxr_speaker_direct(before.card):
        return before, tr("Direct on speakers requires confirmation of the RCA Direct profile · PCM 1.")
    if before.playback_target() == target and mode in ("DSP", "SBX"):
        if reason := zxr_processing_clock_block(before):
            return before, reason
    if before.playback_target() != target or mode not in processing_choices(before):
        return before, tr("ZxR switching unavailable for this output.")
    card = before.card
    output = card.settings["output"].value
    desired = requested_processing(card)
    clock = before.session.graph_clock
    if (desired == "Direct" and mode != "Direct" and card.requested_output == "Casque"
            and clock and clock.forced_rate > max(rates.ZXR_DSP)):
        return before, tr("Select and confirm a sample rate of 96 kHz or less before leaving Direct.")
    if mode == desired:
        return before, tr("Requested value already observed · PCM 0 path unconfirmed.")
    crossing = output == "Direct Stereo" or mode == "Direct"
    active = bool(card.pcm or before.session.playback_active)
    streams = zxr_playing_streams(before)
    LOG.debug("ZxR %.6f · demande %s · ALSA %s · PCM %s %s · flux %s.",
              time.monotonic(), mode, output, card.pcm_endpoint, card.pcm, sorted(streams))
    if active and (card.pcm_endpoint != "pcm0p" or not streams):
        return before, tr("Switch canceled: PCM 0 and active stereo links are unconfirmed.")
    if crossing:
        port = ZXR_PORTS.get(card.requested_output)
        if not port:
            return before, tr("Switch canceled: ALSA port unconfirmed.")
        value = "Direct Stereo" if mode == "Direct" else port
        before, error = write_zxr_control(
            before, target, zxr_card.OUTPUT_SELECT, value, output,
            qualify=lambda fresh: (fresh.card.pcm == card.pcm and zxr_playing_streams(fresh) == streams
                                   and zxr_card.speaker_layout(fresh.card) == zxr_card.speaker_layout(card)
                                   and fresh.session.graph_clock == initial.session.graph_clock),
            watch_links=active, expected_clock=initial.clock_observation,
        )
        if error:
            return before, error
        if report:
            report(before)
        LOG.debug("ZxR %.6f · Output Select relu %s · PCM %s.", time.monotonic(), value, before.card.pcm)
        if mode == "Direct" and port == "Headphones":
            setting = before.card.settings.get("direct_output")
            if not setting:
                return before, tr("Direct read back · headphone selection unconfirmed.")
            before, error = write_zxr_control(before, before.playback_target(), zxr_card.DIRECT_OUTPUT, port, setting.value,
                                              zxr_setting_reader("direct_output"))
            if error:
                return before, tr("Direct read back · headphone selection unconfirmed. {error}").format(error=error)
            if report:
                report(before)

    resumed = closed = False
    if crossing and active:
        deadline = time.monotonic() + 4
        crossed = before
        while True:
            writer = CURRENT.get()
            if writer and writer.closing.is_set():
                return before, tr("Switch interrupted: closing.")
            if (not zxr_same_playback_route(before, target)
                    or any(before.card.settings.get(key) != crossed.card.settings.get(key)
                           for key in ("output", "direct_output", "sbx_scout"))):
                return before, tr("ALSA command read back · target changed while resuming.")
            closed |= before.card.pcm_released
            if (before.card.pcm_endpoint == "pcm0p" and initial.card.pcm_started and before.card.pcm_started
                    and before.card.pcm_started != initial.card.pcm_started
                    and before.session.playback_active and zxr_playing_streams(before)):
                resumed = True
                LOG.debug("ZxR %.6f · PCM 0 démarré %s · fermeture observée %s · flux %s.",
                          time.monotonic(), before.card.pcm, closed, sorted(zxr_playing_streams(before)))
                break
            if time.monotonic() >= deadline:
                return before, tr("ALSA command read back · PCM restart unconfirmed.")
            time.sleep(.15)
            before = observe()
            if report:
                report(before)
    replaced_stream = resumed and zxr_playing_streams(before) != streams
    state = tr("PCM reopened and restarted · ") if resumed and closed else tr("PCM restarted · ") if resumed else ""
    if replaced_stream:
        state += tr("stream replaced · ")
    if mode != "Direct":
        if reason := zxr_processing_clock_block(before):
            return before, reason
        master = before.card.settings.get("sbx_master")
        if not master:
            return before, tr("Output read back · SBX master became unavailable.")
        enable_sbx = mode == "SBX"
        if master.value != enable_sbx:
            if replaced_stream or enable_sbx not in zxr_sbx_master_choices(before):
                return before, tr("ALSA command read back · {state}SBX master preserved.").format(state=state)
            guards = (("sbx_scout", before.card.settings.get("sbx_scout")),)
            pcm, started = before.card.pcm, before.card.pcm_started
            before, error = write_zxr_control(
                before, before.playback_target(), SBX, enable_sbx, master.value,
                zxr_setting_reader("sbx_master", guards=guards),
                qualify=lambda fresh: enable_sbx in zxr_sbx_master_choices(fresh)
                and not zxr_processing_clock_block(fresh)
                and zxr_card.speaker_layout(fresh.card) == zxr_card.speaker_layout(card)
                and fresh.session.graph_clock == initial.session.graph_clock
                and fresh.card.pcm == pcm and fresh.card.pcm_started == started
                and zxr_playing_streams(fresh) == streams,
                watch_links=active, expected_clock=before.clock_observation,
            )
            if error:
                return before, tr("Output read back · SBX master unconfirmed. {error}").format(error=error)
            if active and not crossing:
                if (before.card.pcm != pcm or before.card.pcm_started != started
                        or zxr_playing_streams(before) != streams or not before.session.playback_active):
                    return before, tr("SBX master read back · PCM or stream continuity unconfirmed.")
                if (zxr_card.separate_pcms(before.card) and started
                        and before.card.pcm_confirmed and before.card.pcm_endpoint == "pcm0p"
                        and requested_processing(before.card) == mode):
                    return before, PlaybackContinued(
                        tr("SBX enabled · Playback continued") if enable_sbx
                        else tr("SBX disabled · Playback continued"))
                state = tr("PCM still playing · ")
    if mode != "Direct" and (reason := zxr_processing_clock_block(before)):
        return before, reason
    return before, ProcessingReadback(tr("ALSA command read back · {state}effective path not measured.").format(state=state))


def _change_processing(target, mode, report, preference, *, expected_clock=None,
                       observe, processing_choices, change_setting, apply_rate_plan, wait_rate):
    snapshot = observe()
    trace_processing(snapshot, mode)
    if not target or target.generation is None or snapshot.playback_target() != target:
        return snapshot, tr("Switch canceled: AE-7 output or PipeWire connection unconfirmed.")
    if mode not in processing_choices(snapshot):
        return snapshot, tr("Switch unavailable: check the Direct switch, SBX master and Scout.")

    want_direct = mode == "Direct"
    card = snapshot.card
    session = snapshot.session
    if not card or not session:
        return snapshot, tr("Switch canceled: the card or session is unavailable.")
    started_with_pcm = bool(card.pcm or session.playback_active)
    writer = CURRENT.get()
    owner = writer.clock_owner if writer else None
    expected = expected_clock
    if expected and snapshot.clock_observation != expected:
        return snapshot, RATE_PREVIEW_CHANGED
    if (want_direct and preference and preference.rate == 0 and owner
            and owner.auto_before_limit is not None):
        # Refuse a stale restoration before touching even the ALSA switch.
        expected = admit_rate_change(target, snapshot)
        snapshot = replace(snapshot, clock_observation=expected)
    plan, auto_before_limit = processing_rate_plan(snapshot, mode, preference, owner=owner)
    if plan and (session.channels != 2 or not card.pcm_confirmed):
        return snapshot, tr("Rate adaptation unavailable: stereo PCM unconfirmed.")
    if plan and expected is None:
        expected = admit_rate_change(target, snapshot)

    def clock_guard(fresh):
        if expected is not None:
            return check_clock(target, fresh, expected)

    changed_switch = card.settings["direct"].value != want_direct
    if changed_switch:
        snapshot, error = change_setting(target, setting="direct", value=want_direct, report=report,
                                         admit=clock_guard)
        trace_processing(snapshot, mode)
        if error:
            return snapshot, error
    if plan and not want_direct:
        expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode,
                                   auto_before_limit=auto_before_limit)
        snapshot, error = wait_rate(target, expected, plan, mode=mode, active=started_with_pcm, report=report)
        if error:
            return snapshot, error

    deadline = time.monotonic() + 3
    while True:
        card, session = snapshot.card, snapshot.session
        if not card or not session or snapshot.playback_target() != target:
            return snapshot, tr("The output changed during the switch.")
        switch = card.settings.get("direct")
        if not switch or switch.value != want_direct:
            return snapshot, tr("The Direct switch changed during the transition.")
        if writer and writer.closing.is_set():
            return snapshot, tr("Switch interrupted: closing.")
        clock_guard(snapshot)
        if reason := processing_path_block(card, mode):
            return snapshot, reason + processing_sbx_remaining(card, mode)
        reported = ae7_reported_path(card)
        master = sbx_master_on_dsp(card)
        pcm_ready = bool(card.pcm) or not (started_with_pcm or session.playback_active)
        if pcm_ready and want_direct and reported == "Direct":
            if plan:
                expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode)
                return wait_rate(target, expected, plan, mode=mode, active=started_with_pcm, report=report)
            if expected_clock:
                return snapshot, None
            return snapshot, tr("Direct reported by ALSA · DAC confirmation unavailable.")
        if pcm_ready and not want_direct and master and reported:
            break
        if not started_with_pcm and not card.pcm and not session.playback_active and reported:
            return snapshot, (tr("{mode} requested · observed path: {path}. The driver is waiting for a compatible PCM to be prepared.").format(mode=mode, path=processing_mode(card))
                              + processing_sbx_remaining(card, mode))
        reopening = changed_switch and started_with_pcm and not card.pcm_confirmed
        if (reported is None and not reopening) or time.monotonic() >= deadline:
            return snapshot, (tr("{mode} requested · switch read back, effective path unconfirmed. The driver did not report the switch.").format(mode=mode))
        time.sleep(.15)
        snapshot = observe()
        trace_processing(snapshot, mode)
        if report:
            report(snapshot)

    want_sbx = mode == "SBX"
    if master.value == want_sbx:
        return snapshot, None
    snapshot, error = change_setting(target, setting="sbx_master", value=want_sbx, report=report,
                                     require_dsp=True, require_open_pcm=started_with_pcm or session.playback_active,
                                     admit=clock_guard)
    trace_processing(snapshot, mode)
    if error:
        return snapshot, error
    clock_guard(snapshot)
    card, session = snapshot.card, snapshot.session
    if not card or not session or snapshot.playback_target() != target:
        return snapshot, tr("The output changed during the SBX adjustment.")
    if reason := processing_path_block(card, mode):
        return snapshot, reason
    master = sbx_master_on_dsp(card)
    if (not master or master.value != want_sbx
            or ((started_with_pcm or session.playback_active) and not card.pcm)):
        return snapshot, tr("{mode} requested · the driver did not confirm the processed path and SBX master.").format(mode=mode)
    return snapshot, None


def _same_profile_destination(before, after, fresh, target, pcm):
    return (target is not None and fresh.playback_target() == target
            and before.core_generation == after.core_generation == fresh.core_generation
            and fresh.session.analog_node == target.route.node_id and fresh.session.analog_pcm == pcm
            and fresh.session.default_sink == after.session.default_sink
            and fresh.session.configured_sinks == after.session.configured_sinks)


def _running_stereo(snapshot):
    session = snapshot.session
    return zxr_playing_streams(snapshot).intersection(
        app.serial for app in session.applications if app.running and not app.system_sound
        and app.sink_nodes == (session.analog_node,))


class _ProfilePlayback:
    """Track only the players on the departing analog path, never a meter."""

    def __init__(self, before):
        session = before.session
        self.streams = _running_stereo(before) if session.playback_active else frozenset()
        players = [app for app in session.applications if session.analog_node in app.sink_nodes]
        self.need_pcm = (bool(before.card.pcm or session.playback_active)
                         and (not players or not all(app.system_sound for app in players)))
        self.deadline = time.monotonic() + 4
        self.recreate_until = None

    def check(self, current, pcm):
        """Return a reason to wait and a separate notice about a departed player."""
        if not self.need_pcm:
            return None, None
        card, session = current.card, current.session
        notice = None
        if self.streams:
            running = _running_stereo(current)
            # Suspended players can disappear from applications. Only a
            # complete inventory proves that a stream node has gone away.
            present = session.zxr_playback_nodes
            remaining = self.streams if present is None else self.streams & present
            if not remaining:
                if not running:
                    # Some applications destroy the old node before creating
                    # the new one. Never extend the overall switch deadline.
                    now = time.monotonic()
                    if self.recreate_until is None:
                        self.recreate_until = min(self.deadline, now + .6)
                    if now < self.recreate_until:
                        return tr("No playback stream observed"), None
                    return None, tr("No playback stream observed")
                notice = ProcessingReadback(tr("ALSA command read back · {state}effective path not measured.").format(
                    state=tr("stream replaced · ")))
            if not session.playback_active or not remaining <= running:
                return tr("{mode} unconfirmed.").format(mode=tr("Playback stream")), None
        # A mono player still needs a running PCM, without a stereo link requirement.
        if (not card.pcm_confirmed or not card.pcm or not card.pcm_started
                or card.pcm_endpoint != f"pcm{pcm}p" or session.node_rate != card.pcm[0]):
            return tr("ALSA command read back · PCM restart unconfirmed."), None
        return None, notice


def wait_profile_playback(before, after, *, released, observe):
    """Read only, after the profile and any authorized clock release."""
    target = after.playback_target()
    pcm = "1" if target and target.route.output in zxr_card.DIRECT_PORTS else "0"
    baseline = after if released else before
    expected = baseline.clock_observation or after.clock_observation
    fresh = after
    playback = _ProfilePlayback(before)
    while True:
        if CURRENT.get().closing.is_set():
            return fresh, tr("Switch interrupted: closing.")
        if not _same_profile_destination(before, after, fresh, target, pcm):
            return fresh, tr("ALSA command read back · target changed while resuming.")
        # A PCM without links can lack a clock observation until it runs.
        if (fresh.session.graph_clock != baseline.session.graph_clock
                or expected and fresh.clock_observation and fresh.clock_observation != expected):
            return fresh, tr("The clock changed during the switch.")
        pending, notice = playback.check(fresh, pcm)
        if not pending or time.monotonic() >= playback.deadline:
            return fresh, pending or notice
        time.sleep(.08)
        fresh = observe()


def return_to_processed_mode(before, target, mode, *,
                             switch_mint_output, observe, processed_mode_block, processing_choices,
                             change_zxr_processing):
    after, error = switch_mint_output(before, target, "Enceintes")
    if error:
        return after, tr("Return to PCM 0 incomplete. {error}").format(error=error)
    new_target = after.playback_target()
    # Confirm the replacement independently before binding an ALSA command.
    fresh = observe()
    partial = tr("Speakers profile read back. Switch incomplete. ")
    # observe() only supplies a revision when the PCM qualifies. Do not
    # mistake a PREPARED PCM for a new revision or authorize an ALSA write on it.
    expected = before.clock_observation or after.clock_observation
    was_playing = bool(before.card.pcm or before.session.playback_active)
    playback = _ProfilePlayback(before)
    # Do not let a temporary change disappear while waiting for PCM 0.
    while True:
        if (not _same_profile_destination(before, after, fresh, new_target, "0")
                or new_target.route.output != "Enceintes" or not zxr_processed_output(fresh.card)
                or fresh.card.requested_output != "Enceintes"):
            return fresh, partial + tr("PCM 0 target replaced or unconfirmed.")
        if reason := processed_mode_block(fresh):
            return fresh, partial + reason
        if zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(before.card):
            return fresh, partial + tr("The speakers layout changed during the switch.")
        if (fresh.session.graph_clock != before.session.graph_clock
                or fresh.session.graph_clock != after.session.graph_clock
                or after.clock_observation is not None and after.clock_observation != expected
                or fresh.clock_observation is not None and expected is not None and fresh.clock_observation != expected):
            return fresh, partial + tr("The clock changed during the switch.")
        master = fresh.card.settings.get("sbx_master")
        if not master or master.value is None or master != after.card.settings.get("sbx_master"):
            return fresh, partial + tr("SBX master changed or unconfirmed.")
        if CURRENT.get().closing.is_set():
            return fresh, partial + tr("PCM 0 target replaced or unconfirmed.")
        pending, notice = playback.check(fresh, "0")
        if notice and not _running_stereo(fresh):
            return fresh, notice if requested_processing(fresh.card) == mode else partial + notice
        if not pending:
            break
        if time.monotonic() >= playback.deadline:
            return fresh, partial + pending
        time.sleep(.08)
        fresh = observe()
    if requested_processing(fresh.card) == mode:
        return fresh, notice
    if ((was_playing and before.clock_observation is None)
            or expected is not None and fresh.clock_observation != expected):
        return fresh, partial + tr("PipeWire clock unconfirmed.")
    if mode not in processing_choices(fresh):
        return fresh, partial + tr("The SBX master control is unavailable on PCM 0.")
    result, message = change_zxr_processing(new_target, mode, None, before=fresh)
    if result.playback_target() != new_target or requested_processing(result.card) != mode:
        return result, partial + (message or tr("{mode} unconfirmed.").format(mode=mode))
    return result, notice or message


def ae9_processing_basis(snapshot, mode, *, ae9_dsp_basis):
    master = snapshot.card.settings.get("sbx_master") if snapshot.card else None
    if mode == "Direct" or mode == "DSP" and (master is None or master.value is False and not master.writable):
        return ae9_format_basis(snapshot)
    return ae9_format_basis(snapshot), ae9_dsp_basis(snapshot)
