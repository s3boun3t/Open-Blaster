# SPDX-License-Identifier: GPL-2.0-only
"""Sound Blaster AE-9 controls and value conversions."""
from dataclasses import replace
import math
import sbx_profiles
from audio_types import Setting, route_binding
from sbae9kit import mixer
from . import common
from .common import EQ_BAND_KEYS, EQ_GAINS

# SbAe9-SBC 0.27.0 (sbcommand/card.py), Kit 0.7.2, and the installed
# DKMS 0.14.1-zxr source: creative_board_id.c and creative_ae9_{core,dsp,fx,pcm}.c.
PCI_IDS = ("1102:0010", "1102:0012")
SUBSYSTEM_ID = "1102:0071"
MODEL_NAME = "Sound Blaster AE-9"
# Both driver families use a single ACP port from 0.15 onwards.
def single_port_driver(version):
    return common.driver_version(version) >= (0, 15, 0)


def controls_supported(version):
    return version == "0.14.1-zxr" or single_port_driver(version)


UPSTREAM_OUTPUT_PORT = "analog-output"
CAPTURE_PCMS = {**common.CAPTURE_PCMS, "optical": 1, "line": 3}
# creative_ae9_pcm.c: analog ACM mic and independent rear RCA ADC.
ADC_RATES = (44100, 48000, 88200, 96000, 192000)
CAPTURE_METER_RATES = {"mic": (48000, 96000), "what_u_hear": (48000, 96000),
                       "line": ADC_RATES, "optical": ADC_RATES}
VOICE_CHOICES = {
    **dict.fromkeys(("voice", *common.VOICE_EFFECTS), (False, True)),
    "mic_eq": (
        'Off',
        'Preset 1 - Reduce Bass, harshness, improve clarity',
        'Preset 2 - Reduce Bass, improve vocal and clarity',
        'Preset 3 - Reduce harshness, improve vocal',
        'Preset 4 - Reduce Bass, improve vocal',
        'Preset 5 - Improve vocal, reduce harshness',
        'Preset 6 - Reduce Bass, improve clarity',
        'Preset 7 - Reduce vocal, improve bass/clarity',
        'Preset 8 - Reduce harshness, improve vocal/clarity',
        'Preset 9 - Reduce harshness, improve clarity',
        'Preset 10 - Improve clarity',
        'Preset DM-1 - Improve vocal and clarity',
    ),
    "morph": ('Neutral', 'Male', 'Female', 'Kid', 'Elderly', 'Deep Voice', 'From Up North', 'Unstable', 'Emo', 'Elf', 'Dwarf', 'Demon', 'Infiltrator', 'Brute', 'Orc', 'Marine', 'Chipmunk', 'Robot'),
}
CAPTURE_WRITES = {"mic_gain": tuple(range(3)), "mic_volume": tuple(range(100)),
                  "capture_bits": ("24-bit", "32-bit"), **VOICE_CHOICES,
                  "monitor": (False, True)}
OPTICAL_PCM = 4
MASTER_MAX = 254
PORTS = {"Speakers": "Enceintes", "Headphones": "Casque"}
ACP_PORTS = {"creative-ae9-speakers": PORTS["Speakers"],
             "creative-ae9-headphones": PORTS["Headphones"]}
ACP_STEREO = ("output:analog-stereo+input:analog-stereo", "output:analog-stereo",
              "basic:output:analog-stereo+input:analog-stereo")
ACP_SURROUND = tuple(name.replace("output:analog-stereo", "output:analog-surround-51") for name in ACP_STEREO)
STEREO_CHANNELS = ("FL", "FR")
SURROUND_CHANNELS = ("FL", "FR", "FC", "LFE", "RL", "RR")
ACM_SWITCHES = {"acm_display": "Head Unit Display", "acm_auto": "Head Unit Auto Switch"}
MIXER_INTERFACE = 2
BOOLEAN, ENUM, INTEGER = mixer.TYPE_BOOLEAN, mixer.TYPE_ENUMERATED, mixer.TYPE_INTEGER

SBX_CONTROLS = common.sbx_controls("Scout Mode Switch")
DSP_CONTROLS = SBX_CONTROLS | common.EQ_CONTROLS
DSP_ENUMS = {"sbx_smart_mode": ("Normal", "Loud", "Night"),
             "eq_preset": tuple(sbx_profiles.HW_EQ_PRESETS)}


PLAYBACK_CONTROLS = {
    "output": ("Head Unit Output", ENUM),
    "master_volume": (common.MASTER, INTEGER),
    "master_switch": (common.MASTER_SWITCH, BOOLEAN),
    "direct": ("Direct Mode Switch", BOOLEAN),
    "speakers": ("Speaker Config", ENUM),
    "filter": ("DAC Filter", ENUM),
    "virtual": ("Headphone Virtualization Switch", BOOLEAN),
    "line_virtual": ("Line Out Virtualization Switch", BOOLEAN),
    "headphone_profile": ("Headphone Profile", ENUM),
    "playback_bits": ("PCM Bit Depth", ENUM),
    "optical": ("Optical Out Playback Switch", BOOLEAN),
    "mirror": ("Optical Out Mirror Switch", BOOLEAN),
    "acm_headphones": ("Head Unit 3.5mm Phones Plugged", BOOLEAN),
    "acm_display": ("Head Unit Display", BOOLEAN),
    "acm_auto": ("Head Unit Auto Switch", BOOLEAN),
    "card_answering": ("Card Answering", BOOLEAN),
    "speaker_redirect": ("Bass Redirect Switch", BOOLEAN),
    "speaker_crossover": ("Bass Redirect Crossover", INTEGER),
    "speaker_sub_boost": ("Bass Redirect Sub Boost Switch", BOOLEAN),
    **DSP_CONTROLS,
}
SPEAKER_CHANNELS = ("Front L", "Front R", "Center", "Sub", "Rear L", "Rear R")
PLAYBACK_CONTROLS.update({
    f"speaker_{key}_{index}": (template.format(channel), INTEGER)
    for index, channel in enumerate(SPEAKER_CHANNELS)
    for key, template in (("level", "Speaker Level {} Volume"), ("distance", "Speaker Distance {}"))
})
LAYOUTS = {
    "2.0": STEREO_CHANNELS, "2.1": (*STEREO_CHANNELS, "LFE"),
    "4.0": (*STEREO_CHANNELS, "RL", "RR"),
    "4.1": (*STEREO_CHANNELS, "LFE", "RL", "RR"), "5.1": SURROUND_CHANNELS,
}
SETUP_CONTROLS = {k: v for k, v in PLAYBACK_CONTROLS.items()
                  if k.startswith("speaker_") or k in ("speakers", "virtual", "line_virtual", "headphone_profile")}
SETUP_RANGES = {"speaker_crossover": (50, 200, 10),
                **{f"speaker_level_{i}": (-12, 12, 1) for i in range(6)},
                **{f"speaker_distance_{i}": (0, 500, 1) for i in range(6)}}
CAPTURE_CONTROLS = {
    "mic_volume": ("Capture Volume", INTEGER),
    "mic_gain": common.MIC_GAIN,
    "mic_jack": ("Head Unit 3.5mm Mic Plugged", BOOLEAN),
    "capture_bits": ("Capture Bit Depth", ENUM),
    "phantom": ("Head Unit Phantom Power", BOOLEAN),
    "voice": ("Voice Clarity Capture Switch", BOOLEAN),
    **common.VOICE_EFFECTS,
    "mic_eq": ("Mic EQ Capture Enum", ENUM),
    "morph": ("Voice Morphing Capture Enum", ENUM),
    "monitor": ("Mic Monitor Playback Switch", BOOLEAN),
    "monitor_used": ("Mic Monitor Used Since Power-up", BOOLEAN),
}
READ_ONLY_CONTROLS = frozenset(("acm_headphones", "mic_jack", "card_answering", "monitor_used"))


FORMAT_CHOICES = {
    "direct": (False, True),
    "playback_bits": ("24-bit", "32-bit"),
    "filter": ("Apodizing Fast Roll Off", "Fast Roll Off", "Slow Roll Off",
               "Fast Roll Off - Minimum Phase", "Slow Roll Off - Minimum Phase",
               "Hybrid Fast Roll Off", "Brick Wall"),
}


def pcm_rates(parameter):
    if not parameter or not parameter.isdecimal():
        return ()
    if int(parameter) == 0:
        return (48000,)
    if int(parameter) == 2:
        return (44100, 48000, 88200, 96000, 176400, 192000, 384000)
    return (48000, 96000, 192000, 384000)


def playable_now(card, channels, mode):
    if channels not in (2, 6) or mode not in ("DSP", "Direct"):
        return ()
    available = card.ae9_rates
    if channels == 6:
        # ae9_surround_rates excludes the entire 44.1 kHz family.
        if not card.ae9_surround or card.requested_output != "Enceintes":
            return ()
        available = tuple(rate for rate in available if rate in (48000, 96000, 192000))
    if mode == "DSP":
        return tuple(rate for rate in available if rate in (48000, 96000))
    return available


def voice_wanted(settings):
    """The driver's AE9_CV_WANT predicate, independent of playback mode."""
    if active_value(settings, "voice") is not True:
        return False
    return (any(active_value(settings, effect) is True for effect in common.VOICE_EFFECTS)
            or active_value(settings, "mic_eq") not in (None, "Off")
            or active_value(settings, "morph") not in (None, "Neutral"))


def capture_rates(key, settings):
    """Rates at open; a running PCM retains its negotiated format."""
    if key == "mic" and voice_wanted(settings):
        return (48000,)
    return CAPTURE_METER_RATES.get(key, ())


def scalar_descriptor(key, control):
    if key == "output":
        return (writable_scalar(control, ENUM) and control.name == "Head Unit Output"
                and tuple(control.items) == tuple(PORTS))
    if key in ACM_SWITCHES:
        return writable_scalar(control, BOOLEAN) and control.name == ACM_SWITCHES[key]
    if key in CAPTURE_WRITES:
        name, kind = CAPTURE_CONTROLS[key]
        options = CAPTURE_WRITES[key]
        return (writable_scalar(control, kind) and control.name == name
                and (tuple(control.items) == options if kind == ENUM else
                     kind == BOOLEAN or (control.min, control.max) == (0, options[-1]) and control.step in (0, 1)))
    if key in SETUP_CONTROLS:
        name, kind = SETUP_CONTROLS[key]
        if not writable_scalar(control, kind) or control.name != name:
            return False
        if key in SETUP_RANGES:
            return (control.min, control.max, control.step) == SETUP_RANGES[key]
        if key == "speakers":
            return tuple(control.items) in (tuple(LAYOUTS)[:2], tuple(LAYOUTS))
        if key == "headphone_profile":
            return bool(control.items and control.items[0] == "Off" and all(control.items)
                        and len(control.items) == len(set(control.items)))
        return kind == BOOLEAN
    if key in DSP_CONTROLS:
        name, kind = DSP_CONTROLS[key]
        if not writable_scalar(control, kind) or control.name != name:
            return False
        if kind == ENUM:
            return tuple(control.items) == DSP_ENUMS[key]
        if kind == INTEGER:
            return (control.min == 0 and control.max == (24 if key in common.EQ_GAINS else 100)
                    and control.step in (0, 1))
        return kind == BOOLEAN
    if key not in FORMAT_CHOICES:
        return False
    name, kind = PLAYBACK_CONTROLS[key]
    return (writable_scalar(control, kind) and control.name == name
            and (kind == BOOLEAN or tuple(control.items) == FORMAT_CHOICES[key]))


def diagnostic_controls(inventory):
    # The channel maps are homonyms. A numid is only valid on this handle.
    for key, name, iface, device, count in (
            ("pcm0p", "Playback Channel Map", 3, 0, 6),
            ("pcm4p", "Playback Channel Map", 3, 4, 2),
            ("health", "Driver Health", MIXER_INTERFACE, 0, 9)):
        matches = [c for c in inventory if c.identity[1:] == (name, iface, device, 0, 0)]
        if len(matches) == 1:
            control = matches[0]
            if (control.type == INTEGER and control.count == count and control.readable
                    and not control.inactive and not control.writable):
                yield key, control


def matches_hardware(pci, pci_id, subsystem_id):
    return bool(pci and pci_id in PCI_IDS and subsystem_id == SUBSYSTEM_ID)


def mixer_readback(key, control, value):
    if control.type == BOOLEAN:
        choices = (False, True)
        if type(value) is not bool:
            value = None
    elif control.type == ENUM:
        choices = tuple(control.items)
        if value not in choices:
            value = None
        if key == "output" and (len(choices) != len(PORTS) or set(choices) != PORTS.keys()):
            value, choices = None, ()
    else:
        minimum, maximum = control.min, control.max
        choices = tuple(range(minimum, maximum + 1)) if -12 <= minimum <= maximum <= 500 else ()
        if key in SETUP_RANGES and (minimum, maximum, control.step) == SETUP_RANGES[key]:
            choices = tuple(range(minimum, maximum + 1, control.step))
        if type(value) is not int or value not in choices:
            value = None
        if key in common.EQ_GAINS:
            value = value - 12 if value is not None and (minimum, maximum) == (0, 24) else None
            choices = tuple(range(-12, 13)) if (minimum, maximum) == (0, 24) else ()
        elif key == "master_volume" and (minimum, maximum) != (0, MASTER_MAX):
            value, choices = None, ()
    writable = (key in (*FORMAT_CHOICES, *CAPTURE_WRITES, *DSP_CONTROLS, *SETUP_CONTROLS)
                and value is not None and scalar_descriptor(key, control))
    return Setting(value, choices, writable, control.inactive)


def jack_presence(setting):
    # hu_plug_get also returns false before a valid ACM status arrives.
    return True if setting and not setting.inactive and setting.value is True else None


def master_level(card):
    raw = active_value(card.settings, "master_volume")
    enabled = active_value(card.settings, "master_switch")
    percent = None
    if type(raw) is int and 0 <= raw <= MASTER_MAX:
        percent = round(100 * master_raw_to_pct(raw))
    return (percent, not enabled if type(enabled) is bool else None) if (
        percent is not None or type(enabled) is bool) else None


def master_raw_to_pct(raw):
    # SBC 0.27.0, card.py: 0.5 dB per step, cubic desktop volume scale.
    return min(1., 10 ** ((raw - MASTER_MAX) / 120)) if raw > 0 else 0.


def master_pct_to_raw(pct):
    if pct <= .0005:
        return 0
    return max(0, min(MASTER_MAX, round(MASTER_MAX + 120 * math.log10(pct))))


def writable_scalar(control, kind):
    return (control is not None and control.type == kind and control.count == 1
            and control.identity[2:] == (MIXER_INTERFACE, 0, 0, 0)
            and control.readable and control.writable and not control.inactive)


def master_descriptor(control, kind):
    return writable_scalar(control, kind) and (
        kind == BOOLEAN or (control.min, control.max, control.step) == (0, MASTER_MAX, 0))


def active_value(settings, name):
    setting = settings.get(name)
    return setting.value if setting and not setting.inactive else None


def stereo_pcm(pcm, encoding, negotiated, *, optical=False):
    rate, channels, format_name = negotiated
    encodings = ("S16_LE", "S32_LE") if optical else ("S32_LE",)
    return (type(rate) is int and rate > 0 and channels == 2 and pcm == (rate, 2)
            and encoding in encodings and format_name in (encoding, encoding.replace("_", "")))


def ae9_voice_choices(snapshot, key):
    settings = snapshot.card.capture_settings
    if any(not settings.get(k) or settings[k].inactive or settings[k].value not in values
           for k, values in VOICE_CHOICES.items()):
        return ()
    if active_value(settings, "monitor") is not False:
        return ()
    if key != "voice" and active_value(settings, "voice") is not True:
        return ()
    pcm, _ = snapshot.card.capture_formats.get("mic", (None, None))
    allowed = []
    for value in VOICE_CHOICES[key]:
        updated = dict(settings, **{key: replace(settings[key], value=value)})
        # cv_apply cannot route a running 96 kHz ADC into the voice processor.
        if (pcm and pcm[0] != 48000 and voice_wanted(updated)
                and value not in (False, "Off", "Neutral") and value != settings[key].value):
            continue
        allowed.append(value)
    return tuple(allowed)


def ae9_setup_choices(snapshot, key):
    card = snapshot.card
    settings = card.settings
    current = settings.get(key)
    if (not current or not current.writable or current.inactive or current.value is None
            or snapshot.ae9_command_blocker(snapshot, "processing") or not snapshot.session.wireplumber_seen
            or card.pcm and card.processing != "DSP"):
        return ()
    if key in ("line_virtual", "virtual"):
        return current.choices
    if key == "headphone_profile":
        if card.requested_output != "Casque":
            return ()
        return ("Off", *(name for name, _, _ in card.ae9_firs if name in current.choices))
    if card.requested_output != "Enceintes":
        return ()
    layout = active_value(settings, "speakers")
    if layout not in LAYOUTS:
        return ()
    if key in ("speaker_sub_boost", "speaker_crossover") and not active_value(settings, "speaker_redirect"):
        return ()
    if key.startswith(("speaker_level_", "speaker_distance_")):
        code = SURROUND_CHANNELS[int(key[-1])]
        if code not in LAYOUTS[layout]:
            return ()
    return current.choices


def ae9_dsp_choices(snapshot, key):
    # fx_update_active publishes EQ_ALONE independently of the SBX master.
    # An idle PCM has no effective mode yet, but can accept DSP settings.
    card = snapshot.card
    if (snapshot.ae9_command_blocker(snapshot, "processing") or not snapshot.session.wireplumber_seen
            or card.pcm and card.processing != "DSP"):
        return ()
    settings = card.settings
    master = active_value(settings, "sbx_master")
    scout = settings.get("sbx_scout")
    if type(master) is not bool or not scout or type(scout.value) is not bool:
        return ()
    if key == "eq_flat":
        return (True,) if all(ae9_dsp_choices(snapshot, band) for band in EQ_BAND_KEYS) else ()
    setting = settings.get(key)
    if not setting or setting.inactive or not setting.writable or setting.value is None:
        return ()
    if key == "sbx_master":
        return setting.choices
    if key == "sbx_scout":
        return setting.choices if master else ()
    if key == "eq_preset" and not all(
            band in settings and settings[band].value is not None for band in EQ_GAINS):
        return ()
    # fx_scout saves only these controls. They remain reserved even if
    # switching the master off temporarily suspends Scout.
    if scout.value and key.startswith(("eq_", "sbx_smart_")):
        return ()
    if key in SBX_CONTROLS and not master:
        return ()
    return setting.choices


def ae9_channel_names(snapshot):
    route = snapshot.session.ae9_analog_route if snapshot.session else None
    if route and route.profile_confirmed:
        if route.profile_name in ACP_SURROUND:
            return SURROUND_CHANNELS
        if route.profile_name in ACP_STEREO:
            return STEREO_CHANNELS
    return ()


def can_ae9_channels(snapshot, target):
    if not (snapshot and target and target.model == "ae9" and target.volume
            and route_binding(target) and snapshot.playback_target() == target):
        return False
    gains, _, channels = snapshot.session.ae9_route_levels
    return (channels == ae9_channel_names(snapshot) and len(gains) == len(channels)
            and bool(channels) and all(0 <= gain <= 1 for gain in gains))


def ae9_master_basis(snapshot):
    settings = snapshot.card.settings
    return (snapshot.session.ae9_route_levels, active_value(settings, "master_volume"),
            active_value(settings, "master_switch"))


def ae9_levels_agree(snapshot):
    levels, raw, enabled = ae9_master_basis(snapshot)
    if not levels or type(raw) is not int or not 0 <= raw <= MASTER_MAX or type(enabled) is not bool:
        return False
    gains, muted, channels = levels
    if (not gains or channels != ae9_channel_names(snapshot) or len(gains) != len(channels)
            or muted is not (not enabled)):
        return False
    peak = math.cbrt(max(gains))
    if peak == 0:
        return master_raw_to_pct(raw) < .005
    return abs(raw - master_pct_to_raw(peak)) <= 1


def choices_for(snapshot, key, target, *, format_ready):
    card, session = snapshot.card, snapshot.session
    route = target.route
    if (len(session.ae9_defaults) != 3 or any(
            len(names) > 1 or None in names for names in (*session.ae9_defaults, session.configured_sinks))):
        return ()
    if key in SETUP_CONTROLS:
        return ae9_setup_choices(snapshot, key)
    if key in DSP_CONTROLS or key == "eq_flat":
        return ae9_dsp_choices(snapshot, key)
    if key in FORMAT_CHOICES:
        setting = card.settings.get(key)
        if (not setting or not setting.writable or setting.inactive
                or setting.choices != FORMAT_CHOICES[key] or not format_ready(snapshot)):
            return ()
        if key == "direct":
            clock = session.graph_clock
            if not clock or not snapshot.clock_observation:
                return ()
            if clock.forced_rate and clock.forced_rate not in playable_now(card, session.channels, "DSP"):
                return (True,)
        return setting.choices
    if key == "output" and card.ae9_port_writable:
        if route.name == UPSTREAM_OUTPUT_PORT:
            if single_port_driver(card.driver) and route.profile_name in ACP_STEREO and target.volume:
                return tuple(PORTS.values())
            return ()
        return tuple(port.output for port in route.routes)
    if key == "stream_layout" and card.ae9_port_writable and route.alternate_profile is not None:
        if route.alternate_profile_name not in ACP_SURROUND:
            return (2,)
        if card.ae9_rates or route.name == UPSTREAM_OUTPUT_PORT:
            clock = session.graph_clock
            compatible = playable_now(card, 6, requested_processing(card))
            if not compatible or clock and clock.forced_rate and clock.forced_rate not in compatible:
                return ()
        return (6,)
    if (key in card.ae9_acm_writes and key in ACM_SWITCHES
            and card.requested_output == route.output
            and type(active_value(card.settings, key)) is bool):
        return False, True
    return ()


def processing_choices(snapshot, choices_for, *, preparing=False):
    card = snapshot.card
    direct = choices_for(snapshot, "direct")
    if preparing and direct == (True,):
        direct = (False, True)
    master = card.settings.get("sbx_master")
    modes = []
    can_write_master = bool(choices_for(snapshot, "sbx_master"))
    can_restore_master = bool(master and type(master.value) is bool
                              and master.choices == (False, True)
                              and active_value(card.settings, "direct") is True
                              and False in direct)
    if can_write_master or can_restore_master:
        modes.extend(("DSP", "SBX"))
    elif False in direct and (master is None or master.value is False):
        modes.append("DSP")
    if True in direct:
        modes.append("Direct")
    return tuple(modes)


def requested_processing(card):
    direct = active_value(card.settings, "direct")
    if card.ae9_rates and type(direct) is bool:
        return "Direct" if direct else "DSP"
    return None
