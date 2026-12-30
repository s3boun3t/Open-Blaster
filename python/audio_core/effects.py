# SPDX-License-Identifier: GPL-2.0-only
"""Scalar and grouped effect transactions with independent ALSA admission.

The facade supplies shared readers and bound writes. AudioWriter retains
connection ownership, clock and level state, and emission serialization.
"""
from contextlib import closing
from dataclasses import replace
import logging

from i18n import gettext_text as tr
import sbx_profiles
from sbae9kit import mixer
from audio_types import CaptureTarget
from audio_writer import CURRENT, WriteRefused
from cards import ae9 as ae9_card
from cards.ae7 import DIRECT, DSP_CONTROLS, PLAYBACK_CONTROLS, sbx_master_on_dsp
from cards.common import EQ_BAND_KEYS, EQ_GAINS
from cards.zxr import ZXR_PLAYBACK_CONTROLS, ZXR_SCOUT_SETTINGS, zxr_effect_choices, zxr_playing_streams
from .card_readback import ae7_dsp_rates, mixer_control, mixer_lists_name
from .profiles import ae9_setup_basis
from .rate_control import ae9_format_basis
from .routes import ae9_switch_basis, ae9_same_defaults, mint_context

LOG = logging.getLogger("open_blaster.audio")


def ae9_voice_basis(snapshot):
    if snapshot.card:
        return tuple(snapshot.card.capture_settings.get(key)
                     for key in (*ae9_card.VOICE_CHOICES, "monitor"))


def ae9_voice_unchanged(reader, before, *, read_settings):
    controls = {key: ae9_card.CAPTURE_CONTROLS[key]
                for key in (*ae9_card.VOICE_CHOICES, "monitor")}
    current = read_settings(reader, controls, ae9_observation=True)
    return tuple(current.get(key) for key in controls) == ae9_voice_basis(before)


def ae9_monitor_start_unchanged(reader, before, *, ae9_voice_unchanged, read_settings):
    if not ae9_voice_unchanged(reader, before):
        return False
    playback = {k: ae9_card.PLAYBACK_CONTROLS[k] for k in
                ("output", "master_volume", "master_switch", "direct", "line_virtual", "acm_headphones")}
    capture = {k: ae9_card.CAPTURE_CONTROLS[k] for k in ("mic_gain", "mic_volume", "phantom", "mic_jack")}
    return (read_settings(reader, playback, ae9_observation=True) ==
            {k: before.card.settings[k] for k in playback if k in before.card.settings}
            and read_settings(reader, capture, ae9_observation=True) ==
            {k: before.card.capture_settings[k] for k in capture if k in before.card.capture_settings})


def ae9_dsp_basis(snapshot):
    if snapshot.card:
        return (ae9_switch_basis(snapshot), tuple(snapshot.card.settings.get(key)
                                                 for key in ("direct", *ae9_card.DSP_CONTROLS)))


def ae9_setting_basis(key):
    if key in ae9_card.SETUP_CONTROLS:
        return ae9_setup_basis
    if key in ae9_card.FORMAT_CHOICES:
        return ae9_format_basis
    if key in ("eq_flat", "eq_preset", "sbx_scout"):
        return ae9_dsp_basis
    return ae9_switch_basis


def ae9_dsp_unchanged(reader, before, *, read_settings):
    # Independent handle. The writer has a prepared element at this point.
    controls = dict(ae9_card.DSP_CONTROLS, direct=ae9_card.PLAYBACK_CONTROLS["direct"])
    return read_settings(reader, controls, ae9_observation=True) == {
        key: before.card.settings[key] for key in controls if key in before.card.settings
    }


def ae9_dsp_delta(key, value):
    """Expected ALSA readback, including the driver's coupled VALUE notifications."""
    delta = {key: value}
    if key == "eq_preset":
        gains = sbx_profiles.HW_EQ_PRESETS[value]
        delta.update(zip(EQ_GAINS, (int(g + .5 if g >= 0 else g - .5) for g in gains), strict=True))
    elif key == "sbx_scout" and value:
        delta.update(sbx_smart_switch=True, sbx_smart_mode="Normal", sbx_smart_level=90, eq_switch=True)
        delta.update(zip(EQ_GAINS, (0, 2, 3, 3, -2, -2, 0, 3, 4, 3, 2), strict=True))
    return delta


def apply_ae9_group(before, target, values, expected, *, change_ae9_scalar):
    # No rollback against a moving target. Check even the controls still to
    # come and the ones not written by this profile after each ioctl.
    if expected != ae9_dsp_basis(before):
        return before, tr("Request canceled: the route, profile or setting changed.")
    basis = ae9_switch_basis(before)
    count = 0
    for key, value in values.items():
        settings = before.card.settings
        delta = ae9_dsp_delta(key, value)
        if all(settings[k].value == v for k, v in delta.items()):
            continue
        after, error = change_ae9_scalar(before, target, key, value, ae9_setting_basis(key)(before))
        if not error:
            count += 1
        if (error or ae9_switch_basis(after) != basis or any(
                after.card.settings.get(k) != (replace(settings[k], value=delta[k]) if k in delta else settings[k])
                for k in ("direct", *ae9_card.DSP_CONTROLS))):
            return after, tr("Profile partially applied · {count} write(s).").format(count=count) + " " + (
                error or tr("Request canceled: the route, profile or setting changed."))
        before = after
    return before, None


def ae7_setting_unchanged(fresh, before, key, value, *, choices_for):
    live = fresh.card.settings
    previous = before.card.settings
    guards = (key, "output", "direct")
    if key in DSP_CONTROLS:
        guards += ("sbx_master", "sbx_scout")
    return (all(live.get(name) == previous.get(name) for name in guards)
            and (key != "output" or mint_context(fresh) == mint_context(before))
            and value in choices_for(fresh, key))


def flatten_bands(handle, before, target, *, read_control, alsa_set, ae7_setting_unchanged):
    for key in EQ_BAND_KEYS:
        name = EQ_GAINS[key][0]
        previous = before.card.settings[key].value + 12
        if read_control(handle, name) != previous:
            return False
        if previous != 12:
            alsa_set(handle, name, 12, target, validate=lambda fresh: (
                ae7_setting_unchanged(fresh, before, key, 0)))
            if read_control(handle, name) != 12:
                return False
    return True


def write_ae7_switch(handle, target, key, before, ctl, element, *, write_ae7_bound):
    def validate(fresh):
        return (fresh.card.settings.get(key) == before.card.settings.get(key)
                and fresh.card.settings.get("direct") == before.card.settings.get("direct")
                and fresh.card.settings.get("sbx_scout") == before.card.settings.get("sbx_scout")
                and fresh.card.pcm == before.card.pcm and fresh.card.pcm_confirmed == before.card.pcm_confirmed
                and fresh.card.dsp_rates == before.card.dsp_rates
                and (before.clock_observation is None or fresh.clock_observation == before.clock_observation))

    return write_ae7_bound(handle, target, validate, ctl, element, expected_clock=before.clock_observation)


def set_alsa_setting(target, key, value, before, *,
                     alsa_target_card, read_settings, pcm_format_at, choices_for, flatten_bands,
                     write_ae7_switch, alsa_set, ae7_setting_unchanged):
    card = alsa_target_card(target, "ae7")
    if card is None:
        LOG.debug(tr("ALSA write canceled: a single matching target could not be confirmed."))
        return False
    try:
        handle = mixer.Mixer(card.id)
        try:
            settings = read_settings(handle)
            fields = EQ_BAND_KEYS if key == "eq_flat" else (key,)
            for name in (*fields, "output", "direct"):
                if settings.get(name) != before.card.settings.get(name):
                    LOG.debug("Écriture ALSA %s annulée : le réglage %s a changé avant l’écriture.",
                              key, name)
                    return False
            if key == "sbx_master":
                pcm, _, confirmed = pcm_format_at(card, "pcm0p")
                fresh_card = replace(before.card, settings=settings, pcm=pcm,
                                     pcm_confirmed=confirmed, dsp_rates=ae7_dsp_rates(card, handle),
                                     direct_supported=mixer_lists_name(handle, DIRECT))
                if (before.card.pcm and not pcm) or not sbx_master_on_dsp(fresh_card):
                    LOG.debug(tr("ALSA SBX write canceled: the DSP path is no longer confirmed."))
                    return False
            if key in DSP_CONTROLS or key == "eq_flat":
                checked = replace(before, card=replace(before.card, settings=settings))
                if value not in choices_for(checked, key):
                    LOG.debug("Écriture ALSA %s annulée : contrôle, traitement ou sortie indisponible.",
                              key)
                    return False
            if key == "eq_flat":
                return flatten_bands(handle, before, target)
            name = PLAYBACK_CONTROLS[key][0]
            raw = value + 12 if key in EQ_GAINS else value
            if key == "output":
                raw = next(item for item, label in ae9_card.PORTS.items() if label == value)
            LOG.debug("Écriture ALSA · carte %s · %s = %r.", card.id, name, raw)
            if key in ("direct", "sbx_master"):
                handle.set(name, raw, write=lambda ctl, element: write_ae7_switch(handle, target, key, before, ctl, element))
            else:
                alsa_set(handle, name, raw, target, validate=lambda fresh: (
                    ae7_setting_unchanged(fresh, before, key, value)))
        finally:
            handle.close()
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Écriture ALSA %s refusée : %s.", key, error)
        return False
    return True


def change_zxr_effect(before, target, key, value, *, write_zxr_control, zxr_setting_reader):
    card = before.card
    if before.playback_target() != target or value not in zxr_effect_choices(before, key):
        return before, tr("ZxR setting became unavailable.")
    effect_switch = key.removesuffix("_level") + "_switch" if key.endswith("_level") else None
    guards = tuple((guard, card.settings.get(guard))
                   for guard in ("sbx_master", "sbx_scout", "speakers", "speaker_redirect",
                                 "sbx_bass_switch", "sbx_smart_switch", effect_switch)
                   if guard and guard != key)
    if key == "sbx_scout":
        guards += tuple((name, card.settings.get(name)) for name in ZXR_SCOUT_SETTINGS
                        if name != "sbx_smart_switch")
    watching_192 = card.pcm == (192000, 2)
    streams = zxr_playing_streams(before) if watching_192 else ()

    def qualify(fresh):
        return (value in zxr_effect_choices(fresh, key) and fresh.card.pcm == card.pcm
                and fresh.card.pcm_started == card.pcm_started
                and (not watching_192 or zxr_playing_streams(fresh) == streams))

    after, error = write_zxr_control(before, target, ZXR_PLAYBACK_CONTROLS[key][0], value, card.settings[key].value,
                                     zxr_setting_reader(key, guards=guards),
                                     qualify=qualify, watch_links=watching_192,
                                     expected_clock=before.clock_observation if key == "speakers" else None)
    if not error and key == "sbx_scout" and value != card.settings[key].value:
        return after, verify_zxr_scout(target, card, after.card, value)
    return after, error


def verify_zxr_scout(target, before, after, enabled):
    writer = CURRENT.get()
    initial = {key: setting.value for key in ZXR_SCOUT_SETTINGS
               if (setting := before.settings.get(key)) and setting.value is not None}
    result = {key: setting.value for key in ZXR_SCOUT_SETTINGS
              if (setting := after.settings.get(key)) and setting.value is not None}
    complete = len(initial) == len(result) == len(ZXR_SCOUT_SETTINGS)
    if enabled:
        writer.zxr_scout_readback = (target, initial, result) if complete else None
        if not complete:
            return tr("Scout read back as active · Smart Volume and equalizer readings incomplete.")
        expected = {"sbx_smart_switch": True, "sbx_smart_mode": "Normal", "eq_switch": True,
                    "sbx_smart_level": initial["sbx_smart_level"]}
        if any(result[key] != value for key, value in expected.items()):
            return tr("Scout read back as active · Smart Volume or the equalizer switch differs from the expected state.")
    else:
        saved = writer.zxr_scout_readback
        writer.zxr_scout_readback = None
        if not complete or not saved or saved[0] != target or saved[2] != initial:
            return tr("Scout read back as off · pre-Scout values unavailable for comparison.")
        if result != saved[1]:
            return tr("Scout read back as off · Smart Volume or equalizer values differ from their initial readings.")
        LOG.debug(tr("Scout off · Smart Volume and equalizer returned to their initial values."))
    return None


def change_ae9_scalar(before, target, key, value, expected, *,
                      ae9_monitor_start_unchanged, ae9_voice_unchanged, ae9_dsp_unchanged,
                      ae9_setup_unchanged, alsa_target_card, observe, ae9_capture_allowed,
                      ae9_setting_request, LISTEN_EMITTED, card_lost_snapshot, CARD_LOST, choices_for):
    writer = CURRENT.get()
    capture = isinstance(target, CaptureTarget)
    if capture:
        def basis(snapshot):
            return snapshot.card.capture_settings.get(key) if snapshot.card else None
        controls, route = ae9_card.CAPTURE_CONTROLS, target.binding
        setting = basis(before)
        if key in (*ae9_card.VOICE_CHOICES, "monitor"):
            basis = ae9_voice_basis
    else:
        basis = ae9_setting_basis(key)
        controls, route = ae9_card.PLAYBACK_CONTROLS, target.route
        setting = before.card.settings[key]
    if not writer or expected != basis(before):
        return before, tr("Request canceled: the route, profile or setting changed.")
    output = key == "output"
    reported_value = next((name for name, label in ae9_card.PORTS.items() if label == value), None) if output else value
    previous = setting.value
    dsp = key in ae9_card.DSP_CONTROLS
    guard = (ae9_monitor_start_unchanged if capture and key == "monitor" and value is True else
             ae9_voice_unchanged if capture and key in (*ae9_card.VOICE_CHOICES, "monitor") else
             ae9_dsp_unchanged if dsp else ae9_setup_unchanged if key in ae9_card.SETUP_CONTROLS else None)
    if previous == reported_value and key != "eq_preset":
        return before, None
    card = alsa_target_card(target, "ae9", acm=True)
    if not card:
        return before, tr("ALSA write refused.")
    name = controls[key][0]
    if key in EQ_GAINS:
        previous += 12
    if type(previous) is str:
        previous = setting.choices.index(previous)
    node = target if capture else route
    parent_serial = route.serial if capture else route.device_serial
    try:
        with closing(mixer.Mixer(card.id)) as handle, closing(mixer.Mixer(card.id)) as reader:
            control = mixer_control(handle, name)
            if not ae9_card.scalar_descriptor(key, control) or handle.get(control) != previous:
                return observe(), tr("ALSA write refused.")
            with writer.bound(target.generation, node.node_id, node.serial,
                              route.device_id, parent_serial, ae9_scope="acm_output" if output else key) as connection:
                revision = writer.watch_mixer(connection, on_route=True, watch_links=False)

                def send(ctl, element):
                    fresh = observe()
                    allowed = ae9_capture_allowed if capture else ae9_setting_request
                    if (not allowed(fresh, target, key, value)
                            or fresh.ae9_command_blocker(before, "capture" if capture else "route")
                            or basis(fresh) != expected
                            or dsp and ae9_dsp_basis(fresh) != ae9_dsp_basis(before)
                            or alsa_target_card(target, "ae9", acm=True) != card):
                        raise WriteRefused(tr("Request canceled: the route, profile or setting changed."))
                    result = writer.write_alsa_bound(connection, revision, target.generation, False,
                                                   writer.commit_ae9_acm, handle, reader, control, card,
                                                   previous, ctl, element,
                                                   (lambda r: guard(r, before)) if guard else None,
                                                   expected_clock=before.clock_observation if key == "direct" else None)

                    if key == "monitor" and value is True and result >= 0 and LISTEN_EMITTED.get():
                        LISTEN_EMITTED.get().set()
                    return result

                handle.set(control, reported_value + 12 if key in EQ_GAINS else reported_value, write=send)
    except mixer.CardLost:
        return card_lost_snapshot(), CARD_LOST
    except OSError as error:
        return observe(), str(error)
    if key == "headphone_profile":
        # HP_SETTLE_MS is 700. Selection is observable, DSP upload completion is not.
        if writer.closing.wait(.75):
            return observe(), tr("Audio connection renewed or closed.")
    after = observe()
    expected_route = route
    if output and after.session and (current := after.session.ae9_analog_route):
        # The alternate 5.1 profile is offered only for speakers. That
        # capability may change while the PCM0 route identity stays fixed.
        expected_route = replace(route, output=value, alternate_profile=current.alternate_profile,
                                 alternate_profile_name=current.alternate_profile_name)
    if (after.ae9_command_blocker(before, "identity")
            or (after.capture_target("mic") != target if capture else after.session.ae9_analog_route != expected_route)
            or output and not ae9_same_defaults(before, after)
            or ae9_card.active_value(after.card.capture_settings if capture else after.card.settings, key) != reported_value):
        return after, tr("The readable value differs from the requested value.")
    if key == "headphone_profile" and (before.card.ae9_firs != after.card.ae9_firs
            or after.card.settings[key].choices != setting.choices or not choices_for(after, key)):
        return after, tr("The requested setting could not be confirmed.")
    if dsp and any(ae9_card.active_value(after.card.settings, k) != v
                   for k, v in ae9_dsp_delta(key, value).items()):
        return after, tr("The readable value differs from the requested value.")
    return after, None
