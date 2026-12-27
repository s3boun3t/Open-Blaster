# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the complete help page and contextual navigation on private GTK."""
import os
import unittest
from unittest.mock import patch

import audio
import help_text
import i18n
from overview import Gdk, Gio, GLib, Gtk, Overview
from test_widget_lifetime import descendants, settle


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class HelpPageTest(unittest.TestCase):
    def window(self, name):
        app = Gtk.Application(application_id=f"org.openblaster.TestHelpPage.{name}",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1460, 900))
        self.addCleanup(i18n.configure)
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        settle()
        return window

    def assert_count(self, window, count):
        expected = (i18n.ngettext_text("{count} topic available", "{count} topics available", count).format(count=count)
                    if count else i18n.gettext_text("No topics match this search."))
        self.assertEqual(sum(topic.get_visible() for topic in window.help_entries.values()), count)
        labels = [w.get_label() for w in descendants(window.grid) if isinstance(w, Gtk.Label)]
        self.assertIn(expected, labels)

    def test_search_clear_counts_and_focus_in_both_languages(self):
        for language in ("fr", "en"):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}):
                window = self.window(language)
                window.open_help()
                search = window.help_search
                self.assertEqual(len(window.help_entries), 30)
                self.assert_count(window, 30)
                focus = window.get_focus()
                self.assertTrue(focus is search or focus.is_ancestor(search))
                search.set_text("DSD64")
                self.assert_count(window, 1)
                self.assertTrue(window.help_entries["dsd"].get_expanded())
                search.set_text("DiReCt")
                count = sum(topic.get_visible() for topic in window.help_entries.values())
                self.assertGreater(count, 1)
                self.assertLess(count, 30)
                self.assert_count(window, count)
                search.set_text("zzz-no-such-topic-zzz")
                self.assert_count(window, 0)
                clear = next(w for w in descendants(window.grid) if isinstance(w, Gtk.Button)
                             and w.get_label() == i18n.gettext_text("Clear search"))
                clear.emit("clicked")
                self.assertEqual(search.get_text(), "")
                self.assert_count(window, 30)
                self.assertTrue(all(not w.get_expanded() for w in window.help_entries.values()))
                focus = window.get_focus()
                self.assertTrue(focus is search or focus.is_ancestor(search))
                panels = window.panels
                window.render(audio.demo("zxr"))
                self.assertIs(window.panels, panels)
                self.assertIs(window.help_search, search)

    def test_contextual_help_navigation_and_release_of_all_topics(self):
        window = self.window("Navigation")
        self.assertFalse(window.help_key_pressed(None, Gdk.KEY_F1, 0, Gdk.ModifierType.CONTROL_MASK))
        self.assertFalse(window.help_key_pressed(None, Gdk.KEY_F2, 0, Gdk.ModifierType(0)))
        self.assertTrue(window.help_key_pressed(None, Gdk.KEY_F1, 0, Gdk.ModifierType(0)))
        self.assertEqual(window.page, "help")
        window.show_page("playback")
        # Exercise ancestor lookup from a child of a real context-help control.
        owner = next(w for w in descendants(window.footer) if getattr(w, "help_topic", None) == "quick")
        with patch.object(window, "get_focus", return_value=owner.get_first_child()):
            self.assertTrue(window.help_key_pressed(None, Gdk.KEY_F1, 0, Gdk.ModifierType(0)))
        self.assertTrue(window.help_entries["quick"].get_expanded())
        self.assertEqual(window.help_search.get_text(), "")
        for _, topics in help_text.groups():
            for key, _, page, _ in topics:
                window.open_help(key)
                item = window.help_entries[key]
                self.assertTrue(item.get_expanded())
                focus = window.get_focus()
                self.assertTrue(focus is item or focus.is_ancestor(item))
                if key == "start":
                    refs = [window.help_search.weak_ref(), *(w.weak_ref() for w in window.help_entries.values())]
                action = next(w for w in descendants(item) if isinstance(w, Gtk.Button)
                              and w.get_label() == i18n.gettext_text("Open related tab"))
                self.assertTrue(action.is_sensitive())
                action.emit("clicked")
                del item, action, focus
                self.assertEqual(window.page, page)
                self.assertEqual(window.help_entries, {})
                self.assertIsNone(window.help_search)
                self.assertIsNone(window.help_filter)
                if key == "start":
                    context = GLib.MainContext.default()
                    while context.pending():
                        context.iteration(False)
                    self.assertTrue(all(ref() is None for ref in refs))
