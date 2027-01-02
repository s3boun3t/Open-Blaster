# SPDX-License-Identifier: GPL-2.0-only
"""Shared Creative driver and ALSA definitions."""
import re

from sbae9kit import ae9, mixer


MINIMUM_DRIVER = (0, 15, 2)
ZXR_EXCEPTION = "0.15.1-zxr1"


def driver_version(version):
    """Recognize stable Creative releases and numbered ZxR revisions."""
    if not isinstance(version, str) or len(version) > 64:
        return ()
    match = re.fullmatch(r"0\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-zxr([1-9][0-9]*))?", version)
    if not match:
        return ()
    return (*ae9.version_tuple(version), int(match[1] or 0))


def driver_supported(model, version):
    release = driver_version(version)
    if model == "zxr":
        return version == ZXR_EXCEPTION or (release >= MINIMUM_DRIVER and release[-1] > 0)
    return model in ("ae7", "ae9") and release >= MINIMUM_DRIVER and release[-1] == 0


# Control names and wpctl volume convention from SbAe9-SBC 0.25.0.
SBX = "SBX Switch"
MASTER = "Master Playback Volume"
MASTER_SWITCH = "Master Playback Switch"

# Speaker Config values compatible with each analog transport.
SPEAKER_CONFIGURATIONS = {
    2: ("2.0", "2.1"),
    6: ("4.0", "4.1", "5.1"),
}

CAPTURE_PCMS = {"mic": 0, "what_u_hear": 2}
MIC_GAIN = ("Mic Gain Capture Volume", mixer.TYPE_INTEGER)
VOICE_EFFECTS = {
    "echo": ("Acoustic Echo Cancellation Capture Switch", mixer.TYPE_BOOLEAN),
    "noise": ("Noise Reduction Capture Switch", mixer.TYPE_BOOLEAN),
    "smart": ("Mic Smart Volume Capture Switch", mixer.TYPE_BOOLEAN),
}

# SBC 0.25.0, sbcommand/card.py: FX controls use the driver's raw 0–100 scale.
SBX_EFFECTS = {
    "surround": "Surround", "crystalizer": "Crystalizer", "bass": "Bass",
    "smart": "Smart Volume", "dialog": "Dialog Plus",
}


def sbx_controls(scout_name):
    controls = {
        "sbx_master": (SBX, mixer.TYPE_BOOLEAN),
        "sbx_scout": (scout_name, mixer.TYPE_BOOLEAN),
        "sbx_smart_mode": ("FX Smart Volume Mode", mixer.TYPE_ENUMERATED),
    }
    for effect, name in SBX_EFFECTS.items():
        controls[f"sbx_{effect}_switch"] = (f"FX {name} Switch", mixer.TYPE_BOOLEAN)
        controls[f"sbx_{effect}_level"] = (f"FX {name} Volume", mixer.TYPE_INTEGER)
    return controls


# SBC 0.25.0, sbcommand/card.py. The release driver encodes 0 dB as 12.
EQ_BANDS = ("31Hz", "62Hz", "125Hz", "250Hz", "500Hz", "1kHz", "2kHz", "4kHz", "8kHz", "16kHz")
EQ_BAND_KEYS = tuple(f"eq_{band}" for band in EQ_BANDS)
EQ_GAINS = {"eq_pregain": ("EQ Pre-gain Volume", mixer.TYPE_INTEGER)}
EQ_GAINS.update({key: (f"EQ {band} Volume", mixer.TYPE_INTEGER)
                 for key, band in zip(EQ_BAND_KEYS, EQ_BANDS)})
EQ_CONTROLS = {"eq_switch": ("EQ Switch", mixer.TYPE_BOOLEAN),
               "eq_preset": ("EQ Preset", mixer.TYPE_ENUMERATED), **EQ_GAINS}


def bass_supported(snapshot):
    card, session = snapshot.card, snapshot.session
    if not card:
        return False
    if card.key == "ae9":
        return True
    speakers = card.settings.get("speakers")
    return card.output == "Casque" or bool(
        card.output == "Enceintes" and session and session.channels == 2
        and speakers and speakers.value == "2.0"
    )


def equalizer_path(card):
    switch = card.settings.get("eq_switch") if card else None
    return bool(switch and switch.value is not None
                and (switch.inactive is False or switch.inactive is None and switch.writable)
                and (card.processing or "").startswith("DSP"))
