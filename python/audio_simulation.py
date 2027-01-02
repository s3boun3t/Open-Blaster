# SPDX-License-Identifier: GPL-2.0-only
"""Build demonstration snapshots from the card catalogue without device I/O."""
import kit_boards as boards
from audio_types import (
    CaptureSource, CaptureTarget, CardState, PlaybackApplication, PlaybackMonitor,
    PlaybackRoute, Session, Setting,
)
from cards import ae7
from cards.ae7 import CAPTURE_PCMS
from cards.common import EQ_BAND_KEYS
from cards.zxr import ZXR_CAPTURE_PCMS


DEMO_CARDS = {key: boards.MODELS[key].name for key in ("zxr", "ae7", "ae9")}


def demo(model, *, snapshot_factory):
    if model not in DEMO_CARDS:
        raise ValueError(f"Unknown demonstration model: {model}")
    if model != "ae9":
        return _demo_stereo_card(model, snapshot_factory=snapshot_factory)
    pci, rate, generation = "0000:07:00.0", 48000, 1
    analog, hdmi = "AE-9 · Analogique", "Écran · HDMI"
    # The fixture knows the applied output independently of Head Unit Output.
    # In a real observation that ALSA value is only the requested output.
    stream = PlaybackApplication("Plex", analog, rate, None, (.27, .27), False,
                                 sink_nodes=(21,), channels=("FL", "FR"), running=True)
    microphone = CaptureSource(CaptureTarget("AE9", pci, "mic", 23, 123, generation, model="ae9"),
                               "ACM · Microphone", "running", None, None, ("FL", "FR"), (rate, 2, "S32LE"))
    return snapshot_factory(
        CardState("ae9", DEMO_CARDS[model], "AE9", pci, "0.15.2",
                  "Casque", None, (rate, 2), (rate, 2), True,
                  pcm_format="S32_LE", pcm_endpoint="pcm0p", requested_output="Casque",
                  settings={"output": Setting("Headphones", (), False),
                            "card_answering": Setting(True, (), False),
                            "acm_headphones": Setting(True, (), False),
                            "acm_auto": Setting(False, (), False), "acm_display": Setting(True, (), False),
                            "line_virtual": Setting(False, (), False),
                            "direct": Setting(False, (), False), "sbx_master": Setting(False, (), False)},
                  capture_settings={"mic_jack": Setting(False, (), False), "phantom": Setting(False, (), False)},
                  capture_formats={"mic": ((rate, 2), "S32_LE"), "line": (None, None),
                                   "optical": (None, None), "what_u_hear": (None, None)},
                  pci_id="1102:0010", subsystem_id="1102:0071", module=boards.DRIVER,
                  ae9_running_pcms=frozenset(("pcm0p", "pcm0c"))),
        "Carte détectée",
        Session(hdmi, analog, (65, False), "Microphone", ((stream.title, analog), ("Firefox", hdmi)),
                channels=2, node_format="S32LE", node_rate=rate, inputs={"mic": microphone},
                applications=(stream, PlaybackApplication("Firefox", hdmi, None, None, running=True)),
                monitor=PlaybackMonitor(pci, 121, "demo-ae9-analog", 1), playback_active=True,
                default_capture="mic", graph_rate=rate, analog_node=21,
                capture_client_nodes=(23,), capture_stereo_nodes=(23,)),
        simulated=True, generation=generation,
    )


def _demo_stereo_card(model, *, snapshot_factory):
    """Illustrative PCM 0 snapshots, with no live route binding or write capability."""
    board = boards.MODELS[model]

    def observed(value):
        return Setting(value, (), False, False)

    zxr = model == "zxr"
    rate = 48000
    device = "0000:06:00.0" if zxr else "0000:08:00.0"
    speakers = "creative-zxr-output;output-speaker" if zxr else ae7.SPEAKERS_STEREO
    analog = f"{board.short} · Analogique"
    mic = "ACM · Microphone" if zxr else "Microphone"
    pcm = ((rate, 2), "S32_LE")
    playback = {
        "output": observed("Speakers"),
        "speakers": observed("2.1" if zxr else "2.0"),
        "sbx_master": observed(not zxr),
        "sbx_scout": observed(False),
        "sbx_crystalizer_switch": observed(not zxr),
        "sbx_crystalizer_level": observed(35),
        "eq_switch": observed(True),
        "eq_preset": observed("Custom" if zxr else "Flat"),
        "eq_pregain": observed(-20 if zxr else 0),
        **{band: observed(0) for band in EQ_BAND_KEYS},
    }
    capture_settings = {"mic_jack": observed(True), "mic_gain": observed(1), "voice": observed(False)}
    if zxr:
        playback.update(jack_headphones=observed(True), acm_gain=observed(False))
    else:
        capture_settings["input_mode"] = Setting("Microphone", (), False)
        playback.update(direct=observed(False), jack_front=observed(True),
                        jack_headphones=observed(False), optical=observed(True), mirror=observed(False))
    card = CardState(
        model, board.name, board.card_id, device, "0.15.1-zxr1" if zxr else "0.15.2",
        output="Enceintes", processing="DSP" if zxr else "DSP · SBX actif",
        pcm=pcm[0], capture=pcm[0], mixer_readable=True, pcm_format=pcm[1],
        settings=playback, pcm_endpoint="pcm0p", pcm_confirmed=True, direct_supported=True,
        requested_output="Enceintes", dsp_rates=(rate,),
        pci_id=f"1102:{board.pci_devices[0]:04x}", subsystem_id=f"1102:{board.subsys[0]:04x}",
        module=boards.DRIVER, mic_channels=(80, 78) if zxr else (), mic_enabled=True,
        capture_settings=capture_settings,
        capture_formats={key: pcm if key == "mic" else (None, None)
                         for key in (ZXR_CAPTURE_PCMS if zxr else CAPTURE_PCMS)},
    )
    route = PlaybackRoute(21, 100, speakers, 4, "Enceintes", False, False, profile_confirmed=True,
                          profile_name="output:stereo-fallback+input:stereo-fallback" if zxr else "")
    microphone = CaptureSource(CaptureTarget(board.card_id, device, "mic", 24, 103, model=model),
                               mic, "running", (.52, .48), False, ("FL", "FR"), (rate, 2, "S32LE"))
    stream = PlaybackApplication("Plex", analog, rate, None, (.64, .64), False,
                                 sink_nodes=(route.node_id,), channels=("FL", "FR"), running=True)
    session = Session(
        analog, analog, (72 if zxr else 65, False), mic, ((stream.title, analog),),
        playback_route=route, channels=2, node_format="S32LE", node_rate=rate,
        optical_sink=None if zxr else "AE-7 · S/PDIF", stereo_gains=(.38, .32),
        inputs={"mic": microphone}, applications=(stream,), playback_active=True,
        default_capture="mic", graph_rate=rate, default_output="analogique", analog_node=route.node_id,
        analog_pcm="0", capture_client_nodes=(microphone.target.node_id,),
    )
    return snapshot_factory(card, "Carte détectée", session, simulated=True)
