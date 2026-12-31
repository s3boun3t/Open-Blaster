# SPDX-License-Identifier: GPL-2.0-only
"""Read confirmed Creative card facts through the Kit and procfs/sysfs.

The observation handle is used only within OBSERVATION. A standalone call
continues to acquire and close its own fresh mixer. The facade supplies its
substitutable readers explicitly, including for fresh command readbacks.
"""
from dataclasses import replace
import hashlib
import logging
import os
from pathlib import Path
import re
import struct
import time

import kit_boards as boards
from sbae9kit import ae9, mixer
from cards import ae7, ae9 as ae9_card, zxr as zxr_card
from cards.common import EQ_GAINS, MASTER, MASTER_SWITCH
from cards.ae7 import (AE7_INPUT_SELECT, CAPTURE_CONTROLS, CAPTURE_PCMS, DIRECT, DSP_CONTROLS,
                       HP_KEYS, OUTPUT, PLAYBACK_CONTROLS, SBX_CONTROLS, ae7_reported_path)
from cards.zxr import (ZXR_CAPTURE_CONTROLS, ZXR_CAPTURE_PCMS, ZXR_INTEGER_RANGES, ZXR_MIC_BANDS,
                       ZXR_MIC_LEVEL, ZXR_MIC_SWITCH, ZXR_PLAYBACK_CONTROLS)
from audio_types import CardState, Setting
from audio_observer import OBSERVATION

LOG = logging.getLogger("open_blaster.audio")


def mixer_control(handle, name):
    control = handle.controls.get(name)
    if not control or not control.readable:
        return None
    if name not in (boards.CARD_MODEL, "IEC958 Playback Default") and (
            control.iface, control.device, control.subdevice, control.index) != (mixer.IFACE_MIXER, 0, 0, 0):
        return None
    if getattr(type(handle), "named", None) is None:
        by_numid = getattr(handle, "by_numid", None)
        if isinstance(by_numid, dict) and sum(c.name == name for c in by_numid.values()) > 1:
            return None
    return control


def mixer_lists_name(handle, name):
    by_numid = getattr(handle, "by_numid", None)
    return name in handle.controls or (
        isinstance(by_numid, dict) and any(control.name == name for control in by_numid.values())
    )


def read_control(handle, name, include_inactive=False):
    control = mixer_control(handle, name)
    if control is None or (control.inactive and not include_inactive):
        return None
    try:
        value = handle.get(name)
    except mixer.CardLost:
        raise
    except OSError:
        return None
    if control.type == mixer.TYPE_ENUMERATED:
        return control.items[value] if type(value) is int and 0 <= value < len(control.items) else None
    return value


def pci_address(card):
    device = Path(card.root) / f"sys/class/sound/card{card.index}/device"
    try:
        address = device.resolve(strict=True).name
    except OSError:
        return None
    return address if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", address) else None


def pci_identifier(device, vendor_file, product_file):
    try:
        parts = [(device / name).read_text().strip().removeprefix("0x")
                 for name in (vendor_file, product_file)]
    except OSError:
        return None
    if all(re.fullmatch(r"[0-9a-f]{4}", part) for part in parts):
        return ":".join(parts)


def master_control(handle, name, control_type, *, read_control):
    control = mixer_control(handle, name)
    if not control or control.type != control_type or control.count != 1:
        return None, False
    value = read_control(handle, name)
    return value, value is not None and control.writable


def stereo_control(handle, name, maximum):
    control = mixer_control(handle, name)
    if not control or control.type != mixer.TYPE_INTEGER or control.count != 2 or control.inactive:
        return (), False
    try:
        values = handle.get(name, channels=True)
    except mixer.CardLost:
        raise
    except OSError:
        return (), False
    if type(values) is not tuple or len(values) != 2 or any(type(value) is not int or not control.min <= value <= control.max for value in values):
        return (), False
    return values, control.writable and control.min == 0 and control.max == maximum


def read_settings(handle, controls=PLAYBACK_CONTROLS, *, zxr=False, ae9_observation=False, read_control):
    settings = {}
    for key, (name, kind) in controls.items():
        control = mixer_control(handle, name)
        if ae9_observation:
            if (not control or control.type != kind or control.count != 1
                    or (control.iface, control.device, control.subdevice, control.index) !=
                    (ae9_card.MIXER_INTERFACE, 0, 0, 0)
                    or key in ae9_card.READ_ONLY_CONTROLS and control.writable):
                continue
            settings[key] = ae9_card.mixer_readback(key, control, read_control(handle, name, include_inactive=True))
            continue
        if (not control or control.type != kind or control.count != 1
                or zxr and key in ("acm_gain_applied", "card_answering") and control.writable):
            if key == "sbx_scout" and mixer_lists_name(handle, name):
                settings[key] = Setting(None, (), False)
            continue
        if zxr and key == "acm_gain_applied" and tuple(control.items) != ("Unknown", "Low", "High"):
            continue
        sbx = key in SBX_CONTROLS
        zxr_preset = zxr and key == "morph"
        zxr_mic_band = zxr and key in ZXR_MIC_BANDS
        stored = key in DSP_CONTROLS or zxr_preset or zxr_mic_band or (zxr and key == "sbx_bass_crossover")
        value = read_control(handle, name, include_inactive=stored)
        if key == "sbx_scout" and type(value) is not bool:
            value = None
        if value is not None or stored:
            if kind == mixer.TYPE_ENUMERATED:
                choices = tuple(control.items)
                if zxr_preset and value not in choices:
                    value = None
            elif kind == mixer.TYPE_BOOLEAN:
                choices = (False, True)
            elif zxr and key in ZXR_INTEGER_RANGES:
                decoded = zxr_card.integer_readback(key, control, value, stored=stored)
                if decoded is None:
                    continue
                value, choices = decoded
            elif key in EQ_GAINS:
                if (control.min, control.max) != (0, 24):
                    continue
                value = value - 12 if type(value) is int and 0 <= value <= 24 else None
                choices = tuple(range(-12, 13))
            else:
                upper = 100 if sbx else 99
                choices = tuple(range(control.min, control.max + 1)) if 0 <= control.min <= control.max <= upper else ()
                if sbx and value not in choices:
                    value = None
            settings[key] = Setting(value, choices, value is not None and control.writable and not control.inactive,
                                    control.inactive)
    return settings


def pcm_directory(card, pcm):
    return Path(card.root) / "proc/asound" / card.id / pcm


def pcm_format_at(card, pcm):
    path = pcm_directory(card, pcm) / "sub0/hw_params"
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeError):
        return None, None, False
    if text.strip() == "closed":
        return None, None, True
    # The Kit defaults to stereo. Require unique fields before using its parser.
    fields = {}
    for field, pattern in (("format", r"\w+"), ("channels", r"[0-9]{1,3}"),
                           ("rate", r"[0-9]{1,9}(?: +\([0-9]+/[1-9][0-9]*\))?")):
        values = re.findall(rf"^{field}:(.*)$", text, re.M)
        if len(values) != 1 or not re.fullmatch(pattern, values[0].strip()):
            return None, None, False
        fields[field] = values[0].strip()
    params = ae9.parse_hw_params(text)
    if not params or min(params) <= 0:
        return None, None, False
    return params, fields["format"], True


def pcm_status_at(card, pcm):
    try:
        return (pcm_directory(card, pcm) / "sub0/status").read_text()
    except OSError:
        return ""


def zxr_direct_pcm(card, *, pcm_format_at):
    """Observe PCM 1 when the driver exposes this optional endpoint."""
    try:
        pcm_directory(card, "pcm1p").stat()
    except FileNotFoundError:
        return None, None, True
    except OSError:
        return None, None, False
    return pcm_format_at(card, "pcm1p")


def ae7_dsp_rates(card, handle):
    marker = mixer_control(handle, AE7_INPUT_SELECT)
    ambiguous = marker is None and mixer_lists_name(handle, AE7_INPUT_SELECT)
    return ae7.observed_dsp_rates(card, marker, ambiguous=ambiguous)


def observe_card(card, pci, *, read_control, read_settings, master_control, pcm_format_at, zxr_direct_pcm):
    if not boards.confirmed(card):
        return None
    output = processing = master_raw = master_enabled = None
    master_writable = switch_writable = False
    settings = capture_settings = {}
    dsp_rates = ()
    direct_supported = None
    requested_output, master_channels = None, ()
    mic_channels, mic_enabled, mic_writable, mic_switch_writable = (), None, False, False
    pcm_started = None
    pcm_endpoint = None
    pcm_released = False
    ae9_optical_pcm_audio = False
    ae9_model_confirmed = False
    ae9_port_writable, ae9_acm_writes = False, ()
    diagnostics = []
    ae9_running_pcms = set()
    zxr_capture_running = set()
    device = Path(card.root) / f"sys/class/sound/card{card.index}/device"
    pci_id = pci_identifier(device, "vendor", "device") if pci else None
    subsystem_id = pci_identifier(device, "subsystem_vendor", "subsystem_device") if pci else None
    if card.key == "ae9" and not ae9_card.matches_hardware(pci, pci_id, subsystem_id):
        return None
    observer = OBSERVATION.get()
    try:
        if observer:
            # The sysfs directory and bound module distinguish a new device even
            # when ALSA recycles its card number and textual model name.
            device_stat = device.stat()
            module_stat = (device / "driver/module").stat()
            identity = (card, pci, pci_id, subsystem_id, device_stat.st_dev,
                        device_stat.st_ino, module_stat.st_dev, module_stat.st_ino)
            handle = observer.mixer_for(card, identity, time.monotonic())
        else:
            handle = mixer.Mixer(card.id)
    except mixer.CardLost:
        raise
    except OSError as error:
        LOG.debug("Mixeur ALSA %s indisponible : %s.", card.id, error)
        readable = False
    else:
        try:
            if mixer_lists_name(handle, boards.CARD_MODEL):
                control = mixer_control(handle, boards.CARD_MODEL)
                if not control or control.type != mixer.TYPE_ENUMERATED or control.count != 1:
                    return None
                name = read_control(handle, boards.CARD_MODEL)
                if (boards.model_by_name(name) != card.model or card.key == "ae9" and
                        (name != ae9_card.MODEL_NAME or control.writable
                         or control.identity[2:] != (0, 0, 0, 0))):
                    return None
                ae9_model_confirmed = card.key == "ae9"
            readable = True
            raw_output = read_control(handle, OUTPUT) if card.key not in ("zxr", "ae9") else None
            if isinstance(raw_output, str):
                output = {"Headphones": "Casque", "Speakers": "Enceintes"}.get(raw_output)
            if card.key == "ae7":
                settings = read_settings(handle)
                ae9_optical_pcm_audio = ae9_iec958_pcm_audio(handle)
                capture_settings = read_settings(handle, CAPTURE_CONTROLS)
                # The AE-7 uses one capture PCM for both positions of the jack.
                # Observe the driver selection without adding an ALSA write target.
                selector = mixer_control(handle, AE7_INPUT_SELECT)
                if (selector and selector.type == mixer.TYPE_ENUMERATED and selector.count == 1
                        and tuple(selector.items) == ("Microphone", "Line-In")):
                    mode = read_control(handle, AE7_INPUT_SELECT)
                    if mode in selector.items:
                        capture_settings["input_mode"] = Setting(mode, (), False)
                dsp_rates = ae7_dsp_rates(card, handle)
                direct_supported = mixer_lists_name(handle, DIRECT)
                master_raw, master_writable = master_control(handle, MASTER, mixer.TYPE_INTEGER)
                master_enabled, switch_writable = master_control(handle, MASTER_SWITCH, mixer.TYPE_BOOLEAN)
            elif card.key == "zxr":
                settings = read_settings(handle, ZXR_PLAYBACK_CONTROLS, zxr=True)
                capture_controls = dict(ZXR_CAPTURE_CONTROLS)
                if pcm_directory(card, "pcm6c").is_dir():
                    capture_controls["line_mute"] = zxr_card.LINE_MUTE
                capture_settings = read_settings(handle, capture_controls, zxr=True)
                master_channels, master_writable = stereo_control(handle, MASTER, zxr_card.MASTER_MAX)
                master_enabled, switch_writable = master_control(handle, MASTER_SWITCH, mixer.TYPE_BOOLEAN)
                mic_channels, mic_writable = stereo_control(handle, ZXR_MIC_LEVEL, zxr_card.MIC_MAX)
                mic_enabled, mic_switch_writable = master_control(handle, ZXR_MIC_SWITCH, mixer.TYPE_BOOLEAN)
            elif card.key == "ae9":
                settings = read_settings(handle, ae9_card.PLAYBACK_CONTROLS, ae9_observation=True)
                capture_settings = read_settings(handle, ae9_card.CAPTURE_CONTROLS, ae9_observation=True)
                master_writable = ae9_card.master_descriptor(mixer_control(handle, MASTER), mixer.TYPE_INTEGER)
                switch_writable = ae9_card.master_descriptor(mixer_control(handle, MASTER_SWITCH), mixer.TYPE_BOOLEAN)
                port_control = mixer_control(handle, "Head Unit Output")
                ae9_port_writable = ae9_card.scalar_descriptor("output", port_control)
                ae9_acm_writes = tuple(key for key, name in ae9_card.ACM_SWITCHES.items()
                                       if ae9_card.writable_scalar(mixer_control(handle, name), mixer.TYPE_BOOLEAN))
                requested_output = ae9_card.PORTS.get(ae9_card.active_value(settings, "output"))
                # Preserve the readback field used by diagnostics. The ACP port
                # does not distinguish an applied headset or speaker route.
                output = requested_output
                ae9_optical_pcm_audio = ae9_iec958_pcm_audio(handle)
                if ae9_model_confirmed and isinstance(getattr(handle, "by_numid", None), dict):
                    for key, ctl in ae9_card.diagnostic_controls(handle.by_numid.values()):
                        try:
                            diagnostics.append((key, handle.get(ctl, channels=True)))
                        except mixer.CardLost:
                            raise
                        except OSError:
                            continue
            else:
                settings = read_settings(handle, {"direct": PLAYBACK_CONTROLS["direct"],
                                                  "sbx_master": PLAYBACK_CONTROLS["sbx_master"]})
        finally:
            if observer:
                # AE-9's readback already includes the live health indicator.
                reading = settings.get("card_answering")
                answering = reading.value if reading else read_control(handle, "Card Answering", include_inactive=True)
                observer.finish_mixer(answering)
            else:
                handle.close()
    pcm, pcm_format, pcm_confirmed = pcm_format_at(card, "pcm0p")
    capture = {}
    mix_pcm_closed = False
    optical_pcm = None
    capture_pcms = {"ae7": CAPTURE_PCMS, "zxr": ZXR_CAPTURE_PCMS, "ae9": ae9_card.CAPTURE_PCMS}
    optical_endpoint = {"ae9": f"pcm{ae9_card.OPTICAL_PCM}p", "ae7": "pcm4p", "zxr": "pcm4p"}.get(card.key)
    if optical_endpoint and pcm_directory(card, optical_endpoint).is_dir():
        params, fmt, confirmed = pcm_format_at(card, optical_endpoint)
        if confirmed or card.key == "zxr":
            optical_pcm = params, fmt
        if card.key in ("ae7", "ae9") and params and confirmed and ae9_pcm_running(card, optical_endpoint):
            ae9_running_pcms.add("pcm4p")
    if card.key == "ae9":
        if pcm and ae9_pcm_running(card, "pcm0p"):
            ae9_running_pcms.add("pcm0p")
        if pcm and pcm_confirmed:
            pcm_endpoint = "pcm0p"
    for key, number in capture_pcms.get(card.key, {}).items():
        if pcm_directory(card, f"pcm{number}c").is_dir():
            params, fmt, confirmed = pcm_format_at(card, f"pcm{number}c")
            capture[key] = params, fmt
            if card.key == "ae9" and params and ae9_pcm_running(card, f"pcm{number}c"):
                ae9_running_pcms.add(f"pcm{number}c")
            if card.key == "zxr" and key == "what_u_hear":
                mix_pcm_closed = confirmed and params is None
            if card.key == "zxr" and key in ("line", "optical") and params and confirmed:
                if ae9_pcm_running(card, f"pcm{number}c"):
                    zxr_capture_running.add(key)
    if card.key == "zxr":
        selected = settings.get("output")
        requested_direct = bool(selected and selected.value == "Direct Stereo")
        raw_pcm, raw_format, raw_confirmed = zxr_direct_pcm(card)
        endpoint = "pcm0p"
        # Legacy drivers could bind Direct on PCM 0. PCM 1 is the dedicated path.
        if raw_pcm and pcm_confirmed and pcm is None:
            pcm, pcm_format = raw_pcm, raw_format
            endpoint = "pcm1p"
        elif raw_pcm or not raw_confirmed:
            pcm, pcm_format, pcm_confirmed = None, None, False
        port = settings.get("direct_output") if requested_direct else selected
        if port:
            requested_output = {"Headphones": "Casque", "Speakers": "Enceintes"}.get(port.value)
    if card.key in ("ae7", "zxr"):
        if card.key == "ae7":
            endpoint = "pcm0p"
        status = pcm_status_at(card, endpoint) if pcm_confirmed else ""
        pcm_released = bool(pcm is None and status.strip() == "closed")
        if pcm and pcm_confirmed:
            pcm_endpoint = endpoint
        if re.search(r"^state:\s*RUNNING\s*$", status, re.M):
            trigger = re.search(r"^trigger_time\s*:\s*(\d+\.\d+)\s*$", status, re.M)
            pcm_started = trigger[1] if trigger and float(trigger[1]) > 0 else None
            if card.key == "zxr" and endpoint == "pcm1p" and requested_direct:
                processing = "Direct"
    bound_module = driver = None
    try:
        bound_module = (device / "driver/module").resolve(strict=True)
        driver = (bound_module / "version").read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError:
        pass
    ae9_rates = ()
    surround = False
    ae9_controls_confirmed = ae9_model_confirmed and ae9_card.controls_supported(driver)
    if card.key == "ae9" and ae9_controls_confirmed:
        ae9_rates = ae9_card.pcm_rates(module_attribute(bound_module, "parameters/pcm_rates"))
        surround = module_attribute(bound_module, "parameters/surround") == "1"
    if card.key == "ae9" and not ae9_controls_confirmed:
        for key in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS):
            if key in settings:
                settings[key] = replace(settings[key], writable=False)
    if card.key == "ae9" and not ae9_controls_confirmed:
        for key in ae9_card.CAPTURE_WRITES:
            if key in capture_settings:
                capture_settings[key] = replace(capture_settings[key], writable=False)
    if card.key == "ae9" and not ae9_rates:
        for key in ae9_card.FORMAT_CHOICES:
            if key in settings:
                settings[key] = replace(settings[key], writable=False)
    state = CardState(
        card.key, card.name, card.id, pci, driver, output, processing,
        pcm, pcm_format_at(card, "pcm0c")[0], readable,
        master_raw, master_enabled, master_writable, switch_writable, settings, pcm_format,
        capture_settings, capture,
        pci_id, subsystem_id,
        bound_module.name if bound_module else None,
        dsp_rates=dsp_rates, pcm_confirmed=pcm_confirmed, direct_supported=direct_supported,
        requested_output=requested_output, master_channels=master_channels,
        mic_channels=mic_channels, mic_enabled=mic_enabled, mic_writable=mic_writable,
        mic_switch_writable=mic_switch_writable,
        mix_pcm_closed=mix_pcm_closed,
        pcm_started=pcm_started,
        pcm_endpoint=pcm_endpoint,
        pcm_released=pcm_released,
        module_srcversion=module_attribute(bound_module, "srcversion"),
        ae9_rates=ae9_rates, ae9_surround=surround,
        ae9_firs=ae9_fir_inventory(settings.get("headphone_profile")) if card.key == "ae9" else (),
        ae9_port_writable=ae9_port_writable, ae9_acm_writes=ae9_acm_writes,
        module_build_id=module_build_id(bound_module),
        kernel_release=os.uname().release if Path(card.root) == Path("/") else None,
        driver_observed_date=time.strftime("%Y-%m-%d") if bound_module else None,
        optical_pcm=optical_pcm,
        ae9_optical_pcm_audio=ae9_optical_pcm_audio,
        ae9_model_confirmed=ae9_model_confirmed, ae9_diagnostics=tuple(diagnostics),
        ae9_running_pcms=frozenset(ae9_running_pcms),
        zxr_dma_state=module_attribute(device, "dma_state") if card.key == "zxr" else None,
        zxr_dma_quiesce=card.key == "zxr" and (device / "dma_quiesce").is_file(),
        zxr_capture_running=frozenset(zxr_capture_running),
    )
    return replace(state, processing=ae7_reported_path(state)) if card.key == "ae7" else state


def ae9_pcm_running(card, endpoint):
    return bool(re.search(r"^state:[ \t]*RUNNING[ \t]*$", pcm_status_at(card, endpoint), re.M))


def ae9_iec958_pcm_audio(handle):
    control = mixer_control(handle, "IEC958 Playback Default")
    if (control is None or control.inactive or control.type != mixer.TYPE_IEC958 or control.count != 1
            or (control.iface, control.device, control.subdevice, control.index) != (3, ae9_card.OPTICAL_PCM, 0, 0)):
        return False
    try:
        status = handle.get_iec958(control)
    except mixer.CardLost:
        raise
    except OSError:
        return False
    return isinstance(status, bytes) and len(status) == 24 and not bool(status[0] & 0x02)


def module_attribute(module, name):
    if module:
        try:
            return (module / name).read_text().strip() or None
        except OSError:
            pass


def module_build_id(module):
    if not module:
        return None
    try:
        note = (module / "notes/.note.gnu.build-id").read_bytes()
        name_size, value_size, kind = struct.unpack_from("=III", note)
    except (OSError, struct.error):
        return None
    start = 12 + ((name_size + 3) & ~3)
    if kind == 3 and name_size == 4 and note[12:16] == b"GNU\0" and 0 < value_size <= len(note) - start:
        return note[start:start + value_size].hex()


def ae9_fir_inventory(setting):
    """Match the driver's advertised names to the first firmware image in kernel search order."""
    if not setting or not setting.writable or len(set(setting.choices)) != len(setting.choices):
        return ()
    release = os.uname().release
    roots = [Path("/lib/firmware") / suffix for suffix in
             (f"updates/{release}", "updates", release, "")]
    try:
        extra = Path("/sys/module/firmware_class/parameters/path").read_text().strip()
        if extra:
            roots.insert(0, Path(extra))
    except OSError:
        pass
    roots = [root for root in roots if (root / "creative-ae9/hp").is_dir()]
    if not roots:
        return ()
    custom = ae9.module_param("hp_custom")
    slots = (custom or "").split(";")
    images = []
    for index, name in enumerate(setting.choices):
        if name == "Off":
            continue
        key = HP_KEYS.get(name)
        slot = index - (len(setting.choices) - 4)
        if custom is not None and slot >= 0 and len(setting.choices) == len(HP_KEYS) + 5:
            entry = slots[slot] if slot < len(slots) else ""
            key, _, title = entry.partition("=")
            if name != (title if entry else f"Custom {slot + 1}"):
                continue
            key = key if entry else f"custom{slot + 1}"
        if not key or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,24}", key):
            continue
        for root in roots:
            path = root / "creative-ae9" / "hp" / (key + ".bin")
            try:
                if not path.is_file():
                    continue
                with path.open("rb") as stream:
                    data = stream.read(4121)
            except OSError:
                break
            if (len(data) == 4120 and struct.unpack_from("<III", data) == (0x4c46584d, 0x40000, 1024)
                    and struct.unpack_from("<III", data, 4108)[::2] == (0x4c46584d, 0)):
                images.append((name, key, hashlib.sha256(data).hexdigest()))
            break
    return tuple(images)
