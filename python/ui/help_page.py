# SPDX-License-Identifier: GPL-2.0-only
"""Help page search, contextual shortcuts and navigation.

Overview owns page changes and clears these bindings on replacement or close.
"""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

import help_text
from i18n import gettext_text as tr, ngettext_text as _n
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def help_key_pressed(self, _controller, keyval, _keycode, state):
    if keyval != Gdk.KEY_F1 or state & Gtk.accelerator_get_default_mod_mask():
        return False
    focus = self.get_focus()
    while focus and not getattr(focus, "help_topic", None):
        focus = focus.get_parent()
    self.open_help(focus.help_topic if focus else None)
    return True

def open_help(self, topic=None):
    self.show_page("help")
    search, filter_help = self.help_search, self.help_filter
    if search is None or filter_help is None:
        return
    search.set_text("")
    filter_help(search)
    if topic in self.help_entries:
        item = self.help_entries[topic]
        item.set_expanded(True)
        item.grab_focus()
    else:
        search.grab_focus()

def clear_help(self):
    self.help_entries.clear()
    self.help_search = self.help_filter = None

def render_help(self, *, panel):
    contents = box(V, 16)
    contents.set_hexpand(True)
    guide = panel("Guide d’Open Blaster", template=True)
    field = box(V, 4)
    field.set_hexpand(True)
    field.append(label(tr("Search help"), "ob-value"))
    search = Gtk.SearchEntry(placeholder_text=tr("E.g. Direct, 48 V, game profile, AE-7"), width_chars=14)
    search.update_property([Gtk.AccessibleProperty.LABEL], [tr("Search help")])
    search.add_css_class("help-search")
    field.append(search)
    toolbar = box(H, 8)
    toolbar.append(field)
    clear = Gtk.Button(label=tr("Clear search"), valign=Gtk.Align.END)
    clear.add_css_class("playback-button")
    self.ui_callbacks.connect(clear, "clicked", lambda *_: (search.set_text(""), search.grab_focus()))
    toolbar.append(clear)
    guide.append(toolbar)
    count = label("", "ob-subtle")
    guide.append(count)
    contents.append(guide)
    groups, matches = [], []
    self.help_search = search
    self.help_entries = {}
    for heading, topics in help_text.groups():
        group = panel(heading, template=True)
        entries = []
        for key, title, page, body in topics:
            summary = label(title, "help-summary")
            summary.set_max_width_chars(38)
            topic = Gtk.Expander(label_widget=summary)
            topic.add_css_class("help-topic")
            detail = box(V, 8, "help-topic-body")
            detail.append(label(body))
            action = Gtk.Button(label=tr("Open related tab"), halign=Gtk.Align.START)
            action.add_css_class("playback-button")
            if page in self.nav_buttons:
                self.ui_callbacks.connect(action, "clicked", lambda _, page=page: self.show_page(page))
            else:
                action.set_label(tr("Tab unavailable"))
                action.set_sensitive(False)
            detail.append(action)
            topic.set_child(detail)
            group.append(topic)
            self.help_entries[key] = topic
            entries.append((topic, help_text.search_key(f"{heading} {title} {body}")))
        groups.append(group)
        matches.append(entries)
    grid = self.detail_grid(groups, ((1780, 4), (1300, 3), (800, 2)))
    grid.add_css_class("help-grid")
    contents.append(grid)

    def filter_help(entry):
        words = help_text.search_key(entry.get_text()).split()
        total = 0
        for group, entries in zip(groups, matches):
            group_count = 0
            for item, text in entries:
                found = all(word in text for word in words)
                item.set_visible(found)
                item.set_expanded(bool(words and found))
                group_count += found
            group.set_visible(bool(group_count))
            total += group_count
        count.set_label(_n("{count} topic available", "{count} topics available", total).format(count=total)
                        if total else tr("No topics match this search."))

    self.help_filter = filter_help
    self.ui_callbacks.connect(search, "changed", filter_help)
    filter_help(search)
    return contents

