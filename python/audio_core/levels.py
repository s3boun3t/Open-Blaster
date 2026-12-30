# SPDX-License-Identifier: GPL-2.0-only
"""Level and capture transactions on qualified audio targets.

The facade supplies the existing fresh observation and shared transaction
entry points. AudioWriter owns emission, generation, locking and caches.
"""
import logging
import math

from i18n import gettext_text as tr
from sbae9kit import mixer
from audio_writer import CURRENT, Operation, WriteRefused
from audio_math import confirmed_gains, route_gains, scaled_gains, stereo_balance
from audio_types import CaptureTarget, OpticalPath, PlaybackTarget, StreamTarget, route_binding, volume_percent
from cards import ae9 as ae9_card, zxr as zxr_card
from cards.ae7 import CAPTURE_CONTROLS
from cards.ae9 import ae9_master_basis
from cards.common import MASTER, MASTER_SWITCH
from cards.zxr import (DIRECT_PORTS, ZXR_CAPTURE_CONTROLS, ZXR_MIC_LEVEL, ZXR_MIC_SWITCH,
                       zxr_capture_prerequisite, zxr_stereo_levels, zxr_stereo_peak)
from .targets import (application_stream, can_balance, capture_balance, capture_level,
                      capture_mixer_level, optical_target, playback_balance, playback_gains,
                      playback_level, direct_pcm1)

LOG = logging.getLogger("open_blaster.audio")


def remember_mixer_balances(writer, snapshot):
    current = {}
    session = snapshot.session
    levels = [(source.target, source.gains, source.channels) for source in session.inputs.values()
              if source.target.binding]
    levels.extend((entry.target, entry.volumes, entry.channels)
                  for entry in (*session.applications, *session.capture_apps) if entry.target)
    digital = optical_target(snapshot)
    if digital and session.optical_levels:
        levels.append((digital, session.optical_levels.software, ("FL", "FR")))
    playback = snapshot.playback_target()
    if playback and playback.volume and route_binding(playback):
        if playback.model == "ae9":
            gains, _, channels = session.ae9_route_levels
            levels.append((playback, gains, channels))
        elif playback.model == "ae7" and session.ae7_surround:
            levels.append((playback, session.ae7_surround, playback.route.ae7_channels))
        else:
            levels.append((playback, session.stereo_gains, ("FL", "FR")))
    for target, gains, channels in levels:
        if gains and max(gains):
            current[target] = channels, gains
        elif gains:
            previous = writer.mixer_balances.get(target)
            if previous and previous[0] == channels:
                current[target] = previous
    writer.mixer_balances = current


def balance_reference(target, gains, channels):
    writer = CURRENT.get()
    remembered = writer.mixer_balances.get(target) if writer else None
    return remembered[1] if gains and not max(gains) and remembered and remembered[0] == channels else gains


def level_readback(snapshot, target, key):
    if not snapshot or not snapshot.card:
        return None
    if isinstance(target, OpticalPath):
        if key in ("volume", "mute") and target == optical_target(snapshot) and target.pcm:
            if key == "mute" and snapshot.session.zxr_device != (*target.device, target.profile):
                return None
            if key == "mute" and zxr_card.separate_pcms(snapshot.card):
                switch = snapshot.card.settings.get("optical")
                if not switch or switch.value is not True:
                    return None
            return snapshot.session.optical_levels
        return None
    if isinstance(target, StreamTarget):
        stream = application_stream(snapshot, target)
        if stream:
            return (stream.muted,) if key == "mute" else (stream.volumes,)
    elif isinstance(target, CaptureTarget):
        if snapshot.capture_target(target.source) != target:
            return None
        if target.model == "zxr" and target.source in ("what_u_hear", "optical") and key in ("volume", "mute"):
            return capture_mixer_level(snapshot, target)
        if key == "mute":
            level = capture_level(snapshot, target.source)
            return (level[1],) if level else None
        if key in ("volume", "balance"):
            if target.model == "zxr" and target.source == "mic":
                return (snapshot.card.mic_channels,)
            current = capture_mixer_level(snapshot, target)
            return (current[0],) if current else None
        return snapshot.card.capture_settings.get(key)
    elif isinstance(target, PlaybackTarget) and snapshot.playback_target() == target:
        if target.model == "ae9":
            if key in ae9_card.DSP_CONTROLS or key in ae9_card.SETUP_RANGES:
                return snapshot.card.settings.get(key)
            return ae9_master_basis(snapshot) if key in ("volume", "mute", "balance") and target.volume else None
        if key == "mute":
            level = playback_level(snapshot)
            if direct_pcm1(snapshot):
                return (level[1], snapshot.session.stereo_gains) if level and target.mute else None
            return (level[1],) if level else None
        if key in ("volume", "balance"):
            if target.model == "ae7" and snapshot.session.ae7_surround:
                return snapshot.session.ae7_surround, snapshot.session.volume
            return (playback_gains(snapshot),)
        return snapshot.card.settings.get(key)


def change_mixer(target, key, value, read, *, expected_level=None, observe):
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    initial = read(before)
    writer = CURRENT.get()
    if initial is None or not writer:
        return before, tr("Request canceled: the input or stream is no longer confirmed.")
    old_gains, old_mute, channels = initial
    gains = muted = None
    # Channel volumes and mute are independent SPA Props on capture endpoints.
    capture_stream = isinstance(target, StreamTarget) and target.capture is not None
    gain_capable = old_mute is not None or (target.model == "ae9" and
                                          (isinstance(target, CaptureTarget) or capture_stream))
    if key == "mute" and type(value) is bool and old_mute is not None:
        if value == old_mute:
            return before, None
        muted = value
    elif key == "volume" and type(value) is int and 0 <= value <= 100 and old_gains and gain_capable:
        if value == volume_percent(old_gains):
            return before, None
        gains = scaled_gains(balance_reference(target, old_gains, channels), value)
    elif (key == "balance" and isinstance(target, CaptureTarget) and type(value) is int
          and -100 <= value <= 100 and channels == ("FL", "FR") and old_gains
          and max(old_gains) > 0 and gain_capable):
        if value == stereo_balance(old_gains):
            return before, None
        gains = route_gains(math.cbrt(max(old_gains)), value)
    else:
        return before, tr("Setting unavailable on this mixer strip.")

    binding = target.binding if isinstance(target, CaptureTarget) else None
    on_route = binding is not None and binding.route is not None
    ae9_route = target.ae9_route if isinstance(target, StreamTarget) and target.model == "ae9" else None
    parent = ((ae9_route.device_id, ae9_route.device_serial) if ae9_route else
              (binding.device_id, binding.serial) if binding else (0, 0))
    scope = {"ae9_scope": "stream"} if ae9_route else {}
    if target.model == "ae9" and binding:
        scope = {"ae9_scope": "capture_route" if on_route else "capture_node"}
    if capture_stream:
        parent = target.capture.binding.device_id, target.capture.binding.serial
        scope = {"ae9_scope": "capture_stream"}
    try:
        with writer.bound(target.generation, target.node_id, target.serial, *parent, **scope) as connection:
            # A TOSLINK source, like a playback stream, owns outgoing links.
            optical_input = isinstance(target, CaptureTarget) and target.model == "zxr" and target.source == "optical"
            revision = writer.watch_mixer(connection, on_route=on_route,
                                          watch_links=2 if capture_stream else binding is None or optical_input)
            fresh = observe()
            if read(fresh) != initial:
                return fresh, tr("The level, mute state, or target changed in the meantime.")
            writer.enqueue_mixer(connection, revision, binding.route if on_route else 0,
                                 binding.slot if binding else 0, gains=gains, muted=muted)
            writer.finish(connection)
    except WriteRefused as error:
        return observe(), str(error)

    after = observe()
    level = read(after)
    if level is None:
        return after, tr("The target changed after the command was sent. Result unknown.")
    actual, is_muted, actual_channels = level
    if (actual_channels != channels or not confirmed_gains(actual, old_gains if gains is None else gains)
            or is_muted != (old_mute if muted is None else muted)):
        return after, tr("The observed level or mute state differs from the expected values.")
    return after, None


def change_zxr_stereo(before, target, name, channels, maximum, *, percent=None, balance=None,
                      write_zxr_control, writable_zxr_stereo):
    cache = CURRENT.get().zxr_levels
    cache_key = target.model, isinstance(target, PlaybackTarget)
    previous_target, previous_readback, reference = cache.get(cache_key, (None, (), ()))
    if previous_target != target or previous_readback != channels:
        reference = channels
        cache.pop(cache_key, None)
    if percent is not None and name == ZXR_MIC_LEVEL:
        peak = round(percent * maximum / 100)
        values = zxr_stereo_peak(reference, peak)
    else:
        values = zxr_stereo_levels(reference if percent is not None else channels, maximum,
                                   percent=percent, balance=balance)
    after, error = write_zxr_control(before, target, name, values, channels,
                                    lambda handle: writable_zxr_stereo(handle, name, maximum))
    if error is None:
        cache[cache_key] = target, values, reference if percent is not None else values
    return after, error


def change_zxr_playback(before, target, *, percent, muted, balance, trims,
                        write_zxr_control, writable_zxr_switch, change_zxr_stereo):
    if before.playback_target() != target:
        return before, tr("Request canceled: the output changed or is no longer confirmed.")
    if sum(value is not None for value in (percent, muted, balance, trims)) != 1:
        return before, tr("Level control unavailable.")
    card = before.card
    if type(muted) is bool and target.mute:
        return write_zxr_control(before, target, MASTER_SWITCH, not muted, card.master_enabled,
                                 lambda handle: writable_zxr_switch(handle, MASTER_SWITCH))
    if (isinstance(trims, tuple) and len(trims) == 2
            and all(type(value) is int and 0 <= value <= 100 for value in trims) and max(trims) == 100):
        balance = trims[1] - trims[0]
    if target.volume and (type(percent) is int and 0 <= percent <= 100
                          or type(balance) is int and -100 <= balance <= 100):
        channels = card.master_channels
        if percent is not None and playback_level(before)[0] == percent:
            return before, None
        writer = CURRENT.get()
        if writer and (percent is not None or can_balance(before, target)):
            return change_zxr_stereo(before, target, MASTER, channels, zxr_card.MASTER_MAX, percent=percent, balance=balance)
    return before, tr("Level control unavailable.")


def change_zxr_capture(target, key, value, *, expected_level=None,
                       observe, capture_choices, read_settings, zxr_setting_reader, write_zxr_control,
                       writable_zxr_switch, change_zxr_stereo):
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if before.capture_target("mic") != target:
        return before, tr("Request canceled: the ACM microphone is no longer confirmed.")
    if key == "mute" and type(value) is bool and card.mic_switch_writable:
        return write_zxr_control(before, target, ZXR_MIC_SWITCH, not value, card.mic_enabled,
                                 lambda handle: writable_zxr_switch(handle, ZXR_MIC_SWITCH))
    if card.mic_writable and CURRENT.get() and type(value) is int:
        if key == "volume" and 0 <= value <= 100:
            return change_zxr_stereo(before, target, ZXR_MIC_LEVEL, card.mic_channels, zxr_card.MIC_MAX, percent=value)
        if key == "balance" and -100 <= value <= 100 and capture_balance(before, "mic") is not None:
            return change_zxr_stereo(before, target, ZXR_MIC_LEVEL, card.mic_channels, zxr_card.MIC_MAX, balance=value)
    if key == "mic_gain" and type(value) is int and value in capture_choices(before, key):
        name, kind = ZXR_CAPTURE_CONTROLS[key]

        def read_gain(handle):
            setting = read_settings(handle, {key: (name, kind)}).get(key)
            if setting and setting.writable and setting.choices == (0, 1, 2, 3):
                return setting.value

        return write_zxr_control(before, target, name, value, card.capture_settings[key].value, read_gain)
    if any(type(value) is type(choice) and value == choice for choice in capture_choices(before, key)):
        guards = tuple((guard, card.capture_settings.get(guard))
                       for guard in ("voice", zxr_capture_prerequisite(key)) if guard and guard != key)
        return write_zxr_control(before, target, ZXR_CAPTURE_CONTROLS[key][0], value,
                                 card.capture_settings[key].value,
                                 zxr_setting_reader(key, capture=True, guards=guards,
                                                    choice=value if key == "morph" else None),
                                 qualify=lambda fresh: value in capture_choices(fresh, key))
    return before, tr("Microphone setting unavailable.")


def change_capture(target, *, key, value, expected_level=None, voice_expected=None,
                   observe, ae9_capture_allowed, ae9_voice_basis, change_ae9_default, change_ae9_scalar,
                   change_zxr_capture, change_mixer, capture_choices, alsa_target_card, read_settings,
                   alsa_set):
    if target and target.model == "ae9":
        before = observe()
        if (not CURRENT.get() or not ae9_capture_allowed(before, target, key, value)
                or expected_level is not None and level_readback(before, target, key) != expected_level):
            return before, tr("Request canceled: the input is no longer confirmed.")
        if key == "default":
            return change_ae9_default(before, target, value)
        if key in ae9_card.CAPTURE_WRITES:
            group = key in ae9_card.VOICE_CHOICES or key == "monitor"
            if group and voice_expected is not None and voice_expected != ae9_voice_basis(before):
                return before, tr("The microphone setting changed in the meantime.")
            expected = ae9_voice_basis(before) if group else before.card.capture_settings[key]
            return change_ae9_scalar(before, target, key, value, expected)
    if target and target.model == "zxr":
        if target.source in ("what_u_hear", "optical"):
            if key not in ("volume", "mute"):
                return observe(), tr("Setting unavailable on this mixer strip.")
            return change_mixer(target, key, value, lambda snap: capture_mixer_level(snap, target),
                                expected_level=expected_level)
        return change_zxr_capture(target, key, value, expected_level=expected_level)
    if key in ("mute", "volume", "balance"):
        return change_mixer(target, key, value, lambda snapshot: capture_mixer_level(snapshot, target),
                            expected_level=expected_level)
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if not target or card is None or target.generation is None or before.capture_target(target.source) != target:
        return before, tr("Request canceled: the input is no longer confirmed.")
    if target.source == "mic":
        if not any(type(value) is type(choice) and value == choice for choice in capture_choices(before, key)):
            return before, tr("Microphone setting unavailable.")
        old = card.capture_settings[key]
        if old.value == value:
            return before, None
        if not alsa_target_card(target, "ae7"):
            return before, tr("Request canceled: the card changed.")
        try:
            handle = mixer.Mixer(target.alsa)
            try:
                current = read_settings(handle, CAPTURE_CONTROLS)
                if current.get(key) != old or current.get("voice") != card.capture_settings.get("voice"):
                    return observe(), tr("The microphone setting changed in the meantime.")
                alsa_set(handle, CAPTURE_CONTROLS[key][0], value, target, validate=lambda fresh: (
                    fresh.card.capture_settings.get(key) == old
                    and fresh.card.capture_settings.get("voice") == card.capture_settings.get("voice")
                    and value in capture_choices(fresh, key)))
            finally:
                handle.close()
        except WriteRefused as error:
            return observe(), str(error)
        except mixer.CardLost:
            raise
        except (OSError, ValueError):
            return observe(), tr("Microphone control write refused.")
    else:
        return before, tr("Setting unavailable for this input.")

    after = observe()
    card = after.card
    if card is None or after.capture_target(target.source) != target:
        return after, tr("The input changed during adjustment.")
    setting = card.capture_settings.get(key)
    confirmed = setting is not None and setting.value == value
    raw = card.capture_settings.get("mic_volume") if target.source == "mic" else None
    LOG.debug("Entrée %s · demande %s=%r · volume PipeWire relu=%r · Capture Volume ALSA=%r · confirmé=%s.",
              target.source, key, value, capture_level(after, target.source), raw.value if raw else None,
              confirmed)
    return after, None if confirmed else tr("The requested value could not be confirmed.")


def change_ae9_master(before, target, *, percent, muted, balance, trims, channel_volume=None,
                      observe, ae9_level_request):
    writer = CURRENT.get()
    change = {key: value for key, value in (("percent", percent), ("muted", muted),
              ("balance", balance), ("trims", trims), ("channel_volume", channel_volume)) if value is not None}
    if not writer or not ae9_level_request(before, target, change):
        return before, tr("Control unavailable for this output.")
    basis = ae9_master_basis(before)
    (old_gains, old_mute, channels), _, _ = basis
    gains = None
    if percent is not None:
        if percent == volume_percent(old_gains):
            return before, None
        reference = balance_reference(target, old_gains, channels)
        gains = scaled_gains(reference, percent)
    elif balance is not None:
        if balance == playback_balance(before):
            return before, None
        peak = max(old_gains[:2])
        gains = (peak * ((100 - max(0, balance)) / 100) ** 3,
                 peak * ((100 + min(0, balance)) / 100) ** 3, *old_gains[2:])
    elif channel_volume is not None:
        channel, value = channel_volume
        index = channels.index(channel)
        # SBC's desktop percentages are absolute cubic volumes. Preserve the
        # other channels exactly; ACP drives the mono hardware Master from
        # the peak and applies the remaining attenuation itself.
        gains = (*old_gains[:index], (value / 100) ** 3, *old_gains[index + 1:])
    elif trims is not None:
        peak = max(old_gains)
        gains = tuple(peak * (value / 100) ** 3 for value in trims)
    elif muted == old_mute:
        return before, None
    if gains == old_gains:
        return before, None

    route = target.route
    error = None
    try:
        with writer.bound(target.generation, route.node_id, route.serial,
                          route.device_id, route.device_serial, ae9_scope="master") as connection:
            revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
            fresh = observe()
            if (fresh.playback_target() != target or fresh.ae9_command_blocker(before, "playback")
                    or ae9_master_basis(fresh) != basis):
                return fresh, tr("The level, mute state, or target changed in the meantime.")
            writer.enqueue_mixer(connection, revision, route.active_index, route.profile_device,
                                 gains=gains, muted=muted)
            writer.finish(connection)
    except WriteRefused as refusal:
        error = str(refusal)
    after = observe()
    if error:
        return after, error
    if after.playback_target() != target:
        return after, tr("The output changed during adjustment. Check the displayed value.")
    (actual, actual_mute, actual_channels), raw, enabled = ae9_master_basis(after)
    expected_mute = old_mute if muted is None else muted
    # ACP merge quantizes the hardware part to the driver's half-dB steps.
    requested_gains = old_gains if gains is None else gains
    peak = math.cbrt(max(requested_gains))
    expected_raw = ae9_card.master_pct_to_raw(peak)
    if gains is None or max(requested_gains) == max(old_gains):
        hardware_matches = raw == basis[1]
    else:
        hardware_matches = abs(raw - expected_raw) <= (1 if expected_raw else 0)
    if (actual_channels != channels or not confirmed_gains(actual, requested_gains)
            or actual_mute != expected_mute or enabled is expected_mute or not hardware_matches):
        return after, tr("The observed level or mute state differs from the expected values.")
    return after, None


def change_ae7_surround(before, target, percent, *, observe):
    writer = CURRENT.get()
    if not writer or not target.volume or type(percent) is not int or not 0 <= percent <= 100:
        return before, tr("Control unavailable for this output.")
    if before.session.volume[0] == percent:
        return before, None
    route = target.route
    basis = level_readback(before, target, "volume")
    gains = scaled_gains(balance_reference(target, before.session.ae7_surround, route.ae7_channels), percent)
    try:
        with writer.bound(target.generation, route.node_id, route.serial,
                          route.device_id, route.device_serial) as connection:
            revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
            fresh = observe()
            if fresh.playback_target() != target or level_readback(fresh, target, "volume") != basis:
                return fresh, tr("The level, mute state, or target changed in the meantime.")
            writer.enqueue_mixer(connection, revision, route.active_index, route.profile_device,
                                 gains=gains, muted=None)
            writer.finish(connection)
    except WriteRefused as refusal:
        return observe(), str(refusal)
    after = observe()
    if after.playback_target() != target:
        return after, tr("The output changed during adjustment. Check the displayed value.")
    if (not confirmed_gains(after.session.ae7_surround, gains)
            or after.session.volume[1] != before.session.volume[1]):
        return after, tr("The observed level or mute state differs from the expected values.")
    return after, None


def change_playback(target, *, percent=None, muted=None, balance=None, trims=None, channel_volume=None, expected_level=None,
                    observe, change_ae9_master, change_zxr_playback, write_route):
    """Apply one setting through ACP, then read back the identified route and ALSA."""
    before = observe()
    key = "mute" if muted is not None else "volume" if percent is not None else "balance"
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    if target and target.model == "ae9":
        return change_ae9_master(before, target, percent=percent, muted=muted, balance=balance, trims=trims,
                                 channel_volume=channel_volume)
    if channel_volume is not None:
        return before, tr("Control unavailable for this output.")
    if target and target.model == "zxr" and target.route.output not in DIRECT_PORTS:
        return change_zxr_playback(before, target, percent=percent, muted=muted, balance=balance, trims=trims)
    session = before.session
    if (target is None or session is None or session.volume is None
            or before.playback_target() != target or not route_binding(target)):
        return before, tr("Request canceled: the output changed or is no longer confirmed.")

    volume, is_muted = session.volume
    if target.model == "ae7" and target.route.ae7_channels:
        if any(value is not None for value in (muted, balance, trims)):
            return before, tr("Control unavailable for this output.")
        return change_ae7_surround(before, target, percent, observe=observe)
    gains = session.stereo_gains
    old_balance = stereo_balance(gains)
    expected_balance = None
    if (percent is None and muted is None and balance is None and isinstance(trims, tuple)
            and len(trims) == 2 and all(type(v) is int and 0 <= v <= 100 for v in trims)
            and max(trims) == 100 and gains is not None and can_balance(before, target)):
        expected_balance = trims[1] - trims[0]
        new_gains = route_gains(math.cbrt(max(gains)), expected_balance)
    elif (trims is None and percent is None and muted is None and type(balance) is int
            and -100 <= balance <= 100 and gains is not None and can_balance(before, target)):
        if old_balance == balance:
            return before, None
        expected_balance = balance
        new_gains = route_gains(math.cbrt(max(gains)), balance)
    elif trims is None and balance is None and muted is None and type(percent) is int and 0 <= percent <= 100 and target.volume:
        if volume == percent:
            return before, None
        old_balance = stereo_balance(balance_reference(target, gains, ("FL", "FR")))
        if old_balance:
            expected_balance = old_balance if percent else None
            new_gains = route_gains(percent / 100, old_balance)
        else:
            expected_balance = 0 if percent else None
            new_gains = ((percent / 100) ** 3,) * 2
    elif trims is None and balance is None and percent is None and type(muted) is bool and target.mute:
        if is_muted == muted:
            return before, None
        new_gains = (float(muted), 0.)
    else:
        return before, tr("Control unavailable for this output.")

    operation = Operation.VOLUME
    if muted is not None:
        operation = Operation.SOFT_MUTE if direct_pcm1(before) else Operation.MUTE
    error = write_route(target, operation, target.route.active_index,
                        lambda snap: snap.session is not None and snap.session.volume == session.volume
                        and snap.session.stereo_gains == gains, new_gains)
    after = observe()
    if error:
        return after, error
    session, card = after.session, after.card
    if session is None or session.volume is None or card is None or after.playback_target() != target:
        return after, tr("The output changed during adjustment. Check the displayed value.")
    actual_volume, actual_mute = session.volume
    if percent is not None and (abs(actual_volume - percent) > 1 or actual_mute != is_muted):
        return after, tr("The observed volume differs from the request.")
    if expected_balance is not None:
        readback = stereo_balance(session.stereo_gains)
        if readback is None or abs(readback - expected_balance) > 1:
            return after, tr("PipeWire did not confirm the requested balance.")
        if (balance is not None or trims is not None) and (abs(actual_volume - volume) > 1 or actual_mute != is_muted):
            return after, tr("Volume or mute changed while adjusting balance.")
    if operation == Operation.SOFT_MUTE:
        if actual_mute is not muted or session.stereo_gains != gains:
            return after, tr("The RCA software mute or observed gains differ from the expected values.")
    elif muted is not None and (actual_mute != muted or card.master_enabled == muted):
        return after, tr("The requested mute state could not be confirmed.")
    return after, None
