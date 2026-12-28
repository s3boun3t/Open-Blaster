# SPDX-License-Identifier: GPL-2.0-only
"""On-demand sound controls. The panel only emits explicit user intents."""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

import audio
from commands import CommandController, drain_worker
from i18n import gettext_text as tr
from ui.text import display_text
from ui.widgets import box, label


def effective_output(session):
    """Only fall back to the default when there is no active playback."""
    if not session:
        return None
    playing = [app for app in session.applications if app.running is True]
    if not playing:
        if session.playback_active or session.optical_running or any(
                app.running is None for app in session.applications):
            return None
        return session.default_output
    if any(len(app.sink_nodes) != 1 for app in playing):
        return None
    nodes = {app.sink_nodes[0] for app in playing}
    if nodes == {session.analog_node} and session.playback_active:
        return "analogique"
    if nodes == {session.optical_node} and session.optical_running:
        return "optique"


def channel(snapshot, mic):
    if not snapshot or not snapshot.card or not snapshot.session:
        return None, None
    if mic:
        return snapshot.capture_target("mic"), audio.capture_level(snapshot, "mic")
    session = snapshot.session
    output = effective_output(session)
    if output == "optique":
        path = audio.optical_target(snapshot)
        if path and path.pcm and not path.passthrough and path.optical and path.optical[0] == session.optical_node:
            return path, audio.optical_level(snapshot)
    elif output == "analogique":
        target = snapshot.playback_target()
        if target and audio.route_binding(target) and target.route.node_id == session.analog_node:
            return target, audio.playback_level(snapshot)
        if snapshot.simulated:
            return None, audio.playback_level(snapshot)
    return None, None


def allowed(snapshot, target, key):
    if not target or audio.level_readback(snapshot, target, key) is None:
        return False
    if isinstance(target, audio.CaptureTarget):
        return audio.capture_session_controls(snapshot, "mic", key)
    if isinstance(target, audio.OpticalPath):
        return True
    return target.volume if key == "volume" else target.mute


def permissions(snapshot, previous, mic, target, level):
    if not target or not previous or channel(previous, mic)[0] != target:
        return False, False
    if snapshot.card.key == "ae9" and snapshot.ae9_command_blocker(previous, "capture" if mic else "playback"):
        return False, False
    return (level[0] is not None and allowed(snapshot, target, "volume"),
            level[1] is not None and allowed(snapshot, target, "mute"))


class Channel:
    def __init__(self, panel, mic):
        self.panel, self.mic = panel, mic
        self.target = self.timer = None
        self.level = (None, None)
        self.title = "Microphone" if mic else "Volume"
        self.scope = "entrée" if mic else "sortie"
        self.row = box(Gtk.Orientation.VERTICAL, 3)
        heading = box(Gtk.Orientation.HORIZONTAL, 8)
        heading.set_margin_start(44)
        title = label(self.title, "ob-value")
        title.set_hexpand(True)
        heading.append(title)
        self.percent = label("—", "ob-value", "ob-volume-value")
        heading.append(self.percent)
        self.row.append(heading)
        self.controls = box(Gtk.Orientation.HORIZONTAL, 12, "volume-with-mute")
        self.row.append(self.controls)
        panel.append(self.row)
        self.set_icon = panel.set_icon
        self.build_controls()

    def build_controls(self):
        # Retire GTK's pointer sequence with the old target, including a held button.
        self.mute = Gtk.Button(child=Gtk.Image(), valign=Gtk.Align.CENTER, sensitive=False)
        self.mute.add_css_class("mute-icon-button")
        self.set_icon(self.mute, None, self.scope)
        self.clicked = self.mute.connect("clicked", self.toggle)
        self.controls.append(self.mute)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.add_css_class("ob-volume-fader")
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.set_sensitive(False)
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [self.title])
        self.changed = self.scale.connect("value-changed", self.adjust)
        self.controls.append(self.scale)

    def cancel(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def close(self):
        self.cancel()
        if self.mute.handler_is_connected(self.clicked):
            self.mute.disconnect(self.clicked)
        if self.scale.handler_is_connected(self.changed):
            self.scale.disconnect(self.changed)

    def toggle(self, button):
        if button.is_sensitive() and self.level[1] is not None:
            self.panel.submit(self.panel.snapshot, self.target, "mute", not self.level[1])

    def adjust(self, scale):
        if not scale.is_sensitive():
            return
        self.percent.set_label(f"{round(scale.get_value())} %")
        if not self.timer:
            self.timer = GLib.timeout_add(self.panel.interval, self.flush, self.panel.snapshot)

    def flush(self, observation):
        self.timer = None
        value = round(self.scale.get_value())
        if self.scale.is_sensitive() and value != self.level[0]:
            self.panel.submit(observation, self.target, "volume", value)
        return GLib.SOURCE_REMOVE

    def render(self, snapshot, previous):
        target, level = channel(snapshot, self.mic)
        if target != self.target:
            self.close()
            self.controls.remove(self.scale)
            self.controls.remove(self.mute)
            self.build_controls()
            self.target = target
        self.level = level or (None, None)
        volume, muted = self.level
        volume_ok, mute_ok = permissions(snapshot, previous, self.mic, target, self.level)
        self.scale.set_sensitive(volume_ok)
        self.mute.set_sensitive(mute_ok)
        self.set_icon(self.mute, muted, self.scope)
        if not self.scale.is_sensitive():
            self.cancel()
        if not self.timer:
            with self.scale.handler_block(self.changed):
                self.scale.set_value(volume or 0)
            self.percent.set_label("—" if volume is None else f"{volume} %")


class SoundPanel(Gtk.Box):
    def __init__(self, submit, open_main, artwork, set_icon, interval):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.add_css_class("ob-card")
        self.set_size_request(316, -1)
        self.snapshot = self.previous = self.model = self.art = None
        self.artwork, self.set_icon, self.interval = artwork, set_icon, interval
        self.submit = submit
        # Reserve the illustration before Cinnamon places the window near a panel edge.
        self.identity = box(Gtk.Orientation.VERTICAL, 6)
        self.identity.set_size_request(-1, 180)
        self.name_label = Gtk.Label(label=tr("Unavailable"), wrap=True, justify=Gtk.Justification.CENTER,
                                    max_width_chars=24, vexpand=True)
        self.name_label.add_css_class("ob-heading")
        self.identity.append(self.name_label)
        self.append(self.identity)
        self.output = Channel(self, False)
        self.microphone = Channel(self, True)
        self.open_button = Gtk.Button(label=tr("Open Open Blaster"))
        self.open_button.set_size_request(-1, 38)
        self.open_handler = self.open_button.connect("clicked", lambda _: open_main())
        self.append(self.open_button)

    def render(self, snapshot):
        if snapshot is not self.snapshot:
            self.previous, self.snapshot = self.snapshot, snapshot
        card = snapshot.card
        model = card.key if card else None
        if model != self.model:
            self.model = model
            if self.art:
                self.identity.remove(self.art)
                self.art = None
            if model in audio.DEMO_CARDS:
                self.art = self.artwork(f"{model}.webp", 540, 405)
                self.art.set_size_request(-1, 150)
                self.identity.prepend(self.art)
        self.name_label.set_label(card.name if card else display_text(snapshot.status))
        for row in (self.output, self.microphone):
            row.render(snapshot, self.previous)

    def cancel(self):
        self.output.cancel()
        self.microphone.cancel()

    def close(self):
        if self.open_button.handler_is_connected(self.open_handler):
            self.open_button.disconnect(self.open_handler)
        self.output.close()
        self.microphone.close()


def apply_level(observation, target, key, value):
    """Run on the serial writer. Recheck effective routing before dispatch."""
    fresh = audio.observe()
    mic = isinstance(target, audio.CaptureTarget)
    expected = audio.level_readback(observation, target, key)
    if (not target or key not in ("volume", "mute") or expected is None
            or channel(observation, mic)[0] != target or channel(fresh, mic)[0] != target
            or not allowed(fresh, target, key) or audio.level_readback(fresh, target, key) != expected
            or (key == "mute" and type(value) is not bool)
            or (key == "volume" and (type(value) is not int or not 0 <= value <= 100))):
        return fresh, tr("Setting canceled: the target or audio value changed.")
    if fresh.card.key == "ae9" and fresh.ae9_command_blocker(observation, "capture" if mic else "playback"):
        return fresh, tr("Control unavailable for this output.")
    if mic:
        return audio.change_capture(target, key=key, value=value, expected_level=expected)
    operation = audio.change_playback
    if isinstance(target, audio.OpticalPath):
        operation = audio.change_optical_mute if key == "mute" else audio.change_optical_volume
    change = {"muted": value} if key == "mute" else {"percent": value}
    return operation(target, expected_level=expected, **change)


class SoundSession:
    """One passive observer and serial worker for either short-lived presentation."""
    def __init__(self, panel, get_application, demo):
        self.panel = panel
        self.get_application = get_application
        self.demo = demo
        self.commands = CommandController(demo)
        self.timer = None

    def start(self):
        if self.demo:
            self.panel.render(audio.demo("zxr"))
        else:
            self.refresh()
            self.timer = GLib.timeout_add(350, self.refresh)

    def refresh(self):
        if self.commands.pending is None and self.commands.worker:
            # No automatic port follow, rate policy, profile or capture changes.
            self.commands.start_worker(self, audio.refresh_ae9_output, follow=False,
                                       incremental=self.panel.previous is not None)
        return GLib.SOURCE_CONTINUE

    def submit(self, observation, target, key, value):
        ctl = self.commands
        if not ctl.worker or not target:
            return
        basis = audio.level_readback(observation, target, key)
        current = audio.level_readback(self.panel.snapshot, target, key)
        if current is None:
            return
        if basis != current:
            # A drag can span the confirmed readback of its own previous step.
            last = ctl.level_readback
            if not (last and last[0]() is observation and last[1] == target and last[2].get(key) == current):
                self.panel.render(self.panel.snapshot)
                return
        ctl.level_intents[target, key] = value, current
        self.start_next()

    def start_next(self):
        ctl = self.commands
        while ctl.worker and ctl.pending is None and ctl.level_intents:
            target, key = next(iter(ctl.level_intents))
            value, basis = ctl.level_intents.pop((target, key))
            observation = self.panel.snapshot
            mic = isinstance(target, audio.CaptureTarget)
            if channel(observation, mic)[0] == target and audio.level_readback(observation, target, key) == basis:
                ctl.active_level = target, key
                ctl.writing = True
                ctl.start_worker(self, apply_level, observation, target, key, value)

    def dispatch_result(self, future):
        self.commands.publish_if_open(self.deliver_result, future)

    def deliver_result(self, future):
        ctl = self.commands
        if future is not ctl.pending:
            return
        result = ctl.take_result(future, None)
        if not result:
            return
        snapshot, _, wrote, active, _ = result
        if not snapshot.card or (wrote and ctl.write_message):
            ctl.level_intents.clear()
            ctl.level_readback = None
            self.panel.cancel()
        elif wrote:
            ctl.reconcile_level(snapshot, active, self.panel.snapshot)
        first = self.panel.snapshot is None
        self.panel.render(snapshot)
        self.start_next()
        # The first frame displays levels but cannot arm a command. Request
        # another full observation immediately, still on the serial worker.
        if first and snapshot.card and any(channel(snapshot, mic)[0] for mic in (False, True)):
            self.refresh()

    def stop(self, *_):
        ctl = self.commands
        if ctl.audio_writer.closing.is_set():
            return False
        ctl.audio_writer.stop_admission()
        if self.timer:
            GLib.source_remove(self.timer)
        self.panel.close()
        ctl.level_intents.clear()
        worker, ctl.worker = ctl.worker, None
        drain_worker(worker, ctl.pending, ctl.audio_writer, self.get_application)
        return False
