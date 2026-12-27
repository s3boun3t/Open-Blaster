# SPDX-License-Identifier: GPL-2.0-only
"""Build the static window hierarchy once, with native GTK4 widgets."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib

from ui.resources import PREFIX, verify_lookup

PATH = f"{PREFIX}/shell/frame.ui"
BINDINGS = {
    "frame": Gtk.ScrolledWindow,
    "shell": Gtk.Box,
    "body": Gtk.Grid,
    "navigation": Gtk.ScrolledWindow,
    "main_area": Gtk.Box,
    "scroll": Gtk.ScrolledWindow,
    "workspace": Gtk.Grid,
    "identity_column": Gtk.Box,
    "identity": Gtk.Box,
    "grid": Gtk.Grid,
    "session_status": Gtk.Label,
    "footer": Gtk.Grid,
}


def install_frame(window):
    """Transfer the Builder's hierarchy to the window and bind its existing attributes."""
    verify_lookup(PATH)
    builder = Gtk.Builder()
    try:
        builder.add_from_resource(PATH)
    except GLib.Error as error:
        raise RuntimeError(f"Invalid Open Blaster frame: {error}") from error
    widgets = {}
    for name, kind in BINDINGS.items():
        widget = builder.get_object(name)
        if type(widget) is not kind:
            raise RuntimeError(f"Invalid frame binding: {name} requires {kind.__name__}")
        widgets[name] = widget
    # The window owns the hierarchy before the local Builder is released.
    # The body and outer scroller need no additional window attributes.
    window.set_child(widgets.pop("frame"))
    widgets.pop("body")
    for name, widget in widgets.items():
        setattr(window, name, widget)
