# SPDX-License-Identifier: GPL-2.0-only
"""Construct and update the identity within the existing frame slot."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from i18n import gettext_text as tr
from ui.widgets import box, label

V = Gtk.Orientation.VERTICAL


def render_card_identity(self, snapshot, *, artwork, display_text):
    card, session = snapshot.card, snapshot.session
    default = (display_text(session.default_output) if session.default_output
               else session.default_sink) if session else None
    state = (card.key, card.name) if card else (None, display_text(snapshot.status))
    model = card.key if card else None
    if state != self.identity_state:
        self.identity_state = state
        keep_art = model is not None and self.identity_art_model == model
        child = self.identity.get_first_child()
        while child:
            following = child.get_next_sibling()
            if child != self.path_panel and (not keep_art or child != self.card_art):
                self.identity.remove(child)
            child = following
        if not keep_art:
            self.card_art = None
            self.identity_art_model = model
        if card and self.card_art is None:
            self.card_art = artwork(f"{card.key}.webp", 540, 405)
            self.identity.prepend(self.card_art)
        content = box(V, 8)
        self.identity.insert_child_after(content, self.card_art)
        self.identity_status = label("", "ob-subtle", "ob-value")
        self.identity_status.set_max_width_chars(10)
        content.append(self.identity_status)
        if card:
            name = label(card.name, "ob-device")
            name.set_max_width_chars(10)
            content.append(name)
        self.identity_default = label("", "ob-value")
        self.identity_default.set_max_width_chars(10)
        content.append(self.identity_default)
    status = display_text(snapshot.status)
    if self.identity_status.get_label() != status:
        self.identity_status.set_label(status)
    output = tr("· Default output: {output}").format(output=default or tr("unconfirmed")) if card else ""
    if self.identity_default.get_label() != output:
        self.identity_default.set_label(output)
