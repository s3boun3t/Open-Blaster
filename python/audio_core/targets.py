# SPDX-License-Identifier: GPL-2.0-only
"""Pure qualification of observed audio targets and read-only capabilities.

Snapshot retains the public type and delegates here. These rules consume
observations only; transaction admission and fresh readbacks belong to audio.
"""
from dataclasses import replace

from i18n import gettext_text as tr
import rate_preferences as rates
from sbae9kit import ae9
from audio_types import PlaybackTarget, route_binding, route_identity, volume_percent
from audio_math import stereo_balance
from cards import ae7, ae9 as ae9_card, common, zxr as zxr_card
from cards.ae7 import ae7_reported_path, processing_path_block
from cards.ae9 import ae9_levels_agree, can_ae9_channels
from cards.zxr import (DIRECT_PORTS, RCA_DIRECT, ZXR_PORTS, ZXR_OUTPUTS, uses_pcm1, zxr_gains,
                       zxr_processed_output, zxr_rate_driver, zxr_playing_streams)
from .graph import graph_index, object_serial

PROCESSING_MODES = ("DSP", "SBX", "Direct")


def driver_ready(card):
    if card.key == "zxr":
        return zxr_card.driver_ready(card)
    if card.key == "ae9":
        return card.module == ae9.DRIVER and ae9_card.controls_supported(card.driver)
    return card.module == ae9.DRIVER and common.driver_supported(card.key, card.driver)


def playback_target(snapshot):
    card, session = snapshot.card, snapshot.session
    if snapshot.simulated or not card or not card.pci or not session or not driver_ready(card):
        return None
    if card.key == "ae9":
        route = session.ae9_analog_route
        if (not session.wireplumber_seen or not route or not route_identity(route)
                or snapshot.ae9_command_blocker(snapshot, "identity")
                or card.requested_output not in ae9_card.PORTS.values()
                or not (route.routes or session.ae9_route_levels)):
            return None
        if card.requested_output != route.output and not (card.ae9_port_writable and route.routes):
            return None
        if ae9_card.single_port_driver(card.driver) and route.name != ae9_card.UPSTREAM_OUTPUT_PORT:
            return None
        master = bool(session.ae9_route_levels and card.master_writable and card.switch_writable
                      and (route.name != ae9_card.UPSTREAM_OUTPUT_PORT or route.hw_volume and route.hw_mute)
                      and snapshot.ae9_command_blocker(snapshot, "playback") is None
                      and ae9_levels_agree(snapshot))
        return PlaybackTarget(card.alsa, card.pci, route, master, master, snapshot.generation, "ae9")
    if card.key not in ("ae7", "zxr"):
        return None
    route = session.playback_route
    if not route:
        return None
    if card.key == "zxr":
        if zxr_card.separate_pcms(card) and (
                not route.profile_name or session.zxr_device != (route.device_id, route.device_serial, route.profile)):
            return None
        if route.output in DIRECT_PORTS:
            if not direct_pcm1(snapshot):
                return None
        elif snapshot.generation is None:
            return None
        levels = zxr_card.playback_controls(card, session)
    else:
        if route.name == ae9_card.UPSTREAM_OUTPUT_PORT and (
                not ae7.native_output(card) or not session.wireplumber_seen
                or session.ae7_device != (route.device_id, route.device_serial, route.profile)
                or not route_identity(route) or type(snapshot.generation) is not int or snapshot.generation <= 0
                or session.analog_node != route.node_id or session.default_output != "analogique"
                or len(session.configured_sinks) > 1 or None in session.configured_sinks
                or not card.pcm_confirmed or card.pcm and card.pcm[1] != session.channels
                or session.channels != (6 if route.profile_name in ae9_card.ACP_SURROUND else 2)
                or session.channels == 6 and not (card.processing or "").startswith("DSP")):
            return None
        levels = ae7.playback_controls(card, session)
    if levels is None:
        return None
    target = PlaybackTarget(card.alsa, card.pci, route, *levels, snapshot.generation, card.key)
    if card.key == "zxr" and not route_binding(target):
        return None
    return target


def identified_capture(snapshot, key):
    source = snapshot.capture_source(key)
    if not source or snapshot.simulated or not snapshot.card:
        return None
    target = source.target
    if (target.model, target.alsa, target.pci, target.source) != (
            snapshot.card.key, snapshot.card.alsa, snapshot.card.pci, key):
        return None
    return target


def capture_meter_target(snapshot, key):
    """A read-only observation never grants mixer or ALSA write access."""
    if snapshot.card and snapshot.card.key == "ae9":
        if not snapshot.simulated and snapshot.ae9_capture_reason(key) is None:
            return snapshot.capture_source(key).target
        return None
    if not snapshot.card or snapshot.card.key != "zxr" or key == "mic":
        return snapshot.capture_target(key)
    if not snapshot.session or not zxr_card.driver_ready(snapshot.card):
        return None
    if zxr_card.separate_pcms(snapshot.card) and not snapshot.session.zxr_device:
        return None
    target = snapshot.identified_capture(key)
    source = snapshot.capture_source(key)
    if (not target or not source
            or type(snapshot.generation) is not int or snapshot.generation <= 0
            or type(target.generation) is not int or target.generation != snapshot.generation):
        return None
    if key == "what_u_hear":
        if source.stereo_mix and zxr_card.stereo_mix_meter(snapshot.card, source):
            return replace(target, binding=None, name="")
        return None
    if key not in ("line", "optical"):
        return None
    if source.muted is False and zxr_dbpro_active(snapshot, key, target, source):
        return replace(target, name="")


def zxr_dbpro_active(snapshot, key, target, source):
    card, session = snapshot.card, snapshot.session
    binding = target.binding
    line_mute = card.capture_settings.get("line_mute")
    # Only follow an existing, externally used 48 kHz DBpro recording.
    # A meter must not open the PCM by itself or keep it open after the client exits.
    return (zxr_card.separate_pcms(card) and binding
            and session.zxr_device == (binding.device_id, binding.serial, binding.profile)
            and key in card.zxr_capture_running
            and card.capture_formats.get(key) == ((48000, 2), "S32_LE")
            and source.state == "running" and source.node_format == (48000, 2, "S32LE")
            and source.channels == ("FL", "FR") and target.node_id in session.capture_stereo_nodes
            and (key != "line" or line_mute and line_mute.value is False))


def ae9_observation_ready(snapshot):
    return bool(snapshot.card and snapshot.card.key == "ae9" and snapshot.session
                and (snapshot.simulated or snapshot.card.ae9_model_confirmed)
                and ae9_card.matches_hardware(snapshot.card.pci, snapshot.card.pci_id, snapshot.card.subsystem_id)
                and type(snapshot.generation) is int and snapshot.generation > 0
                and ae9_card.active_value(snapshot.card.settings, "card_answering") is True)


def ae9_command_blocker(snapshot, previous, family):
    """Check family preconditions on two observations of the same card."""
    if (not previous or any(sample.simulated or not sample.ae9_observation_ready()
                           or not sample.card.mixer_readable or not sample.card.alsa
                           for sample in (snapshot, previous))):
        return "identity"
    card, old_card = snapshot.card, previous.card
    if not (card.module == old_card.module == ae9.DRIVER):
        return "module"
    if not ae9_card.controls_supported(card.driver) or not ae9_card.controls_supported(old_card.driver):
        return "identity"
    identity_fields = ("alsa", "pci", "pci_id", "subsystem_id", "driver",
                       "module_srcversion", "module_build_id")
    if snapshot.generation != previous.generation or any(
            getattr(card, field) != getattr(old_card, field) for field in identity_fields):
        return "changed"
    if family == "identity":
        return None

    if family in ("playback", "route", "processing"):
        route, old_route = snapshot.session.ae9_analog_route, previous.session.ae9_analog_route
        if (route != old_route or card.requested_output != old_card.requested_output
                or snapshot.session.default_output != previous.session.default_output):
            return "changed"
        if route is None:
            return "port"
        if card.requested_output != route.output:
            return "transition"
        if family == "playback":
            keys = ("master_volume", "master_switch")
            if any(card.settings.get(key) != old_card.settings.get(key) for key in keys):
                return "changed"
            level = ae9_card.master_level(card)
            if level is None or None in level:
                return "master-readback"
        if family == "processing":
            direct = ae9_card.active_value(card.settings, "direct")
            if direct != ae9_card.active_value(old_card.settings, "direct"):
                return "changed"
            if direct is not False:
                return "dsp"
        return None

    if family == "capture":
        source, old_source = snapshot.ae9_acm_target(), previous.ae9_acm_target()
        if source != old_source:
            return "changed"
        return None if source else "input"
    if family == "mixer":
        return "stream-binding"
    if family == "stream":
        route = snapshot.session.ae9_analog_route
        if not snapshot.session.wireplumber_seen or not route:
            return "port"
        return None if route.output == card.requested_output else "transition"
    if family in ("clock", "profile"):
        return "session-policy"
    if family == "phantom":
        return "phantom-consent"
    if family == "iec958":
        return "iec958-guard"
    return "unsupported"


def ae9_acm_target(snapshot, key="mic"):
    source = snapshot.capture_source(key)
    if key not in ae9_card.CAPTURE_METER_RATES:
        return None
    if not source or not snapshot.ae9_observation_ready() or not snapshot.card.mixer_readable:
        return None
    card, target = snapshot.card, source.target
    if ((target.model, target.alsa, target.pci, target.source, target.generation) ==
            (card.key, card.alsa, card.pci, key, snapshot.generation)
            and graph_index(target.node_id) and object_serial(target.serial)
            and target.observation and target.observation[0] is not None):
        return target


def ae9_capture_reason(snapshot, key):
    source = snapshot.capture_source(key)
    if key not in ae9_card.CAPTURE_METER_RATES or not source:
        return tr("Input unavailable")
    if not snapshot.ae9_acm_target(key):
        return tr("Not confirmed")
    if source.muted or key == "mic" and ae9_card.active_value(snapshot.card.capture_settings, "mic_volume") == 0:
        return tr("Input muted")
    if source.state == "error":
        return tr("Error reported by PipeWire")
    if source.node_format[1] == 1:
        return tr("Mono source")
    pcm, fmt = snapshot.card.capture_formats.get(key, (None, None))
    if (not source.target.channels or pcm and
            (pcm[1] != len(source.target.channels) or fmt != "S32_LE"
             or pcm[0] not in ae9_card.CAPTURE_METER_RATES[key])):
        return tr("Not confirmed")
    return None


def ae9_capture_reader_state(snapshot, target, token):
    """Check the dedicated reader and PCM after opening; None means still waiting."""
    key = target.source
    if target != snapshot.capture_meter_target(key):
        return False
    linked = dict(snapshot.session.ae9_capture_readers).get(token)
    if linked is False or linked and linked != (target.node_id, target.serial):
        return False
    if linked is None:
        return None
    source = snapshot.capture_source(key)
    pcm, encoding = snapshot.card.capture_formats.get(key, (None, None))
    endpoint = f"pcm{ae9_card.CAPTURE_PCMS[key]}c"
    if source.state != "running" or endpoint not in snapshot.card.ae9_running_pcms or not pcm:
        return None
    rate, count, fmt = source.node_format
    return (pcm[0] in ae9_card.CAPTURE_METER_RATES[key] and pcm[1] == len(target.channels)
            and encoding == "S32_LE" and count in (None, pcm[1])
            and rate in (None, pcm[0]) and fmt in (None, "S32_LE", "S32LE"))


def ae9_passive_capture_pcm(snapshot, key):
    """Recognize external PCM use for Connectique, independently of our meter."""
    source = snapshot.capture_source(key)
    if not source or not snapshot.ae9_observation_ready() or key not in ae9_card.CAPTURE_PCMS:
        return None
    target = source.target
    expected = snapshot.identified_capture(key) if not snapshot.simulated else target
    if (target != expected or target.generation != snapshot.generation
            or not snapshot.simulated and (not target.observation or target.observation[0] is None)
            or source.muted or source.state != "running"
            or target.node_id not in snapshot.session.capture_stereo_nodes):
        return None
    pcm, encoding = snapshot.card.capture_formats.get(key, (None, None))
    if (f"pcm{ae9_card.CAPTURE_PCMS[key]}c" in snapshot.card.ae9_running_pcms
            and ae9_card.stereo_pcm(pcm, encoding, source.node_format)):
        return target


def ae9_playback_monitor(snapshot, *, optical=False):
    return snapshot.ae9_playback_pcm(optical=optical) if not snapshot.simulated else None


def ae9_playback_pcm(snapshot, *, optical=False):
    """Qualified output PCM and channel map, independent of the source layout."""
    if not snapshot.ae9_observation_ready():
        return None
    card, session = snapshot.card, snapshot.session
    if optical:
        monitor = session.ae9_optical_monitor
        pcm, encoding = card.optical_pcm or (None, None)
        observed = session.optical_rate, 2, session.optical_format
        if (not card.ae9_optical_pcm_audio or "pcm4p" not in card.ae9_running_pcms
                or ae9_card.active_value(card.settings, "optical") is False):
            return None
    else:
        monitor = session.monitor
        pcm, encoding = card.pcm, card.pcm_format
        observed = session.node_rate, session.channels, session.node_format
        if "pcm0p" not in card.ae9_running_pcms:
            return None
    if not monitor or monitor.pci != card.pci:
        return None
    rate, count, format_name = observed
    if monitor.channels == ae9_card.STEREO_CHANNELS:
        valid = ae9_card.stereo_pcm(pcm, encoding, observed, optical=optical)
    else:
        valid = (not optical and monitor.channels == ae9_card.SURROUND_CHANNELS
                 and type(rate) is int and rate > 0 and count == 6 and pcm == (rate, 6)
                 and encoding == "S32_LE" and format_name in ("S32LE", "S32_LE"))
    if valid:
        return replace(monitor, generation=snapshot.generation, rate=rate)


def capture_target(snapshot, key):
    target = snapshot.identified_capture(key)
    if not target or not driver_ready(snapshot.card):
        return None
    if snapshot.card.key == "ae9":
        binding = target.binding
        if (binding and snapshot.ae9_acm_target(key) == target and snapshot.generation is not None
                and not snapshot.ae9_command_blocker(snapshot, "identity") and snapshot.session.ae9_device
                and snapshot.session.ae9_device[:3] == (binding.device_id, binding.serial, binding.profile)):
            return target
        return None
    if snapshot.card.key == "zxr" and key in ("what_u_hear", "optical"):
        binding = target.binding
        source = snapshot.capture_source(key)
        pcm = snapshot.card.capture_formats.get(key)
        if (not binding or binding.route is not None or not target.name or not snapshot.card.mixer_readable
                or not zxr_card.separate_pcms(snapshot.card) or not zxr_card.driver_ready(snapshot.card)
                or type(snapshot.generation) is not int or snapshot.generation <= 0
                or type(target.generation) is not int or target.generation != snapshot.generation
                or not snapshot.session.wireplumber_seen
                or snapshot.session.zxr_device != (binding.device_id, binding.serial, binding.profile)
                or source.channels != ("FL", "FR") or not source.gains or source.muted is None):
            return None
        if key == "optical":
            # Mute stops the reader, but the external stereo client must still be present.
            return target if zxr_dbpro_active(snapshot, key, target, source) else None
        if (snapshot.capture_meter_target(key)
                and snapshot.session.zxr_profile_name in zxr_card.ZXR_STEREO_MIX_PROFILES
                and (snapshot.card.mix_pcm_closed and pcm == (None, None)
                     or pcm == ((48000, 2), "S32_LE") and source.node_format == (48000, 2, "S32LE"))):
            return target
        return None
    if snapshot.card.key == "ae7" and key in ae7.BOUND_CAPTURE_SOURCES:
        return target
    if (snapshot.card.key == "zxr" and key in zxr_card.BOUND_CAPTURE_SOURCES and target.binding
            and zxr_card.driver_ready(snapshot.card)
            and snapshot.generation is not None and snapshot.generation == target.generation):
        binding = target.binding
        if zxr_card.separate_pcms(snapshot.card) and (
                snapshot.session.zxr_device != (binding.device_id, binding.serial, binding.profile)):
            return None
        return target
    return None


def native_output_path(snapshot):
    """Keep the observed mappings even when another device is the default."""
    card, session = snapshot.card, snapshot.session
    if (snapshot.simulated or not card or not session or not session.optical_path
            or not card.mixer_readable or type(snapshot.generation) is not int or snapshot.generation <= 0):
        return None
    path = session.optical_path
    route = path.analog_route
    if (not route or not route_identity(route) or route.name != ae9_card.UPSTREAM_OUTPUT_PORT
            or not path.optical or path.pcm or path.passthrough or path.native_model != card.key
            or (path.pci, path.alsa) != (card.pci, card.alsa)
            or (session.analog_node, session.optical_node) != (path.analog[0], path.optical[0])
            or not session.wireplumber_seen or not ae9_card.single_port_driver(card.driver)
            or len(session.configured_sinks) > 1 or None in session.configured_sinks
            or session.channels != (6 if route.profile_name in ae9_card.ACP_SURROUND else 2)
            or not card.pcm_confirmed or card.pcm and card.pcm[1] != session.channels):
        return None
    if card.key == "ae7":
        if (ae7.native_output(card) != route.output or session.ae7_device != (*path.device, path.profile)
                or session.channels == 6 and not (card.processing or "").startswith("DSP")):
            return None
    elif (card.key != "ae9" or snapshot.ae9_command_blocker(snapshot, "identity")
          or not card.ae9_port_writable or card.requested_output != route.output
          or session.ae9_analog_route != route
          or session.ae9_device != (*path.device, path.profile, route.profile_name)):
        return None
    return path


def native_default_target(snapshot):
    path = native_output_path(snapshot)
    if not path:
        return None
    session = snapshot.session
    if path.default == path.analog[2]:
        if session.default_output != "analogique":
            return None
    elif path.default != path.optical[2] or session.default_output != "optique":
        return None
    return replace(path, generation=snapshot.generation)


def native_optical_blocker(card, session):
    # The mirror is neither proof of PCM 4 nor a prerequisite for it.
    switch = ae9_card.active_value(card.settings, "optical")
    if switch is False:
        return tr("Optical output disabled")
    if switch is not True or not card.ae9_optical_pcm_audio or card.optical_pcm is None:
        return tr("PCM 4 or IEC958 audio mode unconfirmed")
    rates = (44100, 48000, 88200, 96000) + ((192000,) if card.key == "ae9" else ())
    clock = session.graph_clock
    if clock and clock.forced_rate and clock.forced_rate not in rates:
        return tr("Clock unconfirmed. Check the PCM, profile and allowed rates.")
    if card.key == "ae7":
        direct = ae9_card.active_value(card.settings, "direct")
        if direct is None or not card.processing:
            return tr("Control unavailable for this output.")
        # Since 0.15.2 Direct PCM no longer silences PCM 4. Native DSD still does.
        if card.pcm and card.pcm_format != "S32_LE":
            return tr("PCM format unconfirmed")
    pcm, encoding = card.optical_pcm
    if pcm is None:
        if encoding is None and not session.optical_running:
            return None
    elif ("pcm4p" in card.ae9_running_pcms and session.optical_running and session.optical_rate in rates
          and ae9_card.stereo_pcm(pcm, encoding, (session.optical_rate, 2, session.optical_format), optical=True)):
        return None
    return tr("PCM format unconfirmed")


def optical_playback_pcm(snapshot):
    """Read PCM 4 independently of meter availability and default selection."""
    path = snapshot.session.optical_path if snapshot.session else None
    if path and path.native_model:
        if (native_output_path(snapshot) and snapshot.session.optical_running
                and not native_optical_blocker(snapshot.card, snapshot.session)):
            return snapshot.card.optical_pcm
    elif snapshot.ae9_playback_pcm(optical=True):
        return snapshot.card.optical_pcm


def optical_target(snapshot):
    if snapshot and snapshot.card and snapshot.card.key in ("ae7", "ae9"):
        return native_default_target(snapshot)
    if (not snapshot or snapshot.simulated or not snapshot.session or not snapshot.card
            or snapshot.card.key != "zxr" or not snapshot.card.mixer_readable or snapshot.generation is None
            or not zxr_card.driver_ready(snapshot.card)):
        return None
    path = snapshot.session.optical_path
    if path and (snapshot.card.pci, snapshot.card.alsa) == (path.pci, path.alsa):
        if (zxr_card.separate_pcms(snapshot.card)
                and snapshot.session.zxr_device != (*path.device, path.profile)):
            return None
        return replace(path, generation=snapshot.generation)


def optical_level(snapshot):
    if snapshot and snapshot.session and snapshot.session.optical_levels:
        level = snapshot.session.optical_levels
        muted = level.mute or level.soft_mute
        if snapshot.card and zxr_card.separate_pcms(snapshot.card):
            switch = snapshot.card.settings.get("optical")
            if switch and switch.value is False:
                muted = True
            elif not muted and (not switch or switch.value is not True):
                muted = None
        return volume_percent(level.software), muted


def optical_destination(snapshot):
    path = optical_target(snapshot)
    if not path or not path.analog_route or not snapshot.session.wireplumber_seen:
        return None
    if path.optical and path.default == path.optical[2]:
        return "analogique"
    if path.native_model and native_optical_blocker(snapshot.card, snapshot.session):
        return None
    if path.default == path.analog[2] and (path.native_model or snapshot.playback_target()):
        return "optique"


def optical_return_ports(snapshot):
    """Offer a destination, never an analog write target, while PCM 4 is default."""
    if optical_destination(snapshot) != "analogique" or snapshot.card.key != "zxr":
        return ()
    route = snapshot.session.optical_path.analog_route
    card = snapshot.card
    if not route_identity(route) or not zxr_processed_output(card) or card.requested_output != route.output:
        return ()
    setting = card.settings["output"]
    return tuple(r.output for r in route.routes if r.output in ZXR_PORTS and
                 (r.output == route.output or setting.writable and ZXR_PORTS[r.output] in setting.choices))


def optical_rca_target(snapshot):
    path = optical_target(snapshot)
    if (path and not path.native_model and optical_destination(snapshot) == "analogique" and route_identity(path.analog_route)
            and snapshot.session.zxr_device == (*path.device, path.profile)
            and zxr_processed_output(snapshot.card)
            and snapshot.card.requested_output == path.analog_route.output
            and RCA_DIRECT in path.analog_route.alternate_outputs
            and "Direct Stereo" in snapshot.card.settings["output"].choices):
        return path


def optical_active(session):
    return bool(session and session.optical_path and (session.optical_path.pcm or session.optical_path.passthrough)
                and session.optical_running
                and any(app.running and session.optical_node in app.sink_nodes for app in session.applications))


def application_stream(snapshot, target):
    if (target is None or snapshot.simulated or not snapshot.session or not snapshot.card
            or not driver_ready(snapshot.card) or snapshot.card.key != target.model or snapshot.generation is None
            or target.generation != snapshot.generation):
        return None
    if target.model == "zxr":
        route = snapshot.session.playback_route
        if (not zxr_card.driver_ready(snapshot.card) or snapshot.session.channels == 6
                or route and "output:analog-surround-51" in route.profile_name):
            return None
        if zxr_card.separate_pcms(snapshot.card) and not snapshot.session.zxr_device:
            return None
    if target.capture:
        source = snapshot.capture_target(target.capture.source)
        if target.model != "ae9" or not source or replace(source, generation=None) != target.capture:
            return None
        matches = [app for app in snapshot.session.capture_apps if app.target == target]
        return matches[0] if len(matches) == 1 else None
    if target.model == "ae9" and (snapshot.ae9_command_blocker(snapshot, "stream")
            or target.ae9_route != snapshot.session.ae9_analog_route or not route_identity(target.ae9_route)):
        return None
    entries = [entry for entry in snapshot.session.applications if entry.target == target]
    if len(entries) == 1 and not entries[0].system_sound:
        return entries[0]


def application_level(snapshot, target):
    entry = application_stream(snapshot, target)
    if entry:
        return entry.volumes, entry.muted, entry.channels


def capture_level(snapshot, key):
    if snapshot.card and snapshot.card.key == "zxr" and key == "mic":
        return zxr_card.microphone_level(snapshot.card)
    source = snapshot.capture_source(key)
    if source and (source.gains or source.muted is not None):
        return volume_percent(source.gains), source.muted


def capture_balance(snapshot, key):
    if snapshot.card and snapshot.card.key == "zxr" and key == "mic":
        return stereo_balance(zxr_gains(snapshot.card.mic_channels, zxr_card.MIC_MAX))
    source = snapshot.capture_source(key)
    if source and source.channels == ("FL", "FR"):
        return stereo_balance(source.gains)


def capture_session_controls(snapshot, key, operation="volume"):
    target = snapshot.capture_target(key)
    if not target or target.generation is None or target.generation != snapshot.generation or not target.binding:
        return False
    if target.model == "zxr":
        if key in ("what_u_hear", "optical"):
            return operation in ("volume", "mute")
        return (snapshot.card.mic_switch_writable if operation == "mute" else
                snapshot.card.mic_writable and bool(snapshot.card.mic_channels))
    source = snapshot.capture_source(key)
    if operation == "mute":
        return source.muted is not None
    if operation == "balance":
        return capture_balance(snapshot, key) is not None
    return bool(source.gains) and (target.model == "ae9" or source.muted is not None)


def capture_mixer_level(snapshot, target):
    if (not target or not target.binding or target.generation is None
            or target.generation != snapshot.generation or snapshot.capture_target(target.source) != target):
        return None
    source = snapshot.capture_source(target.source)
    return source.gains or (), source.muted, source.channels


def direct_pcm1(snapshot):
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    return bool(card and card.key == "zxr" and route and route.output in DIRECT_PORTS
                and session.default_output == "analogique" and session.analog_node == route.node_id
                and zxr_card.direct_stereo(card, session) and requested_processing(card) == "Direct")


def rca_direct(snapshot):
    return direct_pcm1(snapshot) and snapshot.session.playback_route.output == RCA_DIRECT


def playback_gains(snapshot):
    if uses_pcm1(snapshot):
        return snapshot.session.stereo_gains if direct_pcm1(snapshot) else None
    if snapshot.card and snapshot.card.key == "zxr" and not snapshot.simulated:
        return zxr_gains(snapshot.card.master_channels, zxr_card.MASTER_MAX)
    if snapshot.card and snapshot.card.key == "ae9":
        levels = snapshot.session.ae9_route_levels if snapshot.session else None
        if levels and ae9_session_level(snapshot):
            return levels[0]
        return None
    return snapshot.session.stereo_gains if snapshot.session else None


def playback_level(snapshot):
    if uses_pcm1(snapshot):
        if not direct_pcm1(snapshot):
            return None
        level = snapshot.session.volume
        if level and zxr_card.separate_pcms(snapshot.card):
            # The software mixer does not report the independent hardware pin mute.
            if snapshot.card.master_enabled is False:
                return level[0], True
            if snapshot.card.master_enabled is None and not level[1]:
                return level[0], None
        return level
    if snapshot.card and snapshot.card.key == "zxr" and not snapshot.simulated:
        return zxr_card.master_level(snapshot.card)
    if snapshot.card and snapshot.card.key == "ae9":
        if ae9_session_level(snapshot):
            return snapshot.session.volume
        return ae9_card.master_level(snapshot.card)
    return snapshot.session.volume if snapshot.session else None


def ae9_session_level(snapshot):
    session = snapshot.session
    return bool(session and session.ae9_route_levels and session.ae9_analog_route
                and session.ae9_analog_route.output == snapshot.card.requested_output
                and ae9_levels_agree(snapshot))


def playback_balance(snapshot):
    gains = playback_gains(snapshot)
    # The front pair is present in both qualified Mint layouts. In surround,
    # balance acts on this pair without changing the four remaining channels.
    return stereo_balance(gains[:2]) if gains and len(gains) >= 2 else None


def processing_mode(card):
    path = card.processing if card else None
    if card and card.key == "ae9" and path == "DSP":
        master = ae9_card.active_value(card.settings, "sbx_master")
        return "SBX" if master is True else "DSP" if master is False else None
    return "SBX" if path == "DSP · SBX actif" else path


def ae9_processing_selection(card):
    """Requested processing, including the independent SBX master."""
    mode = requested_processing(card)
    if mode == "DSP":
        master = ae9_card.active_value(card.settings, "sbx_master")
        return "SBX" if master is True else "DSP" if master is False else None
    return mode


def requested_processing(card):
    if not card:
        return None
    if card.key == "ae9":
        return ae9_card.requested_processing(card)
    if card.key == "zxr":
        output = card.settings.get("output")
        if output and output.value in (*ZXR_PORTS.values(), "Direct Stereo"):
            return zxr_card.requested_processing(output.value, card.settings.get("sbx_master"))
    # Preserve the legacy Direct switch fallback when no ZxR output is recognized.
    return ae7.requested_processing(card)


def zxr_rate_ready(snapshot):
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    if not target or not zxr_rate_driver(card) or not card.mixer_readable:
        return False
    route = target.route
    mode = requested_processing(card)
    return bool(route.output == card.requested_output == ZXR_OUTPUTS.get(route.name)
                and card.requested_output in ZXR_PORTS and graph_index(route.profile)
                and playable_now(card, session.channels, mode)
                and ((not session.playback_active and not card.pcm)
                     or (session.playback_active and card.pcm and card.pcm_started
                         and card.pcm_format == "S32_LE" and card.pcm[0] in rates.ZXR_DIRECT
                         and session.node_rate == card.pcm[0] and zxr_playing_streams(snapshot))))


def zxr_direct_clock_ready(snapshot):
    """Observe the clock on qualified PCM 1 without enabling PCM 0 controls."""
    card, session = snapshot.card, snapshot.session
    if (not direct_pcm1(snapshot) or not snapshot.playback_target() or not zxr_rate_driver(card)
            or not card.mixer_readable or not session.wireplumber_seen or session.analog_pcm != "1"):
        return False
    if not card.pcm:
        return card.pcm_released and not session.playback_active
    return bool(session.playback_active and card.pcm_started and card.pcm[0] in rates.ZXR_DIRECT
                and zxr_playing_streams(snapshot))


def rate_card_key(card):
    if not card or not card.pci or not card.pci_id or not card.subsystem_id or not driver_ready(card):
        return None
    if card.key in ("ae7", "zxr") or (card.key == "ae9" and card.ae9_rates and card.ae9_model_confirmed):
        return f"{card.key}:{card.pci}:{card.pci_id}:{card.subsystem_id}"
    return None


def rate_choices(card, channels=None):
    if not rate_card_key(card):
        return ()
    if card.key == "ae9":
        return playable_now(card, channels or (card.pcm[1] if card.pcm else 2), requested_processing(card))
    return tuple(sorted(set(playable_now(card, 2, "DSP")) | set(playable_now(card, 2, "Direct"))))


def playable_now(card, channels, mode):
    """SBC tables, restricted to controls exposed by the loaded driver."""
    if card and card.key == "ae9":
        return ae9_card.playable_now(card, channels, mode)
    if card and card.key == "zxr":
        return zxr_card.playable_now(card, channels, mode)
    if card and card.key == "ae7" and mode in PROCESSING_MODES:
        return ae7.playable_now(card, channels, mode)
    return ()


def dsp_waiting_rate(card):
    mode = requested_processing(card)
    if card and card.key == "ae9":
        if (mode == "DSP" and processing_mode(card) is None and card.pcm_confirmed
                and card.pcm and card.pcm_endpoint == "pcm0p"):
            rate, channels = card.pcm
            compatible = playable_now(card, channels, mode)
            if compatible and rate not in compatible:
                # The driver may defer the DSP path until PCM 0 reopens.
                return rate
        return None
    if (card and card.pcm and mode in ("DSP", "SBX") and processing_mode(card) == "Direct"
            and processing_path_block(card, mode)):
        return card.pcm[0]
    return None


def treatment_display(card):
    if card and card.key == "ae9":
        mode = ae9_processing_selection(card)
        if mode and mode == processing_mode(card):
            return mode
        if mode:
            return tr("{mode} requested").format(mode=mode) + tr(" · effective path unconfirmed")
        return tr("Processing unconfirmed")
    path = (ae7_reported_path(card) if card.key == "ae7" else card.processing) if card else None
    if path == "DSP · SBX actif":
        return "SBX"
    if path == "DSP · état SBX inconnu":
        return tr("DSP · SBX state unknown")
    if path:
        return path
    if card and card.key == "zxr" and (mode := requested_processing(card)):
        return tr("{mode} requested").format(mode=mode) + tr(" · effective path unconfirmed")
    switch = card.settings.get("direct") if card else None
    if switch and switch.value:
        return tr("Direct requested · effective path unconfirmed")
    return tr("Processing unconfirmed")


def zxr_processing_clock_block(snapshot):
    if snapshot.card and snapshot.card.key == "zxr" and snapshot.session:
        if snapshot.card.requested_output == "Enceintes":
            return zxr_card.processed_clock_block(snapshot.card, snapshot.session)


def ae9_format_ready(snapshot):
    card, session = snapshot.card, snapshot.session
    if (snapshot.ae9_command_blocker(snapshot, "route") or not card.ae9_rates
            or not session.wireplumber_seen or not card.pcm_confirmed
            or not playable_now(card, session.channels, requested_processing(card))):
        return False
    route = session.ae9_analog_route
    if session.channels != (6 if route.profile_name in ae9_card.ACP_SURROUND else 2):
        return False
    return (not card.pcm and not session.playback_active) or bool(snapshot.ae9_playback_pcm())


def zxr_test_blocker(snapshot):
    """Only analog speakers with a confirmed stereo transport. No routing changes."""
    card, session = snapshot.card, snapshot.session
    if (snapshot.simulated or not card or card.key != "zxr" or not card.mixer_readable
            or not zxr_card.meets_minimum_driver(card) or not zxr_card.driver_ready(card)
            or type(snapshot.generation) is not int or snapshot.generation <= 0):
        return tr("Test unavailable: ZxR driver or card identity unconfirmed.")
    if session and (session.channels == 6 or "surround-51" in (session.zxr_profile_name or "")
                    or zxr_card.speaker_layout(card) == "5.1"):
        return tr("ZxR test unavailable in 5.1: only stereo FL/FR is qualified.")
    target = snapshot.playback_target()
    if (not target or not session.wireplumber_seen or session.default_output != "analogique"
            or session.analog_node != target.route.node_id or session.channels != 2
            or len(session.configured_sinks) > 1 or None in session.configured_sinks
            or card.requested_output != "Enceintes" or ZXR_OUTPUTS.get(target.route.name) != target.route.output):
        return tr("Test requires confirmed analog stereo speakers as the default output.")
    direct = rca_direct(snapshot)
    output = ae9_card.active_value(card.settings, "output")
    if not (direct and session.analog_pcm == "1" and output == "Direct Stereo"
            and ae9_card.active_value(card.settings, "direct_output") == "Speakers"
            or target.route.output == "Enceintes" and session.analog_pcm == "0" and output == "Speakers"
            and zxr_card.speaker_layout(card) in ("2.0", "2.1")):
        return tr("Test requires confirmed analog stereo speakers as the default output.")
    if ae9_card.active_value(card.settings, "mirror") is not False:
        return tr("Test unavailable: optical mirroring is on or unconfirmed.")
    if (not target.volume or not target.mute or card.master_enabled is not True
            or not session.zxr_test_levels or not session.volume or session.volume[1] is not False
            or not 0 < session.volume[0] <= 100
            or not direct and (len(card.master_channels) != 2 or not all(
                0 < level <= zxr_card.MASTER_MAX for level in card.master_channels))):
        return tr("Check both speaker levels, mute and FL/FR channel order.")
    if not zxr_test_pcm_valid(card, session, direct):
        return tr("Test unavailable: stereo PCM format or route unconfirmed.")
    return None


def zxr_test_pcm_valid(card, session, direct):
    allowed = rates.ZXR_DIRECT if direct else zxr_card.processed_rates(card)
    if card.pcm is None:
        valid_pcm = card.pcm_released and not session.playback_active
    else:
        valid_pcm = (
            card.pcm_endpoint == ("pcm1p" if direct else "pcm0p") and card.pcm_started
            and card.pcm == (session.node_rate, 2) and session.node_rate in allowed
            and session.node_format == {"S32_LE": "S32LE", "S16_LE": "S16LE"}.get(card.pcm_format)
            and session.zxr_test_format)
    return card.pcm_confirmed and bool(valid_pcm)


def zxr_test_basis(snapshot):
    if zxr_test_blocker(snapshot):
        return None
    card, session = snapshot.card, snapshot.session
    return (snapshot.playback_target(), card.driver, card.module_srcversion, card.module_build_id,
            card.pci_id, card.subsystem_id, card.master_channels, session.volume, session.zxr_test_levels,
            session.configured_sinks, tuple(card.settings.get(k) for k in (
                "output", "direct_output", "speakers", "sbx_master", *zxr_card.ZXR_SPEAKER_CONTROLS)))


def ae7_test_layout(snapshot, target):
    card, session, route = snapshot.card, snapshot.session, target.route
    if (not route_binding(target) or not target.volume or not route.hw_mute or not card.switch_writable
            or not card.mixer_readable or card.module != ae9.DRIVER or not rate_card_key(card)
            or not session.wireplumber_seen or session.default_output != "analogique"
            or session.analog_node != route.node_id or len(session.configured_sinks) > 1
            or None in session.configured_sinks or route.output != "Enceintes" or card.output != "Enceintes"
            or ae9_card.active_value(card.settings, "mirror") is not False or card.master_enabled is not True
            or type(card.master_raw) is not int or not 0 < card.master_raw <= 180
            or not session.volume or session.volume[1] is not False or not 0 < session.volume[0] <= 100
            or not card.pcm_confirmed):
        return ()
    if ae7.speaker_channels(route) == 6:
        layout, gains = ae9_card.SURROUND_CHANNELS, session.ae7_surround
        if route.ae7_channels != layout:
            return ()
    elif ae7.speaker_channels(route) == 2:
        layout, gains = ae9_card.STEREO_CHANNELS, session.stereo_gains
    else:
        return ()
    if (session.channels != len(layout) or not gains or len(gains) != len(layout)
            or not all(0 < gain <= 1 for gain in gains)
            or len(session.speaker_test_output) != 2 * len(layout)
            or session.speaker_test_output[:len(layout)] != gains):
        return ()
    direct = ae9_card.active_value(card.settings, "direct")
    config = ae9_card.active_value(card.settings, "speakers")
    if direct is True:
        if len(layout) != 2 or card.processing != "Direct":
            return ()
    elif (direct is not False or config not in common.SPEAKER_CONFIGURATIONS.get(len(layout), ())
          or processing_mode(card) not in ("DSP", "SBX")):
        return ()
    if card.pcm is None:
        return layout if card.pcm_released and not session.playback_active else ()
    if (card.pcm_endpoint != "pcm0p" or not card.pcm_started or card.pcm != (session.node_rate, len(layout))
            or card.pcm_format != "S32_LE" or session.node_format not in ("S32LE", "S32_LE")
            or session.node_rate not in ae7.playable_now(card, len(layout), processing_mode(card))):
        return ()
    return layout


def test_layout(snapshot):
    if snapshot.card and snapshot.card.key == "zxr":
        return () if zxr_test_blocker(snapshot) else ("FL", "FR")
    target = snapshot.playback_target()
    if target and target.model == "ae7":
        return ae7_test_layout(snapshot, target)
    if (not target or target.model != "ae9" or not target.volume or not target.route.profile_confirmed
            or len(snapshot.session.ae9_defaults) != 3 or len(snapshot.session.ae9_defaults[0]) != 1
            or len(snapshot.session.configured_sinks) > 1
            or snapshot.ae9_command_blocker(snapshot, "playback")
            or snapshot.session.default_output != "analogique" or not snapshot.session.ae9_route_levels
            or snapshot.session.ae9_route_levels[1] or not snapshot.card.pcm_confirmed):
        return ()
    route = target.route
    layout = (ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND else
              ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
    if not layout or layout != snapshot.session.ae9_route_levels[2]:
        return ()
    if snapshot.card.pcm and snapshot.card.pcm[1] != len(layout):
        return ()
    if route.output == "Casque" and (len(layout) != 2 or
            ae9_card.active_value(snapshot.card.settings, "line_virtual") is not False):
        return ()
    return layout


def testable_channels(snapshot):
    layout = test_layout(snapshot)
    if not layout:
        return ()
    if snapshot.card.key == "zxr":
        return layout
    if snapshot.card.key == "ae9":
        gains = snapshot.session.ae9_route_levels[0]
        if (not all(0 < gain <= 1 for gain in gains)
                or len(snapshot.session.speaker_test_output) != 2 * len(layout)
                or snapshot.session.speaker_test_output[:len(layout)] != gains
                or ae9_card.active_value(snapshot.card.settings, "mirror") is not False):
            return ()
    if snapshot.card.requested_output == "Casque" or ae9_card.active_value(snapshot.card.settings, "direct") is True:
        return layout
    config = ae9_card.active_value(snapshot.card.settings, "speakers")
    return tuple(ch for ch in layout if ch in ae9_card.LAYOUTS.get(config, ()))


def can_test_channels(snapshot):
    return bool(testable_channels(snapshot))


def can_balance(snapshot, target):
    session = snapshot.session if snapshot else None
    if target and target.model == "ae9" and not can_ae9_channels(snapshot, target):
        return False
    return bool(target and target.volume and route_binding(target) and session
                and playback_balance(snapshot) is not None)
