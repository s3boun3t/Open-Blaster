# SPDX-License-Identifier: GPL-2.0-only
"""Profile and setup qualification, ordered application and readback.

Actual ALSA operations use the existing shared admissions supplied at the
facade boundary. The Kit and card descriptors remain their original owners.
"""
from dataclasses import replace
import logging
from pathlib import Path
import re

from i18n import gettext_text as tr
import sbx_profiles
from sbae9kit import ae9, mixer
from audio_types import route_binding
from cards import ae9 as ae9_card
from cards.ae7 import HP_DIRS, HP_KEYS, PLAYBACK_CONTROLS
from cards.common import EQ_BAND_KEYS, EQ_GAINS, SBX_EFFECTS, bass_supported
from .routes import ae9_switch_basis

LOG = logging.getLogger("open_blaster.audio")


def ae9_setup_basis(snapshot):
    if snapshot.card:
        return (ae9_switch_basis(snapshot), snapshot.card.ae9_firs,
                tuple(snapshot.card.settings.get(k) for k in ("direct", *ae9_card.SETUP_CONTROLS)
                      if k not in ae9_card.SETUP_RANGES))


def ae9_setup_unchanged(reader, before, *, read_settings):
    controls = dict(ae9_card.SETUP_CONTROLS, direct=ae9_card.PLAYBACK_CONTROLS["direct"])
    return read_settings(reader, controls, ae9_observation=True) == {
        key: before.card.settings[key] for key in controls if key in before.card.settings
    }


def headphone_profiles(choices):
    # The driver appends four custom slots when its custom profile API exists.
    custom = ae9.module_param("hp_custom")
    slots = (custom or "").split(";")
    installed = []
    for index, name in enumerate(choices):
        if name == "Off":
            installed.append(name)
            continue
        key = HP_KEYS.get(name)
        slot = index - len(HP_KEYS) - 1
        if custom is not None and len(choices) == len(HP_KEYS) + 5 and 0 <= slot < 4:
            entry = slots[slot] if slot < len(slots) else ""
            key = entry.partition("=")[0].strip() or f"custom{slot + 1}"
        if key and re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            relative = Path("creative-ae9/hp") / f"{key}.bin"
            if any((Path(directory) / relative).is_file() for directory in HP_DIRS):
                installed.append(name)
    return tuple(installed)


def profile_changes(snapshot, profile, *, choices_for):
    card = snapshot.card
    target = snapshot.playback_target()
    if (not target or not route_binding(target) or not card
            or card.key != "ae9" and not (card.processing or "").startswith("DSP")):
        return None
    master = card.settings.get("sbx_master")
    scout = card.settings.get("sbx_scout")
    if not master or master.value is not True or not master.writable or (scout and scout.value is not False):
        return None
    try:
        values = sbx_profiles.settings_for(profile, SBX_EFFECTS, EQ_BAND_KEYS)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if card.key == "ae9":
        if not choices_for(snapshot, "sbx_master") or not all(
                (setting := card.settings.get(k)) and setting.writable and not setting.inactive
                and setting.value is not None and type(v) is type(setting.value) and v in setting.choices
                for k, v in values.items()):
            return None
        # Disable first, set levels and modes, then enable.
        def order(item):
            value = item[1]
            return -1 if value is False else 1 if value is True else 0
        return dict(sorted(values.items(), key=order))
    if not bass_supported(snapshot):
        if values["sbx_bass_switch"]:
            return None
        values.pop("sbx_bass_level")
    for key, value in values.items():
        setting = card.settings.get(key)
        if not setting or not setting.writable or not any(
            type(value) is type(choice) and value == choice for choice in setting.choices
        ):
            return None
    return values


def change_sbx_profile(target, profile, *, mint_expected=None,
                       observe, profile_changes, apply_ae9_group, alsa_target_card, read_settings,
                       read_control, alsa_set):
    before = observe()
    values = profile_changes(before, profile) if before.playback_target() == target else None
    if not values:
        return before, tr("Profile incompatible with the mode or output.")
    if target.model == "ae9":
        return apply_ae9_group(before, target, values, mint_expected)
    if not alsa_target_card(target, "ae7"):
        return observe(), tr("Profile canceled: the card became unavailable.")
    applied = []

    def interrupted(reason):
        progress = (tr("Profile partially applied · {count} write(s).").format(count=len(applied)) if applied
                    else tr("Profile interrupted."))
        return observe(), f"{progress} {reason}"

    try:
        handle = mixer.Mixer(target.alsa)
        try:
            settings = read_settings(handle)
            fresh = replace(before, card=replace(before.card, settings=settings))
            if profile_changes(fresh, profile) != values or any(
                settings.get(key) != before.card.settings.get(key)
                for key in (*values, "output", "direct", "sbx_master", "sbx_scout")
            ):
                return observe(), tr("Profile canceled: the settings changed.")
            guards = {key: settings.get(key) for key in ("output", "direct", "sbx_master", "sbx_scout")}
            for key, value in values.items():
                name = PLAYBACK_CONTROLS[key][0]
                raw = value + 12 if key in EQ_GAINS else value
                current = read_control(handle, name)
                if current is None:
                    return interrupted(tr("A control became unavailable."))
                if key == "eq_preset" or raw != current:
                    def validate(fresh):
                        live = fresh.card.settings
                        setting = live.get(key)
                        observed_raw = setting.value if setting else None
                        if key in EQ_GAINS and observed_raw is not None:
                            observed_raw += 12
                        return (observed_raw == current and profile_changes(fresh, profile) == values
                                and all(live.get(field) == old for field, old in guards.items()))

                    alsa_set(handle, name, raw, target, validate=validate)
                    applied.append(key)
                    if read_control(handle, name, include_inactive=True) != raw:
                        return interrupted(tr("The requested value remains unconfirmed."))
        finally:
            handle.close()
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Profil SBX interrompu · %s", error)
        return interrupted(tr("Check the observed values."))
    after = observe()
    if after.playback_target() != target or not after.card:
        progress = tr("Profile partially confirmed.") if applied else tr("Profile interrupted.")
        return after, tr("{progress} The output changed while applying the profile.").format(progress=progress)
    matches = all((setting := after.card.settings.get(key)) is not None and setting.value == value
                  for key, value in values.items())
    return after, None if matches else tr("Only part of the SBX profile was confirmed.")
