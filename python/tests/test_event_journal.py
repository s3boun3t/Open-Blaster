# SPDX-License-Identifier: GPL-2.0-only
"""Transition journal with a simulated clock, without a server, GTK or command."""
import ctypes as C
import errno
from itertools import count
from types import SimpleNamespace
import unittest

from audio_core.link_history import MAX_AGE_NS, MAX_BREAKS, MAX_PENDING, LinkHistory
import pipewire_native as native
from pipewire_native import (CHANGE_ADDED, CHANGE_REMOVED, CHANGE_STATE, KIND_LINK, KNOWN_AFTER,
                             KNOWN_BEFORE, LINK_ACTIVE, MORE, SESSION_CHANGED, Event, JournalCursor, JournalPolicy,
                             JournalStatus)

SECOND = 10**9
PAUSED = 3


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.lib = native.library()

    def open(self, session=7, *, age=300 * SECOND, size=2 * 1024 * 1024, events=4096):
        handle = C.c_void_p()
        self.addCleanup(self.lib.ob_journal_close_v1, C.byref(handle))
        policy = JournalPolicy(age, size, events)
        self.assertEqual(self.lib.ob_journal_open_v1(policy, session, C.byref(handle)), 0)
        return handle

    def append(self, handle, now, ident=1):
        self.lib.ob_journal_append_v1(handle, Event(id=ident, time_ns=99, sequence=99), now)

    def read(self, handle, cursor, now, capacity=4096):
        rows, status = (Event * max(capacity, 1))(), JournalStatus()
        count = self.lib.ob_journal_read_v1(handle, cursor, now, rows, capacity, status)
        self.assertGreaterEqual(count, 0)
        return [(row.sequence, row.time_ns, row.id) for row in rows[:count]], status

    def test_order_clock_and_incremental_reads_by_independent_consumers(self):
        journal = self.open()
        for index in range(5):
            self.append(journal, 100 + index, index)
        rows, first = self.read(journal, JournalCursor(), 200, 3)
        self.assertEqual(rows, [(1, 100, 0), (2, 101, 1), (3, 102, 2)])
        self.assertEqual((first.flags, first.first, first.next, first.now_ns), (MORE, 1, 6, 200))
        rows, second = self.read(journal, first.cursor, 200)
        self.assertEqual([row[0] for row in rows], [4, 5])
        self.assertEqual((second.flags, second.lost), (0, 0))
        self.assertEqual(self.read(journal, second.cursor, 200)[0], [])
        self.assertEqual(len(self.read(journal, JournalCursor(), 200)[0]), 5)

    def test_age_applies_at_rest_and_names_its_next_expiry(self):
        journal = self.open(age=5 * SECOND)
        self.append(journal, SECOND)
        self.append(journal, 3 * SECOND)
        expire = self.lib.ob_journal_expire_v1
        self.assertEqual(expire(journal, 6 * SECOND - 1), 6 * SECOND)
        self.assertEqual(expire(journal, 6 * SECOND), 8 * SECOND)
        rows, status = self.read(journal, JournalCursor(), 8 * SECOND)
        self.assertEqual(rows, [])
        self.assertEqual((status.expired, status.overflowed, status.first, status.next, status.lost), (2, 0, 3, 3, 2))
        self.assertEqual(expire(journal, 9 * SECOND), 0)
        self.append(journal, 9 * SECOND)
        self.assertEqual(self.read(journal, status.cursor, 9 * SECOND)[0], [(3, 9 * SECOND, 1)])

    def test_first_of_count_and_byte_limits_evicts_and_reports_a_slow_reader(self):
        for options in ({"events": 4}, {"size": 4 * C.sizeof(Event) + 119}):
            with self.subTest(**options):
                journal = self.open(**options)
                _, start = self.read(journal, JournalCursor(), 0)
                for index in range(10):
                    self.append(journal, index)
                rows, status = self.read(journal, start.cursor, 10)
                self.assertEqual([row[0] for row in rows], [7, 8, 9, 10])
                self.assertEqual((status.lost, status.overflowed, status.expired, status.first), (6, 6, 0, 7))
                self.assertEqual(self.read(journal, status.cursor, 10)[1].lost, 0)

    def test_default_policy_keeps_4096_events_below_two_mebibytes(self):
        from audio_observer import JOURNAL
        self.assertEqual((JOURNAL.max_age_ns, JOURNAL.max_events, JOURNAL.max_bytes), (MAX_AGE_NS, 4096, 2 * 1024 * 1024))
        self.assertLess(JOURNAL.max_events * C.sizeof(Event), JOURNAL.max_bytes)

    def test_another_session_is_explicit(self):
        old, new = self.open(7), self.open(8)
        self.append(old, 1)
        self.append(new, 2)
        _, status = self.read(old, JournalCursor(), 3)
        rows, status = self.read(new, status.cursor, 3)
        self.assertEqual((rows, status.flags, status.session), ([(1, 2, 1)], SESSION_CHANGED, 8))

    def test_invalid_policies_and_cursors_are_refused(self):
        for policy in ((0, 2**20, 0), (0, C.sizeof(Event) - 1, 4), (0, 2**40, 65537)):
            handle = C.c_void_p()
            self.assertEqual(self.lib.ob_journal_open_v1(JournalPolicy(*policy), 1, C.byref(handle)), -errno.EINVAL)
            self.assertFalse(handle)
        self.assertEqual(self.lib.ob_journal_read_v1(self.open(), JournalCursor(7, 2), 0, None, 0, JournalStatus()),
                         -errno.EINVAL)


class ReaderEventsTest(unittest.TestCase):
    """GraphReader.events() over a real journal, with a simulated barrier."""

    def setUp(self):
        self.lib, self.journal = native.library(), C.c_void_p()
        self.addCleanup(self.lib.ob_journal_close_v1, C.byref(self.journal))
        self.reader = native.GraphReader.__new__(native.GraphReader)
        self.reader.lib = SimpleNamespace(ob_graph_journal_v1=lambda _handle, cursor, rows, capacity, status:
                                          self.lib.ob_journal_read_v1(self.journal, cursor, 0, rows, capacity, status))
        self.reader.handle, self.reader.cursor, self.reader.revision = None, JournalCursor(), 1

    def fill(self, *generations, capacity=4096):
        if not self.journal:
            self.lib.ob_journal_open_v1(JournalPolicy(0, 2**20, capacity), 7, C.byref(self.journal))
        for generation in generations:
            self.lib.ob_journal_append_v1(self.journal, Event(generation=generation), 0)

    def events(self, revision):
        self.reader.revision = revision
        rows, lost = self.reader.events()
        return [row.sequence for row in rows], lost

    def test_a_mixed_batch_returns_confirmed_events_only_and_each_once(self):
        self.fill(2, 2, 3, 3)
        self.assertEqual(self.events(1), ([], 0))
        self.assertEqual(self.events(2), ([1, 2], 0))
        self.assertEqual(self.events(2), ([], 0))
        self.fill(4)
        self.assertEqual(self.events(3), ([3, 4], 0))
        self.assertEqual(self.events(4), ([5], 0))
        self.assertEqual(self.events(4), ([], 0))

    def test_the_boundary_may_fall_anywhere_in_the_batches(self):
        size = native.JOURNAL_BATCH
        for confirmed in (size - 1, size, size + 1, 2 * size):
            with self.subTest(confirmed=confirmed):
                self.lib.ob_journal_close_v1(C.byref(self.journal))
                self.reader.cursor = JournalCursor()
                self.fill(*[2] * confirmed, *[3] * 5)
                self.assertEqual(self.events(2), (list(range(1, confirmed + 1)), 0))
                self.assertEqual(self.events(3), (list(range(confirmed + 1, confirmed + 6)), 0))

    def test_eviction_between_the_barrier_and_the_read_is_reported_once(self):
        self.fill(2, 2, 2, capacity=4)
        self.assertEqual(self.events(1), ([], 0))
        self.fill(3, 3, 3)
        self.assertEqual(self.events(2), ([3], 2))
        self.assertEqual(self.events(3), ([4, 5, 6], 0))
        self.fill(*[4] * 7)
        self.assertEqual(self.events(3), ([], 3))
        self.assertEqual(self.events(4), ([10, 11, 12, 13], 0))


def link(change, time_ms, ident, source, sink, before=None, after=None, serial=None):
    row = Event(kind=KIND_LINK, change=change, time_ns=time_ms * 10**6, id=ident, serial=serial or ident,
                flags=(KNOWN_BEFORE if before is not None else 0) | (KNOWN_AFTER if after is not None else 0))
    row.peer_serial[:] = source, sink
    row.before[0], row.after[0] = before or 0, after or 0
    return row


def view(*links, sinks=((43, 44), (50, 51)), streams=((60, 61),)):
    """Nodes are (id, serial), and links are (source id, sink id)."""
    nodes = [(ident, serial, "Audio/Sink") for ident, serial in sinks]
    nodes += [(ident, serial, "Stream/Output/Audio") for ident, serial in streams]
    return ([{"id": ident, "type": "PipeWire:Interface:Node",
              "info": {"props": {"object.serial": serial, "media.class": media}}} for ident, serial, media in nodes]
            + [{"id": 900 + index, "type": "PipeWire:Interface:Link",
                "info": {"state": "active", "output-node-id": source, "input-node-id": sink}}
               for index, (source, sink) in enumerate(links)])


class LinkHistoryTest(unittest.TestCase):
    def setUp(self):
        self.history = LinkHistory()

    def apply(self, events, objects, *, lost=0, now_ms=1000):
        self.history.update(events, lost, objects, now_ms * 10**6)
        return self.history.reading(now_ms * 10**6)

    @staticmethod
    def rows(reading):
        return [(row.stream, row.before, row.after, (row.restored_ns - row.lost_ns) / 10**6, row.removed)
                for row in reading.breaks]

    @staticmethod
    def cycle(start, stop, source=61, sink=44, target=None):
        target = target or sink
        return [*(link(CHANGE_REMOVED, start, ident, source, sink, LINK_ACTIVE) for ident in (1, 2)),
                *(link(CHANGE_ADDED, start, ident, source, target, serial=1000 * stop + ident) for ident in (1, 2)),
                *(link(CHANGE_STATE, stop, ident, source, target, PAUSED, LINK_ACTIVE, 1000 * stop + ident)
                  for ident in (1, 2))]

    def test_each_cycle_of_one_view_keeps_its_own_duration(self):
        reading = self.apply(self.cycle(10, 11) + self.cycle(25, 26) + self.cycle(40, 42), view((60, 43)))
        self.assertEqual(self.rows(reading), [(61, 44, 44, 1, True), (61, 44, 44, 1, True), (61, 44, 44, 2, True)])
        self.assertTrue(reading.complete)

    def test_a_break_spanning_views_waits_for_every_channel_and_the_view(self):
        events = self.cycle(10, 70)
        self.assertEqual(self.apply(events[:4], view()).breaks, ())
        self.assertEqual(self.apply(events[4:5], view()).breaks, ())
        self.assertEqual(self.apply(events[5:], view()).breaks, ())
        self.assertEqual(self.rows(self.apply([], view((60, 43)))), [(61, 44, 44, 60, True)])

    def test_paused_links_are_not_reported_as_recreated(self):
        events = [link(CHANGE_STATE, 5, 1, 61, 44, LINK_ACTIVE, PAUSED), link(CHANGE_STATE, 9, 1, 61, 44, PAUSED, LINK_ACTIVE)]
        self.assertEqual(self.rows(self.apply(events, view((60, 43)))), [(61, 44, 44, 4, False)])

    def test_one_destination_never_restores_another(self):
        lost = [link(CHANGE_REMOVED, 10, ident, 61, 51, LINK_ACTIVE) for ident in (3, 4)]
        both = view((60, 43))
        self.assertEqual(self.apply(lost, both).breaks, ())
        reading = self.apply(self.cycle(20, 21), both)
        self.assertEqual(self.rows(reading), [(61, 44, 44, 1, True)])
        back = [link(CHANGE_STATE, 30, ident, 61, 51, PAUSED, LINK_ACTIVE) for ident in (5, 6)]
        reading = self.apply(back, view((60, 43), (60, 50)))
        self.assertEqual(self.rows(reading)[1:], [(61, 51, 51, 20, True)])
        self.assertEqual(reading.sinks, {(43, 44), (50, 51)})

    def test_two_losses_and_one_new_destination_stay_undecided(self):
        events = [link(CHANGE_REMOVED, 10, 1, 61, 44, LINK_ACTIVE), link(CHANGE_REMOVED, 10, 2, 61, 51, LINK_ACTIVE),
                  link(CHANGE_STATE, 12, 3, 61, 71, PAUSED, LINK_ACTIVE)]
        self.assertEqual(self.apply(events, view((60, 70), sinks=((70, 71),))).breaks, ())

    def test_recycled_sink_ids_and_round_trips_are_told_apart_by_serial(self):
        events = self.cycle(10, 12, sink=44, target=80) + self.cycle(30, 33, sink=80, target=90)
        reading = self.apply(events, view((60, 43), sinks=((43, 90),)))
        self.assertEqual(self.rows(reading), [(61, 44, 80, 2, True), (61, 80, 90, 3, True)])
        self.assertEqual(reading.sinks, {(43, 90)})

    def test_recreated_stream_with_a_recycled_id_is_not_a_reconnection(self):
        events = [link(CHANGE_REMOVED, 10, 1, 61, 44, LINK_ACTIVE), link(CHANGE_STATE, 12, 1, 99, 44, PAUSED, LINK_ACTIVE)]
        reading = self.apply(events, view((60, 43), streams=((60, 99),)))
        self.assertEqual((reading.breaks, reading.complete, self.history.losses), ((), True, {}))

    def play(self, *steps, links=None):
        """Steps are (ms, sink, signed number of links), from links already active."""
        links = links if links is not None else {}
        serials = count(max((serial for row in links.values() for serial in row), default=100) + 1)
        events = []
        for time_ms, sink, number in steps:
            row = links.setdefault(sink, [])
            for _ in range(abs(number)):
                if number < 0:
                    events.append(link(CHANGE_REMOVED, time_ms, 1, 61, sink, LINK_ACTIVE, serial=row.pop(0)))
                else:
                    row.append(next(serials))
                    events.append(link(CHANGE_STATE, time_ms, 1, 61, sink, PAUSED, LINK_ACTIVE, row[-1]))
        ids = {44: 43, 51: 50, 71: 70}
        sinks = tuple((ident, serial) for serial, ident in ids.items())
        return links, events, view(*((60, ids[sink]) for sink, row in links.items() for _ in row), sinks=sinks)

    def follow(self, *steps, links=None, now_ms=1000):
        links, events, objects = self.play(*steps, links=links)
        return links, self.apply(events, objects, now_ms=now_ms)

    def test_links_added_to_a_kept_destination_are_not_a_move(self):
        links, reading = self.follow((1, 44, 2), (1, 51, 2))
        links, reading = self.follow((10, 44, -2), (12, 51, 2), links=links)
        self.assertEqual((reading.breaks, reading.complete), ((), True))
        links, reading = self.follow((20, 71, 2), links=links)
        self.assertEqual(reading.breaks, ())
        self.assertEqual(self.rows(self.follow((30, 44, 2), links=links)[1]), [(61, 44, 44, 20, True)])

    def test_each_pair_is_confirmed_on_its_own(self):
        links, _ = self.follow((1, 44, 2), (1, 51, 2))
        links, reading = self.follow((10, 44, -2), (11, 44, 2), (12, 51, -2), (15, 51, 2), (20, 44, -2), links=links)
        self.assertEqual(self.rows(reading), [(61, 51, 51, 3, True)])
        links, reading = self.follow((40, 44, 2), links=links)
        self.assertEqual(self.rows(reading), [(61, 44, 44, 1, True), (61, 51, 51, 3, True), (61, 44, 44, 20, True)])

    def test_a_chain_is_proven_by_its_last_destination(self):
        links, _ = self.follow((1, 44, 2))
        steps = (10, 44, -2), (12, 51, 2), (20, 51, -2), (23, 51, 2), (30, 51, -2), (34, 71, 2)
        _, reading = self.follow(*steps, links=links)
        self.assertEqual(self.rows(reading), [(61, 44, 51, 2, True), (61, 51, 51, 3, True), (61, 51, 71, 4, True)])

    def test_two_new_destinations_are_undecided_in_any_order(self):
        for order in ((51, 51, 71, 71), (51, 71, 51, 71), (71, 51, 51, 71)):
            with self.subTest(order=order):
                self.history = LinkHistory()
                links, _ = self.follow((1, 44, 2))
                steps = [(12 + index, sink, 1) for index, sink in enumerate(order)]
                self.assertEqual(self.follow((10, 44, -2), *steps, links=links)[1].breaks, ())

    def test_a_partial_destination_does_not_hide_the_next_move(self):
        links, _ = self.follow((1, 44, 2))
        links, reading = self.follow((10, 44, -2), (12, 51, 1), (13, 51, -1), (15, 44, 2), links=links)
        self.assertEqual(self.rows(reading), [(61, 44, 44, 5, True)])
        self.assertEqual(self.rows(self.follow((30, 44, -2), (33, 71, 2), links=links)[1])[1:], [(61, 44, 71, 3, True)])

    def test_links_replaced_before_their_removal_were_never_interrupted(self):
        links, _ = self.follow((1, 44, 2))
        links, reading = self.follow((10, 44, 2), (12, 44, -2), links=links)
        self.assertEqual((reading.breaks, self.history.losses), ((), {}))
        self.assertEqual(self.rows(self.follow((20, 44, -2), (24, 44, 2), links=links)[1]), [(61, 44, 44, 4, True)])

    def test_a_replacement_seen_by_an_earlier_view_is_not_a_reconnection(self):
        for first in (2, 4):  # The replacement comes with a second view, or is already in the first one.
            with self.subTest(first=first):
                self.history = LinkHistory()
                links, _ = self.follow((1, 44, first))
                if first == 2:
                    links, _ = self.follow((10, 44, 2), links=links)
                links, reading = self.follow((12, 44, -2), links=links)
                self.assertEqual(reading.breaks, ())
                links, reading = self.follow((20, 44, 2), links=links)
                self.assertEqual((reading.breaks, reading.complete), ((), True))
                links, reading = self.follow((30, 44, -4), (33, 44, 4), links=links)
                self.assertEqual(self.rows(reading), [(61, 44, 44, 3, True)])

    def test_a_pair_that_kept_a_link_was_not_interrupted(self):
        links, _ = self.follow((1, 44, 2))
        links, reading = self.follow((10, 44, -1), (14, 44, 1), links=links)
        self.assertEqual((reading.breaks, self.history.losses), ((), {}))
        links, _ = self.follow((20, 44, -1), links=links)
        links, reading = self.follow((30, 44, -1), (35, 44, 1), links=links)
        self.assertEqual(self.rows(reading), [(61, 44, 44, 5, True)])

    def test_a_new_link_does_not_stand_for_a_paused_one(self):
        self.follow((1, 44, 1))
        objects = view((60, 43), (60, 43))
        events = [link(CHANGE_STATE, 10, 1, 61, 44, LINK_ACTIVE, PAUSED, 101),
                  link(CHANGE_STATE, 12, 2, 61, 44, PAUSED, LINK_ACTIVE, 102)]
        self.assertEqual(self.apply(events, view((60, 43))).breaks, ())
        back = [link(CHANGE_STATE, 19, 1, 61, 44, PAUSED, LINK_ACTIVE, 101)]
        self.assertEqual(self.rows(self.apply(back, objects)), [(61, 44, 44, 9, False)])
        self.history = LinkHistory()
        self.follow((1, 44, 1))
        removed = [link(CHANGE_REMOVED, 14, 1, 61, 44, PAUSED, serial=101)]
        self.assertEqual(self.rows(self.apply(events + removed, view((60, 43)))), [(61, 44, 44, 2, True)])

    def test_unconfirmed_restorations_expire_and_are_never_published_late(self):
        links, _ = self.follow((1, 44, 2), (1, 51, 2))
        links, reading = self.follow((10, 44, -2), (11, 44, 2), (20, 44, -2), links=links)
        self.assertEqual((reading.breaks, len(self.history.unconfirmed)), ((), 1))
        late = MAX_AGE_NS // 10**6 + 11
        self.assertTrue(self.history.reading(late * 10**6).complete)
        self.assertEqual((self.history.unconfirmed, len(self.history.losses)), ([], 1))
        _, reading = self.follow((late, 44, 2), links=links, now_ms=late)
        self.assertEqual(self.rows(reading), [(61, 44, 44, late - 20, True)])
        self.assertTrue(reading.complete)

    def test_expired_rows_are_not_a_truncation(self):
        links, _ = self.follow((1, 44, 2))
        old = [step for index in range(MAX_BREAKS) for step in ((10 + index, 44, -2), (11 + index, 44, 2))]
        links, reading = self.follow(*old, links=links)
        self.assertEqual((len(reading.breaks), reading.complete), (MAX_BREAKS, True))
        late = MAX_AGE_NS // 10**6 + 100
        _, reading = self.follow((late, 44, -2), (late + 1, 44, 2), links=links, now_ms=late + 1)
        self.assertEqual((self.rows(reading), reading.complete), ([(61, 44, 44, 1, True)], True))

    def test_pending_rows_and_losses_are_bounded_and_say_so(self):
        cycles = [step for index in range(MAX_PENDING + 5) for step in ((10 + index, 44, -2), (11 + index, 44, 2))]
        links, _ = self.follow((1, 44, 2))
        _, reading = self.follow(*cycles, (900, 44, -2), links=links)
        self.assertEqual((reading.breaks, reading.complete, len(self.history.unconfirmed)), ((), False, MAX_PENDING))
        self.history = LinkHistory()
        lost = [link(CHANGE_REMOVED, 10 + index, 1, 61, 1000 + index, LINK_ACTIVE) for index in range(MAX_PENDING + 1)]
        reading = self.apply(lost, view())
        self.assertEqual((reading.complete, len(self.history.losses)), (False, MAX_PENDING))
        self.assertEqual(self.history.gap_ns, 10 * 10**6)

    def test_events_after_a_hole_are_not_interpreted(self):
        reading = self.apply(self.cycle(10, 11), view((60, 43)), lost=2)
        self.assertEqual((reading.breaks, reading.complete, self.history.losses), ((), False, {}))
        self.assertEqual(self.rows(self.apply(self.cycle(20, 21), view((60, 43)))), [(61, 44, 44, 1, True)])

    def test_recording_links_are_ignored(self):
        self.assertEqual(self.apply(self.cycle(1, 2, sink=61, source=44), view((43, 60))).breaks, ())

    def test_truncation_lost_events_and_unknown_peers_are_reported_until_they_expire(self):
        events = [event for index in range(MAX_BREAKS + 1) for event in self.cycle(index * 10, index * 10 + 1)]
        reading = self.apply(events, view((60, 43)))
        self.assertEqual((len(reading.breaks), reading.complete), (MAX_BREAKS, False))
        self.assertEqual(reading.breaks[0].lost_ns, 10 * 10**6)
        self.assertTrue(self.history.reading(MAX_AGE_NS).complete)
        self.assertEqual(self.history.reading(MAX_AGE_NS + SECOND).breaks, ())
        for events, lost in (([], 3), ([link(CHANGE_REMOVED, 1000, 1, 0, 44, LINK_ACTIVE)], 0)):
            self.history = LinkHistory()
            self.assertFalse(self.apply(events, view((60, 43)), lost=lost).complete)
            self.assertTrue(self.history.reading(SECOND + MAX_AGE_NS).complete)


if __name__ == "__main__":
    unittest.main()
