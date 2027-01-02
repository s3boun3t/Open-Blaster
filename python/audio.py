# SPDX-License-Identifier: GPL-2.0-only
"""Observe Creative audio and control the confirmed AE-7 analog output."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial, wraps
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time
from threading import Thread

from i18n import gettext_text as tr
import kit_boards as boards
import pipewire_native
from sbae9kit import ae9, mixer
from cards import ae9 as ae9_card
import rate_preferences as rates
from audio_types import (
    CaptureBinding, CaptureSource, CaptureTarget, CardState, Node, OpticalLevels, OpticalPath, OutputRoute,
    PlaybackApplication, PlaybackMonitor, PlaybackRoute, PlaybackTarget, RateConsent,
    Session, Setting, SnapshotData, StreamTarget, route_binding, route_identity, volume_percent,
)
from audio_math import confirmed_gains, route_gains, scaled_gains, stereo_balance
from audio_simulation import DEMO_CARDS, demo as _simulate_demo, _demo_stereo_card as _simulate_stereo_card
from audio_writer import CURRENT, Operation, WriteRefused
from audio_observer import OBSERVATION, decode_pw_dump
# Keep the audio.* entry points while passing the existing read substitutions at call time.
from audio_core import card_readback as _card_readback, graph as _graph
from audio_core import zxr_routing
from audio_core.card_readback import (
    mixer_control, mixer_lists_name, read_control, pci_address, pci_identifier, stereo_control, pcm_directory,
    pcm_format_at, pcm_status_at, ae7_dsp_rates, ae9_pcm_running, ae9_iec958_pcm_audio, module_attribute,
    module_build_id, ae9_fir_inventory,
)
from audio_core.graph import (
    device_params, playback_route, creative_audio_node, creative_node_props, alsa_hardware_path,
    alsa_identity_matches, hardware_audio_node, matches_card, destination_ids, object_serial, graph_index,
    mixer_levels, node_mixer_props, negotiated_format, playback_applications, default_names, default_node,
    stereo_links, ae9_mint_analog_route, ae9_acp_ports, ae9_mint_route_levels, ae9_playback_layout,
    ae9_graph_channels, ae9_capture_readers, mic_feedback, ae9_playback_graph_monitor, ae9_capture_apps,
    capture_binding, alsa_pcm_number, alsa_pcm_from_props, zxr_stereo_mix, capture_sources, test_links,
)
from cards import ae7, zxr as zxr_card

# Keep the existing audio.* names for GTK, simulations and other callers.
from cards.common import (
    EQ_BANDS, EQ_BAND_KEYS, EQ_CONTROLS, EQ_GAINS, MASTER, MASTER_SWITCH, SBX, SBX_EFFECTS,
)
from cards.ae7 import (
    ae7_reported_path, processing_path_block, processing_sbx_remaining, sbx_master_on_dsp,
    AE7_DSP_OLD, AE7_INPUT_SELECT, AE7_OUTPUTS, CAPTURE_CONTROLS, CAPTURE_PCMS,
    DIRECT, DSP_CONTROLS, HP_DIRS, HP_KEYS, OUTPUT, PLAYBACK_CONTROLS, SBX_CONTROLS,
)
from cards.zxr import (
    uses_pcm1, zxr_capture_prerequisite, zxr_gains, zxr_processed_output, zxr_rate_driver,
    zxr_playing_streams, zxr_processed_controls, zxr_running_stereo_192, zxr_sbx_master_choices,
    zxr_speaker_direct, zxr_stereo_levels, zxr_stereo_peak,
    DIRECT_PORTS, RCA_DIRECT, ZXR_CAPTURE_CONTROLS, ZXR_CAPTURE_PCMS, ZXR_INTEGER_RANGES, ZXR_MIC_BANDS,
    ZXR_MIC_LEVEL, ZXR_MIC_SWITCH, ZXR_OUTPUTS, ZXR_PLAYBACK_CONTROLS, ZXR_PORTS,
    ZXR_SCOUT_SETTINGS, ZXR_SPEAKER_CHANNELS, ZXR_SPEAKER_CONTROLS, ZXR_STEREO_MIX_PROFILES,
)

from audio_core import targets as _targets
from audio_core.targets import (
    PROCESSING_MODES, native_optical_blocker, optical_playback_pcm,
    optical_target, optical_level, optical_destination, optical_return_ports, optical_rca_target, optical_active,
    application_stream, application_level, capture_level, capture_balance, capture_session_controls, capture_mixer_level,
    direct_pcm1, rca_direct, playback_gains, playback_level, ae9_session_level, playback_balance,
    processing_mode, ae9_processing_selection, requested_processing, zxr_rate_ready, zxr_direct_clock_ready,
    rate_card_key, rate_choices, playable_now,
    zxr_test_blocker, dsp_waiting_rate, treatment_display, zxr_processing_clock_block, ae9_format_ready,
    test_layout, testable_channels, can_test_channels,
)
from cards.ae9 import (
    ae9_voice_choices, ae9_setup_choices, ae9_dsp_choices,
    ae9_channel_names, can_ae9_channels, ae9_master_basis, ae9_levels_agree,
)
from cards.zxr import zxr_speaker_indices, zxr_speaker_layout_clock_blocked, zxr_effect_choices
from cards.common import bass_supported, equalizer_path

from audio_core import levels as _levels
from audio_core.levels import balance_reference, level_readback, remember_mixer_balances

from audio_core import routes as _routes
from audio_core.routes import (ae9_same_defaults, ae9_switch_basis, mint_context,
                               mint_default_compatible, optical_context)

from audio_core import rate_control as _rate_control
from audio_core.rate_control import (
    RATE_AWAITING_PCM,
    RATE_PCM_INCOMPLETE,
    RATE_PREVIEW_CHANGED,
    playback_rate_plan,
    zxr_rate_scope,
    zxr_auto_direct_release,
    zxr_direct_auto_ready,
    zxr_offer_direct_auto,
    startup_rate_plan,
    pending_dsp_rate_plan,
    check_clock,
    admit_rate_change,
    retain_confirmed_clock,
    observed_clock_text,
    rate_mode_matches,
    zxr_rate_reconfirmed,
    rate_streams,
    rate_request_plan,
    zxr_rate_context,
    zxr_speaker_layout_preparation,
    rate_consent,
    clock_consent,
    processing_rate_plan,
    ae9_format_basis,
    ae9_format_context,
)
from audio_core import processing as _processing
from audio_core.processing import (
    PlaybackContinued,
    trace_processing,
)

from audio_core import effects as _effects
from audio_core.effects import (
    ae9_voice_basis,
    ae9_dsp_basis,
    ae9_setting_basis,
    ae9_dsp_delta,
    verify_zxr_scout,
)
from audio_core import profiles as _profiles
from audio_core.profiles import (
    ae9_setup_basis,
    headphone_profiles,
)
from audio_core import listening as _listening
from audio_core.listening import (
    ae9_listen_basis,
    ae9_listen_modes,
    ae9_dsp_path_ready,
    channel_block,
)

LOG = logging.getLogger("open_blaster.audio")
TEST_TOKEN = ContextVar("ae9_test_token", default=None)
LISTEN_PERMISSION = ContextVar("ae9_listen_permission", default=None)
LISTEN_EMITTED = ContextVar("ae9_listen_emitted", default=None)
READ_ENV = ContextVar("audio_read_environment", default=None)
MINT_PROFILE_DEVICE = ContextVar("audio_mint_profile_device", default=None)
CARD_LOST = "Carte audio perdue. Nouveau relevé requis."


@dataclass(frozen=True)
class Snapshot(SnapshotData):
    def playback_target(self):
        return _targets.playback_target(self)

    def capture_source(self, key):
        return self.session.inputs.get(key) if self.card and self.session else None

    def identified_capture(self, key):
        return _targets.identified_capture(self, key)

    def capture_meter_target(self, key):
        """A read-only observation never grants mixer or ALSA write access."""
        return _targets.capture_meter_target(self, key)

    def ae9_observation_ready(self):
        return _targets.ae9_observation_ready(self)

    def ae9_command_blocker(self, previous, family):
        """Check family preconditions on two observations of the same card."""
        return _targets.ae9_command_blocker(self, previous, family)

    def ae9_acm_target(self, key="mic"):
        return _targets.ae9_acm_target(self, key)

    def ae9_capture_reason(self, key):
        return _targets.ae9_capture_reason(self, key)

    def ae9_capture_reader_state(self, target, token):
        """Check the dedicated reader and PCM after opening; None means still waiting."""
        return _targets.ae9_capture_reader_state(self, target, token)

    def ae9_passive_capture_pcm(self, key):
        """Recognize external PCM use for Connectique, independently of our meter."""
        return _targets.ae9_passive_capture_pcm(self, key)

    def ae9_playback_monitor(self, *, optical=False):
        return _targets.ae9_playback_monitor(self, optical=optical)

    def ae9_playback_pcm(self, *, optical=False):
        """Qualified output PCM and channel map, independent of the source layout."""
        return _targets.ae9_playback_pcm(self, optical=optical)

    def capture_target(self, key):
        return _targets.capture_target(self, key)


def session_environment():
    env = dict(os.environ, LC_ALL="C")
    env["PIPEWIRE_REMOTE"] = env.get("PIPEWIRE_REMOTE") or "pipewire-0"
    if not env.get("XDG_RUNTIME_DIR") and not env.get("PIPEWIRE_RUNTIME_DIR"):
        runtime = Path(f"/run/user/{os.getuid()}")
        try:
            if runtime.stat().st_uid == os.getuid() and (runtime / "pipewire-0").is_socket():
                env["XDG_RUNTIME_DIR"] = str(runtime)
        except OSError:
            pass
    return env


def command(*args, timeout=3):
    try:
        return subprocess.run(
            args, capture_output=True, text=True, check=True, timeout=timeout,
            env=READ_ENV.get() or session_environment(),
        ).stdout
    except subprocess.CalledProcessError as error:
        LOG.debug("%s a échoué avec le code %d.", args[0], error.returncode)
    except subprocess.TimeoutExpired as error:
        LOG.debug("%s n’a pas répondu en %s s.", args[0], error.timeout)
    except OSError as error:
        LOG.debug("%s indisponible : %s.", args[0], error.strerror)
    except (UnicodeError, subprocess.SubprocessError) as error:
        LOG.debug("%s : résultat illisible (%s).", args[0], type(error).__name__)
    return None


def alsa_target_card(target, model, *, acm=False):
    if not (model in ("ae7", "zxr") or model == "ae9" and acm) or getattr(target, "model", model) != model:
        return None
    cards = boards.find_cards()
    if ae9.reload_notice_active() or len(cards) != 1:
        return None
    card = cards[0]
    if boards.confirmed(card) and (card.key, card.id, pci_address(card)) == (model, target.alsa, target.pci):
        return card
    return None


def master_control(handle, name, control_type):
    return _card_readback.master_control(handle, name, control_type, read_control=read_control)


def read_settings(handle, controls=PLAYBACK_CONTROLS, *, zxr=False, ae9_observation=False):
    return _card_readback.read_settings(handle, controls, zxr=zxr, ae9_observation=ae9_observation,
                                        read_control=read_control)


def zxr_direct_pcm(card):
    return _card_readback.zxr_direct_pcm(card, pcm_format_at=pcm_format_at)


def observe_card(card, pci):
    return _card_readback.observe_card(card, pci, read_control=read_control, read_settings=read_settings,
                                       master_control=master_control, pcm_format_at=pcm_format_at,
                                       zxr_direct_pcm=zxr_direct_pcm)


def sink_volume(sink, route_gains, route_mute):
    return _graph.sink_volume(sink, route_gains, route_mute, command=command)


def observe_optical(card, pci, analog, optical, devices, default, sinks):
    return _graph.observe_optical(card, pci, analog, optical, devices, default, sinks,
                                  pcm_format_at=pcm_format_at)


def observe_session(card=None, pci=None, *, upstream_output=None):
    observer = OBSERVATION.get()
    if observer:
        return observer.observe_session(card, pci, READ_ENV.get() or session_environment(),
                                        decode_session, lambda: fresh_session(card, pci, upstream_output=upstream_output),
                                        upstream_output=upstream_output)
    return fresh_session(card, pci, upstream_output=upstream_output)


def fresh_objects():
    """An inventory requested now, from PipeWire itself or else pw-dump."""
    writer = CURRENT.get()
    environment = READ_ENV.get() or session_environment()
    use_direct = False
    if writer and writer.connection:
        try:
            path, device, inode = pipewire_native.endpoint(environment)
            use_direct = writer.endpoint == path and writer.identity == (device, inode)
        except OSError:
            pass
    if use_direct:
        deadline = time.monotonic() + pipewire_native.FRESH_TIMEOUT
        try:
            return pipewire_native.fresh_inventory(environment, deadline)
        except (OSError, ValueError) as error:
            LOG.debug("Lecture PipeWire directe indisponible · %s", error)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        raw = command("pw-dump", timeout=remaining)
    else:
        # With no persistent writer, unloading libpipewire leaks on every
        # isolated context. Let the short-lived process own those allocations.
        raw = command("pw-dump")
    if raw is None:
        return None
    try:
        objects = decode_pw_dump(raw)
    except ValueError:
        return None
    return None if use_direct and time.monotonic() >= deadline else objects


def fresh_session(card=None, pci=None, *, upstream_output=None):
    objects = fresh_objects()
    if not isinstance(objects, list):
        return None
    return decode_session(objects, card, pci, upstream_output=upstream_output)


def decode_session(objects, card=None, pci=None, *, upstream_output=None):
    return _graph.decode_session(objects, card, pci, sink_volume=sink_volume, observe_optical=observe_optical,
                                 test_token=TEST_TOKEN.get, upstream_output=upstream_output)


def ae9_level_request(snapshot, target, change):
    if isinstance(target, PlaybackTarget) and target.model == "ae9" and snapshot.playback_target() == target:
        return ((target.volume and change.keys() == {"percent"}
                 and type(change["percent"]) is int and 0 <= change["percent"] <= 100)
                or (target.mute and change.keys() == {"muted"} and type(change["muted"]) is bool)
                or (change.keys() == {"balance"} and type(change["balance"]) is int
                    and -100 <= change["balance"] <= 100 and can_balance(snapshot, target))
                or (change.keys() == {"channel_volume"} and can_ae9_channels(snapshot, target)
                    and isinstance(change["channel_volume"], tuple) and len(change["channel_volume"]) == 2
                    and change["channel_volume"][0] in ae9_channel_names(snapshot)
                    and type(change["channel_volume"][1]) is int and 0 <= change["channel_volume"][1] <= 100)
                or (change.keys() == {"trims"} and can_ae9_channels(snapshot, target)
                    and isinstance(change["trims"], tuple) and len(change["trims"]) == len(ae9_channel_names(snapshot))
                    and all(type(value) is int and 0 <= value <= 100 for value in change["trims"])
                    and max(change["trims"]) == 100))
    if isinstance(target, CaptureTarget) and target.model == "ae9" and change.keys() in ({"capture_key", "value"}, {"capture_key", "value", "voice_expected"}):
        return (ae9_capture_allowed(snapshot, target, change["capture_key"], change["value"])
                and ("voice_expected" not in change or change["voice_expected"] == ae9_voice_basis(snapshot)))
    if isinstance(target, StreamTarget) and target.model == "ae9" and change.keys() == {"application", "value"}:
        entry = application_stream(snapshot, target)
        if entry and (entry.muted is not None or target.capture):
            value = change["value"]
            return ((change["application"] == "volume" and bool(entry.volumes)
                     and type(value) is int and 0 <= value <= 100)
                    or (change["application"] == "mute" and entry.muted is not None and type(value) is bool))
    return False


def change_application(target, *, application, value, expected_level=None):
    return change_mixer(target, application, value, lambda snapshot: application_level(snapshot, target),
                        expected_level=expected_level)


def ae9_voice_unchanged(reader, before):
    return _effects.ae9_voice_unchanged(reader, before, read_settings=read_settings)


def ae9_monitor_start_unchanged(reader, before):
    return _effects.ae9_monitor_start_unchanged(reader, before, ae9_voice_unchanged=ae9_voice_unchanged,
                                                read_settings=read_settings)


def capture_choices(snapshot, key):
    target = snapshot.capture_target("mic")
    if snapshot.generation is None or not target:
        return ()
    if target.model == "ae7" and (not target.binding or target.binding.route is None):
        return ()
    settings = snapshot.card.capture_settings
    setting = settings.get(key)
    if not setting or not setting.writable or key == "mic_jack":
        return ()
    if snapshot.card.key == "ae9":
        if (key in ae9_card.CAPTURE_WRITES and not setting.inactive
                and ae9_card.controls_supported(snapshot.card.driver)
                and setting.choices == ae9_card.CAPTURE_WRITES[key]):
            if key in ae9_card.VOICE_CHOICES:
                return ae9_voice_choices(snapshot, key)
            if key == "monitor":
                if setting.value is True:
                    return (False,)
                permission = LISTEN_PERMISSION.get()
                return (True,) if permission and permission == ae9_listen_basis(snapshot) else ()
            return setting.choices
        return ()
    if snapshot.card.key == "zxr":
        return zxr_card.capture_choices(settings, key, setting)
    return ae7.capture_choices(settings, key, setting)


def change_mixer(target, key, value, read, *, expected_level=None):
    return _levels.change_mixer(target, key, value, read, expected_level=expected_level, observe=observe)


def commit_alsa(writer, target, handle, card, ctl, element):
    # Already inside the PipeWire and emission locks. No round trip here.
    def admit():
        # Consume the single-use prepared element even on refusal. No fallback
        # through Mixer.set's default writer or the unguarded IEC958 setter.
        if target.model not in ("ae7", "zxr") or card.key != target.model or card.id != target.alsa:
            raise WriteRefused(tr("ALSA write refused."))
        if writer.closing.is_set() or writer.generation != target.generation:
            raise WriteRefused(tr("Audio connection renewed. Request canceled."))

    return handle.write_prepared(ctl, element, card=(card.index, card.id), admit=admit)


def alsa_set(handle, name, value, target, *, validate):
    handle.set(name, value, write=lambda ctl, element: write_ae7_bound(handle, target, validate, ctl, element))


def write_ae7_bound(handle, target, validate, ctl, element, *, expected_clock=None):
    """Check the target and ALSA prerequisites after preparing the element."""
    writer = CURRENT.get()
    playback = isinstance(target, PlaybackTarget)
    if not writer or target.generation is None:
        raise WriteRefused(tr("Audio connection unconfirmed."))
    if playback and route_binding(target):
        route = target.route
        identity = route.node_id, route.serial, route.device_id, route.device_serial
    elif not playback and target.binding and target.binding.route is not None:
        identity = target.node_id, target.serial, target.binding.device_id, target.binding.serial
    else:
        raise WriteRefused(tr("AE-7 route unconfirmed."))
    with writer.bound(target.generation, *identity) as connection:
        revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
        fresh = observe()
        selected = fresh.playback_target() if playback else fresh.capture_target(target.source)
        if (target.model != "ae7" or selected != target or not validate(fresh)
                or not (card := alsa_target_card(target, "ae7"))):
            raise WriteRefused(tr("The card, route or setting changed before the ALSA command."))
        return writer.write_alsa_bound(connection, revision, target.generation, playback,
                                       partial(commit_alsa, writer, target, handle, card), ctl, element,
                                       expected_clock=expected_clock)


def zxr_output_guard(handle):
    setting = read_settings(handle, {"output": ZXR_PLAYBACK_CONTROLS["output"]}).get("output")
    return setting.value if setting else None


def zxr_binding(target):
    if isinstance(target, PlaybackTarget):
        route = target.route
        return route.node_id, route.serial, route.device_id, route.device_serial, route.profile, route.profile_device
    binding = target.binding
    return target.node_id, target.serial, binding.device_id, binding.serial, binding.profile, binding.slot


def write_zxr_control(before, target, name, value, expected, read=None, *, qualify=None, watch_links=False,
                      expected_clock=None):
    """Write one ALSA control while the corresponding PipeWire identity is bound."""
    writer = CURRENT.get()
    playback = isinstance(target, PlaybackTarget)
    if not writer or not target or target.model != "zxr" or target.generation is None or expected is None:
        return before, tr("ALSA control unavailable.")
    if read is None:
        read = zxr_setting_reader("output")

    def selected(snapshot):
        return snapshot.playback_target() if playback else snapshot.capture_target("mic")

    def setting_for(card):
        controls = ZXR_PLAYBACK_CONTROLS if playback else ZXR_CAPTURE_CONTROLS
        values = card.settings if playback else card.capture_settings
        return next((values.get(key) for key, (control, _) in controls.items() if control == name), None)

    def available(card):
        if name == MASTER:
            return card.master_writable
        if name == MASTER_SWITCH:
            return card.switch_writable
        if name == ZXR_MIC_LEVEL:
            return card.mic_writable
        if name == ZXR_MIC_SWITCH:
            return card.mic_switch_writable
        setting = setting_for(card)
        return setting and setting.writable and not setting.inactive

    def current_value(snapshot):
        card = snapshot.card
        if name == MASTER:
            return card.master_channels
        if name == MASTER_SWITCH:
            return card.master_enabled
        if name == ZXR_MIC_LEVEL:
            return card.mic_channels
        if name == ZXR_MIC_SWITCH:
            return card.mic_enabled
        setting = setting_for(card)
        return setting.value if setting else None

    try:
        with writer.bound(target.generation, *zxr_binding(target)[:4]) as connection:
            revision = writer.watch_mixer(connection, on_route=True, watch_links=watch_links)
            if qualify:
                fresh = observe()
                if selected(fresh) != target or not qualify(fresh):
                    return fresh, tr("The target or ALSA setting changed in the meantime.")
            if not alsa_target_card(target, "zxr"):
                return observe(), tr("Request canceled: the card changed.")
            handle = mixer.Mixer(target.alsa)
            try:
                if read(handle) != expected:
                    return observe(), tr("The ALSA control changed or is unavailable.")
                if playback and zxr_output_guard(handle) != before.card.settings["output"].value:
                    return observe(), tr("The ALSA port changed before the command was sent.")
                if value != expected or name == "EQ Preset":
                    def send(ctl, element):
                        fresh = observe()
                        if (selected(fresh) != target or current_value(fresh) != expected
                                or not available(fresh.card) or qualify and not qualify(fresh)
                                or not (card := alsa_target_card(target, "zxr"))):
                            raise WriteRefused(tr("The target or ALSA setting changed in the meantime."))
                        if playback and fresh.card.settings.get("output") != before.card.settings.get("output"):
                            raise WriteRefused(tr("The ALSA output changed in the meantime."))
                        if expected_clock is not None:
                            check_clock(target, fresh, expected_clock)
                        return writer.write_alsa_bound(connection, revision, target.generation, playback,
                                                       partial(commit_alsa, writer, target, handle, card), ctl, element,
                                                       expected_clock=expected_clock)
                    handle.set(name, value, write=send)
            finally:
                handle.close()
    except WriteRefused as error:
        return observe(), str(error)
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Écriture ZxR %s refusée · %s", name, error)
        return observe(), tr("ALSA write refused.")
    after = observe()
    current = selected(after)
    same = current == target if name not in (zxr_card.OUTPUT_SELECT, zxr_card.DIRECT_OUTPUT) else zxr_same_playback_route(after, target)
    if not same:
        return after, tr("The target changed after the command was sent. Command unconfirmed.")
    if current_value(after) != value:
        return after, tr("The observed ALSA value differs from the request.")
    return after, None


def zxr_same_playback_route(snapshot, target):
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    if (not card or not card.pcm_confirmed or not route or not route.profile_confirmed
            or snapshot.generation != target.generation
            or (card.key, card.alsa, card.pci) != (target.model, target.alsa, target.pci)):
        return False
    return zxr_binding(replace(target, route=route)) == zxr_binding(target)


def writable_zxr_stereo(handle, name, maximum):
    values, writable = stereo_control(handle, name, maximum)
    return values if writable else None


def writable_zxr_switch(handle, name):
    value, writable = master_control(handle, name, mixer.TYPE_BOOLEAN)
    return value if writable else None


def change_zxr_stereo(before, target, name, channels, maximum, *, percent=None, balance=None):
    return _levels.change_zxr_stereo(before, target, name, channels, maximum, percent=percent, balance=balance,
                                     write_zxr_control=write_zxr_control,
                                     writable_zxr_stereo=writable_zxr_stereo)


def change_zxr_playback(before, target, *, percent, muted, balance, trims):
    return _levels.change_zxr_playback(before, target, percent=percent, muted=muted, balance=balance,
                                       trims=trims, write_zxr_control=write_zxr_control,
                                       writable_zxr_switch=writable_zxr_switch,
                                       change_zxr_stereo=change_zxr_stereo)


def change_zxr_capture(target, key, value, *, expected_level=None):
    return _levels.change_zxr_capture(target, key, value, expected_level=expected_level, observe=observe,
                                      capture_choices=capture_choices, read_settings=read_settings,
                                      zxr_setting_reader=zxr_setting_reader, write_zxr_control=write_zxr_control,
                                      writable_zxr_switch=writable_zxr_switch,
                                      change_zxr_stereo=change_zxr_stereo)


def card_lost_snapshot():
    if writer := CURRENT.get():
        writer.invalidate_card()
    return Snapshot(None, CARD_LOST)


def refuse_on_card_loss(operation):
    @wraps(operation)
    def apply(*args, **kwargs):
        try:
            snapshot, message = operation(*args, **kwargs)
        except mixer.CardLost:
            snapshot = card_lost_snapshot()
            message = None
        if snapshot.status == CARD_LOST:
            return snapshot, tr("Sound card lost during the command. Result unconfirmed.")
        return snapshot, message
    return apply


def ae9_capture_allowed(snapshot, target, key, value):
    if not target or target != snapshot.capture_target(target.source):
        return False
    if key == "default":
        defaults = snapshot.session.ae9_defaults
        return (snapshot.session.wireplumber_seen and isinstance(target.name, str) and target.name
                and "\x00" not in target.name and len(defaults) == 3
                and len(defaults[1]) == 1 and bool(defaults[1][0]) and len(defaults[2]) <= 1
                and None not in defaults[2] and defaults[1] != (target.name,) and value == defaults)
    if key in ("volume", "mute", "balance"):
        return (capture_session_controls(snapshot, target.source, key)
                and (type(value) is bool if key == "mute" else
                     type(value) is int and (-100 if key == "balance" else 0) <= value <= 100))
    return target.source == "mic" and any(type(value) is type(v) and value == v
                                          for v in capture_choices(snapshot, key))


def change_ae9_default(before, target, expected):
    return _routes.change_ae9_default(before, target, expected, observe=observe,
                                      ae9_capture_allowed=ae9_capture_allowed)


@refuse_on_card_loss
def change_capture(target, *, key, value, expected_level=None, voice_expected=None):
    return _levels.change_capture(target, key=key, value=value, expected_level=expected_level,
                                  voice_expected=voice_expected, observe=observe,
                                  ae9_capture_allowed=ae9_capture_allowed, ae9_voice_basis=ae9_voice_basis,
                                  change_ae9_default=change_ae9_default, change_ae9_scalar=change_ae9_scalar,
                                  change_zxr_capture=change_zxr_capture, change_mixer=change_mixer,
                                  capture_choices=capture_choices, alsa_target_card=alsa_target_card,
                                  read_settings=read_settings, alsa_set=alsa_set)


def observe():
    writer = CURRENT.get()
    environment = session_environment()
    generation = writer.begin_observation(environment) if writer else None
    token = READ_ENV.set(environment)
    try:
        snapshot = observe_audio()
    finally:
        READ_ENV.reset(token)
    if writer and snapshot.card and snapshot.card.key == "zxr" and (key := rate_card_key(snapshot.card)):
        try:
            policy = rates.policy_for(key)
        except (OSError, ValueError):
            policy = None
        snapshot = replace(snapshot, rate_policy=policy, core_generation=writer.core_generation)
    if writer:
        card, session = snapshot.card, snapshot.session
        no_route = (card and card.key in ("ae7", "zxr") and session and session.analog_node is None
                    and not session.inputs and session.playback_route is None)
        if not card or not card.mixer_readable or not session or no_route:
            device = (session.ae7_device or session.zxr_device) if no_route else None
            if (no_route and card.mixer_readable and device and device[:2] == MINT_PROFILE_DEVICE.get()):
                # Only a confirmed profile command may wait through a node gap.
                writer.clear_card_readbacks()
            else:
                if snapshot.status != CARD_LOST:
                    writer.invalidate_card()
                return snapshot
    if writer and not writer.closing.is_set() and generation is not None and writer.matches(generation):
        session = snapshot.session
        if session:
            inputs = {key: replace(source, target=replace(source.target, generation=generation))
                      for key, source in session.inputs.items()}
            applications = tuple(
                replace(entry, target=replace(entry.target, generation=generation)) if entry.target else entry
                for entry in session.applications
            )
            monitor = session.monitor
            if monitor:
                monitor = replace(monitor, generation=generation)
            capture_apps = tuple(replace(app, target=replace(app.target, generation=generation))
                                 if app.target else app for app in session.capture_apps)
            session = replace(session, inputs=inputs, applications=applications, monitor=monitor,
                              capture_apps=capture_apps)
            snapshot = replace(snapshot, session=session, generation=generation)
            target = snapshot.playback_target()
            for key, current, channels in (
                (("zxr", True), target, snapshot.card.master_channels if snapshot.card else ()),
                (("zxr", False), snapshot.capture_target("mic"), snapshot.card.mic_channels if snapshot.card else ()),
            ):
                previous = writer.zxr_levels.get(key)
                if previous and (current is None or previous[:2] != (current, channels)):
                    writer.zxr_levels.pop(key, None)
            if writer.zxr_scout_readback and writer.zxr_scout_readback[0] != target:
                writer.zxr_scout_readback = None
            if target and session.graph_clock and route_binding(target) and (
                    target.model in ("ae7", "ae9") or zxr_rate_ready(snapshot) or zxr_direct_clock_ready(snapshot)):
                try:
                    observation = writer.read_clock(target)
                except WriteRefused:
                    pass
                else:
                    clock = session.graph_clock
                    if observation[1] == rates.RatePlan(clock.forced_rate, clock.forced_quantum):
                        owner = rates.confirmed_owner(writer.clock_owner, target, observation, clock)
                        snapshot = replace(snapshot, clock_observation=observation, clock_owner=owner)
            if target and target.model == "ae9" and ae9_format_ready(snapshot) and snapshot.card.pcm:
                mode = requested_processing(snapshot.card)
                if snapshot.card.pcm[0] in playable_now(snapshot.card, session.channels, mode):
                    snapshot = replace(snapshot, card=replace(snapshot.card, processing=mode))
            remember_mixer_balances(writer, snapshot)
            if snapshot.card and snapshot.card.key == "zxr":
                snapshot = replace(snapshot, zxr_routing=zxr_routing.read_policy(snapshot))
            return snapshot
        else:
            writer.mixer_balances.clear()
            writer.zxr_levels.clear()
            writer.zxr_scout_readback = None
        return replace(snapshot, session=session, generation=generation)
    if writer:
        writer.zxr_levels.clear()
    return snapshot


def observe_audio():
    observer = OBSERVATION.get()
    if ae9.reload_notice_active():
        if observer:
            observer.close()
            observer.unresponsive = None
        return Snapshot(None, "Le pilote est en cours de rechargement.")
    cards = boards.find_cards()
    if len(cards) != 1:
        if observer:
            observer.drop_mixer()
            if not cards:
                observer.unresponsive = None
        status = ("Plusieurs cartes Creative compatibles détectées."
                  if cards else "Aucune AE-7, AE-9 ou ZxR active avec le pilote Creative.")
        return Snapshot(None, status, observe_session())
    card = cards[0]
    if not boards.confirmed(card):
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "Identité de la carte Creative non confirmée.", observe_session())
    pci = pci_address(card)
    try:
        state = observe_card(card, pci)
    except mixer.CardLost:
        if observer:
            observer.drop_mixer()
        return card_lost_snapshot()
    if state is None:
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "Identité de la carte Creative non confirmée.", observe_session())
    upstream_output = (state.requested_output if state.key == "ae9" and ae9_card.single_port_driver(state.driver)
                       and state.module == ae9.DRIVER and state.ae9_model_confirmed and state.ae9_port_writable
                       and ae9_card.active_value(state.settings, "card_answering") is True
                       and ae9_card.matches_hardware(state.pci, state.pci_id, state.subsystem_id)
                       else ae7.native_output(state))
    session = observe_session(card, pci, upstream_output=upstream_output)
    if ae9.reload_notice_active() or cards != boards.find_cards() or pci != pci_address(card):
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "La carte audio a changé. Nouvelle détection au prochain relevé.")
    if writer := CURRENT.get():
        # Losing the module or the fork's capabilities also invalidates pending writes.
        identity = (card.key, card.id, card.index, pci, state.module_build_id, state.driver,
                    state.module_srcversion, state.pci_id, state.subsystem_id, _targets.driver_ready(state))
        writer.check_card_identity(identity)
    return Snapshot(state, "Carte détectée", session)


def pulse_socket():
    runtime = os.environ.get("PIPEWIRE_RUNTIME_DIR") or os.environ.get("XDG_RUNTIME_DIR")
    return Path(runtime or f"/run/user/{os.getuid()}") / "pulse/native"


def can_balance(snapshot: Snapshot | None, target: PlaybackTarget | None):
    return _targets.can_balance(snapshot, target)


def write_route(target, operation, index, precondition, gains=(0., 0.)):
    return _routes.write_route(target, operation, index, precondition, gains, observe=observe)


def change_ae9_master(before, target, *, percent, muted, balance, trims, channel_volume=None):
    return _levels.change_ae9_master(before, target, percent=percent, muted=muted, balance=balance, trims=trims,
                                     channel_volume=channel_volume, observe=observe,
                                     ae9_level_request=ae9_level_request)


@refuse_on_card_loss
def change_playback(target, *, percent=None, muted=None, balance=None, trims=None, channel_volume=None, expected_level=None):
    """Apply one setting through ACP, then read back the identified route and ALSA."""
    return _levels.change_playback(target, percent=percent, muted=muted, balance=balance, trims=trims,
                                   channel_volume=channel_volume, expected_level=expected_level, observe=observe,
                                   change_ae9_master=change_ae9_master, change_zxr_playback=change_zxr_playback,
                                   write_route=write_route)


def ae9_setup_unchanged(reader, before):
    return _profiles.ae9_setup_unchanged(reader, before, read_settings=read_settings)


def apply_rate_plan(target, snapshot, expected, plan, *, mode, auto_before_limit=None,
                    approved_plan=None, keep_unowned=False):
    return _rate_control.apply_rate_plan(target, snapshot, expected, plan, mode=mode,
                                         auto_before_limit=auto_before_limit, approved_plan=approved_plan,
                                         keep_unowned=keep_unowned, observe=observe, wait_rate=wait_rate)


def wait_rate(target, expected, plan, *, mode, active, report, allow_release=False, reopening=None):
    return _rate_control.wait_rate(target, expected, plan, mode=mode, active=active, report=report,
                                   allow_release=allow_release, reopening=reopening, observe=observe)


def change_zxr_rate(snapshot, target, preference, approved, restoring, report, *, replace_forcing=False):
    """Serialize a consent, its bound clock writes and the per-card grant."""
    return _rate_control.change_zxr_rate(snapshot, target, preference, approved, restoring, report,
                                         replace_forcing=replace_forcing, observe=observe,
                                         apply_rate_plan=apply_rate_plan, wait_rate=wait_rate)


def change_playback_rate(target, preference, *, approved_clock=None, approved_plan=None, report=None,
                         restoring=False, replace_forcing=False):
    """Apply a choice explicitly confirmed for the current graph by the user."""
    return _rate_control.change_playback_rate(target, preference, approved_clock=approved_clock,
                                              approved_plan=approved_plan, report=report, restoring=restoring,
                                              replace_forcing=replace_forcing, observe=observe,
                                              change_zxr_rate=change_zxr_rate, apply_rate_plan=apply_rate_plan,
                                              wait_rate=wait_rate)


def change_zxr_routing(target, *, routing, enabled):
    snapshot = observe()
    writer = CURRENT.get()
    if (not writer or writer.closing.is_set() or (enabled and not target) or target != snapshot.playback_target()
            or not routing or routing != snapshot.zxr_routing):
        return snapshot, tr("Setting canceled: the audio target changed.")
    try:
        zxr_routing.apply(snapshot, routing, enabled)
    except OSError:
        return observe(), tr("Could not update the WirePlumber files. Check your user configuration.")
    after = observe()
    if not after.zxr_routing or after.zxr_routing.conflict or after.zxr_routing.enabled != enabled:
        return after, tr("WirePlumber configuration unconfirmed.")
    return after, None


@refuse_on_card_loss
def change_quantum(target, quantum, approved_plan):
    return _rate_control.change_quantum(target, quantum, approved_plan, observe=observe)


def processed_mode_block(snapshot):
    return _processing.processed_mode_block(snapshot, choices_for=choices_for)


def processing_choices(snapshot):
    return _processing.processing_choices(snapshot, choices_for=choices_for)


@refuse_on_card_loss
def change_processing(target, mode, *, report=None, preference=None, mint_expected=None, approved_mode=None,
                      expected_clock=None):
    if approved_mode:
        if preference is not None or expected_clock is not None:
            return observe(), RATE_PREVIEW_CHANGED
        return _processing.change_confirmed_mode(
            target, mode, approved_mode, report=report, mint_expected=mint_expected, observe=observe,
            processing_choices=processing_choices, ae9_processing_basis=ae9_processing_basis,
            change_mode=change_processing, return_to_processed_mode=return_to_processed_mode, wait_rate=wait_rate)
    return _processing.change_processing(target, mode, report=report, preference=preference,
                                         mint_expected=mint_expected, expected_clock=expected_clock, observe=observe,
                                         processing_choices=processing_choices,
                                         ae9_processing_basis=ae9_processing_basis,
                                         change_ae9_scalar=change_ae9_scalar, choices_for=choices_for,
                                         change_zxr_processing=change_zxr_processing,
                                         _change_processing=_change_processing)


def zxr_setting_reader(key, *, capture=False, guards=(), choice=None):
    mapping = ZXR_CAPTURE_CONTROLS if capture else ZXR_PLAYBACK_CONTROLS
    def read(handle):
        controls = {name: mapping[name] for name in (key, *(name for name, _ in guards))}
        settings = read_settings(handle, controls, zxr=True)
        if any(settings.get(name) != expected for name, expected in guards):
            return None
        setting = settings.get(key)
        if setting and setting.writable and (choice is None or choice in setting.choices):
            return setting.value
    return read


def change_zxr_processing(target, mode, report, *, before=None):
    return _processing.change_zxr_processing(target, mode, report, before=before, observe=observe,
                                             processing_choices=processing_choices,
                                             write_zxr_control=write_zxr_control,
                                             zxr_setting_reader=zxr_setting_reader,
                                             zxr_same_playback_route=zxr_same_playback_route)


def _change_processing(target, mode, report, preference, *, expected_clock=None):
    return _processing._change_processing(target, mode, report, preference, observe=observe,
                                          expected_clock=expected_clock,
                                          processing_choices=processing_choices, change_setting=change_setting,
                                          apply_rate_plan=apply_rate_plan, wait_rate=wait_rate)


def choices_for(snapshot, key, *, preparing=False):
    target = snapshot.playback_target()
    if not target or not route_binding(target):
        return ()
    card = snapshot.card
    if card.key == "ae9":
        return ae9_card.choices_for(snapshot, key, target, format_ready=ae9_format_ready)
    if card.key == "zxr":
        return zxr_card.choices_for(snapshot, key, target, direct_pcm1=direct_pcm1,
                                    processing_choices=processing_choices, preparing=preparing)
    return ae7.choices_for(snapshot, key, target, choices_for=choices_for,
                           headphone_profiles=headphone_profiles)


def ae9_dsp_unchanged(reader, before):
    return _effects.ae9_dsp_unchanged(reader, before, read_settings=read_settings)


def apply_ae9_group(before, target, values, expected):
    return _effects.apply_ae9_group(before, target, values, expected, change_ae9_scalar=change_ae9_scalar)


def profile_changes(snapshot, profile):
    return _profiles.profile_changes(snapshot, profile, choices_for=choices_for)


@refuse_on_card_loss
def change_sbx_profile(target, profile, *, mint_expected=None):
    return _profiles.change_sbx_profile(target, profile, mint_expected=mint_expected, observe=observe,
                                        profile_changes=profile_changes, apply_ae9_group=apply_ae9_group,
                                        alsa_target_card=alsa_target_card, read_settings=read_settings,
                                        read_control=read_control, alsa_set=alsa_set)


def ae7_setting_unchanged(fresh, before, key, value):
    return _effects.ae7_setting_unchanged(fresh, before, key, value, choices_for=choices_for)


def flatten_bands(handle, before, target):
    return _effects.flatten_bands(handle, before, target, read_control=read_control, alsa_set=alsa_set,
                                  ae7_setting_unchanged=ae7_setting_unchanged)


def write_ae7_switch(handle, target, key, before, ctl, element):
    return _effects.write_ae7_switch(handle, target, key, before, ctl, element, write_ae7_bound=write_ae7_bound)


def set_alsa_setting(target, key, value, before):
    return _effects.set_alsa_setting(target, key, value, before, alsa_target_card=alsa_target_card,
                                     read_settings=read_settings, pcm_format_at=pcm_format_at,
                                     choices_for=choices_for, flatten_bands=flatten_bands,
                                     write_ae7_switch=write_ae7_switch, alsa_set=alsa_set,
                                     ae7_setting_unchanged=ae7_setting_unchanged)


def change_zxr_effect(before, target, key, value):
    return _effects.change_zxr_effect(before, target, key, value, write_zxr_control=write_zxr_control,
                                      zxr_setting_reader=zxr_setting_reader)


@contextmanager
def mint_profile_observation(device):
    token = MINT_PROFILE_DEVICE.set(device)
    try:
        yield
    finally:
        MINT_PROFILE_DEVICE.reset(token)


def send_optical(path, node, operation, validate, gains=(0., 0.)):
    return _routes.send_optical(path, node, operation, validate, gains, observe=observe)


@refuse_on_card_loss
def change_optical_volume(path, *, percent, expected_level=None):
    return _routes.change_optical_volume(path, percent=percent, expected_level=expected_level, observe=observe,
                                         send_optical=send_optical)


@refuse_on_card_loss
def change_optical_mute(path, *, muted, expected_level=None):
    return _routes.change_optical_mute(path, muted=muted, expected_level=expected_level, observe=observe,
                                       send_optical=send_optical)


@refuse_on_card_loss
def change_default(path, *, destination, context, port=None):
    return _routes.change_default(path, destination=destination, context=context, port=port, observe=observe,
                                  write_route=write_route, mint_profile_observation=mint_profile_observation,
                                  send_optical=send_optical, choices_for=choices_for,
                                  switch_mint_output=switch_mint_output)


@refuse_on_card_loss
def change_optical_rca(path, *, context):
    return _routes.change_optical_rca(path, context=context, observe=observe,
                                      switch_mint_output=switch_mint_output)


def switch_mint_output(before, target, value, *, return_path=None):
    """Keep the default on this device. WirePlumber owns node replacement and stream policy."""
    return _routes.switch_mint_output(before, target, value, return_path=return_path, write_route=write_route,
                                      choices_for=choices_for, observe=observe,
                                      mint_profile_observation=mint_profile_observation,
                                      wait_mint_output=wait_mint_output)


def wait_mint_output(before, target, route, value, index, *, profile_change):
    return _routes.wait_mint_output(before, target, route, value, index, profile_change=profile_change,
                                    observe=observe, choices_for=choices_for,
                                    switch_mint_output=switch_mint_output)


def return_to_processed_mode(before, target, mode):
    return _processing.return_to_processed_mode(before, target, mode, switch_mint_output=switch_mint_output,
                                                observe=observe, processed_mode_block=processed_mode_block,
                                                processing_choices=processing_choices,
                                                change_zxr_processing=change_zxr_processing)


def ae9_processing_basis(snapshot, mode):
    return _processing.ae9_processing_basis(snapshot, mode, ae9_dsp_basis=ae9_dsp_basis)


def ae9_setting_request(snapshot, target, key, value):
    return (isinstance(target, PlaybackTarget) and target.model == "ae9"
            and snapshot.playback_target() == target
            and snapshot.session.ae9_device == (target.route.device_id, target.route.device_serial,
                                                 target.route.profile, target.route.profile_name)
            and any(type(value) is type(choice) and value == choice for choice in choices_for(snapshot, key)))


def refresh_ae9_output(*, follow=True, incremental=False):
    """Follow a hardware-originated port change once, on the same ACP mapping."""
    return _routes.refresh_ae9_output(follow=follow, incremental=incremental, observe=observe,
                                      ae9_setting_request=ae9_setting_request,
                                      change_ae9_output=change_ae9_output)


def wait_ae9_output(before, writer, connection, revision, target, index, output, profile):
    return _routes.wait_ae9_output(before, writer, connection, revision, target, index, output, profile,
                                   observe=observe)


def change_ae9_output(before, target, key, value, expected):
    return _routes.change_ae9_output(before, target, key, value, expected, observe=observe,
                                     ae9_setting_request=ae9_setting_request, wait_ae9_output=wait_ae9_output)


def change_ae9_scalar(before, target, key, value, expected):
    return _effects.change_ae9_scalar(before, target, key, value, expected,
                                      ae9_monitor_start_unchanged=ae9_monitor_start_unchanged,
                                      ae9_voice_unchanged=ae9_voice_unchanged,
                                      ae9_dsp_unchanged=ae9_dsp_unchanged,
                                      ae9_setup_unchanged=ae9_setup_unchanged, alsa_target_card=alsa_target_card,
                                      observe=observe, ae9_capture_allowed=ae9_capture_allowed,
                                      ae9_setting_request=ae9_setting_request, LISTEN_EMITTED=LISTEN_EMITTED,
                                      card_lost_snapshot=card_lost_snapshot, CARD_LOST=CARD_LOST,
                                      choices_for=choices_for)


@refuse_on_card_loss
def change_setting(target, *, setting, value, report=None, require_dsp=False, require_open_pcm=False,
                   admit=None, expected_level=None, mint_expected=None, release_direct_rate=False, approved_mode=None):
    before = observe()
    if target and target.model == "ae9":
        if (not ae9_setting_request(before, target, setting, value)
                or setting not in ("output", "stream_layout", "eq_flat", *ae9_card.DSP_CONTROLS,
                                   *ae9_card.SETUP_CONTROLS, *ae9_card.ACM_SWITCHES, *ae9_card.FORMAT_CHOICES)):
            return before, tr("Control unavailable for this output.")
        if expected_level is not None and level_readback(before, target, setting) != expected_level:
            return before, tr("Setting canceled: the audio value changed before it was sent.")
        if setting == "eq_flat":
            return apply_ae9_group(before, target, dict.fromkeys(EQ_BAND_KEYS, 0), mint_expected)
        if setting == "output" and target.route.name == ae9_card.UPSTREAM_OUTPUT_PORT:
            return change_ae9_scalar(before, target, "output", value, mint_expected)
        if setting in ("output", "stream_layout"):
            return change_ae9_output(before, target, setting, value, mint_expected)
        return change_ae9_scalar(before, target, setting, value, mint_expected)
    if mint_expected is not None and mint_context(before) != mint_expected:
        return before, tr("Switch canceled: the session changed since confirmation.")
    if expected_level is not None and level_readback(before, target, setting) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if not target or target.generation is None or card is None or before.playback_target() != target:
        return before, tr("Request canceled: the output changed or is no longer confirmed.")
    if approved_mode and (target.model != "zxr" or setting != "output" or value != RCA_DIRECT
                          or mint_expected is None or approved_mode != clock_consent(before, mode="Direct")):
        return before, RATE_PREVIEW_CHANGED
    if release_direct_rate and (target.model != "zxr" or setting != "output" or value != RCA_DIRECT
                                or not zxr_offer_direct_auto(before)):
        return before, RATE_PREVIEW_CHANGED
    if target.model == "zxr":
        if setting == "direct_auto":
            if value is not True or mint_expected is None or not zxr_direct_auto_ready(before):
                return before, RATE_PREVIEW_CHANGED
            return _rate_control.release_zxr_direct_limit(before, before, observe=observe,
                                                          apply_rate_plan=apply_rate_plan, explicit=True)
        if setting == "processed_mode" and (reason := processed_mode_block(before)):
            return before, reason
        if not any(type(value) is type(choice) and value == choice for choice in choices_for(before, setting)):
            return before, tr("Setting unavailable for this output.")
        if mint_expected is None and (setting == "processed_mode" or
                setting == "output" and (value in DIRECT_PORTS or direct_pcm1(before))):
            return before, tr("Output profile change needs confirmation.")
        if setting == "processed_mode":
            after, error = return_to_processed_mode(before, target, value)
            if not error:
                return _rate_control.restore_zxr_direct_limit(before, after, observe=observe,
                                                              apply_rate_plan=apply_rate_plan, wait_rate=wait_rate)
            return after, error
        if setting == "output":
            if target.route.profile_name and (value in DIRECT_PORTS or direct_pcm1(before) or zxr_processed_output(card)):
                release = value == RCA_DIRECT and (approved_mode or release_direct_rate or zxr_auto_direct_release(before))
                early = False
                if release and mint_expected is not None:
                    approved = approved_mode or clock_consent(before, mode="Direct")
                    ready, error = _rate_control.prepare_direct_profile(
                        before, approved, observe=observe, wait_rate=wait_rate, report=report)
                    if error:
                        return ready, error
                    early = ready is not before
                    if early:
                        before = ready
                        release = False
                after, error = switch_mint_output(before, target, value)
                if release and not error:
                    after, error = _rate_control.release_zxr_direct_limit(
                        before, after, observe=observe, apply_rate_plan=apply_rate_plan,
                        explicit=bool(approved_mode or release_direct_rate))
                if (not error and before.session.playback_active
                        and (value in DIRECT_PORTS) != (target.route.output in DIRECT_PORTS)):
                    after, error = _processing.wait_profile_playback(before, after, released=release, observe=observe)
                if early:
                    if error and not isinstance(error, _processing.ProcessingReadback):
                        return after, tr("Switch interrupted; changes may have been partially applied: {error} {clock}").format(
                            error=error, clock=observed_clock_text(after))
                    try:
                        if not _rate_control.zxr_direct_clock_ready(after):
                            raise WriteRefused(RATE_PREVIEW_CHANGED)
                        after = _rate_control.transfer_profile_clock(before, after)
                    except WriteRefused as error:
                        return after, f"{error} {observed_clock_text(after)}"
                if not error and value == "Enceintes" and direct_pcm1(before):
                    return _rate_control.restore_zxr_direct_limit(before, after, observe=observe,
                                                                  apply_rate_plan=apply_rate_plan, wait_rate=wait_rate)
                return after, error
            key = "direct_output"
            return write_zxr_control(before, target, ZXR_PLAYBACK_CONTROLS[key][0], ZXR_PORTS[value],
                                     card.settings[key].value, zxr_setting_reader(key))
        if setting == "sbx_master":
            return change_zxr_processing(target, "SBX" if value else "DSP", report, before=before)
        if setting == "eq_flat":
            start = before.card.settings
            for key in EQ_BAND_KEYS:
                if key not in before.card.settings or before.card.settings[key] != start[key]:
                    return before, tr("Flattening interrupted: a band changed.")
                before, error = change_zxr_effect(before, target, key, 0)
                if error:
                    return before, tr("Partially flattened. {error}").format(error=error)
            return before, None
        return change_zxr_effect(before, target, setting, value)
    if require_dsp:
        if require_open_pcm and not card.pcm:
            return before, tr("SBX master unchanged: playback PCM is closed or unconfirmed.")
        if not sbx_master_on_dsp(card):
            return before, tr("SBX master unchanged: the DSP path or requested Direct mode changed.")
        if reason := processing_path_block(card, "SBX" if value else "DSP"):
            return before, reason
    if (value not in choices_for(before, setting) or (setting in EQ_GAINS and type(value) is not int)
            or (setting == "eq_flat" and value is not True)):
        return before, tr("Setting unavailable for this output.")
    route = target.route
    requested = None
    error = None
    if setting == "output":
        if card.output == value:
            return before, None
        if route.name == ae9_card.UPSTREAM_OUTPUT_PORT:
            if mint_expected is None or not set_alsa_setting(target, setting, value, before):
                return observe(), tr("ALSA write refused.")
            after = observe()
            fresh = after.playback_target()
            if fresh:
                # The driver owns the level of each output. Switching to
                # headphones also removes the alternative surround profile.
                expected = replace(route, output=value, alternate_profile=fresh.route.alternate_profile,
                                   alternate_profile_name=fresh.route.alternate_profile_name)
                if (fresh.route == expected and fresh.generation == target.generation
                        and (fresh.model, fresh.pci, fresh.alsa) == (target.model, target.pci, target.alsa)
                        and after.session.configured_sinks == before.session.configured_sinks
                        and ae7.native_output(after.card) == value):
                    return after, None
            return after, tr("The readable value differs from the requested value.")
        requested = next(choice for choice in route.routes if choice.output == value)
        error = write_route(target, Operation.ROUTE, requested.index,
                            lambda fresh: value in choices_for(fresh, setting))
        applied = error is None
    elif setting == "stream_layout":
        if mint_expected is None:
            return before, tr("Output profile change needs confirmation.")
        error = write_route(target, Operation.PROFILE, route.alternate_profile,
                            lambda fresh: value in choices_for(fresh, setting)
                            and mint_context(fresh) == mint_expected)
        applied = error is None
    else:
        if setting not in ("eq_flat", "eq_preset") and card.settings[setting].value == value:
            return before, None
        if admit:
            before = replace(before, clock_observation=admit(before))
        applied = set_alsa_setting(target, setting, value, before)
    if not applied:
        message = (tr("Flattening interrupted. Bands show their observed values.")
                   if setting == "eq_flat" else tr("Command refused or output became unavailable."))
        return observe(), error or message

    # The driver may report the requested port before ACP has finished the switch.
    if setting == "stream_layout":
        with mint_profile_observation((route.device_id, route.device_serial)):
            return _routes.wait_ae7_profile(before, target, value, observe=observe, report=report)
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        if report:
            report(after)
        card = after.card
        if (after.generation != target.generation or not card
                or (card.alsa, card.pci) != (target.alsa, target.pci)):
            return after, tr("The card changed during adjustment.")
        fresh = after.playback_target()
        if requested is not None:
            confirmed = bool(fresh and fresh.route.profile_confirmed and fresh.route.name == requested.name
                             and fresh.route.active_index == requested.index
                             and fresh.route.device_serial == target.route.device_serial
                             and fresh.route.profile == target.route.profile and card.output == value)
        elif setting == "eq_flat":
            confirmed = bool(fresh and fresh.route == target.route and all(
                (band := card.settings.get(key)) is not None and band.value == 0 for key in EQ_BAND_KEYS
            ))
        else:
            readback = card.settings.get(setting)
            confirmed = bool(readback and readback.value == value and fresh and (
                fresh.route == target.route if setting in DSP_CONTROLS
                else fresh.route.output == target.route.output
            ))
        if confirmed:
            LOG.debug("Relecture confirmée · %s = %r · port %s · traitement %s.",
                      setting, value, card.output, card.processing)
            return after, None
        if time.monotonic() >= deadline:
            actual = card.settings.get(setting)
            LOG.debug("Relecture expirée · %s demandé=%r, relu=%r · port %s · traitement %s.",
                      setting, value, actual.value if actual else None, card.output, card.processing)
            return after, tr("The requested setting could not be confirmed.")
        time.sleep(.2)


def stop_owned_monitor(handle, card, target, initial):
    """Only turn off our own activation on the still-open, confirmed ALSA card."""
    return _listening.stop_owned_monitor(handle, card, target, initial, alsa_target_card=alsa_target_card,
                                         observe_card=observe_card)


def listen_process(command, serial, token, *, capture=False):
    return _listening.listen_process(command, serial, token, capture=capture,
                                     session_environment=session_environment)


def run_ae9_listen(target, mode, cancelled, expected, report, *, progress=None):
    """An explicit, cancellable listening session. Never rearm it."""
    return _listening.run_ae9_listen(target, mode, cancelled, expected, report, progress=progress,
                                     observe=observe, TEST_TOKEN=TEST_TOKEN, alsa_target_card=alsa_target_card,
                                     listen_process=listen_process, ae9_dsp_path_ready=ae9_dsp_path_ready,
                                     Thread=Thread, LISTEN_PERMISSION=LISTEN_PERMISSION,
                                     LISTEN_EMITTED=LISTEN_EMITTED, change_capture=change_capture,
                                     stop_owned_monitor=stop_owned_monitor)


channel_test_basis = _listening.channel_test_basis


def test_channels(target, channels, cancelled, on_channel, *, expected=None):
    """Start silent. Require the exact client links and PCM before every short lease."""
    return _listening.test_channels(target, channels, cancelled, on_channel, expected=expected, observe=observe,
                                    session_environment=session_environment, Thread=Thread,
                                    TEST_TOKEN=TEST_TOKEN)


def demo(model="ae9"):
    return _simulate_demo(model, snapshot_factory=Snapshot)


def _demo_stereo_card(model):
    return _simulate_stereo_card(model, snapshot_factory=Snapshot)
