# SPDX-License-Identifier: GPL-2.0-only
"""Playback continuity on the private test Core. Never run on a desktop server."""
from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from unittest.mock import patch

import numpy as np

import audio
import pipewire_native as native
from audio_writer import AudioWriter, Operation
from banc import Probe, RT, call, env, event, launch, obj, param, wait_socket
from rate_pipewire import configure_wp, wait_metadata
from recording_meter import meter_arguments


def source():
    # 80 ms markers, 20 ms analysis windows. Two tones encode the low
    # and high digits of a unique frame number, independently of gain.
    t = np.arange(3840) * (2 * np.pi * 50 / 48000)
    path = RT / "sequence.raw"
    with path.open("wb") as out:
        for i in range(750):
            marker = np.column_stack((np.sin((10 + i % 50) * t), np.sin((70 + i // 50) * t)))
            out.write((marker * 3500).astype("<i2").tobytes())
    return path


def decode(raw):
    samples = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    bins = np.abs(np.fft.rfft(samples, axis=0))
    left, right = bins.argmax(axis=0)
    peaks = bins.max(axis=0)
    if (10 <= left < 60 and 70 <= right < 85 and min(peaks) > 48000
            and np.all(peaks ** 2 > .75 * (bins ** 2).sum(axis=0))):
        return int(left - 10 + 50 * (right - 70))
    return None


def progressing(tags):
    values = [tag for tag in tags if tag is not None]
    return (len(values) >= 8 and all(a <= b <= a + 1 for a, b in zip(values, values[1:]))
            and values[-1] - values[0] >= 2)


def client(stack, args, *, on_exit=None):
    log = stack.enter_context((RT / (args[0] + ".log")).open("ab"))
    proc = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log)

    def close():
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=3)
        if on_exit:
            on_exit()
        proc.stdout.close()

    stack.callback(close)
    return proc


class Monitor:
    def __init__(self, stack, sink):
        _, serial = sink
        target = audio.PlaybackMonitor("private", serial, "fixture", 0, rate=48000)
        self.samples = []
        self.peaks = []
        self.bytes_read = 0
        self.proc = client(stack, meter_arguments(target), on_exit=lambda: self.thread.join(2))

        def consume():
            while raw := self.proc.stdout.read(3840):
                self.bytes_read += len(raw)
                if len(raw) != 3840:
                    break
                self.peaks.append(int(np.abs(np.frombuffer(raw, dtype="<i2")).max()))
                self.samples.append((time.monotonic_ns(), decode(raw)))

        self.thread = threading.Thread(target=consume, daemon=True)
        self.thread.start()

    def check(self, since, previous):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows = [(stamp, tag) for stamp, tag in self.samples if stamp >= since]
            tags = [tag for _, tag in rows[-16:]]
            if progressing(tags) and min(v for v in tags if v is not None) > previous:
                return rows, max(v for v in tags if v is not None)
            time.sleep(.025)
        raise AssertionError((self.proc.poll(), self.samples[-20:]))


def fixture(model, direct=False, phones=False):
    from test_ae9_dsp import sample
    from test_ae9_outputs import with_route
    from test_processing_modes import Driver
    from test_zxr import ZxrObservationTest

    if model == "zxr":
        case = ZxrObservationTest()
        try:
            case.setUp()
            case.configured()
            case.zxr5_identity()
            case.control(audio.SBX, audio.mixer.TYPE_BOOLEAN, False)
            case.active_plex_192()
            case.mint_route(direct, phones)
            case.pcm(int(not direct), "p")
            case.pcm(int(direct), "p", "format: S32_LE\nchannels: 2\nrate: 48000\n",
                     state="RUNNING\ntrigger_time: 12.30")
            case.graph[1]["info"]["state"] = "running"
            return case.observed()
        finally:
            case.doCleanups()
    port = "Casque" if phones else "Enceintes"
    if model == "ae9":
        base = sample(False)
        route = base.session.ae9_analog_route
        route = replace(route, output=port, routes=())
        return with_route(base, route, port)
    base = Driver("Direct" if direct else "DSP", 48000, expanded=True).observe()
    ports = (audio.OutputRoute(1, "ae7-mint-speakers-stereo", "Enceintes"),
             audio.OutputRoute(2, "ae7-mint-headphones", "Casque"))
    route = replace(base.session.playback_route, name=ports[phones].name, output=port,
                    routes=ports, active_index=ports[phones].index)
    card = replace(base.card, output=port, requested_output=port, pci_id="1102:0010", subsystem_id="1102:0081",
                   settings=dict(base.card.settings, output=audio.Setting(
                       "Headphones" if phones else "Speakers", ("Speakers", "Headphones"), True, False)))
    return replace(base, card=card, session=replace(base.session, playback_route=route))


def metadata(graph, name):
    items = [obj for obj in graph if obj.get("props", {}).get("metadata.name") == name
             and obj["type"].endswith(":Metadata")]
    if not items and name == "default":
        return {}
    item, = items
    return {entry["key"]: entry["value"] for entry in item["metadata"] if entry["subject"] == 0}


def links(graph, source, *, state="active"):
    ports = {row["id"]: row["info"]["props"].get("audio.channel")
             for row in graph if row["type"].endswith(":Port")}
    return sorted((info["input-node-id"], ports[info["output-port-id"]], ports[info["input-port-id"]])
                  for row in graph if row["type"].endswith(":Link")
                  for info in (row["info"],) if info["output-node-id"] == source
                  and (state is None or info["state"] == state))


def identity(row):
    return row["id"], row["info"]["props"]["object.serial"]


class Session:
    def __init__(self, stack, model, *, pinned=False):
        self.stack = stack
        self.model = model
        self.direct = False
        self.phones = False
        self.base = fixture(model)
        self.writer = AudioWriter()
        stack.callback(self.writer.close)
        self.generation = self.writer.begin_observation(env)
        card = self.base.card
        if model == "ae9":
            self.writer.check_card_identity((model, card.alsa, 0, card.pci, card.module_build_id, card.driver,
                                             card.module_srcversion, card.pci_id, card.subsystem_id, True))
        self.hub = Probe(stack, "hub")
        self.device = self.hub.create("device", "private-device")
        route = self.base.session.ae9_analog_route or self.base.session.playback_route
        for key, index in (("Route", route.active_index), ("Profile", route.profile)):
            call("pw-cli", "set-param", str(self.device[0]), key, f"{{ index: {index} }}")
        self.confirm_device(route)
        self.sink_name = "analog"
        self.sink = self.hub.create("node", self.sink_name)
        self.monitor = Monitor(stack, self.sink)
        props = "target.object=analog node.dont-fallback=true node.linger=true node.dont-move=true" if pinned else ""
        self.player = client(stack, ["pw-play", "--raw", "--rate", "48000", "--format", "s16",
                                     "--channels", "2", "-P", "{ node.name=continuity " + props + " }", str(source())])
        self.marker = -1
        self.stream = None
        self.previous_monitor = self.monitor
        self.confirm_device(route)
        self.check("start", time.monotonic_ns())

    def confirm_device(self, route):
        # The fixture describes the intended profile. Read the device itself
        # and its owner, independently of the simulated card snapshot.
        device = obj(self.device[0])
        params = device["info"]["params"]
        actual = (params["Profile"][0]["index"], params["Route"][0]["index"])
        owner = self.hub.send("query", "private-device")
        expected = (route.profile, route.active_index)
        if self.model == "zxr" and self.direct:
            # The simulated Direct port is inferred from the profile. The
            # private device retains the last explicitly written DSP route.
            expected = (route.profile, int(self.phones))
        if (identity(device) != self.device or actual != expected
                or tuple(map(int, owner.split()[1:3])) != expected):
            raise AssertionError((self.device, expected, actual, owner, (RT / "hub.log").read_text()[-1500:]))
        event("device-confirmed", device=self.device, profile=actual[0], route=actual[1])

    def graph(self):
        graph = json.loads(call("pw-dump").stdout)
        stream, = [row for row in graph if row.get("info", {}).get("props", {}).get("node.name") == "continuity"]
        sink, = [row for row in graph if row["id"] == self.sink[0]]
        assert identity(sink) == self.sink
        if self.stream is None:
            self.stream = identity(stream)
        assert self.player.poll() is None and self.stream == identity(stream)
        return graph, stream, sink

    def check(self, name, since):
        rows, marker = self.monitor.check(since, self.marker)
        graph, stream, sink = self.graph()
        outgoing = links(graph, stream["id"])
        observed = links(graph, sink["id"])
        default = metadata(graph, "default")["default.audio.sink"]["name"]
        # Delivery timestamps include recorder buffering and, after a profile
        # change, monitor creation. They do not measure silence at a DAC.
        segment = [r for r in self.previous_monitor.samples if r[0] >= self.previous_end] if self.marker >= 0 else []
        if self.previous_monitor is not self.monitor:
            segment += list(self.monitor.samples)
        valid = sorted(stamp for stamp, value in segment if value is not None)
        gap = max((b-a for a,b in zip(valid, valid[1:])), default=0) / 1e6
        gains = []
        for obj in (stream, sink):
            props = obj["info"]["params"]["Props"][0]
            gains.append((props["mute"], props["channelVolumes"]))
        if self.marker < 0:
            self.initial_gains = gains
        assert gains == self.initial_gains
        event(name, model=self.model, gains=gains, player=self.stream, pid=self.player.pid, destination=self.sink,
              max_delivery_gap_ms=gap, transition=segment,
              default=default, links=outgoing, monitor=observed, format=sink["info"]["params"]["Format"],
              clock=metadata(graph, "settings"), start=since, samples=rows)
        assert default == self.sink_name
        assert outgoing == [(self.sink[0], ch, ch) for ch in ("FL", "FR")]
        assert len(observed) == 2 and observed == [(observed[0][0], ch, ch) for ch in ("FL", "FR")]
        reader, = [r for r in graph if r["id"] == observed[0][0]]
        assert reader["info"]["props"]["openblaster.meter"]
        assert stream["info"]["state"] == sink["info"]["state"] == "running"
        if self.model == "zxr":
            fresh = self.observe()
            assert fresh.card.pcm_endpoint == ("pcm1p" if self.direct else "pcm0p")
            if self.direct:
                assert fresh.session.playback_route.output == audio.RCA_DIRECT
        self.marker = marker
        self.previous_end = rows[-1][0]
        self.previous_monitor = self.monitor

    def observe(self):
        graph, stream, sink = self.graph()
        session, card = self.base.session, self.base.card
        route = session.ae9_analog_route or session.playback_route
        route = replace(route, device_id=self.device[0], device_serial=self.device[1],
                        node_id=self.sink[0], serial=self.sink[1])
        clock = audio.rates.graph_clock(metadata(graph, "settings"))
        formats = sink["info"]["params"].get("Format", [])
        rate = formats[0]["rate"] if formats else None
        active = links(graph, stream["id"]) == [(self.sink[0], ch, ch) for ch in ("FL", "FR")]
        pcm = int(self.direct and self.model == "zxr")
        app = audio.PlaybackApplication("Continuity", self.sink_name if active else "", 48000, None,
                                        serial=self.stream[1],
                                        sink_nodes=(self.sink[0],) if active else (),
                                        running=stream["info"]["state"] == "running", channels=("FL", "FR"))
        # The null sink negotiates F32P. Model the driver's integer PCM
        # only while the matching sink actually runs with a stereo link.
        running = bool(active and rate and sink["info"]["state"] == "running")
        card = replace(card, pcm=(rate, 2) if running else None, pcm_format="S32_LE" if running else None,
                       pcm_started=card.pcm_started if running else None, pcm_released=not running,
                       pcm_endpoint=f"pcm{pcm}p" if running else None,
                       ae9_running_pcms=frozenset({"pcm0p"} if running and self.model == "ae9" else ()))
        mon = audio.PlaybackMonitor(card.pci, route.serial, route.name, route.profile, self.generation, rate=rate)
        default = metadata(graph, "default").get("default.audio.sink", {}).get("name")
        session = replace(session, applications=(app,) if active or app.running else (),
                          playback_active=active, monitor=mon,
                          analog_node=route.node_id, analog_sink=self.sink_name, channels=2,
                          default_sink=default,
                          default_output="analogique" if default == self.sink_name else None, analog_pcm=str(pcm), wireplumber_seen=True,
                          graph_clock=clock, graph_rate=rate, node_rate=rate, node_format="S32LE")
        if self.model == "ae9":
            session = replace(session, ae9_analog_route=route, ae9_device=(*self.device, route.profile, route.profile_name),
                              ae9_defaults=((self.sink_name,), ("mic",), ("mic",)))
        else:
            session = replace(session, playback_route=route)
            if self.model == "zxr":
                session = replace(session, zxr_device=(*self.device, route.profile),
                                  zxr_playback_nodes=frozenset({self.stream[1]}),
                                  zxr_linked_streams=(self.stream[1],) if active else ())
        snap = replace(self.base, card=card, session=session, generation=self.generation,
                       core_generation=self.writer.core_generation, clock_owner=self.writer.clock_owner,
                       rate_policy=audio.rates.policy_for(audio.rate_card_key(card)) if self.model == "zxr" else None)
        target = snap.playback_target()
        if not target or (self.model == "zxr" and not (
                audio.zxr_rate_ready(snap) or audio.zxr_direct_clock_ready(snap))):
            return replace(snap, clock_observation=None)
        return replace(snap, clock_observation=self.writer.read_clock(target))

    def settled_route(self, operation):
        # A replacement sink may already play while WirePlumber is still
        # publishing route events. Wait before requesting a new switch.
        before = self.observe()
        route = before.playback_target().route
        deadline = time.monotonic() + 2
        scope = "output" if self.model == "ae9" else None
        with self.writer.bound(self.generation, *self.sink, *self.device, ae9_scope=scope) as connection:
            revision = self.writer.watch_route(connection, operation)
            while time.monotonic() < deadline:
                current = self.writer.wait_route_event(connection, revision)
                if current == revision:
                    break
                event("route-event", serial=self.sink[1], previous=revision, current=current)
                revision = current
            else:
                raise AssertionError("Route events did not settle")
        fresh = self.observe()
        basis = audio.ae9_switch_basis if self.model == "ae9" else audio.mint_context
        assert basis(fresh) == basis(before)
        if self.model == "zxr":
            assert fresh.session.zxr_linked_streams == (self.stream[1],)
        self.confirm_device(route)
        return fresh

    def switch(self, value, destination="analog", *, on_drop=None):
        mode = value in ("DSP", "Direct")
        profile = mode and self.model == "zxr"
        if profile:
            before = self.settled_route(Operation.PROFILE)
        elif not mode:
            before = self.settled_route(Operation.AE9_ROUTE if self.model == "ae9" else Operation.ROUTE)
        else:
            before = self.observe()
        target = before.playback_target()
        event("switch", model=self.model, value=value, mode=audio.requested_processing(before.card),
              outputs=audio.choices_for(before, "output"), route=str(target.route), pcm=before.card.pcm)
        if self.model == "ae9" and not mode:
            # One ACP port since 0.15.0. Only the simulated ALSA selection changes.
            def select(sample, bound, key, requested, basis):
                assert bound == target and key == "output" and requested == value
                assert basis == audio.ae9_switch_basis(sample)
                self.phones = requested == "Casque"
                self.base = fixture("ae9", phones=self.phones)
                return self.observe(), None

            with patch.object(audio, "change_ae9_scalar", side_effect=select):
                after, error = self.writer.run(audio.change_setting, target, setting="output",
                                               value=value, mint_expected=audio.ae9_switch_basis(before))
            assert not error, error
            self.confirm_device(target.route)
        elif profile or not mode:
            expected = (target.route.alternate_profile if profile else
                        next(p.index for p in target.route.routes if p.output == value))
            kind = "Profile" if profile else "Route"
            assert param(self.device[0], kind)[0]["index"] != expected

            def readback():
                if param(self.device[0], kind)[0]["index"] == expected:
                    if profile and self.direct != (value == "Direct"):
                        self.direct = value == "Direct"
                        self.base = fixture(self.model, self.direct)
                        self.hub.send("drop", self.sink_name)
                        if on_drop:
                            on_drop()
                        self.sink_name = destination
                        self.sink = self.hub.create("node", self.sink_name)
                        self.monitor = Monitor(self.stack, self.sink)
                        assert self.sink[1] != target.route.serial
                    elif not profile and self.phones != (value == "Casque"):
                        self.phones = value == "Casque"
                        self.base = fixture(self.model, phones=self.phones)
                fresh = self.observe()
                event("route-read", stamp=time.monotonic_ns(), serial=self.sink[1], default=fresh.session.default_sink,
                      profile=param(self.device[0], "Profile")[0]["index"], linked=fresh.session.zxr_linked_streams,
                      nodes=sorted(fresh.session.zxr_playback_nodes or ()),
                      applications=[a.serial for a in fresh.session.applications],
                      pcm=fresh.card.pcm_endpoint, active=fresh.session.playback_active)
                return fresh

            basis = audio.ae9_switch_basis(before) if self.model == "ae9" else audio.mint_context(before)
            with patch.object(audio, "observe", side_effect=readback):
                after, error = self.writer.run(
                    audio.change_setting, target, setting="processed_mode" if value == "DSP" else "output",
                    value=audio.RCA_DIRECT if value == "Direct" else value, mint_expected=basis)
            if destination == "absent":
                assert error and "Flux de lecture" in error, error
            else:
                assert not error, error
            assert param(self.device[0], kind)[0]["index"] == expected
        else:
            def alsa(bound, key, requested, sample):
                assert bound == target and key == "direct" and requested == (value == "Direct")
                self.direct = requested
                self.base = fixture("ae7", requested)
                return True

            def scalar(sample, bound, key, requested, basis):
                assert bound == target and key == "direct" and requested == (value == "Direct")
                self.direct = requested
                card = self.base.card
                settings = dict(card.settings, direct=replace(card.settings[key], value=requested))
                self.base = replace(self.base, card=replace(card, settings=settings))
                return self.observe(), None

            basis = audio.ae9_processing_basis(before, value) if self.model == "ae9" else None
            with (patch.object(audio, "set_alsa_setting", side_effect=alsa),
                  patch.object(audio, "change_ae9_scalar", side_effect=scalar)):
                after, error = self.writer.run(audio.change_processing, target, value, mint_expected=basis)
        event("switched", stamp=time.monotonic_ns(), message=error, mode=audio.requested_processing(after.card),
              port=after.card.requested_output, pcm=after.card.pcm_endpoint, route=str(after.playback_target().route))
        if not profile and mode:
            assert not error or (self.model == "ae7" and value == "Direct" and "DAC" in error), error
        if profile and destination == "late":
            assert after.card.pcm and after.session.zxr_linked_streams == (self.stream[1],)
        assert (audio.requested_processing(after.card) if mode else after.card.requested_output) == value
        assert after.playback_target() == self.observe().playback_target()
        if profile:
            try:
                with self.writer.bound(self.generation, target.route.node_id, target.route.serial, *self.device):
                    raise AssertionError("Replaced node accepted")
            except audio.WriteRefused as refused:
                event("stale-refused", old=target.route.serial, new=self.sink[1], reason=str(refused))

    def failed_profile(self):
        before = self.observe()
        target = before.playback_target()
        with patch.object(self.writer, "enqueue", side_effect=audio.WriteRefused("injected")) as write:
            after, error = self.writer.run(audio.change_setting, target, setting="output",
                                           value=audio.RCA_DIRECT, mint_expected=audio.mint_context(before))
        event("failed-profile", error=error, attempts=write.call_count, serial=self.sink[1])
        write.assert_called_once()
        assert error == "injected" and after.playback_target() == target
        assert param(self.device[0], "Profile")[0]["index"] == target.route.profile
        self.check("unchanged", time.monotonic_ns())

    def rate(self, rate, quantum):
        before = self.observe()
        choice = audio.rates.Preference(rate, quantum, self.model == "zxr")
        consent = audio.rate_consent(before, choice)
        event("request", model=self.model, preference=str(choice), consent=str(consent.plan),
              clock=str(before.clock_observation), pcm=before.card.pcm)
        assert consent.plan is not None, consent
        after, error = self.writer.run(audio.change_playback_rate, before.playback_target(), choice,
                                       approved_plan=consent)
        event("readback", error=error, clock=str(after.clock_observation), pcm=after.card.pcm)
        assert after.clock_observation[1] == consent.plan and not error, error
        assert after.card.pcm == (consent.plan.rate, 2) and after.session.node_rate == consent.plan.rate


def pinned_control(bench):
    # This player is pinned from startup, on a different destination.
    # Its file contains 1.2 s of zeros, 1.2 s of one repeated marker, then
    # a progressing sequence. No pause, seek or gain command is involved.
    sink = bench.hub.create("node", "pinned")
    monitor = Monitor(bench.stack, sink)
    track = RT / "control.raw"
    raw = (RT / "sequence.raw").read_bytes()
    track.write_bytes(bytes(15 * 15360) + raw[:15360] * 15 + raw)
    player = client(bench.stack, ["pw-play", "--raw", "--rate", "48000", "--format", "s16",
                                  "--channels", "2", "--target", str(sink[1]), "-P",
                                  "{ node.name=witness node.dont-fallback=true node.dont-move=true }", str(track)])

    def verify(name, previous, quantum):
        graph, _, _ = bench.graph()
        node, = [r for r in graph if r.get("info", {}).get("props", {}).get("node.name") == "witness"]
        destination, = [r for r in graph if r["id"] == sink[0]]
        actual = links(graph, node["id"])
        clock = metadata(graph, "settings")
        event(name, stream=identity(node), destination=identity(destination), links=actual,
              clock=clock, samples=monitor.samples[-16:], peaks=monitor.peaks[-16:])
        assert player.poll() is None and (previous is None or identity(node) == previous)
        assert identity(destination) == sink and actual == [(sink[0], ch, ch) for ch in ("FL", "FR")]
        assert node["info"]["state"] == destination["info"]["state"] == "running"
        assert int(clock["clock.force-quantum"]) == quantum
        return identity(node)

    before = bench.observe()
    assert audio.rate_consent(before, audio.rates.Preference(48000, 512)).plan is None
    deadline = time.monotonic() + 2
    while len(monitor.samples) < 4 and time.monotonic() < deadline:
        time.sleep(.02)
    initial = verify("pin-start", None, 0)
    # AE-9 rejects a manual quantum. Simulate an independent session policy.
    call("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "512")
    bench.check("external-quantum", time.monotonic_ns())
    pinned = initial
    for name, count, tag in (("silent", 30, None), ("frozen", 95, 0)):
        deadline = time.monotonic() + 4
        while len(monitor.samples) < count and time.monotonic() < deadline:
            time.sleep(.02)
        pinned = verify(name, pinned, 512)
        tags = [value for _, value in monitor.samples[-16:]]
        assert len(tags) == 16 and set(tags) == {tag} and not progressing(tags)
        assert (max(monitor.peaks[-16:]) <= 2) == (tag is None)
    monitor.check(time.monotonic_ns(), 0)
    call("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0")
    bench.check("external-release", time.monotonic_ns())
    verify("moving", pinned, 0)
    return lambda: verify("still-pinned", pinned, 0)


def two_outputs(bench, pinned):
    """Expose fallback between two successful profile reads, even if the final route is right."""
    call("pw-cli", "create-node", "adapter",
         "{ factory.name=support.null-audio-sink node.name=other media.class=Audio/Sink "
         "priority.session=-100 object.linger=true audio.position=[ FL FR ] }")
    reader = native.GraphReader(env, journal=native.JournalPolicy(300 * 10**9, 2 * 1024 * 1024, 4096))
    bench.stack.callback(reader.close)
    graph, stream, _ = bench.graph()
    other, = [identity(row) for row in graph if row.get("info", {}).get("props", {}).get("node.name") == "other"]
    assert reader.read(2) not in (None, native.PENDING)
    assert not reader.events()[1]  # Start at the inventory barrier, before either profile request.
    assert links(graph, stream["id"]) == [(bench.sink[0], ch, ch) for ch in ("FL", "FR")]

    def gap():
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            view = json.loads(call("pw-dump").stdout)
            default = metadata(view, "default").get("default.audio.sink", {}).get("name")
            outgoing = links(view, bench.stream[0])
            if default == "other" and outgoing == expected:
                assert identity(next(row for row in view if row["id"] == bench.stream[0])) == bench.stream
                event("profile-gap", player=bench.stream, other=other, default=default, links=outgoing)
                return
            time.sleep(.02)
        raise AssertionError((default, outgoing, expected))

    expected = [] if pinned else [(other[0], ch, ch) for ch in ("FL", "FR")]
    for mode in ("Direct", "DSP"):
        old = bench.sink
        # A player can wait for a stable name, not infer a different profile's name.
        destination = "analog" if pinned or mode == "DSP" else "direct"
        with patch.object(bench.writer, "enqueue", wraps=bench.writer.enqueue) as enqueue:
            bench.switch(mode, destination, on_drop=gap)
        enqueue.assert_called_once()
        bench.check(mode, time.monotonic_ns())
        assert reader.read(2) not in (None, native.PENDING)
        rows, lost = reader.events()
        assert rows and not lost and not reader.status().flags & (native.INCOMPLETE | native.FAILED)
        assert [e.sequence for e in rows] == list(range(rows[0].sequence, rows[-1].sequence + 1))
        active = []
        previous = set()
        for e in rows:
            if e.kind != native.KIND_LINK or e.change not in (native.CHANGE_STATE, native.CHANGE_REMOVED):
                continue
            assert e.serial and all(e.peer_serial)
            if e.peer_serial[0] != bench.stream[1]:
                continue
            event("player-link", sequence=e.sequence, time_ns=e.time_ns, player=bench.stream,
                  link=e.serial, sink=e.peer_serial[1], before=e.before[0], after=e.after[0], flags=e.flags)
            if e.flags & native.KNOWN_AFTER and e.after[0] == native.LINK_ACTIVE:
                assert e.serial not in previous
                previous.add(e.serial)
                active.append(e.peer_serial[1])
        # The initial pair belongs to the inventory, only transitions are journaled.
        path = ([] if pinned else [other[1]]) + [bench.sink[1]]
        event("two-outputs", mode=mode, pinned=pinned, player=bench.stream, old=old,
              fallback=other, replacement=bench.sink, active=active, lost=lost)
        assert active == [serial for serial in path for _ in range(2)]


def delay_policy():
    # Only the disposable WirePlumber sees this fault injection. Keep the
    # default, profile and monitor observable even when playback cannot link.
    env["XDG_DATA_HOME"] = str(RT / "data")
    script = RT / "data/wireplumber/scripts/continuity.lua"
    script.parent.mkdir(parents=True)
    script.write_text("""
local utils = require ("linking-utils")
local ready, timer = false, nil
SimpleEventHook {
  name = "test/continuity",
  after = "linking/prepare-link",
  before = "linking/link-target",
  interests = { EventInterest { Constraint { "event.type", "=", "select-target" } } },
  execute = function (event)
    local source, om, si, props, flags, target = utils:unwrap_select_target_event (event)
    if not target or props["node.name"] ~= "continuity" then return end
    local name = target.properties["node.name"]
    if name == "absent" then
      event:stop_processing ()
    elseif name == "late" and not ready then
      event:stop_processing ()
      if not timer then
        timer = Core.timeout_add (1200, function ()
          ready = true
          source:call ("schedule-rescan", "linking")
        end)
      end
    end
  end
}:register ()
""")
    (RT / "config/wireplumber/wireplumber.conf.d/98-delay.conf").write_text(
        "wireplumber.components = [ { name = continuity.lua, type = script/lua, provides = test.delay } ]\n"
        "wireplumber.profiles = { main = { test.delay = required } }\n")


def delayed_links(bench, returning):
    # Profile confirmation and link recovery must not depend on a new meter.
    if not returning:
        bench.rate(0, 512)
        bench.check("owned-limit", time.monotonic_ns())
        before = bench.observe()
        assert audio.zxr_auto_direct_release(before)
    for name in ("late", "absent"):
        if returning:
            bench.switch("Direct")
            bench.check("Direct", time.monotonic_ns())
        start = time.monotonic_ns()
        with (patch(__name__ + ".Monitor", return_value=None),
              patch.object(bench.writer, "enqueue", wraps=bench.writer.enqueue) as enqueue,
              patch.object(bench.writer, "write_clock", wraps=bench.writer.write_clock) as clock):
            bench.switch("DSP" if returning else "Direct", destination=name)
        enqueue.assert_called_once()
        graph, stream, sink = bench.graph()
        fresh = bench.observe()
        assert not links(graph, sink["id"]) and bench.monitor is None
        assert metadata(graph, "default")["default.audio.sink"]["name"] == name
        event("no-monitor", sink=name, player=bench.stream, destination=bench.sink, start=start,
              stamp=time.monotonic_ns(), links=links(graph, stream["id"]), state=sink["info"]["state"],
              pcm=fresh.card.pcm_endpoint, clock=str(fresh.clock_observation), writes=clock.call_count)
        if name == "late" and not returning:
            clock.assert_called_once()
            assert clock.call_args.args[2:] == ("rate", 0)
            assert fresh.clock_observation == (before.clock_observation[0] + 1, audio.rates.RatePlan(0, 512))
            assert fresh.rate_policy == before.rate_policy
        else:
            clock.assert_not_called()
        if name == "late":
            assert time.monotonic_ns() - start >= 1_200_000_000
            assert fresh.session.zxr_linked_streams == (bench.stream[1],) and fresh.card.pcm
            bench.monitor = Monitor(bench.stack, bench.sink)
            bench.check("late-policy", time.monotonic_ns())
            if not returning:
                bench.switch("DSP")
                bench.check("DSP-return", time.monotonic_ns())
        else:
            assert fresh.session.zxr_playback_nodes == {bench.stream[1]}
            assert not fresh.session.applications
            assert time.monotonic_ns() - start >= 4_000_000_000
            assert not links(graph, stream["id"], state=None) and not fresh.card.pcm
            # Close the reader before checking the byte count, including a partial final block.
            with ExitStack() as capture:
                reader = Monitor(capture, bench.sink)
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    graph, stream, sink = bench.graph()
                    assert not links(graph, stream["id"], state=None)
                    assert metadata(graph, "default")["default.audio.sink"]["name"] == name
                    time.sleep(.05)
                assert reader.proc.poll() is None and reader.thread.is_alive()
                assert sink["info"]["state"] == "suspended"
                # Passive capture connects to the idle sink without waking it.
                observed = links(graph, sink["id"], state="paused")
                assert len(observed) == 2 and observed == [(observed[0][0], ch, ch) for ch in ("FL", "FR")]
                meter, = [row for row in graph if row["id"] == observed[0][0]]
                assert meter["info"]["props"]["openblaster.meter"]
                assert not links(graph, sink["id"])
            assert not reader.thread.is_alive()
            assert not reader.samples and not reader.peaks and reader.bytes_read == 0
            event("no-resumption", player=bench.stream, sink=bench.sink, state=sink["info"]["state"],
                  links=links(graph, stream["id"], state=None), paused_monitor=observed,
                  bytes_read=reader.bytes_read, samples=reader.samples, peak=max(reader.peaks, default=0))


def main():
    if not __debug__:
        raise RuntimeError("The continuity bench requires Python assertions")
    if Path("/dev/snd").exists() or Path("/run/user").exists():
        raise RuntimeError("Private test root required: /dev/snd and /run/user must be absent")
    if not str(RT).startswith("/tmp/open-blaster-lot1a."):
        raise RuntimeError("Private test root required: unexpected runtime path")
    if (Path.cwd() != Path("/app") or os.environ.get("HOME") != str(RT.parent)
            or not os.environ.get("OPENBLASTER_TEST_RECEIPT") or not os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        raise RuntimeError("Use the isolated Meson runner")
    env["PIPEWIRE_DEBUG"] = "1"
    configure_wp()
    conf = RT / "config/pipewire/pipewire.conf.d"
    conf.mkdir(parents=True)
    (conf / "test.conf").write_text("context.properties = { default.clock.allowed-rates = [ 48000 96000 192000 ] }\n")
    for case in ("ae7", "ae9", "zxr", "fallback", "pinned", "delayed", "return"):
        model = case if case in ("ae7", "ae9") else "zxr"
        with ExitStack() as stack, patch.dict(os.environ, XDG_CONFIG_HOME=env["XDG_CONFIG_HOME"]):
            if case == "delayed":
                delay_policy()
            launch(stack, "pipewire", "core")
            wait_socket("pipewire-0")
            launch(stack, "wireplumber", "wp")
            wait_metadata("default")
            bench = Session(stack, model, pinned=case == "pinned")
            with patch.object(audio, "observe", side_effect=bench.observe):
                if case in ("fallback", "pinned"):
                    two_outputs(bench, case == "pinned")
                    continue
                if case in ("delayed", "return"):
                    delayed_links(bench, case == "return")
                    continue
                if model == "ae9":
                    verify_pin = pinned_control(bench)
                for rate, quantum in ((48000, 512), (48000, 1024), (96000, 1024), (96000, 512), (48000, 0)):
                    if model == "ae9":
                        if quantum == 1024:
                            continue
                        quantum = 0
                    bench.rate(rate, quantum)
                    bench.check("rate", time.monotonic_ns())
                for value in ("Direct", "DSP", "Casque", "Enceintes"):
                    bench.switch(value)
                    bench.check(value, time.monotonic_ns())
                if model == "ae9":
                    verify_pin()
                if model == "zxr":
                    bench.failed_profile()


if __name__ == "__main__":
    main()
