# SPDX-License-Identifier: GPL-2.0-only
"""Window navigation selection, focus and X11 tooltips."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk


NAV_PAGES = {"Vue d’ensemble": "overview", "Lecture": "playback",
             "Enregistrement": "recording", "Mélangeur": "mixer", "Effets SBX": "sbx",
             "Égaliseur": "equalizer", "Scout Mode": "scout", "Encodeur": "encoder",
             "Diagnostic": "diagnostic", "Paramètres": "settings", "Aide": "help"}


def nav_tooltip(button, text, drawing_available):
    button.set_tooltip_text(text)
    if not drawing_available or button.get_display().__gtype__.name != "GdkX11Display":
        return
    import cairo

    caption = Gtk.Label(label=text)

    def input_region(label, visible):
        native = label.get_native()
        surface = native.get_surface() if native else None
        if surface is not None and isinstance(surface, Gdk.Popup):
            # On X11 an input region can otherwise cover adjacent navigation buttons.
            surface.set_input_region(cairo.Region(cairo.RectangleInt(0, 0, 0, 0)) if visible else None)

    def query(_button, _x, _y, _keyboard, tooltip):
        tooltip.set_custom(caption)
        return True

    caption.connect("map", input_region, True)
    caption.connect("unmap", input_region, False)
    button.connect("query-tooltip", query)


def sync_navigation(self):
    for page, button in self.nav_buttons.items():
        selected = self.page == page
        (button.add_css_class if selected else button.remove_css_class)("selected")
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
        ])


def navigation_bounds_changed(self, _adjustment):
    self.ui_callbacks.idle(self.reveal_navigation_focus)


def reveal_navigation_focus(self):
    if self.navigation.get_mapped():
        focus = self.get_focus()
        if focus and focus.is_ancestor(self.navigation):
            self.navigation.get_child().scroll_to(focus, None)
    return GLib.SOURCE_REMOVE
