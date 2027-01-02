# SPDX-License-Identifier: GPL-2.0-only
"""Read-only observation caches owned by the serial audio worker.

The command paths never borrow these values. ALSA event handling follows SBC's
subscription/rescan/refresh_info pattern. PipeWire monitor records are used
only for display; a writer still obtains an independent fresh observation.
"""
from contextvars import ContextVar
from dataclasses import replace
import errno
import json
import logging
import os
from pathlib import Path
import select
import subprocess
import time

from audio_core.link_history import MAX_AGE_NS, LinkHistory
from audio_types import LinkReading
from pipewire_native import GraphReader, JournalPolicy, PENDING, FRESH_TIMEOUT
from sbae9kit import mixer

LOG = logging.getLogger("open_blaster.observer")
OBSERVATION = ContextVar("audio_observation", default=None)
ALSA_RECONCILE = 2.5
GRAPH_RECONCILE = 10.0
# The 200 ms GLib tick can reach the original 400 ms PCM cadence despite
# small scheduling jitter, while delivering control events on either tick.
PCM_INTERVAL = .38
EVENT_LIMIT = 4096
GRAPH_LIMIT = 16 * 1024 * 1024
# Five minutes, in memory only. The first of the three limits applies.
JOURNAL = JournalPolicy(max_age_ns=MAX_AGE_NS, max_bytes=2 * 1024 * 1024, max_events=4096)


class MixerReadback:
    """One observation-only handle, no setters or unverified ioctls."""

    def __init__(self, card):
        self.handle = mixer.Mixer(card.id)
        self.values = {}
        self.failed = False
        self.deadline = 0
        try:
            self.handle.verify_card(card.index, card.id)
            self.fd = self.handle.subscribe()
        except BaseException:
            self.handle.close()
            raise

    @property
    def controls(self):
        return self.handle.controls

    @property
    def by_numid(self):
        return self.handle.by_numid

    def named(self, *args, **kwargs):
        return self.handle.named(*args, **kwargs)

    def close(self):
        self.values.clear()
        self.handle.close()

    def pending(self, now):
        if now >= self.deadline:
            return True
        poll = select.poll()
        poll.register(self.fd, select.POLLIN)
        return bool(poll.poll(0))

    def update(self, card, now):
        self.handle.verify_card(card.index, card.id)
        poll = select.poll()
        poll.register(self.fd, select.POLLIN)
        ready = poll.poll(0)
        if any(mask & (select.POLLERR | select.POLLHUP | select.POLLNVAL) for _, mask in ready):
            raise OSError(errno.ENODEV, "ALSA event connection lost")
        events = self.handle.read_events(limit=EVENT_LIMIT) if ready else []
        if events:
            self.handle.verify_card(card.index, card.id)
        rescan = now >= self.deadline or len(events) >= EVENT_LIMIT
        changed = set()
        for numid, mask in events:
            if (mask == mixer.EVENT_MASK_REMOVE or mask & mixer.EVENT_MASK_ADD
                    or numid not in self.by_numid):
                rescan = True
            changed.add(numid)
        if rescan:
            self.handle.rescan()
            self.values.clear()
            self.deadline = now + ALSA_RECONCILE
        else:
            for numid in {numid for numid, mask in events if mask & mixer.EVENT_MASK_INFO}:
                if self.handle.refresh_info(numid) is None:
                    raise OSError(errno.ESTALE, "ALSA control metadata unavailable")
            for numid in changed:
                self.values.pop(numid, None)
        return rescan or bool(events)

    def get(self, name, *, channels=False):
        control = mixer.resolve(self.controls, self.by_numid, name)
        # Identity and the driver's lost-card indicator are always live reads.
        try:
            if control.numid not in self.values or control.name in ("Card Model", "Card Answering"):
                self.values[control.numid] = self.handle.get(control, channels=True)
            values = self.values[control.numid]
        except OSError:
            self.failed = True
            raise
        return values if channels else values[0]

    def get_iec958(self, name):
        control = mixer.resolve(self.controls, self.by_numid, name)
        try:
            if control.numid not in self.values:
                self.values[control.numid] = self.handle.get_iec958(control)
            return self.values[control.numid]
        except OSError:
            self.failed = True
            raise


def decode_pw_dump(raw):
    """Decode one inventory or update, leaving removals and metadata values intact."""
    objects = json.loads(raw)
    if not isinstance(objects, list):
        raise ValueError("Invalid pw-dump batch")
    for obj in objects:
        if not isinstance(obj, dict):
            raise ValueError("Invalid pw-dump object")
        # Newer pw-dump writes unset properties as null. Only filter the
        # object's property maps, never route parameters or metadata entries.
        for owner in (obj, obj.get("info")):
            if isinstance(owner, dict):
                props = owner.get("props")
                if isinstance(props, dict) and None in props.values():
                    owner["props"] = {key: value for key, value in props.items() if value is not None}
    return objects


def graph_kind(obj):
    return obj.get("type", "").rsplit(":", 1)[-1]


def relevant(obj):
    kind = graph_kind(obj)
    if kind in ("Node", "Device", "Port", "Link"):
        return True
    if kind == "Metadata":
        props = obj.get("props") or {}
        if not isinstance(props, dict):
            raise ValueError("Invalid monitor metadata properties")
        return props.get("metadata.name") in ("default", "settings")
    if kind == "Client":
        info = obj.get("info") or {}
        props = info.get("props") or {} if isinstance(info, dict) else None
        if not isinstance(props, dict):
            raise ValueError("Invalid monitor client properties")
        return props.get("application.process.binary") == "wireplumber"
    return False


class GraphMonitor:
    """Follow the graph on a private Core, or through pw-dump when refused.

    The direct reader returns complete changed objects and the live ids.

    With pw-dump, complete objects replace their prior versions. Metadata
    updates are deltas, and deletions can be empty arrays. Merge explicit
    subject-zero assignments; obtain a new inventory for ambiguous deletions,
    replacement or malformed records.
    """

    def __init__(self):
        self.reader = None
        self.refused = False
        self.waiting_since = None
        self.process = None
        self.endpoint = None
        self.buffer = bytearray()
        self.objects = None
        self.links = None
        self.interrupted = False
        self.revision = 0
        self.deadline = self.retry = 0

    def close(self):
        process, self.process = self.process, None
        reader, self.reader = self.reader, None
        self.waiting_since = None
        # Whatever the reason, the former history is gone and nothing is
        # followed until the next direct view: silence would be misleading.
        self.interrupted |= self.objects is not None
        self.objects = None
        self.links = None
        self.buffer.clear()
        self.endpoint = None
        if reader:
            reader.close()
        if process:
            try:
                # pw-dump may be blocked writing a burst into a full pipe.
                # Releasing the read end lets it exit instead of delaying
                # renewal until the termination timeout.
                process.stdout.close()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=.3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        self.revision += 1

    def start(self, environment, endpoint, now):
        self.close()
        self.endpoint = endpoint
        self.deadline = now + GRAPH_RECONCILE
        # A refusal selects pw-dump until its next renewal, then tries again.
        refused, self.refused = self.refused, False
        if not refused:
            try:
                self.reader = GraphReader(environment, journal=JOURNAL)
                self.links = LinkHistory()
                return
            except (OSError, ValueError) as error:
                LOG.debug("Direct PipeWire monitor unavailable: %s", error)
        self.process = subprocess.Popen(
            ["pw-dump", "--monitor", "--no-colors"], env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        os.set_blocking(self.process.stdout.fileno(), False)

    @staticmethod
    def readable(fd, wait=0):
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        return bool(poll.poll(round(wait * 1000)))

    def pending(self, now):
        try:
            if self.reader:
                return (now >= self.deadline or self.waiting_since is not None
                        or self.readable(self.reader.fd))
            if self.process is None:
                return now >= self.retry
            return (now >= self.deadline or self.process.poll() is not None
                    or self.readable(self.process.stdout))
        except (OSError, ValueError):
            return True

    def apply(self, batch):
        if not isinstance(batch, list):
            raise ValueError("Invalid monitor batch")
        initial = self.objects is None
        objects = {} if initial else self.objects
        seen = set()
        changed = initial
        for obj in batch:
            if (not isinstance(obj, dict) or type(obj.get("id")) is not int
                    or not 0 <= obj["id"] < 2**31 or obj["id"] in seen):
                raise ValueError("Invalid or duplicated monitor id")
            ident = obj["id"]
            seen.add(ident)
            old = objects.get(ident)
            if obj.get("info", False) is None and "type" not in obj:
                if initial:
                    raise ValueError("Removal in initial monitor inventory")
                if old is not None:
                    del objects[ident]
                    changed = True
                continue
            if not isinstance(obj.get("type"), str):
                raise ValueError("Missing monitor object type")
            info = obj.get("info")
            if info is not None and (not isinstance(info, dict) or any(
                    info.get(key) is not None and not isinstance(info[key], dict)
                    for key in ("props", "params"))):
                raise ValueError("Invalid monitor object information")
            if not relevant(obj):
                if old is not None:
                    del objects[ident]
                    changed = True
                continue
            if graph_kind(obj) == "Metadata" and old is not None:
                entries = obj.get("metadata")
                previous = old.get("metadata")
                if (not isinstance(entries, list) or not entries or not isinstance(previous, list)
                        or old.get("props") != obj.get("props") or any(
                            not isinstance(entry, dict) or type(entry.get("subject")) is not int
                            for entry in (*entries, *previous))):
                    return False
                updates = [entry for entry in entries if entry["subject"] == 0]
                if not updates:
                    continue
                if any(not isinstance(entry.get("key"), str) or entry.get("value") is None for entry in updates):
                    return False
                keys = {entry["key"] for entry in updates}
                previous_keys = [entry.get("key") for entry in previous if entry["subject"] == 0]
                if (len(keys) != len(updates) or any(not isinstance(key, str) for key in previous_keys)
                        or len(set(previous_keys)) != len(previous_keys)):
                    return False
                # Only subject zero is consumed by decode_session. Preserve
                # unmodified defaults and settings, including other subjects.
                obj = dict(obj, metadata=[entry for entry in previous
                                          if entry["subject"] != 0 or entry["key"] not in keys] + updates)
            if old != obj:
                objects[ident] = obj
                changed = True
        self.objects = objects
        if changed:
            self.revision += 1
        return True

    def update(self, wait, now):
        """Merge a complete view from the direct reader, if there is one."""
        changes = self.reader.read(wait)
        if changes is PENDING:
            if self.waiting_since is None:
                self.waiting_since = now
            elif now - self.waiting_since >= FRESH_TIMEOUT:
                raise TimeoutError(errno.ETIMEDOUT, "Incomplete PipeWire barrier")
            return
        if changes is None:
            return
        self.waiting_since = None
        rows, live = changes
        previous = self.objects
        objects = {ident: previous[ident] for ident in live if ident in previous} if previous else {}
        changed = previous is None or len(objects) != len(previous)
        for obj in rows:
            ident = obj["id"]
            if not relevant(obj):
                changed = objects.pop(ident, None) is not None or changed
            elif objects.get(ident) != obj:
                objects[ident] = obj
                changed = True
        self.objects = objects
        if changed:
            self.revision += 1
        now_ns = time.monotonic_ns()
        self.links.update(*self.reader.events(), objects.values(), now_ns)
        if self.interrupted:
            self.links.incomplete(now_ns)  # The gap ends with this first view.
            self.interrupted = False

    def link_reading(self):
        """pw-dump does not follow transitions: its history is always incomplete."""
        return self.links.reading(time.monotonic_ns()) if self.links else LinkReading((), False, frozenset())

    def drain(self, wait=0, now=None):
        if self.reader:
            self.update(wait, time.monotonic() if now is None else now)
            return
        fd = self.process.stdout.fileno()
        if wait and not self.readable(fd, wait):
            return
        total = 0
        while total < GRAPH_LIMIT:
            try:
                block = os.read(fd, 65536)
            except BlockingIOError:
                break
            if not block:
                raise OSError(errno.EPIPE, "PipeWire monitor ended")
            total += len(block)
            self.buffer.extend(block)
            # pw-dump's top-level array terminates at a column-zero ']'.
            # Nested structures are indented, JSON strings escape newlines.
            while (end := self.buffer.find(b"\n]\n")) >= 0:
                # Newer pw-dump puts a comma on its own line between arrays.
                # Keep it buffered until the following array is complete.
                start = 2 if self.objects is not None and self.buffer.startswith(b",\n") else 0
                batch = decode_pw_dump(self.buffer[start:end + 2])
                del self.buffer[:end + 3]
                if not self.apply(batch):
                    raise ValueError("PipeWire metadata changed; renew inventory")
            if len(self.buffer) > GRAPH_LIMIT:
                raise ValueError("Oversized PipeWire monitor record")
        if total >= GRAPH_LIMIT:
            raise ValueError("PipeWire monitor backlog exceeds bound")

    def poll(self, environment, now, *, wait_for_view=False):
        directory = environment.get("PIPEWIRE_RUNTIME_DIR") or environment.get("XDG_RUNTIME_DIR")
        remote = environment.get("PIPEWIRE_REMOTE", "pipewire-0")
        try:
            if not directory or Path(remote).name != remote:
                raise OSError("Invalid PipeWire endpoint")
            path = Path(directory) / remote
            details = path.stat()
            endpoint = path, details.st_dev, details.st_ino
        except OSError:
            self.close()
            self.retry = now + .4
            return None
        if now < self.retry and not self.process and not self.reader:
            return None
        try:
            if self.reader and endpoint == self.endpoint:
                if now >= self.deadline and self.waiting_since is None:
                    self.reader.reconcile()
                    self.deadline = now + GRAPH_RECONCILE
            elif not self.process or endpoint != self.endpoint or now >= self.deadline:
                self.start(environment, endpoint, now)
            self.drain(.25 if self.objects is None else 0, now)
            if wait_for_view and self.waiting_since is not None:
                # The worker must distinguish a barrier in flight from a lost
                # session. Wait only for the remainder of this same barrier.
                deadline = self.waiting_since + FRESH_TIMEOUT
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    self.update(remaining, now)
                if self.waiting_since is not None or time.monotonic() >= deadline:
                    raise TimeoutError(errno.ETIMEDOUT, "Incomplete PipeWire barrier")
                details = path.stat()
                if (path, details.st_dev, details.st_ino) != self.endpoint:
                    raise OSError(errno.ESTALE, "PipeWire endpoint replaced during barrier")
            if self.process and self.process.poll() is not None:
                raise OSError("PipeWire monitor exited")
        except (OSError, ValueError) as error:
            if self.reader:
                self.refused = (self.objects is None or isinstance(error, (PermissionError, ValueError))
                                or error.errno in (errno.EACCES, errno.EPERM, errno.ENOTSUP,
                                                   errno.EPROTO, errno.EOVERFLOW))
            LOG.debug("PipeWire monitor renewal: %s", error)
            self.close()
            self.retry = now + .4
            return None
        if self.waiting_since is not None or self.objects is None or self.buffer.strip():
            return None
        return tuple(self.objects.values())


class AudioObserver:
    """Persistent observation state, exclusively used by the audio worker."""

    def __init__(self):
        self.mixer = None
        self.card_identity = None
        self.graph = GraphMonitor()
        self.session_key = None
        self.session = None
        self.unresponsive = None
        self.last_snapshot = None
        self.next_pcm = 0
        self.follow_after = 0

    def due(self, now):
        return (self.last_snapshot is None or now >= self.next_pcm
                or (self.mixer is not None and self.mixer.pending(now)) or self.graph.pending(now))

    def remember(self, snapshot, now):
        self.last_snapshot = snapshot
        self.next_pcm = now + PCM_INTERVAL

    def drop_mixer(self):
        handle, self.mixer = self.mixer, None
        self.card_identity = None
        self.session_key = None
        self.last_snapshot = None
        if handle:
            handle.close()

    def close(self):
        try:
            self.drop_mixer()
        finally:
            self.graph.close()
            self.session = None
            self.next_pcm = 0
            self.follow_after = 0

    def mixer_for(self, card, identity, now):
        if self.card_identity != identity:
            self.drop_mixer()
        if self.unresponsive == identity:
            raise OSError(errno.ENODEV, "Card stopped answering; waiting for reload")
        self.unresponsive = None
        if self.mixer is None:
            self.mixer = MixerReadback(card)
            self.card_identity = identity
        try:
            self.mixer.update(card, now)
        except BaseException:
            self.drop_mixer()
            raise
        return self.mixer

    def finish_mixer(self, answering):
        if answering is False:
            self.unresponsive = self.card_identity
            self.drop_mixer()
        elif self.mixer and self.mixer.failed:
            self.drop_mixer()

    def observe_session(self, card, pci, environment, decoder, fallback, *, upstream_output=None):
        now = time.monotonic()
        objects = self.graph.poll(environment, now, wait_for_view=True)
        if objects is None:
            self.session_key = None
            self.session = None
            if self.graph.waiting_since is not None or now < self.graph.retry:
                return None
            return self.with_links(fallback())
        # The generic ACP port can stay unchanged during an ACM switch.
        key = card, pci, self.graph.revision, upstream_output
        if key != self.session_key:
            self.session = decoder(objects, card, pci, upstream_output=upstream_output)
            self.session_key = key
        self.session = self.with_links(self.session)
        return self.session

    def with_links(self, session):
        links = self.graph.link_reading()
        return replace(session, link_history=links) if session and session.link_history != links else session
