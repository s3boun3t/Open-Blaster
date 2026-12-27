# SPDX-License-Identifier: GPL-2.0-only
"""Interactive channel diagram and shared speaker positions."""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GObject, Gtk

from appearance import set_svg
from i18n import gettext_text as tr
from ui.text import display_text
from ui.widgets import box, label, playback_heading, playback_icon

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL

SPEAKER_NAMES = {"FL": "Avant gauche", "FC": "Centre", "FR": "Avant droite",
                 "RR": "Arrière droite", "RL": "Arrière gauche", "LFE": "Caisson"}
SPEAKER_POSITIONS = {"FL": (.19, .41), "FC": (.5, .31), "FR": (.81, .41),
                     "RR": (.81, .85), "RL": (.19, .85), "LFE": (.84, .14)}
SPEAKER_LAYOUTS = {"2.0": ("FL", "FR"), "2.1": ("FL", "FR", "LFE"),
                   "4.0": ("FL", "FR", "RR", "RL"), "4.1": ("FL", "FR", "RR", "RL", "LFE"),
                   "5.1": tuple(SPEAKER_NAMES)}


class ChannelPlan(Gtk.Box):
    def __init__(self, names, configuration, headphones, select, start, stop, callbacks=None):
        super().__init__(orientation=V, spacing=8, valign=Gtk.Align.START)
        connect = callbacks.connect if callbacks is not None else GObject.Object.connect
        self.names = {channel: display_text(name) for channel, name in names.items()}
        self.headphones = headphones
        self.configuration = configuration
        self.append(playback_heading(tr("Headphone test") if headphones else tr("Speaker layout"),
                                     display_text(configuration), "playback-badge"))
        frame = box(V, 4, "playback-diagram")
        frame.set_vexpand(True)
        diagram = Gtk.Overlay(vexpand=True)
        self.backdrop = Gtk.Box()
        self.backdrop.set_size_request(-1, 98 if headphones else 270)
        diagram.set_child(self.backdrop)
        self.buttons = {}
        listener = self.marker("listener", tr("Listening position"), 31)
        for channel, title in self.names.items():
            kind = "headphone" if headphones else ("sub" if channel == "LFE" else "speaker")
            icon = self.marker(kind, title, 27, True)
            button = Gtk.Button(child=icon)
            button.add_css_class("playback-channel")
            connect(button, "clicked", select, channel)
            self.buttons[channel] = button
        markers = {**self.buttons, "listener": listener}
        if headphones:
            positions = {"FL": (.21, .5), "listener": (.5, .5), "FR": (.79, .5)}
        else:
            diagram.add_css_class("playback-speakers")
            guides = Gtk.Picture(content_fit=Gtk.ContentFit.FILL, can_target=False)
            set_svg(guides, "guides")
            diagram.add_overlay(guides)
            markers["screen"] = self.marker("screen", tr("Screen"), 24)
            positions = {**SPEAKER_POSITIONS, "listener": (.5, .67), "screen": (.5, .09)}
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
            button.set_tooltip_text(None if channel in available else tr("Test unavailable for this channel"))
            button.set_sensitive(not running)
        self.start.set_sensitive(bool(available) and not running)
        focused = self.stop.has_focus()
        self.stop.set_visible(running)
        if focused and not running and available:
            self.start.grab_focus()
        (self.status_dot.add_css_class if active else self.status_dot.remove_css_class)("testing")
        self.status.set_label(message)
