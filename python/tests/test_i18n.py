# SPDX-License-Identifier: GPL-2.0-only
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import i18n
import help_text
from overview import Gdk, Gio, Gtk, Overview
from appearance import Scheme
from test_widget_lifetime import descendants, settle
from ui import diagnostic


class LanguageSelectionTest(unittest.TestCase):
    def test_explicit_and_system_languages(self):
        for choice, system, expected in (
            ("fr", "en_US", "fr"), ("en", "fr_FR", "en"),
            ("system", "fr_FR.UTF-8", "fr"), ("system", "en-US", "en"),
            ("system", "de_DE", "en"), ("system", "de:fr", "fr"), ("other", "fr_FR", "en"),
        ):
            with self.subTest(choice=choice, system=system):
                self.assertEqual(i18n.language_for(choice, system), expected)

    def test_no_system_locale_falls_back_to_english(self):
        with patch.dict(i18n.os.environ, {}, clear=True):
            self.assertEqual(i18n.language_for("system"), "en")

    def test_system_uses_messages_environment_before_ctype(self):
        with patch.dict(i18n.os.environ, {"LANGUAGE": "fr:en", "LC_CTYPE": "en_US",
                                         "LANG": "en_US"}, clear=True):
            self.assertEqual(i18n.language_for("system"), "fr")

    def test_display_labels_are_reused_only_for_the_active_catalog(self):
        from ui.text import display_text

        self.addCleanup(i18n.configure)
        for language, expected in (("fr", "Casque"), ("en", "Headphones"), ("fr", "Casque")):
            catalog = i18n.translation(language)
            with (patch.object(i18n, "translation", return_value=catalog),
                  patch.object(catalog, "gettext", wraps=catalog.gettext) as translate):
                i18n.configure(language)
                self.assertEqual(display_text("Casque"), expected)
                translate.reset_mock()
                self.assertEqual(display_text("Casque"), expected)
                self.assertEqual(display_text("Radio • 42"), "Radio • 42")
                translate.assert_not_called()
        with patch.object(i18n, "LOCALE_DIR", "/nonexistent"):
            i18n.configure("fr")
            self.assertEqual(display_text("Casque"), "Headphones")

    def test_missing_catalog_falls_back_to_source(self):
        with patch.object(i18n, "LOCALE_DIR", "/nonexistent"):
            self.assertEqual(i18n.translation("fr").gettext("Headphones"), "Headphones")


class HelpTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.configure("system")

    def test_help_keeps_topics_and_destinations_across_languages(self):
        i18n.configure("fr")
        french = help_text.groups()
        i18n.configure("en")
        english = help_text.groups()
        def identities(groups):
            return [(key, page) for _, entries in groups for key, _, page, _ in entries]
        self.assertEqual(identities(french), identities(english))
        self.assertEqual(len(identities(english)), 30)
        self.assertEqual(english[0][1][0][1], "Getting started and detection")
        self.assertEqual(french[0][1][0][1], "Premiers pas et détection")
        self.assertIn("what u hear", help_text.search_key(english[2][1][0][1]))
        self.assertIn("what u hear", help_text.search_key(french[2][1][0][1]))

    def test_help_counts_follow_catalog_plural_rules(self):
        for language, expected in (("en", ("1 topic available", "2 topics available")),
                                   ("fr", ("1 rubrique disponible", "2 rubriques disponibles"))):
            i18n.configure(language)
            result = tuple(i18n.ngettext_text("{count} topic available", "{count} topics available", n)
                           .format(count=n) for n in (1, 2))
            self.assertEqual(result, expected)


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class ApplicationVersionTest(unittest.TestCase):
    def test_coexisting_installations_require_both_payloads(self):
        with TemporaryDirectory() as temp:
            user = Path(temp) / "share/open-blaster"
            system = Path(temp) / "lib/open-blaster"
            for root in (user, system):
                root.mkdir(parents=True)
                (root / "VERSION").write_text("0.2.0-alpha.2")
                (root / "open-blaster").touch()
            self.assertFalse(diagnostic.coexisting_installations(user, system))
            (user / ".installed-files.json").touch()
            self.assertTrue(diagnostic.coexisting_installations(user, system))
            self.assertFalse(diagnostic.coexisting_installations(user, user))
            (system / "open-blaster").unlink()
            self.assertFalse(diagnostic.coexisting_installations(user, system))

    def test_routes_compare_and_filter_without_commands(self):
        from dataclasses import replace
        import audio
        from i18n import gettext_text as tr

        app = Gtk.Application(application_id="org.openblaster.TestRoutes",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1080, 780))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        base = audio.demo("zxr")
        player = audio.PlaybackApplication("VLC", "Analog", 48000, None, serial=7, sink_nodes=(21,))
        other = replace(player, title="Radio", serial=8, sink_nodes=(22,))
        before = replace(base, session=replace(base.session, applications=(player, other),
                         analog_node=21, optical_node=22, analog_pcm="0"))
        after = replace(before, session=replace(before.session, applications=(other,),
                        zxr_playback_nodes=frozenset({7, 8})))
        with patch.object(window, "queue_request") as queue:
            window.render(before)
            window.show_page("diagnostic")
            panel = window.panels[2]

            def button(text):
                return next(item for item in descendants(panel)
                            if isinstance(item, Gtk.Button) and item.get_label() == tr(text))

            def labels():
                return {item.get_text() for item in descendants(panel) if isinstance(item, Gtk.Label)}

            self.assertIn("VLC", labels())
            self.assertIn("S/PDIF", labels())
            self.assertNotIn(tr("Observed"), labels())
            self.assertFalse(button("Last comparison").get_parent().get_visible())
            self.assertFalse(button("Changed").get_parent().get_visible())
            button("Save current outputs").emit("clicked")
            window.render(after)
            button("Compare outputs").emit("clicked")
            self.assertIn(tr("Player present · link unconfirmed"), labels())
            self.assertIn("Radio", labels())
            button("Unconfirmed links").emit("clicked")
            self.assertNotIn("Radio", labels())
            self.assertIn("VLC", labels())
            button("Unconfirmed links").emit("clicked")
            self.assertIn("Radio", labels())
            button("Unconfirmed links").emit("clicked")
            button("Current outputs").emit("clicked")
            self.assertNotIn("VLC", labels())
            self.assertIn("Radio", labels())
            button("Last comparison").emit("clicked")
            self.assertIn("VLC", labels())
            button("Unconfirmed links").emit("clicked")
            copy = next(item for item in descendants(panel)
                        if isinstance(item, Gtk.Button) and item.get_tooltip_text() == tr("Copy report"))
            copy.emit("clicked")
            clipboard = window.get_clipboard()
            result = []
            clipboard.read_text_async(None, lambda clip, ready: result.append(clip.read_text_finish(ready)))
            settle()
            self.assertTrue(result)
            self.assertIn(tr("Last comparison"), result[0])
            self.assertIn(tr("Before") + " · ", result[0])
            self.assertNotIn("Radio", result[0])
            window.render(replace(after, session=replace(after.session, default_sink="Other output")))
            self.assertFalse(button("Unconfirmed links").get_active())
            self.assertIn("Radio", labels())
            self.assertNotIn("VLC", labels())
            window.render(before)
            button("Save current outputs").emit("clicked")
            window.render(replace(after, session=replace(after.session, zxr_playback_nodes=None)))
            button("Compare outputs").emit("clicked")
            self.assertIn(tr("Destination unconfirmed"), labels())
            self.assertTrue(any(value.startswith(tr("Before") + " · ") for value in labels()))
            button("Current outputs").emit("clicked")
            button("Save current outputs").emit("clicked")
            unlinked = replace(player, serial=9, sink_nodes=())
            uncertain = replace(player, serial=10, sink_nodes=(21, 22))
            window.render(replace(after, session=replace(after.session, applications=(other, unlinked, uncertain))))
            button("Compare outputs").emit("clicked")
            button("Unconfirmed links").emit("clicked")
            self.assertIn(tr("No confirmed link"), labels())
            self.assertIn(tr("Destination unconfirmed"), labels())
            self.assertNotIn(tr("New stream"), labels())
            self.assertNotIn("Radio", labels())
            queue.assert_not_called()

    def test_route_history_follows_inventory_only_refresh(self):
        from concurrent.futures import Future
        from dataclasses import replace
        from unittest.mock import Mock
        import audio

        app = Gtk.Application(application_id="org.openblaster.TestInventory",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1080, 780))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        base = audio.demo("zxr")
        before = replace(base, session=replace(base.session, zxr_playback_nodes=frozenset({17})))
        after = replace(before, session=replace(before.session, zxr_playback_nodes=frozenset()))
        self.assertEqual(before, after)
        with patch.object(window, "worker", Mock()):
            window.render(before)
            window.show_page("diagnostic")
            window.render(before)
            for sample in (after, before):
                window.pending = Future()
                window.pending.set_result(sample)
                window.refreshed(window.pending)
                self.assertEqual(window.route_history.current.inventory, sample.session.zxr_playback_nodes)

    def test_ae9_route_filter_retains_focus(self):
        from dataclasses import replace
        import audio
        from i18n import gettext_text as tr

        app = Gtk.Application(application_id="org.openblaster.TestRouteFocus",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1080, 780))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        window.show_page("diagnostic")
        settle()
        panel = window.panels[2]
        button = next(item for item in descendants(panel)
                      if isinstance(item, Gtk.Button) and item.get_label() == tr("Unconfirmed links"))
        base = window.snapshot
        player = audio.PlaybackApplication("Radio", "Unknown", 48000, None, serial=17)
        window.render(replace(base, session=replace(base.session, applications=(player,), default_sink="Other")))
        button.emit("clicked")
        button.grab_focus()
        window.render(replace(base, session=replace(base.session, applications=(player,), default_sink="Other 2")))
        self.assertIs(window.panels[2], panel)
        self.assertTrue(button.get_active())
        self.assertIs(window.get_focus(), button)

    def test_diagnostic_without_card_shows_running_installation(self):
        import audio

        app = Gtk.Application(application_id="org.openblaster.TestInstallation",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.addCleanup(i18n.configure)
        with patch.dict(os.environ, LANGUAGE="fr"), patch.object(
                diagnostic, "coexisting_installations", return_value=True):
            window = Overview(app, True, (1100, 900))
            try:
                window.present()
                window.render(audio.Snapshot(None, "Unsupported card", simulated=True), force=True)
                window.show_page("diagnostic")
                settle()
                texts = [w.get_text() for w in descendants(window.panels[0]) if isinstance(w, Gtk.Label)]
                self.assertIn("Installations utilisateur et système détectées", texts)
                self.assertIn(str(Path(__file__).resolve().parents[2] / "open-blaster"), texts)
                self.assertIn(diagnostic.APP_VERSION, texts)
            finally:
                window.close()
                settle()

    def test_information_shows_separate_application_and_module_versions(self):
        app = Gtk.Application(application_id="org.openblaster.TestApplicationVersion",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.addCleanup(i18n.configure)
        version = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="ascii").strip()
        for language, version_label, driver_label in (
            ("en", "Open Blaster version", "Loaded module version"),
            ("fr", "Version d’Open Blaster", "Version du module chargé"),
        ):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}):
                window = Overview(app, True, (1100, 900))
                try:
                    window.present()
                    settle()
                    window.show_page("diagnostic")
                    for theme, scheme in (("light", Scheme.LIGHT), ("dark", Scheme.DARK)):
                        with self.subTest(theme=theme):
                            window.appearance.apply(window, theme)
                            settle()
                            self.assertEqual(window.appearance.provider.props.prefers_color_scheme, scheme)
                            info = window.panels[0]
                            fields = {}
                            row = info.get_first_child().get_next_sibling()
                            while row:
                                title, reading = row.get_first_child(), row.get_last_child()
                                if isinstance(title, Gtk.Label) and isinstance(reading, Gtk.Box):
                                    fields[title.get_text()] = reading.get_first_child().get_text()
                                row = row.get_next_sibling()
                            self.assertEqual(fields.get(version_label), version)
                            path_label = "Application path" if language == "en" else "Chemin de l’application"
                            self.assertEqual(fields.get(path_label), str(Path(__file__).resolve().parents[2] / "open-blaster"))
                            self.assertEqual(fields.get(driver_label), window.snapshot.card.driver)
                finally:
                    window.close()
                    settle()
