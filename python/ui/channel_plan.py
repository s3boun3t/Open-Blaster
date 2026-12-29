# SPDX-License-Identifier: GPL-2.0-only
"""Interactive channel diagram and shared speaker positions."""
import ctypes
from functools import lru_cache
import math
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, GObject, Gtk

from i18n import gettext_text as tr
from ui.text import display_text
from ui.widgets import box, label, playback_heading, playback_icon

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL

SPEAKER_NAMES = {"FL": "Avant gauche", "FC": "Centre", "FR": "Avant droite",
                 "RR": "Arrière droite", "RL": "Arrière gauche", "LFE": "Caisson"}
SPEAKER_POSITIONS = {"FL": (.235, .31), "FC": (.5, .245), "FR": (.765, .31),
                     "RR": (.845, .82), "RL": (.155, .82), "LFE": (.90, .145)}
SPEAKER_LAYOUTS = {"2.0": ("FL", "FR"), "2.1": ("FL", "FR", "LFE"),
                   "4.0": ("FL", "FR", "RR", "RL"), "4.1": ("FL", "FR", "RR", "RL", "LFE"),
                   "5.1": tuple(SPEAKER_NAMES)}


class WaveFront(ctypes.Structure):
    _fields_ = [(key, ctypes.c_double) for key in ("radius", "spread", "alpha", "weight", "glow")]


WAVE_INTERVAL_MS = 50


class WaveState(ctypes.Structure):
    _fields_ = [("last_us", ctypes.c_int64), ("phase", ctypes.c_double), ("level", ctypes.c_double)]

    def __init__(self):
        super().__init__(-1)
        self.buffer = (WaveFront * 4)()
        self.fronts = ()

    def advance(self, distance, now, db):
        count = wave_calculator()(ctypes.byref(self), distance, now, db if db is not None else 0,
                                  db is None, self.buffer)
        self.fronts = self.buffer[:count]
        return self.fronts


@lru_cache(maxsize=1)
def wave_calculator():
    try:
        calculate = ctypes.CDLL(str(Path(__file__).parents[1] / "pipewire_writer.so")).ob_speaker_waves_v2
    except (OSError, AttributeError):
        return None
    calculate.argtypes = (ctypes.POINTER(WaveState), ctypes.c_double, ctypes.c_int64, ctypes.c_double,
                          ctypes.c_int, ctypes.POINTER(WaveFront))
    calculate.restype = ctypes.c_uint
    return calculate


def draw_bass_rings(cr, color, x, y, width, height, phase):
    """Keep the rings inside the plan, even when the cabinet is near an edge."""
    limit = min(x, width - x, y, height - y) - 3
    if limit <= 15:
        return
    fractions = (.55,) if phase is None else ((phase + ring / 3) % 1 for ring in range(3))
    for fraction in fractions:
        radius = 15 + fraction * (limit - 15)
        alpha = min(1., fraction * 7) * (1 - fraction ** 2)
        cr.arc(x, y, radius, 0, math.tau)
        cr.set_source_rgba(*color, alpha * .12)
        cr.set_line_width(7)
        cr.stroke_preserve()
        cr.set_source_rgba(*color, alpha * .95)
        cr.set_line_width(2.4 - fraction * 1.2)
        cr.stroke()


def draw_speaker(area, cr, width, height):
    """The cabinet front points down before rotation toward the listening spot."""
    center, bass = area.channel == "FC", area.channel == "LFE"
    half = 35 if center else 17 if bass else 12
    top, bottom = (-10, 14) if center else (-13, 18)
    depth = 6 if center else 8
    cr.translate(width / 2, height / 2)
    cr.rotate(area.angle - math.pi / 2)

    def disc(x, y, radius, shade):
        cr.set_source_rgb(*shade)
        cr.arc(x, y, radius, 0, math.tau)
        cr.fill()

    def driver(x, y, radius):
        for size, shade in ((1, (.06, .08, .11)), (.89, (.62, .67, .73)),
                            (.78, (.12, .14, .17)), (.61, (.31, .35, .41)),
                            (.33, (.08, .10, .14)), (.22, (.51, .56, .63))):
            disc(x, y, radius * size, shade)

    cr.set_source_rgba(0, 0, 0, .22)
    cr.rectangle(-half + 1, top, half * 2, bottom - top + 2)
    cr.fill()
    cr.move_to(-half, top)
    cr.line_to(3 - half, top - depth)
    cr.line_to(half - 3, top - depth)
    cr.line_to(half, top)
    cr.close_path()
    cr.set_source_rgb(.37, .42, .49)
    cr.fill()
    cr.rectangle(-half, top, half * 2, bottom - top)
    cr.set_source_rgb(.16, .19, .23)
    cr.fill_preserve()
    cr.set_line_width(1)
    cr.set_source_rgb(.47, .52, .59)
    cr.stroke()
    cr.rectangle(2 - half, top + 2, 2 * half - 4, bottom - top - 4)
    cr.set_source_rgb(.09, .11, .14)
    cr.fill()
    if center:
        for x in (-20, 20):
            driver(x, 2, 9)
        driver(0, 0, 5)
    elif bass:
        driver(0, 0, 11)
        cr.rectangle(-9, 12, 18, 2)
        cr.set_source_rgb(.02, .03, .04)
        cr.fill()
    else:
        driver(0, -6, 4)
        driver(0, 7, 8.5)
    color = area.get_color()
    cr.set_source_rgb(color.red, color.green, color.blue)
    cr.rectangle(-4, bottom - 2, 8, 2)
    cr.fill()


class SpeakerRoom(Gtk.Overlay):
    """Native buttons above a passive drawing. Optical channels have no actions."""
    def __init__(self, names, buttons=None):
        super().__init__(vexpand=True)
        self.add_css_class("playback-speakers")
        self.canvas = Gtk.DrawingArea(can_target=False)
        self.canvas.set_size_request(-1, 270 if buttons is not None else 220)
        self.set_child(self.canvas)
        self.plane = Gtk.Fixed()
        self.add_overlay(self.plane)
        self.set_clip_overlay(self.plane, True)
        self.screen = box(V, 0)
        display = label(tr("Screen"), "speaker-screen")
        display.set_xalign(.5)
        display.set_wrap(False)
        self.screen.append(display)
        for width, height in ((12, 4), (42, 2)):
            stand = box(H, 0, "speaker-stand")
            stand.set_size_request(width, height)
            stand.set_halign(Gtk.Align.CENTER)
            self.screen.append(stand)
        self.plane.put(self.screen, 0, 0)
        self.markers = {}
        self.positions = {}
        for channel, title in names.items():
            icon = Gtk.DrawingArea(content_width=78 if channel == "FC" else 54, content_height=54, can_target=False)
            icon.channel = channel
            icon.angle = 0
            icon.set_draw_func(draw_speaker)
            caption = label(title, "speaker-caption")
            caption.set_wrap(False)
            icon.set_halign(Gtk.Align.CENTER)
            marker = box(V, 0)
            marker.append(icon)
            if channel in ("RL", "RR"):
                marker.append(caption)
            else:
                marker.prepend(caption)
            if buttons is not None:
                marker = Gtk.Button(child=marker)
                marker.add_css_class("playback-channel")
                marker.update_property([Gtk.AccessibleProperty.LABEL], [title])
                buttons[channel] = marker
            self.plane.put(marker, 0, 0)
            self.markers[channel] = marker, caption, icon
        self.test_ended = 0
        self.levels = {}
        self.stereo_activity = False
        self.origins = {}
        self.deadline = self.timer = self.expiry = 0
        self.canvas.connect("resize", SpeakerRoom.place)
        self.canvas.set_draw_func(SpeakerRoom.draw)
        self.connect("map", SpeakerRoom.mapped)
        self.connect("unmap", SpeakerRoom.unmapped)

    @staticmethod
    def place(area, width, height):
        room = area.get_parent()
        screen = room.screen
        screen.set_size_request(round(width * .32), -1)
        room.plane.move(screen, round(width * .34), 5)
        for key, (marker, caption, icon) in room.markers.items():
            fx, fy = SPEAKER_POSITIONS[key]
            w, h = marker.measure(H, -1)[1], marker.measure(V, -1)[1]
            ch = caption.measure(V, -1)[1]
            x = max(w / 2 + 2, min(width - w / 2 - 2, round(width * fx)))
            rear = key in ("RL", "RR")
            offset = (h - ch) / 2 if rear else (h + ch) / 2
            top = max(2, min(height - h - 2, round(height * fy - offset)))
            if key in ("FL", "FR") and "LFE" in room.markers:
                top = max(top, h + 5)
            elif key == "FC":
                top = max(top, 8 + screen.measure(V, -1)[1])
            room.plane.move(marker, x - w / 2, top)
            y = top + offset
            dx, dy = width * .5 - x, height * .65 - y
            icon.angle = math.atan2(dy, dx)
            icon.queue_draw()
            room.positions[key] = x, y, icon.angle, math.hypot(dx, dy)
        room.advance(GLib.get_monotonic_time())

    @staticmethod
    def draw(area, cr, width, height):
        room = area.get_parent()
        colors = room.get_root().colors
        cx, cy = width * .5, height * .65
        cr.set_source_rgba(*colors["line"], .85)
        cr.set_dash([3, 6])
        cr.set_line_width(1)
        cr.arc(cx, cy, height * .42, 0, math.tau)
        cr.stroke()
        cr.set_dash([])
        if room.stereo_activity and room.origins:
            # Use the shared frame time, independent of which stereo channel is active.
            frame = next(iter(room.origins.values()))
            x, y = room.positions["LFE"][:2]
            phase = frame.last_us / 1_500_000 if room.timer else None
            draw_bass_rings(cr, colors["red"], x, y, width, height, phase)
        for key, wave in room.origins.items():
            x, y, angle, _ = room.positions[key]
            if key == "LFE":
                draw_bass_rings(cr, colors["red"], x, y, width, height, wave.phase if room.timer else None)
                continue
            for front in wave.fronts:
                cr.arc(x, y, front.radius, angle - front.spread, angle + front.spread)
                cr.set_source_rgba(*colors["accent"], front.glow)
                cr.set_line_width(9)
                cr.stroke_preserve()
                cr.set_source_rgba(*colors["accent"], front.alpha)
                cr.set_line_width(front.weight)
                cr.stroke()
        for radius, opacity, weight in ((23, .25, 1.5), (14, .55, 1.5), (4, 1, 7)):
            cr.set_source_rgba(*colors["accent"], opacity)
            cr.set_line_width(weight)
            cr.arc(cx, cy, radius, 0, math.tau)
            cr.stroke()

    def mapped(self, *_):
        self.handler = self.get_settings().connect("notify::gtk-enable-animations", self.sync_animation)
        self.sync_animation()

    def unmapped(self, *_):
        self.get_settings().disconnect(self.handler)
        self.stop()

    def stop(self):
        for source in (self.timer, self.expiry):
            if source:
                GLib.source_remove(source)
        self.timer = self.expiry = 0
        if self.origins:
            self.origins.clear()
            self.canvas.queue_draw()

    def present_levels(self, meter=None, testing=None):
        levels = {}
        stereo_activity = False
        deadline = 0
        if testing is None and None in self.levels.values():
            # Never reinterpret a sample from the test as ordinary playback.
            self.test_ended = GLib.get_monotonic_time()
        if testing in self.markers:
            levels[testing] = None
        elif (meter and meter.target and meter.target == meter.requested and meter.levels
              and meter.sample_time > self.test_ended):
            channels = meter.target.channels
            if len(channels) == len(meter.levels) and len(set(channels)) == len(channels):
                levels = {key: db for key, db in zip(channels, meter.levels)
                          if key in self.markers and math.isfinite(db) and db > -60}
                stereo_activity = (bool(levels) and tuple(self.markers) == SPEAKER_LAYOUTS["2.1"]
                                   and set(channels) == {"FL", "FR"})
                deadline = meter.sample_time + meter.sample_interval + 125_000
        if (levels, deadline, stereo_activity) != (self.levels, self.deadline, self.stereo_activity):
            if bool(self.deadline) != bool(deadline):
                self.stop()
            self.levels, self.deadline = levels, deadline
            self.stereo_activity = stereo_activity
            self.sync_animation()

    def sync_animation(self, *_):
        root = self.get_root()
        now = GLib.get_monotonic_time()
        if (not self.levels or not self.get_mapped() or root.presentation_suspended
                or root.resize_animations_paused or (self.deadline and now >= self.deadline)
                or not wave_calculator()):
            self.stop()
            return
        ok, rect = self.canvas.compute_bounds(root.scroll)
        if not ok or not -rect.get_height() < rect.get_y() < root.scroll.get_height():
            self.stop()
            return
        animate = self.get_settings().get_property("gtk-enable-animations")
        mode_changed = animate != bool(self.timer)
        if mode_changed or self.origins.keys() != self.levels.keys():
            if animate and not self.timer:
                self.timer = GLib.timeout_add(WAVE_INTERVAL_MS, self.tick)
            elif not animate and self.timer:
                GLib.source_remove(self.timer)
                self.timer = 0
            self.origins = {key: self.origins[key] if key in self.origins else WaveState()
                            for key in self.levels}
            # A change in the measured channel set joins the pending frame.
            if mode_changed or not animate or not self.deadline:
                self.advance(now)
                self.canvas.queue_draw()
        if self.deadline and not self.expiry:
            self.expiry = GLib.timeout_add(math.ceil((self.deadline - now) / 1000), self.expire)

    def advance(self, now):
        for key, wave in self.origins.items():
            if key in self.positions:
                wave.advance(self.positions[key][3], now if self.timer else -1, self.levels[key])

    def expire(self):
        self.expiry = 0
        self.sync_animation()
        return GLib.SOURCE_REMOVE

    def tick(self):
        now = GLib.get_monotonic_time()
        if self.deadline and now >= self.deadline:
            self.timer = 0
            self.stop()
            return GLib.SOURCE_REMOVE
        self.advance(now)
        self.canvas.queue_draw()
        return GLib.SOURCE_CONTINUE


class ChannelPlan(Gtk.Box):
    def __init__(self, names, configuration, headphones, select, start, stop, callbacks=None, *, drawing=True):
        super().__init__(orientation=V, spacing=8, valign=Gtk.Align.START)
        connect = callbacks.connect if callbacks is not None else GObject.Object.connect
        self.names = {channel: display_text(name) for channel, name in names.items()}
        self.headphones = headphones
        self.configuration = configuration
        self.append(playback_heading(tr("Headphone test") if headphones else tr("Speaker layout"),
                                     display_text(configuration), "playback-badge"))
        frame = box(V, 4, "playback-diagram")
        frame.set_vexpand(True)
        self.buttons = {}
        self.room = None
        if not headphones and drawing:
            diagram = self.room = SpeakerRoom(self.names, self.buttons)
            self.backdrop = diagram.canvas
        else:
            diagram = self.static_plan()
        for channel, button in self.buttons.items():
            connect(button, "clicked", select, channel)
        frame.append(diagram)
        actions = box(H, 8)
        actions.set_margin_start(8)
        actions.set_margin_bottom(8)
        self.start = Gtk.Button(icon_name="media-playback-start-symbolic")
        self.start.set_tooltip_text(tr("Test available channels"))
        self.start.update_property([Gtk.AccessibleProperty.LABEL], [tr("Test available channels")])
        self.start.set_name("audio-control-test-channels")
        self.stop = Gtk.Button(child=label(tr("Stop")))
        for button, callback in ((self.start, start), (self.stop, stop)):
            button.add_css_class("playback-button")
            connect(button, "clicked", callback)
            actions.append(button)
        frame.append(actions)
        self.append(frame)
        status = box(H, 6)
        self.status_dot = box(H, 0, "playback-test-dot")
        self.status_dot.set_valign(Gtk.Align.CENTER)
        self.status = label("", "ob-subtle", "playback-test-status")
        status.append(self.status_dot)
        status.append(self.status)
        self.append(status)

    def static_plan(self):
        headphones = self.headphones
        diagram = Gtk.Overlay(vexpand=True)
        self.backdrop = Gtk.Box()
        self.backdrop.set_size_request(-1, 98 if headphones else 270)
        diagram.set_child(self.backdrop)
        for channel, title in self.names.items():
            kind = "headphone" if headphones else ("sub" if channel == "LFE" else "speaker")
            icon = self.marker(kind, title, 27, True)
            button = Gtk.Button(child=icon)
            button.add_css_class("playback-channel")
            self.buttons[channel] = button
        markers = dict(self.buttons)
        if headphones:
            markers["listener"] = self.marker("listener", tr("Listening position"), 31)
            positions = {"FL": (.21, .5), "listener": (.5, .5), "FR": (.79, .5)}
        else:
            positions = SPEAKER_POSITIONS
        plane = Gtk.Fixed()
        for widget in markers.values():
            plane.put(widget, 0, 0)
        # Overlay the nodes without making the panel minimum size follow their positions.
        area = Gtk.DrawingArea(can_target=False)
        diagram.add_overlay(area)

        interactive_channels = frozenset(self.buttons)

        def place(_area, width, height):
            button_width = min(105, max(65, round(width * .26)), max(1, width // 3))
            for channel, widget in markers.items():
                x, y = positions[channel]
                if channel in interactive_channels:
                    w, h = button_width, 72
                    widget.set_size_request(w, h)
                else:
                    w = widget.measure(H, -1)[1]
                    h = widget.measure(V, w)[1]
                plane.move(widget, max(0, width * x - w / 2), max(0, height * y - h / 2))

        area.connect("resize", place)
        diagram.add_overlay(plane)
        diagram.set_clip_overlay(plane, True)
        return diagram

    @staticmethod
    def marker(kind, title, size, bordered=False):
        marker = box(V, 3, "playback-marker")
        icon = playback_icon(kind, size)
        if bordered:
            icon.add_css_class("playback-channel-icon")
        icon.set_halign(Gtk.Align.CENTER)
        marker.append(icon)
        name = label(title)
        name.set_wrap(bordered)
        name.set_justify(Gtk.Justification.CENTER)
        name.set_halign(Gtk.Align.CENTER)
        marker.append(name)
        return marker

    def sync(self, selected, active, available, running, message):
        for channel, button in self.buttons.items():
            for css, enabled in (("selected", channel == selected), ("testing", channel == active)):
                (button.add_css_class if enabled else button.remove_css_class)(css)
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if channel == selected else Gtk.AccessibleTristate.FALSE),
            ])
            if channel == "LFE" and self.configuration == "2.1" and channel not in available:
                hint = tr("Stereo activity only. No separate subwoofer measurement or test.")
                button.set_tooltip_text(hint)
                button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [hint])
            else:
                button.set_tooltip_text(None if channel in available else tr("Test unavailable for this channel"))
            button.set_sensitive(not running)
        self.start.set_sensitive(bool(available) and not running)
        focused = self.stop.has_focus()
        self.stop.set_visible(running)
        if focused and not running and available:
            self.start.grab_focus()
        (self.status_dot.add_css_class if active else self.status_dot.remove_css_class)("testing")
        self.status.set_label(message)
