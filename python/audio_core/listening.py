# SPDX-License-Identifier: GPL-2.0-only
"""Explicit listening sessions and channel tests with qualified destinations.

The caller supplies the existing context variables, observation and
admission functions. Streams and cleanup retain their transaction lifetime.
"""
from concurrent.futures import CancelledError
from contextlib import nullcontext
import fcntl
import logging
import os
import re
import struct
import subprocess
import time
from threading import Event

from i18n import gettext_text as tr
from sbae9kit import mixer
from audio_types import volume_percent
from tone import NativeTone, arguments, FRAMES
from audio_writer import CURRENT, WriteRefused
from cards import ae9 as ae9_card
from cards.ae9 import ae9_master_basis
from .card_readback import mixer_control
from .effects import ae9_voice_basis
from .profiles import ae9_setup_basis
from .targets import capture_level, test_layout, testable_channels, zxr_test_basis, zxr_test_pcm_valid


def ae9_listen_basis(snapshot):
    """The confirmed microphone and headphone connection and safe gain."""
    if not snapshot or not snapshot.card or not snapshot.session:
        return None
    target = snapshot.capture_target("mic")
    output = snapshot.playback_target()
    card, session = snapshot.card, snapshot.session
    if (not target or target.channels != ae9_card.STEREO_CHANNELS
            or card.driver != "0.14.1-zxr"
            or not output or output.model != "ae9" or output.route.output != "Casque"
            or card.requested_output != "Casque" or card.output != "Casque"
            or not output.route.profile_confirmed or test_layout(snapshot) != ae9_card.STEREO_CHANNELS
            or not session.ae9_route_levels or volume_percent(session.ae9_route_levels[0]) not in range(11)
            or ae9_card.active_value(card.settings, "master_volume") not in range(137)
            or ae9_card.active_value(card.settings, "line_virtual") is not False
            or ae9_card.active_value(card.capture_settings, "phantom") is not False
            or session.ae9_mic_feedback or not snapshot.capture_meter_target("mic")):
        return None
    direct = ae9_card.active_value(card.settings, "direct")
    if type(direct) is not bool:
        return None
    return (target, output, direct, ae9_master_basis(snapshot),
            ae9_card.active_value(card.capture_settings, "mic_gain"),
            ae9_card.active_value(card.capture_settings, "mic_volume"),
            card.settings.get("acm_headphones"), card.capture_settings.get("mic_jack"),
            capture_level(snapshot, "mic"))


def ae9_listen_modes(snapshot):
    basis = ae9_listen_basis(snapshot)
    if not basis or ae9_card.active_value(snapshot.card.capture_settings, "monitor") is not False:
        return ()
    reading = snapshot.card.capture_settings.get("monitor")
    # The driver fixed Voice Clarity after monitor-off in 0.12.7.
    return ("software",) if basis[2] or not reading or not reading.writable else ("hardware", "software")


def stop_owned_monitor(handle, card, target, initial, *, alsa_target_card, observe_card):
    """Only turn off our own activation on the still-open, confirmed ALSA card."""
    name = ae9_card.CAPTURE_CONTROLS["monitor"][0]

    def admit():
        if alsa_target_card(target, "ae9", acm=True) != card:
            raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))
        current = observe_card(card, target.pci)
        fields = ("module_build_id", "module_srcversion", "driver", "subsystem_id")
        if not current or any(getattr(current, k) != getattr(initial, k) for k in fields):
            raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))

    admit()
    control = mixer_control(handle, name)
    if not ae9_card.scalar_descriptor("monitor", control):
        raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))
    if handle.get(control):
        handle.set(control, False, write=lambda ctl, element: handle.write_prepared(
            ctl, element, card=(card.index, card.id), admit=admit))
    if handle.get(control) is not False:
        raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))


def listen_process(command, serial, token, *, capture=False, session_environment):
    props = ("node.dont-fallback=true node.dont-move=true node.dont-reconnect=true "
             "stream.dont-remix=true node.description=Open-Blaster-Listen ")
    props += ("openblaster.capture.token=" + token + " openblaster.listen=true" if capture
              else "openblaster.test.token=" + token)
    args = [command, "--target", str(serial), "--raw", "--format", "s16",
            "--rate", "48000", "--channels", "2", "--channel-map", "FL,FR",
            "--latency", "20ms", "-P", "{ " + props + " }", "-"]
    return subprocess.Popen(args, stdin=subprocess.DEVNULL if capture else subprocess.PIPE,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=session_environment())


def ae9_dsp_path_ready(snapshot):
    if snapshot.card.pcm_endpoint == "pcm0p" and snapshot.card.pcm and snapshot.card.processing == "DSP":
        return True
    # SBC 0.27.0 card.py, scoped to this PCI device. An inaccessible journal
    # is inconclusive; the explicit listening session can warm the path.
    up = r"switching the running stream to DSP mode|router chip stream format (0x[0-9a-f]{2} ok|now 0x)"
    down = r"DSP firmware downloaded and running|Direct Mode on"
    try:
        log = subprocess.run(["journalctl", "-k", "-b", "-q", "--no-pager", "-o", "cat",
                              "-g", f"{up}|{down}"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = [line for line in log.stdout.splitlines() if snapshot.card.pci in line]
    return log.returncode == 0 and bool(lines and re.search(up, lines[-1]))


def run_ae9_listen(target, mode, cancelled, expected, report, *, progress=None,
                   observe, TEST_TOKEN, alsa_target_card, listen_process, ae9_dsp_path_ready, Thread,
                   LISTEN_PERMISSION, LISTEN_EMITTED, change_capture, stop_owned_monitor):
    """An explicit, cancellable listening session. Never rearm it."""
    writer = CURRENT.get()
    first = observe()
    refused = tr("Microphone monitoring unavailable on this connection.")
    if (not writer or cancelled.is_set() or not expected or expected != ae9_listen_basis(first)
            or target != expected[0] or mode not in ae9_listen_modes(first)):
        return first, refused
    token = "oblisten" + os.urandom(12).hex()
    marker = TEST_TOKEN.set(token)
    card = handle = recorder = player = feeder = None
    owned = False
    emitted = Event()
    done = Event()
    expiry = 0.
    error = None
    try:
        # A silent playback explicitly warms the DSP path if needed. The
        # software path also starts silent until both exact links are observed.
        if mode == "hardware":
            card = alsa_target_card(target, "ae9", acm=True)
            if not card:
                raise WriteRefused(refused)
            handle = mixer.Mixer(card.id)
        else:
            recorder = listen_process("pw-record", target.serial, token, capture=True)
        snap = first
        if recorder or not ae9_dsp_path_ready(first):
            player = listen_process("pw-play", expected[1].route.serial, token)

            def feed():
                silence = bytes(960)
                try:
                    while not (done.is_set() or cancelled.is_set() or writer.closing.is_set()):
                        block = recorder.stdout.read(len(silence)) if recorder else silence
                        if len(block) != len(silence):
                            break
                        if recorder and time.monotonic() < expiry:
                            # Keep a generous digital margin, with no samples
                            # retained beyond this block and the playback pipes.
                            block = struct.pack("<480h", *(v // 8 for v in struct.unpack("<480h", block)))
                        else:
                            block = silence
                        player.stdin.write(block)
                        player.stdin.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    done.set()

            feeder = Thread(target=feed, daemon=True)
            feeder.start()
            deadline = time.monotonic() + 4
            while not cancelled.is_set() and not writer.closing.is_set():
                snap = observe()
                if (done.is_set() or ae9_listen_basis(snap) != expected
                        or ae9_card.active_value(snap.card.capture_settings, "monitor") is not False):
                    raise WriteRefused(refused)
                ready = (snap.session.ae9_test_links == ("FL", "FR") and snap.card.pcm_endpoint == "pcm0p"
                         and snap.card.pcm and snap.card.pcm[1] == 2)
                if recorder:
                    ready = ready and snap.ae9_capture_reader_state(target, token) is True
                if ready:
                    break
                if time.monotonic() > deadline:
                    raise WriteRefused(refused)
                cancelled.wait(.03)
        if cancelled.is_set() or writer.closing.is_set():
            raise CancelledError
        if mode == "hardware":
            if player and snap.card.processing != "DSP":
                raise WriteRefused(refused)
            permission = LISTEN_PERMISSION.set(expected)
            emission = LISTEN_EMITTED.set(emitted)
            try:
                # The normal Kit/PipeWire guard checks the fresh route and
                # all CrystalVoice controls at the moment of this write.
                after, error = change_capture(target, key="monitor", value=True,
                                              voice_expected=ae9_voice_basis(snap))
            finally:
                LISTEN_PERMISSION.reset(permission)
                LISTEN_EMITTED.reset(emission)
                owned = emitted.is_set()
            if error or not owned or not after.card or ae9_card.active_value(after.card.capture_settings, "monitor") is not True:
                raise WriteRefused(error or refused)
            # Path is warm. Release our silent stream, leaving the driver
            # responsible for its mic binding and DSP mix.
            if player:
                done.set()
                player.kill()
                player.wait()
                feeder.join()
        report(mode)
        next_report = 0.
        while not cancelled.is_set() and not writer.closing.is_set():
            snap = observe()
            state = ae9_card.active_value(snap.card.capture_settings, "monitor") if snap.card else None
            if owned and state is False:
                owned = False
                raise WriteRefused(refused)
            if ae9_listen_basis(snap) != expected or state is not owned:
                raise WriteRefused(refused)
            if recorder:
                if (done.is_set() or snap.session.ae9_test_links != ("FL", "FR")
                        or snap.ae9_capture_reader_state(target, token) is not True):
                    raise WriteRefused(refused)
                expiry = time.monotonic() + .18
            if progress and time.monotonic() >= next_report:
                progress(snap)
                next_report = time.monotonic() + .4
            cancelled.wait(.05)
    except CancelledError:
        pass
    except (OSError, ValueError) as exc:
        error = str(exc)
    finally:
        expiry = 0.
        done.set()

        def finish(operation, *args):
            nonlocal error
            try:
                operation(*args)
            except Exception as exc:
                # A failed cleanup must never skip another release or hide
                # the original failure (especially an unconfirmed stop).
                logging.getLogger(__name__).exception("Fin de l’écoute micro")
                error = "\n".join(filter(None, (error, str(exc) or type(exc).__name__)))

        # A buffered pipe can still raise EPIPE on close after the player
        # was killed. Release our hardware activation before draining it.
        finish(TEST_TOKEN.reset, marker)
        if handle is not None:
            if owned:
                finish(stop_owned_monitor, handle, card, target, first.card)
            finish(handle.close)
        for proc in (player, recorder):
            if proc is not None:
                finish(proc.kill)
        for proc in (player, recorder):
            if proc is not None:
                finish(proc.wait)
        if feeder is not None and feeder.ident is not None:
            finish(feeder.join)
        if player is not None:
            finish(player.stdin.close)
        if recorder is not None:
            finish(recorder.stdout.close)
    return observe(), error


def channel_block(layout, channel, start, *, _producer=None):
    """Return an independent block, or borrow the feeder's private buffer."""
    if channel is None:
        arguments(layout, channel, start)
        return bytearray(2 * len(layout) * FRAMES)
    producer = _producer if _producer is not None else NativeTone()
    return producer(layout, channel, start)


def test_pcm(card):
    if card.pcm:
        return card.pcm_endpoint, card.pcm_started, card.pcm, card.pcm_format


def channel_test_basis(snapshot):
    if snapshot.card and snapshot.card.key == "zxr":
        basis = zxr_test_basis(snapshot)
        return (basis, test_pcm(snapshot.card)) if basis else None
    if snapshot.card and snapshot.card.key == "ae7":
        if not test_layout(snapshot):
            return None
        card, session = snapshot.card, snapshot.session
        return (snapshot.playback_target(), card.driver, card.module_build_id, card.module_srcversion,
                card.pci_id, card.subsystem_id, card.master_raw, card.master_enabled, card.settings,
                session.configured_sinks, session.volume, session.speaker_test_output)
    if snapshot.card and snapshot.card.key == "ae9" and testable_channels(snapshot):
        return (ae9_setup_basis(snapshot), snapshot.session.speaker_test_output,
                snapshot.card.settings.get("mirror"))


def test_channels(target, channels, cancelled, on_channel, *, expected=None,
                  observe, session_environment, Thread, TEST_TOKEN):
    """Start silent. Require the exact client links and PCM before every short lease."""
    refused = (tr("Test canceled: output or settings changed.") if target and target.model == "zxr"
               else tr("Channel test unavailable: the stream destination could not be guaranteed."))
    writer = CURRENT.get()
    first = observe()
    if (not writer or not cancelled or cancelled.is_set() or not channels or not expected
            or writer.closing.is_set() or not target or first.playback_target() != target
            or channel_test_basis(first) != expected or len(set(channels)) != len(channels)
            or not all(ch in testable_channels(first) for ch in channels)):
        return first, refused
    route = target.route
    binding = (writer.bound(target.generation, route.node_id, route.serial, route.device_id, route.device_serial)
               if target.model in ("ae7", "zxr") else nullcontext())
    try:
        with binding:
            return stream_channels(first, target, channels, cancelled, on_channel, expected, writer,
                                   refused, observe, session_environment, Thread, TEST_TOKEN)
    except OSError as exc:
        return first, str(exc)


def stream_channels(first, target, channels, cancelled, on_channel, expected, writer,
                    refused, observe, session_environment, Thread, TEST_TOKEN):
    layout = test_layout(first)
    zxr = target.model == "zxr"
    pcm = expected[1] if zxr else test_pcm(first.card)
    stream = ()
    try:
        producer = NativeTone()
    except (OSError, AttributeError) as error:
        return first, str(error)
    token = "ob" + os.urandom(12).hex()
    args = ["pw-play", "--raw", "--format", "s16", "--rate", "48000", "--latency", "10ms",
            "--channels", str(len(layout)), "--channel-map", ",".join(layout),
            "--target", str(target.route.serial), "-P",
            "{ node.dont-fallback=true node.dont-move=true node.dont-reconnect=true "
            "stream.dont-remix=true openblaster.test.token=" + token + " }", "-"]
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=session_environment(), bufsize=0, pipesize=4096)
    except OSError:
        return first, tr("Test unavailable: player could not start.")
    lease = (None, 0)
    consumed = (None, 0)
    emitted = False
    done = Event()
    incomplete = tr("Speaker test incomplete: playback data not confirmed.")
    duration = 28800
    period = FRAMES / 48000

    def feed():
        nonlocal consumed, emitted
        previous = None
        cursor = sent = 0
        first_block = True
        try:
            fd = proc.stdin.fileno()
            os.set_blocking(fd, False)
            capacity = fcntl.fcntl(fd, fcntl.F_GETPIPE_SZ)
            next_block = time.monotonic()
            while not (done.is_set() or cancelled.is_set() or writer.closing.is_set()):
                # Pace even the silent pre-roll. Never fill a large pipe ahead of playback.
                if done.wait(max(0, next_block - time.monotonic())):
                    break
                channel, until = lease
                if channel != previous:
                    previous, cursor, sent = channel, 0, 0
                # A lease can arrive before the feeder first runs. Always start in silence.
                play = channel if not first_block and cursor < duration and time.monotonic() < until else None
                block = channel_block(layout, play, cursor, _producer=producer)
                if done.is_set() or cancelled.is_set() or writer.closing.is_set():
                    break
                now = time.monotonic()
                if channel != lease[0] or (play and now >= until):
                    continue
                if play and not any(block):
                    break
                # Both layouts fit in PIPE_BUF. A full nonblocking pipe accepts nothing.
                written = proc.stdin.write(block)
                if written is None:
                    done.wait(.002)
                    continue
                if written != len(block):
                    break
                first_block = False
                next_block = max(now, next_block + period)
                if play:
                    emitted = True
                    cursor += FRAMES
                if play or cursor == duration:
                    # Only bytes beyond the pipe capacity must have been read by pw-play.
                    # Trailing silence proves consumption of the last tone block.
                    sent += written
                    consumed = channel, min(cursor, max(0, sent - capacity) // (2 * len(layout)))
        except (OSError, ValueError):
            pass
        finally:
            done.set()

    # The first full tone block can precede the channel announcement.
    changed = WriteRefused(refused)
    feeder = Thread(target=feed, daemon=True)
    marker = TEST_TOKEN.set(token)
    error = None
    try:
        feeder.start()
        for channel in channels:
            start = None
            announced = False
            deadline = time.monotonic() + 2
            while not cancelled.is_set() and not writer.closing.is_set():
                observed_at = time.monotonic()
                snap = observe()
                now = time.monotonic()
                if cancelled.is_set() or writer.closing.is_set():
                    break
                if done.is_set() or proc.poll() is not None:
                    raise WriteRefused(incomplete)
                if now >= observed_at + .18:
                    raise WriteRefused(tr("Test interrupted: check exceeded 180 ms."))
                if snap.playback_target() != target or test_layout(snap) != layout:
                    raise changed
                linked = snap.session.ae9_test_links == tuple(sorted(layout))
                current = test_pcm(snap.card)
                links = snap.session.zxr_test_stream if zxr else snap.session.speaker_test_stream
                basis = zxr_test_basis(snap) if zxr else channel_test_basis(snap)
                if not writer.matches(target.generation) or basis != (expected[0] if zxr else expected):
                    raise changed
                if pcm and current != pcm:
                    raise WriteRefused(tr("Test interrupted: PCM changed."))
                if stream and links != stream:
                    raise WriteRefused(tr("Test interrupted: playback stream changed."))
                pcm = current
                ready = linked and pcm and links and snap.session.playback_active
                if ready and target.model == "ae9":
                    monitor = snap.ae9_playback_pcm()
                    ready = (monitor and monitor.channels == layout and monitor.serial == target.route.serial
                             and snap.card.pcm_endpoint == "pcm0p" and snap.card.processing)
                if ready:
                    stream = links
                if start is None and now >= deadline:
                    raise WriteRefused(tr("Test unavailable: playback not ready in 2 s."))
                if not ready:
                    if stream or start is not None:
                        raise WriteRefused(tr("Test interrupted: channel links lost.") if not linked else
                                           tr("Test interrupted: playback stopped."))
                else:
                    if start is None:
                        start = now
                    lane, frames = consumed
                    if not announced and lane == channel and frames >= FRAMES:
                        on_channel(channel)
                        announced = True
                    if now - start >= .85:
                        if lane != channel or frames != duration:
                            raise WriteRefused(incomplete)
                        break
                    lease = (channel, min(start + .85, observed_at + .18))
                cancelled.wait(.03)
            lease = (None, 0)
            if cancelled.is_set() or writer.closing.is_set():
                break
    except OSError as exc:
        error = exc
    finally:
        TEST_TOKEN.reset(marker)
        done.set()
        proc.kill()
        proc.wait()
        if feeder.ident is not None:
            feeder.join()
        try:
            proc.stdin.close()
        except OSError:
            pass
    if error is not None:
        error = (tr("Test interrupted: output or settings changed.")
                 if emitted and error is changed else str(error))
    final = observe()
    if writer.closing.is_set():
        cancelled.set()
    if not error and not cancelled.is_set():
        # The player consumed every channel before shutdown. Its PCM may now
        # be between running and closed. Keep the final check independent.
        if not writer.matches(target.generation) or final.playback_target() != target:
            error = tr("Test sent. Output unconfirmed.")
        elif not zxr and channel_test_basis(final) != expected:
            error = tr("Test sent. Final check inconclusive.")
        elif zxr and (basis := zxr_test_basis(final)) != expected[0]:
            if basis:
                error = tr("Test sent. Settings changed.")
            elif not zxr_test_pcm_valid(final.card, final.session, final.session.analog_pcm == "1"):
                error = tr("Test sent. PCM unconfirmed.")
            else:
                error = tr("Test sent. Final check inconclusive.")
    return final, error
