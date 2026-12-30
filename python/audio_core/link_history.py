# SPDX-License-Identifier: GPL-2.0-only
"""Interpret confirmed link transitions. No command may depend on this history.

The native journal retains the notifications. This keeps only the interruptions
derived from them, for the same time and the same connection. A restored link
says nothing about the sound, and a format change alone is not an interruption.

Links are followed by source and sink, so that a stream playing to several
outputs never reports the return of one as the return of another. A stream is
said to have moved only when it lost its single output, then gained another.
An interruption means that no link was left, not that one of several was lost.
Anything less certain is left out.
"""
from collections import Counter
from dataclasses import dataclass, field

from audio_types import LinkBreak, LinkReading
from pipewire_native import (CHANGE_REMOVED, CHANGE_STATE, KIND_LINK, KNOWN_AFTER, KNOWN_BEFORE, LINK_ACTIVE)

MAX_AGE_NS = 300 * 10**9
MAX_BREAKS = 32
MAX_PENDING = 128  # Open losses, and likewise restorations not confirmed yet.


@dataclass
class Loss:
    """Links between one source and one sink that stopped being active."""
    time_ns: int
    alone: bool  # No other destination was active when it began, nor since.
    missing: dict = field(default_factory=dict)  # link serial: removed
    restored_ns: int = 0
    removed: bool = False
    broken: bool = False  # No link was left at some point.
    settled: bool = False  # The source went on without these links.
    target: int | None = None
    gained: int = 0


class LinkHistory:
    def __init__(self):
        self.sinks = {}
        self.others = set()
        self.linked = Counter()  # Active links by pair, in the last view.
        self.active = Counter()  # The same, following the events.
        self.spares = {}  # Pair: links added to those of the last view, with their time.
        self.losses = {}
        self.unconfirmed = []
        self.breaks = ()
        self.gap_ns = None

    def incomplete(self, time_ns):
        self.gap_ns = max(time_ns, self.gap_ns or 0)

    def expire(self, now_ns):
        oldest = now_ns - MAX_AGE_NS
        if self.gap_ns is not None and self.gap_ns <= oldest:
            self.gap_ns = None
        self.losses = {pair: loss for pair, loss in self.losses.items() if loss.time_ns > oldest}
        self.unconfirmed = [row for row in self.unconfirmed if row.lost_ns > oldest]
        self.breaks = tuple(row for row in self.breaks if row.lost_ns > oldest)

    def reading(self, now_ns):
        """Drop what is older than the retention, even without any event."""
        self.expire(now_ns)
        return LinkReading(self.breaks, self.gap_ns is None,
                           frozenset((ident, serial) for serial, ident in self.sinks.items()))

    def elsewhere(self, *pairs):
        """Whether the source of these pairs has an active link outside them."""
        return any(count > 0 and pair[0] == pairs[0][0] and pair not in pairs for pair, count in self.active.items())

    def close(self, pair, after):
        loss = self.losses.pop(pair)
        # Fewer links are not an interruption: a replacement may already have
        # been active, even before the first view, and then hides which is which.
        if loss.broken and loss.restored_ns > loss.time_ns:
            self.unconfirmed.append(LinkBreak(*pair, after, loss.time_ns, loss.restored_ns, loss.removed))
        for other, remaining in self.losses.items():
            if other[0] == pair[0]:
                remaining.settled = True

    def replaced(self, pair, serial, time_ns):
        loss = self.losses[pair]
        del loss.missing[serial]
        loss.restored_ns = max(loss.restored_ns, time_ns)
        if not loss.missing:
            self.close(pair, pair[1])

    def lost(self, pair, serial, removed, time_ns):
        spares = self.spares.get(pair, {})
        spare = spares.pop(serial, None) is not None
        loss = self.losses.get(pair)
        if spare:
            if loss and self.active[pair] <= 0:
                loss.broken = True
            return
        if loss is None or loss.settled:
            loss = self.losses[pair] = Loss(time_ns, not self.elsewhere(pair))
            for other, earlier in self.losses.items():
                if other[0] == pair[0] and earlier.target == pair[1]:
                    earlier.settled = True
        loss.missing[serial] = False
        loss.broken |= self.active[pair] <= 0
        if removed:
            self.removed(pair, serial)

    def removed(self, pair, serial):
        """Only a removed link can be replaced. A paused one may still resume."""
        loss = self.losses.get(pair)
        if loss is None or serial not in loss.missing:
            return
        loss.missing[serial] = loss.removed = True
        if spares := self.spares.get(pair):
            self.replaced(pair, serial, spares.pop(next(iter(spares))))

    def gained(self, pair, serial, time_ns):
        loss = self.losses.get(pair)
        if loss is None and self.moved(pair, time_ns):
            return
        # The source also plays here: its other losses are no longer replaceable
        # by a single destination, nor are the moves this view has yet to prove.
        for other, open_loss in self.losses.items():
            if other[0] == pair[0] and other != pair:
                open_loss.alone = False
        if self.unconfirmed and self.elsewhere(pair):
            self.unconfirmed = [row for row in self.unconfirmed if row.stream != pair[0] or row.before == row.after
                                or row.after == pair[1] or self.active[row.stream, row.after] <= 0]
        if loss:
            former = serial if serial in loss.missing else next(
                (other for other, removed in loss.missing.items() if removed), None)
            if former is not None:
                self.replaced(pair, former, time_ns)
                return
        if loss or self.linked[pair]:
            self.spares.setdefault(pair, {})[serial] = time_ns

    def moved(self, pair, time_ns):
        """Whether this link takes over the only destination its source had."""
        lost = [other for other, loss in self.losses.items() if other[0] == pair[0] and not loss.settled]
        if len(lost) != 1 or self.elsewhere(pair):
            return False
        loss = self.losses[lost[0]]
        if not loss.alone or not all(loss.missing.values()) or loss.target != pair[1] and self.active[pair] != 1:
            return False
        if loss.target != pair[1]:
            loss.target, loss.gained = pair[1], 0
        loss.gained += 1
        loss.restored_ns = time_ns
        if loss.gained == len(loss.missing):
            self.close(lost[0], pair[1])
        return True

    def follow(self, event):
        pair = tuple(event.peer_serial)
        if not all(pair) or not event.serial:
            self.incomplete(event.time_ns)
            return
        if pair[1] in self.others:
            return
        removed = event.change == CHANGE_REMOVED
        if event.flags & KNOWN_BEFORE and event.before[0] == LINK_ACTIVE:
            self.active[pair] -= 1
            self.lost(pair, event.serial, removed, event.time_ns)
        elif removed:
            self.removed(pair, event.serial)
        elif event.flags & KNOWN_AFTER and event.after[0] == LINK_ACTIVE:
            self.active[pair] += 1
            self.gained(pair, event.serial, event.time_ns)

    def confirm(self):
        """Publish what the view proves: a restored pair still active, and the steps that led to it."""
        waiting, confirmed, proven = [], [], {pair for pair, count in self.linked.items() if count > 0}
        for row in reversed(self.unconfirmed):
            if (row.stream, row.after) in proven:
                proven.add((row.stream, row.before))
                confirmed.append(row)
            else:
                waiting.append(row)
        self.unconfirmed = waiting[::-1]
        if confirmed:
            # A row confirmed late keeps its own place in time.
            self.breaks = tuple(sorted((*self.breaks, *confirmed), key=lambda row: (row.restored_ns, row.lost_ns)))

    def bound(self):
        """Dropping something still in its retention is a gap, for as long as it would have been kept."""
        dropped = [row.lost_ns for row in (*self.breaks[:-MAX_BREAKS], *self.unconfirmed[:-MAX_PENDING])]
        self.breaks, self.unconfirmed = self.breaks[-MAX_BREAKS:], self.unconfirmed[-MAX_PENDING:]
        oldest = sorted(self.losses, key=lambda pair: self.losses[pair].time_ns)[:-MAX_PENDING]
        dropped += [self.losses.pop(pair).time_ns for pair in oldest]
        if dropped:
            self.incomplete(max(dropped))

    def update(self, events, lost, objects, now_ns):
        """Apply the events confirmed by this view, then compare with the view itself."""
        nodes, links = {}, []
        for obj in objects:
            info = obj.get("info") or {}
            kind = obj["type"].rsplit(":", 1)[-1]
            if kind == "Node":
                props = info.get("props") or {}
                nodes[obj["id"]] = props.get("object.serial"), props.get("media.class")
            elif kind == "Link" and info.get("state") == "active":
                links.append((info.get("output-node-id"), info.get("input-node-id")))
        # A node removed since the last view is still named by these events.
        others = {serial for serial, media in nodes.values() if media != "Audio/Sink"}
        self.others |= others
        if lost:
            # What follows a hole cannot be told from what it hides.
            self.losses.clear()
            self.unconfirmed.clear()
            self.incomplete(now_ns)
        else:
            for event in events:
                if event.kind == KIND_LINK and event.change in (CHANGE_REMOVED, CHANGE_STATE):
                    self.follow(event)
        self.others = others
        self.sinks = {serial: ident for ident, (serial, media) in nodes.items() if media == "Audio/Sink"}
        sources = {serial for serial, _ in nodes.values()}
        self.linked = Counter((nodes[source][0], nodes[sink][0]) for source, sink in links
                              if source in nodes and sink in nodes and nodes[sink][1] == "Audio/Sink")
        self.active = self.linked.copy()
        self.spares.clear()
        self.losses = {pair: loss for pair, loss in self.losses.items() if pair[0] in sources}
        self.unconfirmed = [row for row in self.unconfirmed if row.stream in sources]
        for pair, loss in self.losses.items():
            loss.settled |= self.elsewhere((pair[0], loss.target))
        self.expire(now_ns)
        self.confirm()
        self.bound()
