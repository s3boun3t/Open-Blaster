# SPDX-License-Identifier: GPL-2.0-only
"""Explicit listening sessions and channel tests with qualified destinations.

The caller supplies the existing context variables, observation and
admission functions. Streams and cleanup retain their transaction lifetime.
"""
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
from .targets import capture_level, test_layout, testable_channels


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
            return observe(), None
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
    except (OSError, ValueError) as exc:
        error = str(exc)
    finally:
        expiry = 0.
        done.set()
        for proc in (player, recorder):
            if proc and proc.poll() is None:
                proc.kill()
            if proc:
                proc.wait()
        if feeder:
            feeder.join()
        for proc, stream in ((player, "stdin"), (recorder, "stdout")):
            if proc:
                getattr(proc, stream).close()
        TEST_TOKEN.reset(marker)
        if handle:
            try:
                if owned:
                    stop_owned_monitor(handle, card, target, first.card)
            except OSError as exc:
                error = str(exc)
            finally:
                handle.close()
    return observe(), error


def channel_block(layout, channel, start, *, _producer=None):
    """Return an independent block, or borrow the feeder's private buffer."""
    if channel is None:
        arguments(layout, channel, start)
        return bytearray(2 * len(layout) * FRAMES)
    producer = _producer if _producer is not None else NativeTone()
    return producer(layout, channel, start)


def test_channels(target, channels, cancelled, on_channel, *, expected=None,
                  observe, session_environment, Thread, TEST_TOKEN):
    """Start silent. Require the exact client links and PCM before every short lease."""
    refused = tr("Channel test unavailable: the stream destination could not be guaranteed.")
    writer = CURRENT.get()
    first = observe()
    if (not writer or not cancelled or cancelled.is_set() or not channels or not expected
            or first.playback_target() != target or ae9_setup_basis(first) != expected
            or not all(ch in testable_channels(first) for ch in channels)):
        return first, refused
    layout = test_layout(first)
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
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, env=session_environment())
    except OSError:
        return first, refused
    lease = (None, 0)
    done = Event()

    def feed():
        previous, cursor = None, 0
        try:
            while not (done.is_set() or cancelled.is_set() or writer.closing.is_set()):
                channel, until = lease
                if channel != previous:
                    previous, cursor = channel, 0
                play = channel if cursor < 28800 and time.monotonic() < until else None
                proc.stdin.write(channel_block(layout, play, cursor, _producer=producer))
                proc.stdin.flush()
                cursor += 240
        except (OSError, ValueError):
            pass
        finally:
            done.set()

    feeder = Thread(target=feed, daemon=True)
    marker = TEST_TOKEN.set(token)
    feeder.start()
    error = None
    try:
        for channel in channels:
            start = None
            deadline = time.monotonic() + 2
            while not cancelled.is_set() and not writer.closing.is_set():
                snap = observe()
                now = time.monotonic()
                if (done.is_set() or proc.poll() is not None or snap.playback_target() != target
                        or ae9_setup_basis(snap) != expected or test_layout(snap) != layout):
                    raise WriteRefused(refused)
                if (snap.session.ae9_test_links != tuple(sorted(layout)) or not snap.card.pcm
                        or snap.card.pcm_endpoint != "pcm0p" or not snap.card.processing):
                    if start is not None or now > deadline:
                        raise WriteRefused(refused)
                else:
                    if start is None:
                        start = now
                        on_channel(channel)
                    if now - start > .85:
                        break
                    lease = (channel, now + .18)
                cancelled.wait(.03)
            lease = (None, 0)
            if cancelled.is_set() or writer.closing.is_set():
                break
    except OSError as exc:
        error = str(exc)
    finally:
        TEST_TOKEN.reset(marker)
        done.set()
        proc.kill()
        proc.wait()
        feeder.join()
        try:
            proc.stdin.close()
        except OSError:
            pass
    return observe(), error
