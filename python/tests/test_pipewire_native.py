# SPDX-License-Identifier: GPL-2.0-only
"""Inventory policy around the direct PipeWire reader, without any server."""
import errno
import fcntl
import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import audio
from audio_observer import GraphMonitor
import pipewire_native


def client(access, pid=None):
    return {"id": 9, "type": "PipeWire:Interface:Client",
            "info": {"props": {"pipewire.access": access, "pipewire.sec.pid": pid or os.getpid()}}}


def node(ident, name):
    return {"id": ident, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": name}}}


class Reader:
    """Scripted views; the last one repeats as unchanged."""
    fd = 0

    def __init__(self, *views):
        self.views = list(views)
        self.transitions = []
        self.closed = self.reconciled = 0

    def read(self, _timeout=0):
        view = self.views.pop(0) if self.views else None
        if isinstance(view, Exception):
            raise view
        return view

    def events(self):
        return self.transitions.pop(0) if self.transitions else ([], 0)

    def reconcile(self):
        self.reconciled += 1

    def close(self):
        self.closed += 1


class FreshTest(unittest.TestCase):
    def setUp(self):
        self.writer = Mock(connection=1, endpoint=Path("/private/pipewire-0"), identity=(1, 2))
        self.enterContext(patch.object(pipewire_native, "endpoint", return_value=(self.writer.endpoint, 1, 2)))
        token = audio.CURRENT.set(self.writer)
        self.addCleanup(audio.CURRENT.reset, token)

    def test_isolated_reads_use_a_short_lived_process(self):
        self.writer.connection = None
        with patch.object(pipewire_native, "fresh_inventory") as direct, \
                patch.object(audio, "command", side_effect=["[]", '[{"id": 2}]']) as cli:
            self.assertEqual(audio.fresh_objects(), [])
            self.assertEqual(audio.fresh_objects(), [{"id": 2}])
        direct.assert_not_called()
        self.assertEqual(cli.call_count, 2)

    def test_pw_dump_omits_only_null_properties(self):
        self.writer.connection = None
        row = node(1, None)
        row["info"]["props"].update({"media.class": None, "index": 0, "enabled": False, "label": ""})
        row["info"]["params"] = {"Route": [{"props": {"mute": None}}]}
        with patch.object(audio, "command", return_value=json.dumps([row])):
            info = audio.fresh_objects()[0]["info"]
        self.assertEqual(audio.Node(1, info["props"], info).name, "")
        self.assertEqual(info["props"], {"index": 0, "enabled": False, "label": ""})
        self.assertEqual(info["params"], row["info"]["params"])

    def test_writer_bound_to_an_old_socket_cannot_select_native_reader(self):
        self.writer.identity = (1, 3)
        with patch.object(pipewire_native, "fresh_inventory") as direct, \
                patch.object(audio, "command", return_value="[]") as cli:
            self.assertEqual(audio.fresh_objects(), [])
        direct.assert_not_called()
        cli.assert_called_once_with("pw-dump")

    def test_access_requires_our_own_unrestricted_client(self):
        own = client("unrestricted")
        other = dict(client("restricted"), id=10)
        self.assertTrue(pipewire_native.full_access([own, other], 9))
        self.assertFalse(pipewire_native.full_access([own, other], 10))
        self.assertFalse(pipewire_native.full_access([own], 10))
        self.assertFalse(pipewire_native.full_access([client("unrestricted", 1)], 9))
        self.assertFalse(pipewire_native.full_access([], 9))

    def test_direct_inventory_never_starts_pw_dump(self):
        with patch.object(pipewire_native, "fresh_inventory", return_value=[]), \
                patch.object(audio, "command") as command:
            self.assertEqual(audio.fresh_objects(), [])
        command.assert_not_called()

    def test_refused_reader_uses_pw_dump_once(self):
        for error in (OSError("missing"), PermissionError("restricted"), ValueError("malformed")):
            with self.subTest(error=error), \
                    patch.object(pipewire_native, "fresh_inventory", side_effect=error), \
                    patch.object(audio, "command", return_value='[{"id": 1}]') as command:
                self.assertEqual(audio.fresh_objects(), [{"id": 1}])
                self.assertEqual(command.call_args.args, ("pw-dump",))
                self.assertLessEqual(command.call_args.kwargs["timeout"], 3)

    def test_connect_timeout_leaves_only_the_remaining_budget(self):
        with patch.object(pipewire_native, "fresh_inventory", side_effect=TimeoutError(errno.ETIMEDOUT, "connect")), \
                patch.object(audio.time, "monotonic", side_effect=[10., 10.5, 11.]), \
                patch.object(audio, "command", return_value="[]") as command:
            self.assertEqual(audio.fresh_objects(), [])
        command.assert_called_once_with("pw-dump", timeout=2.5)

    def test_spent_deadline_is_not_doubled(self):
        with patch.object(pipewire_native, "fresh_inventory", side_effect=TimeoutError()), \
                patch.object(audio.time, "monotonic", side_effect=[10., 13.]), \
                patch.object(audio, "command") as command:
            self.assertIsNone(audio.fresh_objects())
        command.assert_not_called()


class ReaderTest(unittest.TestCase):
    def test_pipewire_minimum_accepts_newer_versions(self):
        for version in ((1, 6, 1), (1, 6, 2), (1, 6, 3), (1, 10, 0), (2, 0, 0)):
            with self.subTest(version=version):
                lib = Mock()
                lib.pw_check_library_version.side_effect = lambda *minimum: version >= minimum
                lib.pw_get_library_version.return_value = b"1.6.1"
                if version < (1, 6, 2):
                    with self.assertRaisesRegex(OSError, r"1\.6\.2.*1\.6\.1"):
                        pipewire_native.require_pipewire(lib)
                else:
                    pipewire_native.require_pipewire(lib)
                lib.pw_check_library_version.assert_called_once_with(1, 6, 2)

    def test_missing_version_check_is_refused(self):
        with self.assertRaisesRegex(OSError, "1.6.2"):
            pipewire_native.require_pipewire(Mock(spec=[]))

    def test_library_without_reader_is_an_os_error(self):
        with patch.object(pipewire_native, "load", side_effect=AttributeError("ob_graph_abi_v1")), \
                self.assertRaises(OSError):
            pipewire_native.library()

    def test_endpoint_must_be_a_local_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "file").touch()
            for remote in ("file", "missing", "../pipewire-0"):
                with self.subTest(remote=remote), self.assertRaises(OSError):
                    pipewire_native.endpoint({"XDG_RUNTIME_DIR": directory, "PIPEWIRE_REMOTE": remote})
        with self.assertRaises(OSError):
            pipewire_native.endpoint({})

    def test_silent_server_is_bounded_and_released(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as server, \
                patch.object(pipewire_native, "FRESH_TIMEOUT", .1):
            server.bind(f"{directory}/pipewire-0")
            server.listen(1)
            with self.assertRaises(TimeoutError):
                pipewire_native.fresh_inventory({"XDG_RUNTIME_DIR": directory})
            peer, _ = server.accept()
            with peer:
                peer.settimeout(2)
                while peer.recv(4096):
                    pass  # The reader closed its end.


class MonitorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(f"{directory.name}/pipewire-0")
        self.environment = {"XDG_RUNTIME_DIR": directory.name}
        self.monitor = GraphMonitor()
        self.addCleanup(self.monitor.close)

    def names(self, now):
        rows = self.monitor.poll(self.environment, now)
        return None if rows is None else {row["id"]: row["info"]["props"]["node.name"] for row in rows}

    def dump_pipe(self):
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, write_end)
        process = Mock(stdout=os.fdopen(read_end, "rb"), poll=Mock(return_value=None))
        self.addCleanup(process.stdout.close)
        self.monitor.refused = True
        self.enterContext(patch("audio_observer.subprocess.Popen", return_value=process))
        return write_end

    def test_pw_dump_separator_across_polls_and_legacy_batches(self):
        fd = self.dump_pipe()
        first = json.dumps([node(1, "old")], indent=2).encode() + b"\n"
        second = json.dumps([node(2, "a,b")], indent=2).encode() + b"\n"
        os.write(fd, first + b",")
        self.assertIsNone(self.names(1))
        os.write(fd, b"\n" + second[:-2])
        self.assertIsNone(self.names(2))
        os.write(fd, second[-2:] + b',\n[\n{"id": 1, "info": null}\n]\n')
        self.assertEqual(self.names(3), {2: "a,b"})
        os.write(fd, first + second)
        self.assertEqual(self.names(4), {1: "old", 2: "a,b"})

    def test_pw_dump_invalid_separator_renews_inventory(self):
        batch = b"[\n]\n"
        invalid = (b",\n", batch + b",\n,\n", batch + b",", batch + b"bad\n")
        for now, prefix in enumerate(invalid, 1):
            with self.subTest(prefix=prefix):
                fd = self.dump_pipe()
                os.write(fd, prefix + batch)
                self.assertIsNone(self.names(now))
                self.assertIsNone(self.monitor.process)
                self.assertIsNone(self.monitor.objects)
                self.assertGreater(self.monitor.retry, now)
        os.write(self.dump_pipe(), batch)
        self.assertEqual(self.names(len(invalid) + 1), {})

    def test_pw_dump_fragmented_record_stays_bounded(self):
        fd = self.dump_pipe()
        with patch("audio_observer.GRAPH_LIMIT", 16):
            os.write(fd, b"[\n]\n,\n[\n")
            self.assertIsNone(self.names(1))
            self.assertIsNotNone(self.monitor.process)
            os.write(fd, b" " * 13)
            self.assertIsNone(self.names(2))
            self.assertIsNone(self.monitor.process)
            self.assertIsNone(self.monitor.objects)

    def test_pw_dump_null_properties_and_metadata_deletion(self):
        fd = self.dump_pipe()
        meta = {"id": 2, "type": "Metadata", "props": {"metadata.name": "default", "label": None},
                "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "sink"}}]}
        os.write(fd, json.dumps([node(1, None), meta], indent=2).encode() + b"\n")
        row, defaults = self.monitor.poll(self.environment, 1)
        self.assertEqual(row["info"]["props"], {})
        self.assertEqual(defaults["props"], {"metadata.name": "default"})
        meta["metadata"][0]["value"] = None
        os.write(fd, b",\n" + json.dumps([meta], indent=2).encode() + b"\n")
        self.assertIsNone(self.monitor.poll(self.environment, 2))
        self.assertIsNone(self.monitor.objects)

    def test_views_merge_by_live_id(self):
        reader = Reader(([node(1, "a"), node(2, "b")], [1, 2]), None,
                        ([node(1, "c")], [1, 2]), ([], [1]), ([node(1, "c")], [1]))
        with patch("audio_observer.GraphReader", return_value=reader), \
                patch("audio_observer.subprocess.Popen") as process:
            seen = [(self.names(now), self.monitor.revision) for now in range(1, 6)]
        self.assertEqual([view for view, _ in seen],
                         [{1: "a", 2: "b"}, {1: "a", 2: "b"}, {1: "c", 2: "b"}, {1: "c"}, {1: "c"}])
        first = seen[0][1]
        self.assertEqual([revision - first for _, revision in seen], [0, 0, 1, 2, 2])
        process.assert_not_called()

    def test_history_follows_views_and_is_discarded_with_the_connection(self):
        from test_event_journal import LinkHistoryTest, view
        rows = view((60, 43))
        reader = Reader((rows, [row["id"] for row in rows]), pipewire_native.PENDING, ([], [row["id"] for row in rows]),
                        OSError("lost"))
        start = time.monotonic_ns() // 10**6
        reader.transitions = [([], 0), (LinkHistoryTest.cycle(start, start + 5), 0)]
        with patch("audio_observer.GraphReader", return_value=reader) as create:
            self.monitor.poll(self.environment, 1)
            revision = self.monitor.revision
            self.assertIsNone(self.monitor.poll(self.environment, 2))
            self.assertEqual(self.monitor.links.reading(time.monotonic_ns()).breaks, ())
            self.monitor.poll(self.environment, 3)
            self.assertEqual(len(self.monitor.links.reading(time.monotonic_ns()).breaks), 1)
            self.assertEqual(self.monitor.revision, revision)
            self.assertIsNone(self.monitor.poll(self.environment, 4))
            self.assertIsNone(self.monitor.links)
            create.return_value = Reader((rows, [row["id"] for row in rows]))
            self.monitor.poll(self.environment, 5)
            reading = self.monitor.links.reading(time.monotonic_ns())
            self.assertEqual((reading.breaks, reading.complete), ((), False))
            self.assertTrue(self.monitor.links.reading(time.monotonic_ns() + 300 * 10**9).complete)
        self.assertEqual(create.call_args.kwargs["journal"].max_events, 4096)

    def reading(self):
        reading = self.monitor.link_reading()
        return reading.breaks, reading.complete

    def replace_socket(self):
        path = Path(self.environment["XDG_RUNTIME_DIR"], "pipewire-0")
        other = socket.socket(socket.AF_UNIX)
        self.addCleanup(other.close)
        other.bind(f"{path}.new")
        os.replace(f"{path}.new", path)

    def test_a_replaced_or_missing_socket_leaves_a_gap_without_any_read_error(self):
        path = Path(self.environment["XDG_RUNTIME_DIR"], "pipewire-0")
        with patch("audio_observer.GraphReader", side_effect=lambda *_a, **_k: Reader(([node(1, "a")], [1]))) as create:
            self.assertEqual(self.names(1), {1: "a"})
            self.assertEqual(self.reading(), ((), True))
            self.replace_socket()
            self.assertEqual(self.names(2), {1: "a"})
            self.assertEqual((create.call_count, self.reading()), (2, ((), False)))
            end = self.monitor.links.gap_ns
            self.assertTrue(self.monitor.links.reading(end + 300 * 10**9).complete)
            path.unlink()
            self.assertIsNone(self.names(3))
            self.assertEqual(self.reading(), ((), False))
            path.touch()
            self.assertEqual(self.names(4), {1: "a"})
            self.assertEqual(self.reading(), ((), False))
            self.assertGreater(self.monitor.links.gap_ns, end)
            self.monitor.close()  # As before any command.
            self.assertEqual(self.names(5), {1: "a"})
            self.assertEqual(self.reading(), ((), False))

    def test_the_pw_dump_period_belongs_to_the_gap(self):
        readers = Reader(([node(1, "a")], [1]), PermissionError(errno.EACCES, "revoked")), Reader(([node(1, "b")], [1]))
        records = b'[\n{"id": 1, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "dump"}}}\n]\n'
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, write_end)
        os.write(write_end, records)
        process = Mock(stdout=os.fdopen(read_end, "rb"), poll=Mock(return_value=None))
        with patch("audio_observer.GraphReader", side_effect=readers), \
                patch("audio_observer.subprocess.Popen", return_value=process):
            self.names(1)
            self.assertIsNone(self.names(2))
            self.assertEqual(self.names(3), {1: "dump"})
            self.assertEqual(self.reading(), ((), False))
            during = time.monotonic_ns()
            self.assertEqual(self.names(self.monitor.deadline), {1: "b"})
            self.assertEqual(self.reading(), ((), False))
            self.assertGreater(self.monitor.links.gap_ns, during)

    def test_a_first_connection_is_not_a_gap(self):
        failing, reader = Reader(OSError("starting")), Reader(([node(1, "a")], [1]))
        with patch("audio_observer.GraphReader", side_effect=[reader]):
            self.names(1)
        self.assertEqual(self.reading(), ((), True))
        self.monitor = GraphMonitor()
        self.addCleanup(self.monitor.close)
        with patch("audio_observer.GraphReader", side_effect=[failing, reader]), \
                patch("audio_observer.subprocess.Popen", side_effect=OSError("stop here")):
            self.assertIsNone(self.names(1))
        self.assertFalse(self.monitor.interrupted)

    def test_reconciliation_keeps_the_core(self):
        reader = Reader(([node(1, "a")], [1]))
        with patch("audio_observer.GraphReader", return_value=reader) as create:
            self.names(1)
            self.names(self.monitor.deadline)
        self.assertEqual((create.call_count, reader.reconciled, reader.closed), (1, 1, 0))

    def test_incomplete_barrier_never_publishes_old_targets(self):
        reader = Reader(([node(1, "old")], [1]), pipewire_native.PENDING,
                        pipewire_native.PENDING, ([], []))
        with patch("audio_observer.GraphReader", return_value=reader):
            self.assertEqual(self.names(1), {1: "old"})
            self.assertIsNone(self.names(2))
            self.assertIsNone(self.names(3))
            self.assertEqual(self.names(4), {})

    def test_worker_waits_for_the_same_barrier_and_publishes_the_delta(self):
        reader = Reader(([node(1, "old")], [1]), pipewire_native.PENDING,
                        ([node(1, "new")], [1]))
        with (patch("audio_observer.GraphReader", return_value=reader),
              patch.object(reader, "read", wraps=reader.read) as read,
              patch("audio_observer.time.monotonic", side_effect=[11.5, 12.])):
            self.assertEqual(self.names(1), {1: "old"})
            rows = self.monitor.poll(self.environment, 11., wait_for_view=True)
            self.assertEqual(rows, (node(1, "new"),))
            self.assertEqual(read.call_args.args, (2.5,))
            self.assertEqual(reader.reconciled, 1)
            self.assertIsNone(self.monitor.waiting_since)

    def test_worker_rejects_late_or_incomplete_views(self):
        for reply in (pipewire_native.PENDING, None, ([node(1, "late")], [1])):
            with self.subTest(reply=reply):
                reader = Reader(([node(1, "old")], [1]), pipewire_native.PENDING, reply)
                self.monitor.close()
                self.monitor.retry = 0
                with (patch("audio_observer.GraphReader", return_value=reader),
                      patch("audio_observer.time.monotonic", side_effect=[2.5, 5.])):
                    self.assertEqual(self.names(1), {1: "old"})
                    self.assertIsNone(self.monitor.poll(self.environment, 2., wait_for_view=True))
                    self.assertIsNone(self.monitor.objects)
                    self.assertEqual(reader.closed, 1)

    def test_stalled_barrier_expires_then_reconnects(self):
        stalled = Reader(([node(1, "old")], [1]), *[pipewire_native.PENDING] * 4)
        fresh = Reader(([node(1, "new")], [1]))
        with patch("audio_observer.GraphReader", side_effect=[stalled, fresh]):
            self.assertEqual(self.names(1), {1: "old"})
            self.assertIsNone(self.names(2))
            self.assertIsNone(self.names(4))
            self.assertIsNone(self.names(5))
            self.assertEqual(stalled.closed, 1)
            self.assertEqual(self.names(6), {1: "new"})

    def test_late_permission_loss_switches_to_cli(self):
        reader = Reader(([node(1, "old")], [1]), PermissionError(errno.EACCES, "revoked"))
        with patch("audio_observer.GraphReader", return_value=reader) as create, \
                patch("audio_observer.subprocess.Popen", side_effect=OSError("stop here")) as process:
            self.assertEqual(self.names(1), {1: "old"})
            self.assertIsNone(self.names(2))
            self.assertIsNone(self.names(3))
        self.assertEqual((create.call_count, process.call_count, reader.closed), (1, 1, 1))

    def test_high_or_closed_descriptor_is_handled_by_poll(self):
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        self.monitor.reader = Reader()
        fd = fcntl.fcntl(read_end, fcntl.F_DUPFD_CLOEXEC, 1024)
        self.monitor.reader.fd = fd
        self.monitor.deadline = 10
        try:
            self.assertFalse(self.monitor.pending(1))
            os.write(write_end, b"x")
            self.assertTrue(self.monitor.pending(1))
        finally:
            os.close(fd)
        self.assertTrue(self.monitor.pending(1))

    def test_lost_core_drops_the_view_then_reconnects(self):
        lost, renewed = Reader(([node(1, "a")], [1]), OSError("lost")), Reader(([node(1, "z")], [1]))
        with patch("audio_observer.GraphReader", side_effect=[lost, renewed]), \
                patch("audio_observer.subprocess.Popen") as process:
            self.assertEqual(self.names(1), {1: "a"})
            self.assertIsNone(self.names(2))
            self.assertIsNone(self.names(2.1))
            self.assertEqual(self.names(3), {1: "z"})
        self.assertEqual(lost.closed, 1)
        process.assert_not_called()

    def test_refused_first_view_selects_pw_dump(self):
        reader = Reader(PermissionError("restricted"))
        with patch("audio_observer.GraphReader", return_value=reader) as create, \
                patch("audio_observer.subprocess.Popen", side_effect=OSError("stop here")) as process:
            self.assertIsNone(self.names(1))
            process.assert_not_called()
            self.assertIsNone(self.names(2))
        self.assertEqual((create.call_count, process.call_count, reader.closed), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
