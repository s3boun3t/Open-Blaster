# SPDX-License-Identifier: GPL-2.0-only
"""Qualify outputs and inputs from complete PipeWire observations."""
from dataclasses import replace
from copy import deepcopy
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

import audio
from audio_writer import AudioWriter
from test_rate_preferences import ae7
from rate_preferences import Preference

snapshot = ae7()
card = audio.boards.Card(index=2, id="AE7", model=audio.boards.MODELS["ae7"])
device = {"id": 22, "type": "Device", "info": {
    "props": {"api.alsa.card": 2, "device.bus-path": f"pci-{snapshot.card.pci}", "object.serial": 101},
    "params": {"Profile": [{"index": 1}], "Route": [{
        "name": "ae7-mint-speakers-stereo", "device": 3, "direction": "Output", "profile": 1,
        "index": 1, "info": [2, "route.hw-volume", "true", "route.hw-mute", "true"],
        "props": {"channelMap": ["FL", "FR"], "channelVolumes": [0.5, 0.5]},
    }]},
}}
analog = {"id": 21, "type": "Node", "info": {"props": {
    "media.class": "Audio/Sink", "node.name": "creative", "alsa.driver_name": audio.ae9.DRIVER,
    "api.alsa.pcm.device": 0, "card.profile.device": 3, "device.id": 22,
    "object.serial": 100, "audio.channels": 2,
}}}
hdmi = {"id": 42, "type": "Node", "info": {"props": {
    "media.class": "Audio/Sink", "node.name": "HDMI",
}}}
settings = {"id": 2, "type": "Metadata", "props": {"metadata.name": "settings"}, "metadata": [
    {"subject": 0, "key": "clock.force-rate", "value": 0},
    {"subject": 0, "key": "clock.force-quantum", "value": 0},
    {"subject": 0, "key": "clock.allowed-rates", "value": "[ 48000 96000 ]"},
]}

mic = {"id": 29, "type": "Node", "info": {"props": {
    "media.class": "Audio/Source", "node.name": "creative-mic",
    "alsa.driver_name": audio.ae9.DRIVER, "api.alsa.pcm.device": 0,
    "api.alsa.path": "front:2", "api.alsa.pcm.stream": "capture",
    "device.id": 22, "card.profile.device": 4,
    "object.serial": 104, "audio.channels": 2,
}}}
device["info"]["params"]["Route"].append({
    "name": "analog-input", "device": 4, "direction": "Input", "profile": 1,
    "index": 2, "props": {"channelMap": ["FL", "FR"], "channelVolumes": [0.5, 0.5]},
})
other_input = {"id": 30, "type": "Node", "info": {"props": {
    "media.class": "Audio/Source", "node.name": "usb-mic",
}}}


def entry(subject, kind, name):
    return {"subject": subject, "key": "default.audio." + kind, "value": {"name": name}}


def defaults(*entries):
    return {"id": 3, "type": "Metadata", "props": {"metadata.name": "default"}, "metadata": entries}


def native_sample(model="ae7", count=2, *, phones=False, digital=False, basic=False, optical=True,
                  analog_props=None, optical_props=None, rate=None, external=False):
    from test_ae9_master import ae9_sample

    sample = ae7(mode="DSP") if model == "ae7" else ae9_sample()
    board = audio.boards.Card(index=2, id=sample.card.alsa, model=audio.boards.MODELS[model])
    output = "Casque" if phones else "Enceintes"
    controls = dict(sample.card.settings,
                    output=audio.Setting("Headphones" if phones else "Speakers", ("Speakers", "Headphones"), True),
                    speakers=audio.Setting("2.0" if count == 2 else "5.1", ("2.0", "5.1"), True),
                    optical=audio.Setting(True, (False, True), True),
                    mirror=audio.Setting(False, (False, True), True))
    state = replace(sample.card, module=audio.ae9.DRIVER, driver="0.15.2", settings=controls,
                    output=output, requested_output=output, ae9_port_writable=True, pcm_confirmed=True,
                    pcm=None, optical_pcm=(None, None), ae9_optical_pcm_audio=True)
    if model == "ae9":
        state = replace(state, ae9_rates=(48000, 96000), ae9_surround=True)
    parent, sink = deepcopy((device, analog))
    parent["info"]["props"]["device.bus-path"] = f"pci-{state.pci}"
    params = parent["info"]["params"]
    profiles = [dict(index=n, available="yes",
                     name=("basic:" if basic else "") + f"output:{mapping}+input:analog-stereo")
                for n, mapping in ((2, "analog-stereo"), (6, "analog-surround-51"))]
    profile = profiles[0 if count == 2 else 1]
    params.update(Profile=[profile], EnumProfile=profiles, EnumRoute=[
        dict(name="analog-output", direction="Output", index=1, profiles=[2, 6], devices=[3], available="unknown")])
    route = params["Route"][0]
    route.update(name="analog-output", profile=count, available="unknown")
    layout = audio.ae9_card.STEREO_CHANNELS if count == 2 else audio.ae9_card.SURROUND_CHANNELS
    route["props"].update(channelMap=list(layout), channelVolumes=[.125] * count, mute=False)
    prefix = "alsa_output.pci-" + state.pci.replace(":", "_") + "."
    mapping = "analog-stereo" if count == 2 else "analog-surround-51"
    sink["info"]["props"].update({"node.name": prefix + mapping, "object.serial": 100 + count,
                                  "api.alsa.pcm.stream": "playback", "device.profile.name": mapping,
                                  "audio.channels": count})
    spdif = deepcopy(sink)
    spdif["id"] = 25
    spdif["info"].update(state="suspended")
    spdif["info"]["props"].update({"node.name": prefix + "optical_out", "object.serial": 125,
                                   "api.alsa.pcm.device": 4, "card.profile.device": 5,
                                   "device.profile.name": "optical_out", "audio.channels": 2})
    sink["info"]["props"].update(analog_props or {})
    spdif["info"]["props"].update(optical_props or {})
    if rate:
        spdif["info"].update(state="running", params={"Format": [
            dict(mediaSubtype="raw", channels=2, rate=rate, format="S32LE", position=["FL", "FR"])]})
        state = replace(state, optical_pcm=((rate, 2), "S32_LE"), ae9_running_pcms=frozenset(("pcm4p",)))
    name = prefix + ("optical_out" if digital else mapping)
    if external:
        name = "HDMI"
    objects = [parent, sink, {"id": 50, "type": "Client", "info": {
        "props": {"application.process.binary": "wireplumber"}}},
        defaults(entry(0, "sink", name), dict(entry(0, "sink", name), key="default.configured.audio.sink"))]
    if external:
        objects.append(hdmi)
    if optical:
        objects.append(spdif)
    with patch("audio_core.graph.pcm_directory") as pcm, patch.object(audio, "command", return_value="Volume: 0.50"):
        pcm.return_value.is_dir.return_value = True
        session = audio.decode_session(json.loads(json.dumps(objects)), board, state.pci, upstream_output=output)
    return replace(sample, card=state, session=session)


class NativeOutputsTest(unittest.TestCase):
    def setUp(self):
        self.writer = MagicMock()
        self.writer.closing.is_set.return_value = False
        token = audio.CURRENT.set(self.writer)
        self.addCleanup(audio.CURRENT.reset, token)

    def test_native_ae7_prepared_selector_only(self):
        for phones in (True, False):
            before, after = native_sample(phones=not phones), native_sample(phones=phones)
            target = before.playback_target()
            request = dict(setting="output", value=after.card.output, mint_expected=audio.mint_context(before))
            handle = MagicMock()
            handle.set.side_effect = lambda name, raw, write: write(1, 2)
            self.writer.reset_mock()
            with (patch.object(audio, "observe", side_effect=[before, before, after]),
                  patch.object(audio, "alsa_target_card", return_value=card),
                  patch.object(audio, "read_settings", return_value=before.card.settings),
                  patch.object(audio.mixer, "Mixer", return_value=handle)):
                self.assertEqual(audio.change_setting(target, **request), (after, None))
            self.assertEqual(handle.set.call_args.args, ("Head Unit Output", after.card.settings["output"].value))
            self.writer.write_alsa_bound.assert_called_once()
            self.writer.enqueue.assert_not_called()

    def test_native_ae7_profile_replacement(self):
        for count in (2, 6):
            before, after = native_sample(count=8 - count), native_sample(count=count)
            gap = replace(after, session=replace(after.session, playback_route=None, analog_node=None))
            self.writer.reset_mock()
            with (patch.object(audio, "observe", side_effect=[before, before, gap, after]),
                  patch("audio_core.routes.time.sleep")):
                self.assertEqual(audio.change_setting(before.playback_target(), setting="stream_layout",
                                                      value=count, mint_expected=audio.mint_context(before)),
                                 (after, None))
            self.writer.enqueue.assert_called_once()
            self.assertEqual(self.writer.enqueue.call_args.args[2:4], (audio.Operation.PROFILE, count))

    def test_native_profile_keeps_family_and_rejects_foreign_configured_default(self):
        for model in ("ae9", "ae7"):
            for count in (2, 6):
                with self.subTest(model=model, count=count):
                    before, after = (native_sample(model, n, basic=True, optical=False) for n in (8 - count, count))
                    basis = audio.ae9_switch_basis if model == "ae9" else audio.mint_context
                    request = dict(setting="stream_layout", value=count, mint_expected=basis(before))
                    self.assertEqual(audio.choices_for(before, "stream_layout"), (count,))
                    self.assertTrue(before.playback_target().route.alternate_profile_name.startswith("basic:"))
                    foreign = replace(after, session=replace(after.session, configured_sinks=("HDMI",)))
                    for last in (after, foreign):
                        self.writer.reset_mock()
                        with patch.object(audio, "observe", side_effect=[before, before, last]):
                            result, error = audio.change_setting(before.playback_target(), **request)
                        self.writer.enqueue.assert_called_once()
                        self.assertEqual(bool(error), last is foreign)

    def test_native_ae7_single_port_and_paired_profiles(self):
        for basic in (False, True):
            stereo = native_sample(basic=basic, optical=not basic)
            self.assertEqual(set(audio.choices_for(stereo, "output")), {"Casque", "Enceintes"})
            self.assertEqual(audio.choices_for(stereo, "stream_layout"), (6,))
            surround = native_sample(count=6, basic=basic, optical=not basic)
            self.assertEqual(audio.choices_for(surround, "stream_layout"), (2,))
            self.assertFalse(audio.choices_for(surround, "output"))
            self.assertTrue(surround.playback_target().volume)
            self.assertEqual(surround.session.ae7_surround, (.125,) * 6)
            self.assertEqual(surround.playback_target().route.name, "analog-output")
        self.assertIsNone(native_sample(count=6, phones=True).playback_target())

    def test_native_surround_requires_hardware_support(self):
        sample = native_sample("ae9")
        for change in (dict(ae9_surround=False), dict(ae9_rates=())):
            self.assertFalse(audio.choices_for(replace(sample, card=replace(sample.card, **change)), "stream_layout"))
        sample = native_sample()
        settings = dict(sample.card.settings, direct=audio.Setting(True, (False, True), True))
        self.assertFalse(audio.choices_for(replace(sample, card=replace(sample.card, settings=settings)),
                                           "stream_layout"))

    def test_independent_default_and_return(self):
        for model in ("ae7", "ae9"):
            with self.subTest(model=model):
                self.assertEqual(audio.optical_destination(native_sample(model)), "optique")
                self.assertEqual(audio.optical_destination(native_sample(model, digital=True)), "analogique")
                self.assertIsNone(audio.optical_destination(native_sample(model, basic=True)))
                self.assertIsNone(audio.optical_destination(native_sample(model, optical=False)))

    def test_native_pcm4_readback_does_not_grant_control(self):
        for model in ("ae7", "ae9"):
            sample = native_sample(model, rate=48000, external=True)
            card, session = sample.card, sample.session
            self.assertEqual(audio.optical_playback_pcm(sample), ((48000, 2), "S32_LE"))
            self.assertIsNone(audio.optical_target(sample))
            self.assertIsNone(audio.optical_destination(sample))
            self.assertFalse(session.optical_path.pcm)
            self.assertIsNone(sample.ae9_playback_monitor(optical=True))
            for change in (dict(ae9_optical_pcm_audio=False), dict(ae9_running_pcms=frozenset()),
                           dict(optical_pcm=((48000, 6), "S32_LE")), dict(optical_pcm=((48000, 2), "S16_LE")),
                           dict(subsystem_id="1102:0033"), dict(module="snd_hda_intel"),
                           dict(settings=dict(card.settings, optical=replace(card.settings["optical"], value=False)))):
                self.assertIsNone(audio.optical_playback_pcm(replace(sample, card=replace(card, **change))))
            for change in (dict(optical_node=71), dict(optical_running=False), dict(optical_rate=96000),
                           dict(optical_format="F32LE"), dict(wireplumber_seen=False)):
                self.assertIsNone(audio.optical_playback_pcm(replace(sample, session=replace(session, **change))))
            self.assertIsNone(audio.optical_playback_pcm(replace(sample, generation=None)))
            self.assertIsNone(audio.optical_playback_pcm(native_sample(model, rate=176400)))
            self.assertIsNone(audio.optical_playback_pcm(native_sample(model)))

    def test_native_mappings_reject_conflicts_and_recheck_rate(self):
        for model in ("ae7", "ae9"):
            for change in ({"api.alsa.pcm.device": 5}, {"object.serial": 102}, {"device.id": 44},
                           {"device.profile.name": "iec958-stereo"}, {"audio.channels": 6}):
                self.assertIsNone(audio.optical_destination(native_sample(model, optical_props=change)))
            for rate in (44100, 48000, 88200, 96000, 176400, 192000):
                sample = native_sample(model, rate=rate)
                expected = "optique" if rate <= 96000 or model == "ae9" and rate == 192000 else None
                self.assertEqual(audio.optical_destination(sample), expected)
            wrong = native_sample(model, analog_props={"device.profile.name": "analog-surround-51"})
            self.assertIsNone(wrong.playback_target())

    def test_native_default_aborts_on_reversal_without_second_write(self):
        for model in ("ae7", "ae9"):
            before, after = native_sample(model), native_sample(model, digital=True)
            waiting = replace(after, session=replace(after.session, configured_sinks=before.session.configured_sinks))
            for drift in (before, native_sample(model, optical=False), replace(after, generation=8)):
                self.writer.reset_mock()
                with (patch.object(audio, "observe", side_effect=[before, before, waiting, drift]),
                      patch("audio_core.routes.time.sleep")):
                    result, error = audio.change_default(audio.optical_target(before), destination="optique",
                                                         context=audio.optical_context(before))
                self.assertTrue(error)
                self.assertIs(result, drift)
                self.writer.enqueue.assert_called_once()

    def test_native_default_waits_for_both_metadata_and_keeps_pinned_player(self):
        app = audio.PlaybackApplication("Pinned", "Analog", 48000, None, serial=301,
                                        running=True, sink_nodes=(21,))
        for model in ("ae7", "ae9"):
            for digital in (True, False):
                with self.subTest(model=model, optical=digital):
                    before, after = (native_sample(model, digital=flag) for flag in (not digital, digital))
                    before = replace(before, session=replace(before.session, applications=(app,)))
                    after = replace(after, session=replace(after.session, applications=(app,)))
                    path = audio.optical_target(before)
                    node = path.optical if digital else path.analog
                    delayed = replace(after, session=replace(after.session,
                                                            configured_sinks=before.session.configured_sinks))
                    self.writer.reset_mock()
                    with (patch.object(audio, "observe", side_effect=[before, before, delayed, after]),
                          patch("audio_core.routes.time.sleep")):
                        result = audio.change_default(path, destination=after.session.default_output,
                                                      context=audio.optical_context(before))
                    self.assertEqual(result, (after, None))
                    self.writer.enqueue.assert_called_once_with(self.writer.bound.return_value.__enter__.return_value,
                                                               self.writer.watch_route.return_value,
                                                               audio.Operation.SET_DEFAULT, path.default, node[2], 0., 0.)
                    self.writer.write_alsa_bound.assert_not_called()
                    if model == "ae9":
                        self.assertEqual(self.writer.bound.call_args.kwargs, {"ae9_scope": "sink"})

    def test_native_optical_refusals(self):
        for model in ("ae7", "ae9"):
            sample = native_sample(model)
            settings = dict(sample.card.settings, optical=audio.Setting(False, (False, True), True),
                            mirror=audio.Setting(True, (False, True), True))
            for change in (dict(settings=settings), dict(optical_pcm=None), dict(ae9_optical_pcm_audio=False),
                           dict(optical_pcm=((48000, 2), "S32_LE")), dict(module="snd_hda_intel"),
                           dict(subsystem_id="1102:0033"), dict(driver="0.14.1-zxr")):
                self.assertIsNone(audio.optical_destination(replace(sample, card=replace(sample.card, **change))))
            self.assertIsNone(audio.optical_destination(replace(sample, generation=None)))
            path = audio.optical_target(sample)
            self.assertIsNone(audio.level_readback(sample, path, "volume"))
            drift = replace(sample, generation=sample.generation + 1)
            with patch.object(audio, "observe", side_effect=[sample, drift, drift]):
                self.assertTrue(audio.change_default(path, destination="optique",
                                                     context=audio.optical_context(sample))[1])
            self.writer.enqueue.assert_not_called()

    def test_ae7_direct_keeps_independent_pcm4_except_dsd_or_unknown_format(self):
        for optical in (None, 48000):
            sample = native_sample(rate=optical)
            controls = dict(sample.card.settings, direct=audio.Setting(True, (False, True), True))
            for rate in (44100, 88200):
                direct = replace(sample.card, processing="Direct", pcm=(rate, 2), pcm_format="S32_LE",
                                 settings=controls)
                snap = replace(sample, card=direct)
                self.assertEqual(audio.optical_destination(snap), "optique")
                if optical:
                    self.assertEqual(audio.optical_playback_pcm(snap), ((48000, 2), "S32_LE"))
                for fmt in ("DSD_U32_BE", "DSD_U8", "unknown", None):
                    invalid = replace(snap, card=replace(direct, pcm_format=fmt))
                    self.assertIsNone(audio.optical_destination(invalid))
                    self.assertIsNone(audio.optical_playback_pcm(invalid))

    def test_ae9_default_scope_excludes_route_gain_and_legacy_driver(self):
        writer = AudioWriter()
        writer.lib = MagicMock()
        writer.lib.ob_pw_watch_route.return_value = 0
        writer.card_identity = ("ae9", "AE9", 2, "0000:01:00.0", None, "0.15.2", None, "1102:0010", "1102:0071", True)
        writer.require_writable_card("sink")
        writer.ae9_scope = "sink"
        writer.watch_route(1, audio.Operation.SET_DEFAULT)
        for op in (audio.Operation.OPTICAL_GAIN, audio.Operation.PROFILE, audio.Operation.AE9_SOURCE):
            with self.assertRaises(audio.WriteRefused):
                writer.watch_route(1, op)
        writer.card_identity = (*writer.card_identity[:5], "0.14.1-zxr", *writer.card_identity[6:])
        with self.assertRaises(audio.WriteRefused):
            writer.require_writable_card("sink")


class DefaultMetadataTest(unittest.TestCase):
    def test_ae7_mint_profile_switch_and_readback(self):
        names = {2: "output:analog-stereo+input:analog-stereo",
                 6: "output:analog-surround-51+input:analog-stereo"}
        ports = {2: audio.ae7.SPEAKERS_STEREO, 6: audio.ae7.SPEAKERS_51}
        profiles = [{"name": name, "index": count} for count, name in names.items()]
        candidates = [dict(direction="Output", name=name, index=count, profiles=[count], devices=[3])
                      for count, name in ports.items()]
        client = {"id": 50, "type": "Client", "info": {"props": {"application.process.binary": "wireplumber"}}}

        def observed(count):
            parent, sink = deepcopy((device, analog))
            params = parent["info"]["params"]
            params.update(Profile=[profiles[0 if count == 2 else 1]], EnumProfile=profiles, EnumRoute=candidates)
            route = params["Route"][0]
            route.update(name=ports[count], index=count, profile=count)
            layout = audio.ae9_card.SURROUND_CHANNELS if count == 6 else audio.ae9_card.STEREO_CHANNELS
            route["props"].update(channelMap=list(layout), channelVolumes=[.125] * count, mute=False)
            sink["info"]["props"].update({"audio.channels": count, "object.serial": 100 + count})
            sink["info"]["params"] = {"Format": [dict(mediaSubtype="raw", format="S32LE",
                                                       rate=44100, channels=count, position=list(layout))]}
            dump = json.dumps([parent, sink, client, defaults(entry(0, "sink", "creative"))])
            with patch.object(audio, "command", side_effect=lambda *args: dump if args[0] == "pw-dump" else "Volume: 0.50"):
                session = audio.observe_session(card, snapshot.card.pci)
            sample = ae7(mode="DSP", channels=count)
            controls = dict(sample.card.settings, speakers=audio.Setting("5.1" if count == 6 else "2.0",
                                                                         ("2.0", "5.1"), True))
            return replace(sample, session=session, card=replace(sample.card, pcm=(44100, count), settings=controls))

        writer = MagicMock()
        writer.closing.is_set.return_value = False
        token = audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset, token)
        for count in (2, 6):
            before, after = observed(8 - count), observed(count)
            target = before.playback_target()
            self.assertEqual(audio.choices_for(before, "stream_layout"), (count,))
            self.assertEqual(target.route.alternate_profile_name, names[count])
            self.assertEqual(before.session.ae7_device, (22, 101, 8 - count))
            request = dict(setting="stream_layout", value=count, mint_expected=audio.mint_context(before))
            writer.reset_mock()
            gap = replace(after, session=replace(after.session, playback_route=None, analog_node=None))
            delayed = replace(after, card=replace(after.card, settings=before.card.settings))
            with patch.object(audio, "observe", side_effect=[before, before, gap, delayed, after]), \
                    patch("audio_core.routes.time.sleep"):
                self.assertEqual(audio.change_setting(target, **request), (after, None))
            writer.enqueue.assert_called_once_with(writer.bound.return_value.__enter__.return_value,
                                                  writer.watch_route.return_value, audio.Operation.PROFILE,
                                                  count, 3, 0., 0.)
            writer.reset_mock()
            drift = replace(before, session=replace(before.session, graph_rate=96000))
            with patch.object(audio, "observe", side_effect=[before, drift, drift]):
                self.assertTrue(audio.change_setting(target, **request)[1])
            writer.enqueue.assert_not_called()
            other = replace(after, session=replace(after.session, ae7_device=(22, 102, count)))
            with patch.object(audio, "observe", side_effect=[before, before, other]):
                self.assertTrue(audio.change_setting(target, **request)[1])
            writer.enqueue.assert_called_once()

    def test_ae7_speaker_test_requires_confirmed_output(self):
        layout = audio.ae9_card.SURROUND_CHANNELS
        parent, sink = deepcopy((device, analog))
        route = parent["info"]["params"]["Route"][0]
        route["name"] = audio.ae7.SPEAKERS_51
        route["props"].update(channelMap=list(layout), channelVolumes=[.125] * 6, mute=False)
        sink["info"]["props"]["audio.channels"] = 6
        sink["info"]["params"] = {"Props": [dict(route["props"], softMute=False, softVolumes=[1.] * 6)]}
        client = {"id": 50, "type": "Client", "info": {"props": {"application.process.binary": "wireplumber"}}}
        dump = json.dumps([parent, sink, client, defaults(entry(0, "sink", "creative"))])
        with patch.object(audio, "command", side_effect=lambda *args: dump if args[0] == "pw-dump" else "Volume: 0.50"):
            session = audio.observe_session(card, snapshot.card.pci)
        sample = ae7(mode="DSP", channels=6)
        settings = dict(sample.card.settings, speakers=audio.Setting("5.1", ("5.1",), True),
                        mirror=audio.Setting(False, (False, True), True))
        state = replace(sample.card, driver="0.15.2", module=audio.ae9.DRIVER, pcm=None, pcm_released=True,
                        master_raw=144, master_enabled=True, settings=settings)
        idle = replace(sample, card=state, session=session)
        self.assertEqual(audio.testable_channels(idle), layout)
        self.assertTrue(audio.channel_test_basis(idle))
        for change in (dict(master_enabled=False), dict(master_raw=0), dict(pcm_released=False),
                       dict(settings=dict(settings, mirror=replace(settings["mirror"], value=True)))):
            self.assertFalse(audio.testable_channels(replace(idle, card=replace(state, **change))))
        self.assertFalse(audio.testable_channels(replace(idle, session=replace(session, ae7_surround=(0.,) * 6))))
        self.assertFalse(audio.testable_channels(replace(idle, simulated=True)))
        stereo = replace(session.playback_route, name=audio.ae7.SPEAKERS_STEREO, ae7_channels=())
        stereo_session = replace(session, playback_route=stereo, channels=2, ae7_surround=None,
                                 stereo_gains=(.125, .125), speaker_test_output=(.125, .125, 1., 1.))
        stereo_state = replace(state, settings=dict(settings, speakers=audio.Setting("2.1", ("2.1",), True)))
        self.assertEqual(audio.testable_channels(replace(idle, card=stereo_state, session=stereo_session)),
                         ("FL", "FR"))
        self.assertFalse(audio.testable_channels(replace(idle, session=stereo_session)))

    def test_ae7_surround_monitor_and_master(self):
        layout = ("FL", "FR", "FC", "LFE", "RL", "RR")
        parent, sink = deepcopy((device, analog))
        route = parent["info"]["params"]["Route"][0]
        route["name"] = "ae7-mint-speakers-51"
        gains = [1., .5, .25, .125, .5, .25]
        route["props"].update(channelMap=list(layout), channelVolumes=gains, mute=False)
        sink["info"]["props"]["audio.channels"] = 6
        fmt = dict(mediaSubtype="raw", format="S32LE", channels=6, rate=44100,
                   position=["FL", "FR", "RL", "RR", "FC", "LFE"])
        sink["info"]["params"] = {"Format": [fmt]}
        def observe():
            dump = json.dumps([parent, sink, defaults(entry(0, "sink", "creative"))])
            with patch.object(audio, "command", side_effect=lambda *args: dump if args[0] == "pw-dump" else "Volume: 1.00"), \
                    patch("shutil.which", return_value="/usr/bin/pw-record"):
                session = audio.observe_session(card, snapshot.card.pci)
            sample = ae7(mode="DSP", channels=6)
            return replace(sample, card=replace(sample.card, pcm=(44100, 6)), session=session)

        before = observe()
        self.assertEqual(before.session.monitor.channels, layout)
        self.assertEqual(before.session.monitor.rate, 44100)
        target = before.playback_target()
        self.assertTrue(target.volume)
        self.assertFalse(audio.can_balance(before, target))
        route["props"]["channelVolumes"] = [gain / 8 for gain in gains]
        after = observe()
        writer = MagicMock()
        token = audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset, token)
        with patch.object(audio, "observe", side_effect=[before, before, after]):
            _, error = audio.change_playback(target, percent=50)
        self.assertIsNone(error)
        self.assertEqual(writer.enqueue_mixer.call_args.kwargs["gains"], tuple(gain / 8 for gain in gains))
        writer.reset_mock()
        with patch.object(audio, "observe", side_effect=[before, after]):
            _, error = audio.change_playback(target, percent=50)
        self.assertTrue(error)
        writer.enqueue_mixer.assert_not_called()
        route["props"]["channelMap"] = ["FL", "FR"] * 3
        self.assertFalse(observe().playback_target().volume)
        fmt["position"] = ["FL", "FR"] * 3
        self.assertIsNone(observe().session.monitor)

    def observe(self, *metadata, extra=()):
        dump = json.dumps([device, analog, hdmi, mic, other_input, settings, *metadata, *extra])
        with patch.object(audio, "command", side_effect=lambda *args: dump if args[0] == "pw-dump" else "Volume: 0.80"):
            session = audio.observe_session(card, snapshot.card.pci)
        return replace(snapshot, session=session)

    def test_only_unique_core_sink_qualifies_for_a_rate(self):
        ae7 = entry(0, "sink", "creative")
        global_hdmi = entry(0, "sink", "HDMI")
        local_ae7 = entry(21, "sink", "creative")
        for entries, eligible in (
            ((ae7,), True), ((global_hdmi,), False), ((), False),
            ((local_ae7,), False), ((global_hdmi, local_ae7), False),
            ((local_ae7, global_hdmi), False), ((global_hdmi, ae7), False),
            ((entry(False, "sink", "creative"),), False), ((entry(0, "sink", 21),), False),
        ):
            with self.subTest(entries=entries):
                observed = self.observe(defaults(*entries))
                self.assertEqual(observed.playback_target() is not None, eligible)
                self.assertEqual(audio.playback_rate_plan(observed, Preference(96000)) is not None, eligible)

    def test_duplicate_metadata_or_node_name_refuses_target(self):
        ae7 = entry(0, "sink", "creative")
        self.assertIsNone(self.observe(defaults(ae7), defaults()).playback_target())
        duplicate = {"id": 44, "type": "Node", "info": {"props": {
            "media.class": "Audio/Sink", "node.name": "creative", "object.serial": 155,
        }}}
        self.assertIsNone(self.observe(defaults(ae7), extra=(duplicate,)).playback_target())

    def test_only_unique_core_source_selects_the_capture_source(self):
        creative = entry(0, "source", "creative-mic")
        usb = entry(0, "source", "usb-mic")
        local = entry(29, "source", "creative-mic")
        for entries, follows in (((creative,), True), ((usb,), False), ((), False),
                                 ((local,), False), ((usb, local), False), ((local, usb), False),
                                 ((creative, usb), False)):
            with self.subTest(entries=entries):
                observed = self.observe(defaults(*entries))
                self.assertEqual(observed.session.default_capture is not None, follows)

    def test_multiple_creative_cards_refuse_hardware_observation(self):
        with (patch.object(audio.boards, "find_cards", return_value=[card, card]),
              patch.object(audio, "observe_card") as alsa,
              patch.object(audio, "observe_session", return_value=None)):
            self.assertIsNone(audio.observe_audio().playback_target())
        alsa.assert_not_called()

    def test_ineligible_fresh_target_never_sends_after_a_default_change(self):
        qualified = self.observe(defaults(entry(0, "sink", "creative")))
        unqualified = self.observe(defaults(entry(0, "sink", "HDMI"), entry(21, "sink", "creative")))
        writer = AudioWriter()
        writer.write_clock = Mock()
        with patch.object(audio, "observe", return_value=unqualified):
            _, error = writer.run(audio.change_playback_rate, qualified.playback_target(), Preference(96000))
        self.assertIsNotNone(error)
        writer.write_clock.assert_not_called()

    def test_ambiguous_parent_or_serial_never_grants_a_route(self):
        for duplicate in (dict(device, id=99), {"id": 99, "type": "Node", "info": {
                "props": {"object.serial": 100, "node.name": "other"}}}):
            observed = self.observe(defaults(entry(0, "sink", "creative")), extra=(duplicate,))
            self.assertIsNone(observed.playback_target())

    def test_rate_compatibility_requires_known_driver(self):
        pref = Preference(96000, restore_at_start=True)
        for version in (None, "", "0.14.1junk", "0.14", "0.14.1~rc1", "0.14.1-other", "1.0.0", "0.12.9",
                        "0.13.1", "0.14.1-zxr", "0.15.0", "0.15.1", "0.15.1-zxr1", "0.15.2-rc1",
                        "0.15.3~rc2", "0.15.2+git", "0.15.3-zxr1", "0.15.2.1", "0.15.2\n"):
            with self.subTest(version=version):
                sample = replace(snapshot, card=replace(snapshot.card, driver=version))
                self.assertIsNone(sample.playback_target())
                self.assertIsNone(audio.playback_rate_plan(sample, pref))
                self.assertIsNone(audio.startup_rate_plan(sample, pref))
        for version in ("0.15.2", "0.15.10", "0.16.0"):
            sample = replace(snapshot, card=replace(snapshot.card, driver=version))
            self.assertIsNotNone(audio.startup_rate_plan(sample, pref))
        with patch.object(audio.ae9, "module_version", return_value="0.14.1"):
            self.assertFalse(audio.ae9.driver_at_least(0, 14, 1, version=None))
            self.assertTrue(audio.ae9.driver_at_least(0, 14, 1))

    def test_loss_then_same_index_requires_fresh_facts_and_generation(self):
        writer = AudioWriter()
        writer.generation = 10000
        writer.zxr_levels["old"] = 1
        fresh = replace(snapshot.card, pcm=(96000, 2))
        with (patch.object(writer, "begin_observation", side_effect=lambda env: writer.generation),
              patch.object(writer, "matches", return_value=True),
              patch.object(writer, "read_clock", side_effect=audio.WriteRefused("isolated")),
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio.boards, "find_cards", side_effect=[[card], [], [card], [card]]),
              patch.object(audio, "pci_address", return_value=snapshot.card.pci),
              patch.object(audio, "observe_session", return_value=snapshot.session),
              patch.object(audio, "observe_card", side_effect=[snapshot.card, fresh])):
            lost = writer.run(audio.observe)
            self.assertIsNone(lost.card)
            self.assertIsNone(lost.session)
            self.assertFalse(writer.zxr_levels)
            back = writer.run(audio.observe)
            self.assertNotEqual(back.generation, 10000)
            self.assertEqual(back.card.pcm, (96000, 2))

    def test_driver_comparison_cannot_replace_model_qualification(self):
        for value in ("0.14.1junk", "0.14.x", "14", "unknown", 14, "9" * 5000 + ".1"):
            self.assertFalse(audio.ae9.driver_at_least(0, 13, 1, version=value))
        for value in ("0.14.1-zxr", "v0.14.1", "0.14.1+git5"):
            self.assertTrue(audio.ae9.driver_at_least(0, 14, 1, version=value))
        for change in (dict(module="snd_hda_intel"), dict(key="ae9"), dict(key="zxr")):
            self.assertIsNone(audio.rate_card_key(replace(snapshot.card, **change)))
