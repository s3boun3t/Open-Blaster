# SPDX-License-Identifier: GPL-2.0-only
"""Exercise consent and metadata topology on an isolated PipeWire server."""
from contextlib import ExitStack
import ctypes as C
from dataclasses import replace
import errno
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import audio
from audio_writer import AudioWriter, WriteRefused
from audio_observer import GraphMonitor, relevant
from audio_core.link_history import LinkHistory
from banc import Probe, call, env, launch, wait_socket
from mixer_pipewire import refuse
import pipewire_native
from rate_pipewire import configure_wp, set_default, target_for, wait_metadata
from rate_preferences import ClockOwnership, RatePlan
from test_rate_preferences import ae7


def set_clock(key, value):
    call("pw-metadata", "-n", "settings", "0", f"clock.force-{key}", str(value))


def snapshot(writer, target):
    _, plan = writer.read_clock(target)
    sample = ae7(forced_rate=plan.rate, forced_quantum=plan.quantum)
    return replace(sample, generation=target.generation,
                   session=replace(sample.session, playback_route=target.route))


def verify_partial(writer, target):
    before = writer.read_clock(target)
    initial = snapshot(writer, target)
    real_write = writer.write_clock

    def interrupt(*args, **kwargs):
        state = real_write(*args, **kwargs)
        writer.stop_admission()
        return state

    with (patch.object(audio, "observe", side_effect=lambda: snapshot(writer, target)),
          patch.object(writer, "write_clock", side_effect=interrupt)):
        refuse(lambda: writer.run(audio.apply_rate_plan, target, initial, before,
                                  RatePlan(192000, 1024), mode="Direct"))
    assert writer.clock_owner.observation[1] == RatePlan(0, 1024)
    writer.close()

    fresh = AudioWriter()
    try:
        target = replace(target, generation=fresh.begin_observation(env))
        recovered = snapshot(fresh, target)
        assert fresh.clock_owner is None
        refuse(lambda: fresh.run(audio.admit_rate_change, target, recovered))
        assert fresh.read_clock(target)[1] == RatePlan(0, 1024)
        print("Fermeture entre les clés puis relance : couple 0/1024 préservé et signalé comme externe.")
    finally:
        fresh.close()


def exported(stack, executable, name):
    process = subprocess.Popen([executable, name], env=env, stderr=subprocess.DEVNULL)

    def stop():
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)

    stack.callback(stop)
    return process


def verify_duplicate_and_settings(stack, writer, target, executable):
    original = wait_metadata("settings")[0]
    with ExitStack() as duplicate:
        exported(duplicate, executable, "default")
        wait_metadata("default", 2)
        generation = writer.begin_observation(env)
        assert generation != target.generation
        target = replace(target, generation=generation)
        expected = writer.read_clock(target)
        refuse(lambda: writer.write_clock(target, expected, "rate", 192000, validate=lambda: None))
        assert writer.begin_observation(env) == generation
    wait_metadata("default")
    target = replace(target, generation=writer.begin_observation(env))
    assert target.generation != generation
    print("Deux objets default simultanés : refus stable. Retrait du doublon : nouvelle génération.")

    exported(stack, executable, "settings")
    _, replacement = wait_metadata("settings", 2)
    duplicate_generation = writer.begin_observation(env)
    refuse(lambda: writer.read_clock(replace(target, generation=duplicate_generation)))
    assert writer.begin_observation(env) == duplicate_generation
    call("pw-cli", "destroy", str(original))
    assert wait_metadata("settings") == (replacement,)
    new_generation = writer.begin_observation(env)
    assert new_generation not in (target.generation, duplicate_generation)
    renewed = replace(target, generation=new_generation)
    expected = writer.read_clock(renewed)
    assert expected[1] == RatePlan(0, 0)
    result = writer.write_clock(renewed, expected, "rate", 96000, validate=lambda: None)
    if result[1] != RatePlan(96000, 0):
        # This replacement is exported by another client, which echoes
        # the property after the server has handled the send barrier.
        for _ in range(40):
            time.sleep(.025)
            result = writer.read_clock(renewed)
            if result[1] == RatePlan(96000, 0):
                break
    assert result[1] == RatePlan(96000, 0), result
    print("Remplacement de settings seul, même Core : refus de l’ambiguïté puis écriture sur la nouvelle génération.")

    set_clock("rate", 0)
    for _ in range(40):
        if writer.read_clock(renewed)[1] == RatePlan(0, 0):
            break
        time.sleep(.025)
    assert writer.read_clock(renewed)[1] == RatePlan(0, 0)
    return renewed


def verify_close_while_opening():
    writer = AudioWriter()
    initial = writer.begin_observation(env)
    assert initial
    writer.close()
    native_open = writer.lib.ob_pw_open

    def interrupt(fd):
        connection = native_open(fd)
        assert connection
        writer.stop_admission()
        return connection

    with patch.object(writer.lib, "ob_pw_open", side_effect=interrupt):
        assert writer.begin_observation(env) is None
    assert writer.connection is None and writer.generation is None
    print("Fermeture pendant la reconstruction : nouvelle connexion libérée, aucune génération publiée.")


def verify_isolated_inventory(probe):
    """Without a writer, repeated reads must not load a new context in-process."""
    ident, _ = probe.create("node", "isolated-node")
    token = audio.READ_ENV.set(env)
    try:
        with patch.object(pipewire_native, "fresh_inventory", side_effect=AssertionError("native context")):
            for index in range(80):
                if index == 40:
                    probe.send("drop", "isolated-node")
                rows = audio.fresh_objects()
                assert rows and any(obj["id"] == ident and
                                    (obj.get("info") or {}).get("props", {}).get("node.name") == "isolated-node"
                                    for obj in rows) == (index < 40)
    finally:
        audio.READ_ENV.reset(token)
    print("80 inventaires isolés par pw-dump, retrait visible à la lecture suivante, aucun Core natif ouvert.")


def verify_inventory():
    """The direct reader and pw-dump must give the decoder the same facts."""
    def comparable(rows):
        facts = {}
        for obj in rows:
            info = obj.get("info") or {}
            # Every reader is itself a client. Ports are read without formats.
            if relevant(obj) and not obj["type"].endswith(":Client"):
                facts[obj["id"]] = (
                    obj["type"], obj.get("permissions"), obj.get("props"), info.get("props"), info.get("state"),
                    {name: values for name, values in (info.get("params") or {}).items()
                     if values and name in ("Props", "Format", "Route", "EnumRoute", "Profile", "EnumProfile")
                     and not obj["type"].endswith(":Port")},
                    sorted(json.dumps(entry, sort_keys=True) for entry in obj.get("metadata") or []))
        return facts

    def descriptors():
        links = []
        for name in os.listdir("/proc/self/fd"):
            try:
                links.append(os.readlink(f"/proc/self/fd/{name}"))
            except FileNotFoundError:
                pass  # The descriptor that listed the directory.
        # Fontconfig may still be scanning its directories in the background.
        return sorted(link for link in links if not link.startswith("/usr/"))

    def dump():
        return comparable(json.loads(subprocess.run(
            ["pw-dump"], env=env, capture_output=True, text=True, check=True, timeout=3).stdout))

    for _ in range(20):
        before, direct, after = dump(), comparable(pipewire_native.fresh_inventory(env)), dump()
        if before == after:
            break
        time.sleep(.05)
    assert before == after and len(direct) >= 5, "Private graph did not settle"
    assert direct == before, {ident: (before.get(ident), direct.get(ident)) for ident in before.keys() | direct.keys()
                              if before.get(ident) != direct.get(ident)}
    with patch.object(pipewire_native, "full_access", return_value=False):
        try:
            pipewire_native.fresh_inventory(env)
        except PermissionError:
            pass
        else:
            raise AssertionError("Restricted client accepted")
        monitor = GraphMonitor()
        try:
            for _ in range(60):
                if monitor.poll(env, time.monotonic()) is not None:
                    break
                time.sleep(.025)
            assert monitor.process and not monitor.reader, "Restricted monitor did not use pw-dump"
        finally:
            monitor.close()
    held = descriptors()
    for _ in range(30):
        pipewire_native.fresh_inventory(env)
    after = descriptors()
    assert after == held, f"Inventory leaked a descriptor: {held} -> {after}"
    print(f"Inventaire direct : {len(direct)} objets identiques à pw-dump, accès restreint refusé, "
          "30 lectures sans fuite.")


def verify_worker_barriers(core, target, probe, stack):
    """Real worker, graph and clock transport, with a synthetic AE-7 readback."""
    sample = ae7(forced_rate=48000)
    card = audio.boards.Card(index=2, id=sample.card.alsa, model=audio.boards.MODELS["ae7"])
    writer = AudioWriter()
    stack.callback(writer.close)
    target = replace(target, generation=writer.begin_observation(env))
    owner = ClockOwnership(target, writer.read_clock(target))
    writer.clock_owner = owner
    observer = writer.observer
    graph = observer.graph
    decode = audio.decode_session

    def session(rows, card, pci, **kwargs):
        decoded = decode(rows, card, pci, **kwargs)
        assert decoded.graph_clock and any(obj["id"] == target.route.node_id for obj in rows)
        return replace(sample.session, playback_route=target.route, graph_clock=decoded.graph_clock)

    def observe(label):
        result = writer.run(audio.refresh_ae9_output, incremental=True, follow=False)
        print(f"{label} : session={result.session is not None}, génération={result.generation}, "
              f"writer={writer.generation}, propriétaire={writer.clock_owner == owner}", flush=True)
        assert result.session is not None and result.generation == writer.generation == target.generation
        assert result.clock_owner == writer.clock_owner == owner and result.playback_target() == target
        assert target in writer.mixer_balances
        assert graph.reader and not graph.process and graph.waiting_since is None

    with (patch.dict(os.environ, env), patch.object(audio.boards, "find_cards", return_value=[card]),
          patch.object(audio.boards, "confirmed", return_value=True),
          patch.object(audio, "pci_address", return_value=sample.card.pci),
          patch.object(audio, "observe_card", return_value=sample.card),
          patch.object(audio, "decode_session", side_effect=session)):
        observe("Inventaire initial")
        reader = graph.reader
        for index in range(2):
            time.sleep(max(0, graph.deadline - time.monotonic()))
            previous = reader.revision
            observe(f"Réconciliation {index + 1}")
            assert graph.reader is reader and reader.revision > previous
            name = f"worker-{index}"
            ident, _ = probe.create("node", name)
            assert graph.readable(reader.fd, 1)
            observe(f"Ajout {index + 1}")
            assert ident in graph.objects
            probe.send("drop", name)
            assert graph.readable(reader.fd, 1)
            observe(f"Retrait {index + 1}")
            assert ident not in graph.objects

        def freeze_after_writer_check(*args):
            core.send_signal(signal.SIGSTOP)
            return sample.card

        try:
            start = time.monotonic()
            graph.deadline = start
            with patch.object(audio, "observe_card", side_effect=freeze_after_writer_check):
                failed = writer.run(audio.refresh_ae9_output, incremental=True, follow=False)
            elapsed = time.monotonic() - start
            print(f"Gel pendant l’observation : {elapsed:.3f} s, session={failed.session is not None}, "
                  f"génération={failed.generation}, writer={writer.generation}", flush=True)
            assert 2.9 <= elapsed < 4 and failed.session is None and failed.generation is None
            assert writer.generation != target.generation and writer.clock_owner is None
            assert not writer.mixer_balances and not reader.handle and graph.objects is None
        finally:
            core.send_signal(signal.SIGCONT)
        time.sleep(max(0, graph.retry - time.monotonic()))
        resumed = writer.run(audio.refresh_ae9_output, incremental=True, follow=False)
        assert resumed.session and resumed.generation == writer.generation != target.generation
        assert resumed.clock_owner is None and writer.clock_owner is None
        assert graph.reader and graph.reader is not reader and not graph.process
        print(f"Worker gelé : session invalidée en {elapsed:.3f} s, nouvelle génération "
              f"{resumed.generation}, ancien propriétaire écarté.", flush=True)
    writer.close()


def verify_reader_failures(core, probe):
    """Only the disposable server and the observer's own client are affected."""
    monitor = GraphMonitor()
    name = "barrier-node"
    ident, _ = probe.create("node", name)

    def wait_for(predicate):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            rows = monitor.poll(env, time.monotonic())
            if predicate(rows):
                return rows
            time.sleep(.025)
        raise AssertionError("Reader did not converge")

    try:
        rows = wait_for(lambda rows: rows and any(obj["id"] == ident for obj in rows))
        reader = monitor.reader
        assert reader and reader.client_id is not None
        assert pipewire_native.full_access(json.loads(call("pw-dump").stdout), reader.client_id)
        core.send_signal(signal.SIGSTOP)
        try:
            start = time.monotonic()
            monitor.deadline = start
            assert monitor.poll(env, start) is None
            assert monitor.waiting_since is not None
            wait_for(lambda rows: rows is None and not reader.handle)
            elapsed = time.monotonic() - start
            assert 2.9 <= elapsed < 4 and monitor.objects is None
        finally:
            core.send_signal(signal.SIGCONT)
        probe.send("drop", name)
        rows = wait_for(lambda rows: rows and monitor.reader and monitor.reader is not reader)
        assert all(obj["id"] != ident or obj.get("info", {}).get("props", {}).get("node.name") != name
                   for obj in rows)
        print(f"Gel après inventaire : vue suspendue, fermeture en {elapsed:.3f} s, reprise sans {name}.")
        ident, _ = probe.create("node", name)
        # pw-cli parses numeric masks. 0610 preserves R, W and M from the
        # server's default rwxm- and removes X alone.
        for mask, expected in (("0", "-----"), ("0610", "rw-m-")):
            wait_for(lambda rows: rows and monitor.reader and any(obj["id"] == ident for obj in rows))
            reader = monitor.reader
            call("pw-cli", "permissions", str(reader.client_id), str(ident), mask)
            permissions = call("pw-cli", "get-permissions", str(reader.client_id)).stdout
            print(f"Permissions du client {reader.client_id} pour {ident}, masque {mask} : {permissions}", flush=True)
            assert "default: rwxm-" in permissions and f"{ident}: {expected}" in permissions
            if mask == "0610":
                print(f"X seul : notification avant réconciliation={monitor.readable(reader.fd, .2)}",
                      flush=True)
            now = time.monotonic()
            monitor.deadline = now
            assert monitor.poll(env, now, wait_for_view=True) is None and not reader.handle
            assert monitor.refused and monitor.objects is None
            rows = wait_for(lambda rows: rows and monitor.process)
            assert not monitor.reader and any(obj["id"] == ident for obj in rows)
            print(f"Révocation {mask} : vue invalidée, inventaire pw-dump confirmé.", flush=True)
            monitor.deadline = time.monotonic()
    finally:
        monitor.close()


def verify_first_interface():
    """A caller of the first ABI gets the same inventory, and no journal."""
    lib, first = pipewire_native.library(), C.c_void_p()
    descriptor, _ = pipewire_native.connect(env)
    assert lib.ob_graph_open_v1(descriptor, C.byref(first)) == 0
    second = pipewire_native.GraphReader(env)
    try:
        views = []
        for handle in (first, second.handle):
            blob = C.POINTER(pipewire_native.Blob)()
            assert lib.ob_graph_read_v1(handle, 0, time.monotonic_ns() + 3 * 10**9, C.byref(blob)) == 0
            rows, live = json.loads(C.string_at(C.addressof(blob.contents) + C.sizeof(pipewire_native.Blob),
                                                blob.contents.size).decode())
            lib.ob_graph_release_v1(blob)
            views.append({row["id"]: row for row in rows if not row["type"].endswith(":Client")})
            assert views[-1].keys() <= set(live)
            status = lib.ob_graph_journal_v1(handle, pipewire_native.JournalCursor(), None, 0,
                                             pipewire_native.JournalStatus())
            assert status == -errno.ENOTSUP
        assert views[0] == views[1] and views[0]
    finally:
        second.close()
        lib.ob_graph_close_v1(C.byref(first))
    assert not first
    print("Interface v1 : même inventaire, aucun journal.")


def verify_journal(core, probe):
    """Real transitions between two reads, a slow reader and a lost server."""
    policy = pipewire_native.JournalPolicy(300 * 10**9, 2 * 1024 * 1024, 4096)
    names = {value: name for name, value in vars(pipewire_native).items() if name.startswith("KIND_")}
    with ExitStack() as stack:
        source, source_serial = probe.create("node", "journal-source")
        sink, sink_serial = probe.create("node", "journal-sink")
        stack.callback(probe.send, "drop", "journal-sink")
        stack.callback(probe.send, "drop", "journal-source")
        channels = [(f"journal-source:monitor_{name}", f"journal-sink:playback_{name}") for name in ("FL", "FR")]

        def connect():
            for pair in channels:
                # An adapter publishes its ports after the node itself.
                for _ in range(80):
                    if not call("pw-link", *pair, check=False).returncode:
                        break
                    time.sleep(.025)
                else:
                    raise AssertionError(f"Ports never linked: {pair}")

        connect()
        reader = pipewire_native.GraphReader(env, journal=policy)
        stack.callback(reader.close)
        slow = pipewire_native.GraphReader(env, journal=pipewire_native.JournalPolicy(0, 2**20, 8))
        stack.callback(slow.close)
        history, objects = LinkHistory(), {}

        def follow(done):
            until = time.monotonic() + 5
            received = []
            while time.monotonic() < until:
                changes = reader.read(.1)
                if changes not in (None, pipewire_native.PENDING):
                    objects.update((row["id"], row) for row in changes[0])
                    for ident in objects.keys() - set(changes[1]):
                        del objects[ident]
                    events, lost = reader.events()
                    assert not lost and all(event.generation <= reader.revision for event in events)
                    received += events
                    history.update(events, lost, objects.values(), time.monotonic_ns())
                    if done(received):
                        return received
            raise AssertionError([(names[row.kind], row.change, row.id) for row in received])

        def active():
            return sum(row["type"].endswith(":Link") and row["info"]["state"] == "active"
                       and (row["info"]["output-node-id"], row["info"]["input-node-id"]) == (source, sink)
                       for row in objects.values()) == 2

        assert follow(lambda _: active()) is not None
        time.sleep(.3)
        while reader.read() not in (None, pipewire_native.PENDING):
            reader.events()
        before = time.monotonic_ns()
        for pair in channels:
            call("pw-link", "-d", *pair)
        connect()
        received = follow(lambda rows: active() and sum(
            row.kind == pipewire_native.KIND_LINK and row.change == pipewire_native.CHANGE_REMOVED for row in rows) == 2)
        assert [row.sequence for row in received] == list(range(received[0].sequence, received[-1].sequence + 1))
        assert before < received[0].time_ns <= received[-1].time_ns < time.monotonic_ns()
        found, = history.reading(time.monotonic_ns()).breaks
        assert (found.stream, found.before, found.after, found.removed) == (source_serial, sink_serial, sink_serial, True)
        print(f"Lien perdu puis recréé : {len(received)} événements, coupure du lien "
              f"{(found.restored_ns - found.lost_ns) / 1e6:.1f} ms, état final identique.")

        for key, value in (("rate", 96000), ("rate", 0), ("quantum", 256), ("quantum", 0)):
            set_clock(key, value)
        keys = {pipewire_native.KEY_FORCE_RATE: "rate", pipewire_native.KEY_FORCE_QUANTUM: "quantum"}

        def settings(rows):
            return [(keys[row.key], row.before[0], row.after[0]) for row in rows if row.key in keys]
        expected = [("rate", 0, 96000), ("rate", 96000, 0), ("quantum", 0, 256), ("quantum", 256, 0)]
        assert settings(follow(lambda rows: len(settings(rows)) >= 4)) == expected
        print("Fréquence et quantum forcés puis relâchés : quatre consignes distinctes dans l’ordre.")

        until = time.monotonic() + 3
        while (changes := slow.read(.2)) is not None and time.monotonic() < until:
            pass
        rows, lost = slow.events()
        assert len(rows) == 8 and lost == rows[0].sequence - 1 > 0 and changes is None
        print(f"Lecteur lent : 8 événements disponibles, {lost} pertes annoncées, inventaire toujours exact.")

        verify_first_interface()
        core.send_signal(signal.SIGSTOP)
        try:
            reader.reconcile()
            assert reader.read() is pipewire_native.PENDING
            assert reader.status().flags & pipewire_native.INCOMPLETE and reader.events() == ([], 0)
        finally:
            core.send_signal(signal.SIGCONT)
        follow(lambda _: True)
        assert not reader.status().flags & pipewire_native.INCOMPLETE
        call("pw-cli", "permissions", str(reader.client_id), str(sink), "0610")
        try:
            # The notification alone may already have revoked the reader.
            reader.reconcile()
            while reader.read(2) is not pipewire_native.PENDING:
                pass
        except PermissionError:
            pass
        status = reader.status()
        assert status.flags & pipewire_native.FAILED and status.error == -13 and reader.events()[1] == 0
        renewed = pipewire_native.GraphReader(env, journal=policy)
        stack.callback(renewed.close)
        assert renewed.status().session > status.session and renewed.read(2) and renewed.events() == ([], 0)
        print("Barrière incomplète, droits révoqués et nouvelle session : trois états explicites.")


def verify_observer_monitor(direct):
    """Real monitor deltas, removals and reconnection on a private Core."""
    monitor = GraphMonitor()
    if not direct:
        refusal = patch("audio_observer.GraphReader", side_effect=OSError("refused"))
        refusal.start()

    def until(predicate):
        start = time.monotonic()
        for _ in range(60):
            objects = monitor.poll(env, time.monotonic())
            if objects is not None and predicate(objects):
                return (time.monotonic() - start) * 1000
            time.sleep(.025)
        raise AssertionError("Monitor did not converge")

    def has_node(objects, name):
        return any((obj.get("info") or {}).get("props", {}).get("node.name") == name for obj in objects)

    def clock(objects, value):
        return any(entry.get("key") == "clock.force-rate" and entry.get("value") == value
                   for obj in objects if obj.get("props", {}).get("metadata.name") == "settings"
                   for entry in obj.get("metadata", []))

    try:
        for iteration in range(2):
            with ExitStack() as stack:
                launch(stack, "pipewire", f"observer-core-{iteration}")
                wait_socket("pipewire-0")
                launch(stack, "wireplumber", f"observer-wp-{iteration}")
                wait_metadata("default")
                probe = Probe(stack, f"observer-probe-{iteration}")
                name = f"observer-{iteration}"
                probe.create("node", name)
                added = until(lambda objects: has_node(objects, name))
                process = monitor.reader if direct else monitor.process
                assert process, "Unexpected monitor transport"
                # The second server follows a silent replacement of the socket.
                assert monitor.link_reading().complete is (direct and not iteration)
                set_clock("rate", 48000)
                changed = until(lambda objects: clock(objects, 48000))
                assert (monitor.reader if direct else monitor.process) is process, "Explicit metadata delta restarted monitor"
                for rate in (0, 48000, 0, 96000, 0):
                    set_clock("rate", rate)
                burst = until(lambda objects: clock(objects, 0))
                probe.send("drop", name)
                removed = until(lambda objects: not has_node(objects, name))
                print(f"Monitor {iteration}: ajout {added:.1f} ms, horloge {changed:.1f} ms, "
                      f"rafale {burst:.1f} ms, retrait {removed:.1f} ms.")
            assert monitor.poll(env, time.monotonic()) is None
            assert not process.handle if direct else process.poll() is not None and process.stdout.closed
        print(f"Monitor {'direct' if direct else 'pw-dump'}: deux Cores successifs, aucune ancienne entrée ni fuite de processus.")
    finally:
        monitor.close()
        if not direct:
            refusal.stop()


def main(executable=None):
    configure_wp()
    with ExitStack() as stack:
        core = launch(stack, "pipewire", "metadata-core")
        wait_socket("pipewire-0")
        wp = launch(stack, "wireplumber", "metadata-wp")
        wait_metadata("default")
        verify_isolated_inventory(Probe(stack, "isolated-probe"))
        writer = AudioWriter()
        stack.callback(writer.close)
        target = target_for(writer, Probe(stack, "metadata-probe"))
        verify_inventory()
        verify_reader_failures(core, Probe(stack, "barrier-probe"))
        verify_journal(core, Probe(stack, "journal-probe"))
        initial = writer.read_clock(target)
        assert initial[1] == RatePlan(0, 0)
        set_default("elsewhere")
        set_default("rate-node", subject=target.route.node_id)
        refused_before = False
        try:
            writer.write_clock(target, initial, "rate", 96000, validate=lambda: None)
        except WriteRefused:
            refused_before = True
        print("Défaut initial Core incompatible et entrée locale compatible, refus", refused_before)
        # Keep going so the reference run also checks the recovery defect.
        now = writer.read_clock(target)
        if now[1].rate:
            call("pw-metadata", "-n", "settings", "0", "clock.force-rate", "0")
        for malformed in (r'{"name\u0000suffix":"rate-node"}', r'{"name":"rate-node\u0000suffix"}',
                          '{"name":"rate-node","name":"ailleurs"}'):
            call("pw-metadata", "-n", "default", "0", "default.audio.sink", malformed, "Spa:String:JSON")
            observation = writer.read_clock(target)
            refuse(lambda: writer.write_clock(target, observation, "rate", 96000, validate=lambda: None))
            assert writer.read_clock(target) == observation
        set_default("rate-node")
        current = writer.read_clock(target)
        changed = writer.write_clock(target, current, "rate", 48000, validate=lambda: None)
        assert changed[1] == RatePlan(48000, 0)
        for value in (512, 0):
            set_clock("quantum", value)
        aba = writer.read_clock(target)
        assert aba[1] == changed[1] and aba[0] > changed[0]
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000, validate=lambda: None))
        print(f"Changement puis retour à la valeur de départ : révision {changed[0]} → {aba[0]}, écriture refusée.")
        changed = aba
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000,
                                         validate=lambda: set_default("elsewhere")))
        assert writer.read_clock(target) == changed
        set_default("rate-node")
        writer.clock_owner = ClockOwnership(target, changed)
        verify_worker_barriers(core, target, Probe(stack, "worker-probe"), stack)
        wp.terminate()
        wp.wait(timeout=5)
        wait_metadata("default", 0)
        absent_generation = writer.begin_observation(env)
        launch(stack, "wireplumber", "metadata-wp-new")
        wait_metadata("default")
        set_default("rate-node")
        renewed = writer.begin_observation(env)
        print("Après retrait puis retour de default", target.generation, absent_generation, renewed)
        assert len({target.generation, absent_generation, renewed}) == 3
        assert refused_before, "La garde native accepte un défaut initial incompatible."
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000, validate=lambda: None))
        candidate = replace(target, generation=renewed)
        observation = writer.read_clock(candidate)
        assert observation[1] == RatePlan(48000, 0) and writer.clock_owner is None
        call("pw-metadata", "-n", "settings", "0", "clock.force-rate", "0")
        observed = writer.read_clock(candidate)
        assert writer.write_clock(candidate, observed, "rate", 96000,
                                  validate=lambda: None)[1] == RatePlan(96000, 0)
        print("Ancienne demande refusée et forçage préservé. Nouvelle écriture confirmée.")

        set_clock("rate", 0)
        verify_partial(writer, candidate)
        if executable:
            recovered = AudioWriter()
            stack.callback(recovered.close)
            candidate = replace(candidate, generation=recovered.begin_observation(env))
            verify_duplicate_and_settings(stack, recovered, candidate, executable)
        verify_close_while_opening()
    verify_observer_monitor(True)
    verify_observer_monitor(False)


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) == 2 else None)
