# SPDX-License-Identifier: GPL-2.0-only
"""The common card structure; callers supply translated text and content."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from ui.resources import PREFIX, verify_lookup

PATH = f"{PREFIX}/components/panel.ui"
resource = verify_lookup(PATH)


@Gtk.Template(resource_path=PATH)
class ObPanel(Gtk.Box):
    __gtype_name__ = "ObPanel"
    heading = Gtk.Template.Child()

    def __init__(self, title):
        super().__init__()
        if not isinstance(self.heading, Gtk.Label):
            raise RuntimeError("ObPanel template requires the heading label")
        self.set_title(title)

    def set_title(self, title):
        self.heading.set_label(title)
