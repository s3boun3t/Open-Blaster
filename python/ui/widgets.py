# SPDX-License-Identifier: GPL-2.0-only
"""Shared native widget constructors."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from appearance import set_svg

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


class UiCallbacks:
    """Own the window's native callbacks without keeping their widgets alive."""

    def __init__(self):
        self.handlers = {}
        self.idles = set()

    def __len__(self):
        return len(self.handlers) + len(self.idles)

    def _forget(self, key):
        self.handlers.pop(key, None)

    def _remember(self, widget, handler):
        key = object()
        self.handlers[key] = widget.weak_ref(self._forget, key), handler

    def connect(self, widget, signal, callback, *args):
        handler = widget.connect(signal, callback, *args)
        self._remember(widget, handler)
        return handler

    def draw(self, widget, callback):
        widget.set_draw_func(callback)
        self._remember(widget, None)

    def idle(self, callback, *args):
        """Schedule one presentation on the GTK thread, owned by this window."""
        def dispatch():
            self.idles.discard(source)
            callback(*args)
            return GLib.SOURCE_REMOVE

        source = GLib.idle_add(dispatch)
        self.idles.add(source)
        return source

    def close(self):
        for source in self.idles:
            GLib.source_remove(source)
        self.idles.clear()
        handlers, self.handlers = self.handlers, {}
        for reference, handler in handlers.values():
            widget = reference()
            if widget is None:
                continue
            reference.unref()
            if handler is None:
                widget.set_draw_func(None)
            elif widget.handler_is_connected(handler):
                widget.disconnect(handler)


def label(text="", *classes):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    for css in classes:
        widget.add_css_class(css)
    return widget


def box(orientation=V, spacing=8, *classes):
    widget = Gtk.Box(orientation=orientation, spacing=spacing)
    for css in classes:
        widget.add_css_class(css)
    return widget


def playback_heading(title, detail, css):
    row = box(H, 8)
    name = label(title, "ob-value")
    name.set_hexpand(True)
    row.append(name)
    row.append(label(detail, css))
    return row


def playback_icon(name, size):
    icon = Gtk.Image(pixel_size=size)
    set_svg(icon, name)
    return icon
