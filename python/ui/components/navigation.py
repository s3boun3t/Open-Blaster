# SPDX-License-Identifier: GPL-2.0-only
"""The common navigation, with a declarative brand and dynamic buttons."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GObject, Gtk

from ui.navigation import NAV_PAGES
from ui.resources import PREFIX, verify_lookup
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
PATH = f"{PREFIX}/shell/navigation.ui"
resource = verify_lookup(PATH)


@Gtk.Template(resource_path=PATH)
class ObNavigation(Gtk.Box):
    __gtype_name__ = "ObNavigation"
    brand = Gtk.Template.Child()
    brand_name = Gtk.Template.Child()

    def __init__(self, navigate, nav_buttons, captions, logo, translate, tooltip, callbacks=None):
        super().__init__()
        connect = callbacks.connect if callbacks is not None else GObject.Object.connect
        if not isinstance(self.brand, Gtk.Box) or not isinstance(self.brand_name, Gtk.Label):
            raise RuntimeError("ObNavigation template requires its brand bindings")
        self.brand.prepend(logo)
        self.brand_name.set_label("OPEN BLASTER")
        captions.append(self.brand_name)
        groups = (
            ("AUDIO", (("Vue d’ensemble", "view-grid-symbolic"), ("Lecture", "audio-headphones-symbolic"),
                       ("Enregistrement", "audio-input-microphone-symbolic"), ("Mélangeur", "multimedia-volume-control-symbolic"))),
            ("TRAITEMENT", (("Égaliseur", "view-list-symbolic"), ("Effets SBX", "audio-x-generic-symbolic"),
                            ("Scout Mode", "find-location-symbolic"), ("Encodeur", "utilities-terminal-symbolic"))),
            ("SYSTÈME", (("Diagnostic", "utilities-system-monitor-symbolic"), ("Paramètres", "preferences-system-symbolic"),
                         ("Aide", "help-browser-symbolic"))),
        )
        for heading, names in groups:
            title = label(translate(heading), "ob-nav-heading")
            self.append(title)
            captions.append(title)
            for name, icon in names:
                row = box(H, 8)
                if icon == "utilities-system-monitor-symbolic" and not Gtk.IconTheme.get_for_display(
                        self.get_display()).has_icon(icon):
                    icon = "applications-system-symbolic"
                row.append(Gtk.Image.new_from_icon_name(icon))
                caption = label(translate(name))
                caption.set_wrap(False)
                row.append(caption)
                captions.append(caption)
                button = Gtk.Button(child=row)
                button.update_property([Gtk.AccessibleProperty.LABEL], [translate(name)])
                tooltip(button, translate(name))
                button.add_css_class("ob-nav-button")
                if name in NAV_PAGES:
                    page = NAV_PAGES[name]
                    nav_buttons[page] = button
                    connect(button, "clicked", lambda _button, page=page: navigate(page))
                else:
                    button.set_sensitive(False)
                self.append(button)
