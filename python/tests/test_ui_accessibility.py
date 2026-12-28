# SPDX-License-Identifier: GPL-2.0-only
"""Accessible names on simulated GTK controls, including confirmed fixture routes."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import audio
from expected_text import localized
from overview import Gdk, Gio, Gtk, Overview
from test_ae9_voice import headphones
from test_widget_lifetime import descendants, settle
import test_zxr


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class AccessibleNamesTest(unittest.TestCase):
    def setUp(self):
        # GTK's variadic test_accessible_check_property is not introspectable.
        names = self.names = {}
        original = Gtk.Widget.update_property

        def observe(widget, properties, values):
            original(widget, properties, values)
            if Gtk.AccessibleProperty.LABEL in properties:
                names[widget] = values[properties.index(Gtk.AccessibleProperty.LABEL)]

        self.enterContext(patch.object(Gtk.Widget, "update_property", observe))
        app = Gtk.Application(application_id="org.openblaster.TestAccessibleNames",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.window = Overview(app, True, (1716, 961))
        self.addCleanup(settle)
        self.addCleanup(self.window.close)
        for meter in (self.window.meter, self.window.playback_meter, self.window.optical_meter):
            self.enterContext(patch.object(meter, "start"))

    def test_footer_follows_confirmation_and_loss(self):
        window = self.window
        scale = window.scale
        fixture = test_zxr.ZxrObservationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.dbpro_alias()
        window.render(fixture.observed())
        self.assertEqual(self.names[scale], localized("Volume S/PDIF indisponible", "S/PDIF volume unavailable"))
        window.render(fixture.observed())
        self.assertTrue(scale.is_sensitive())
        self.assertEqual(self.names[scale], localized("Volume logiciel S/PDIF", "S/PDIF software volume"))
        window.render(audio.Snapshot(None, "Unavailable"))
        self.assertEqual(self.names[scale], localized("Volume indisponible", "Volume unavailable"))
        snap = headphones()
        window.render(snap)
        window.render(replace(snap))
        self.assertEqual(self.names[scale], localized("Volume analogique", "Analog volume"))

    def test_mixer_identifies_sources_and_duplicate_streams(self):
        snap = audio.demo("zxr")
        app = snap.session.applications[0]
        streams = tuple(replace(app, serial=i) for i in (121, 122))
        self.window.render(replace(snap, session=replace(snap.session, applications=streams)))
        self.window.show_page("mixer")
        labels = {v.get_name(): self.names[v] for v in descendants(self.window.grid) if isinstance(v, Gtk.Scale)}
        volumes = [labels[f"audio-control-capture-{key}-volume"]
                   for key in ("mic", "optical", "line", "what_u_hear")]
        self.assertEqual(len(set(volumes)), 4)
        self.assertIn("TOSLINK", volumes[1])
        self.assertIn("S/PDIF", labels["audio-control-spdif-volume"])
        names = [labels[f"audio-control-flux-volume-{s.serial}"] for s in streams]
        self.assertNotEqual(*names)
        self.assertTrue(all(app.title in name for name in names))

        def mutes():
            return {v.get_name(): v for v in descendants(self.window.grid)
                    if isinstance(v, Gtk.Button) and v.get_name().endswith("-mute")}

        buttons = mutes()
        for key, source in zip(("mic", "optical", "line", "what_u_hear"),
                               ("Microphone", "TOSLINK", "RCA", "What U Hear")):
            self.assertIn(source, self.names[buttons[f"audio-control-capture-{key}-mute"]])
        self.assertIn("S/PDIF", self.names[buttons["audio-control-spdif-mute"]])
        self.assertIn(localized("Analogique", "Analog"), self.names[buttons["audio-control-sortie-mute"]])

        def stream_buttons():
            return [v for v in descendants(self.window.grid)
                    if v.get_name().startswith("audio-control-flux-mute-")]

        pair = stream_buttons()
        self.assertEqual(len(pair), 2)
        self.assertNotEqual(*[self.names[v] for v in pair])
        for muted in (True, False, None):
            updated = (replace(streams[0], muted=muted), streams[1])
            self.window.render(replace(snap, session=replace(snap.session, applications=updated)))
            current = stream_buttons()
            first = next(v for v in current if v.get_name().endswith("-121"))
            self.assertIn(first.get_tooltip_text(), self.names[first])
            self.assertIn(app.title, self.names[first])
            self.assertIn(localized("Flux 1", "Stream 1"), self.names[first])
            self.assertEqual(first.has_css_class("capture-muted"), bool(muted))
            if muted is None:
                self.assertFalse(first.is_sensitive())
        renamed = replace(streams[0], title="Renamed")
        self.window.render(replace(snap, session=replace(snap.session, applications=(renamed,))))
        only, = stream_buttons()
        self.assertIn("Renamed", self.names[only])
        self.assertNotIn(app.title, self.names[only])

    def test_mixer_keeps_output_monitor_detail_in_tooltip(self):
        self.window.render(audio.demo("ae7"))
        self.window.show_page("mixer")
        _, status = self.window.playback_widgets[0]
        self.assertEqual(status.get_label(), localized("Moniteur indisponible", "Monitor unavailable"))
        self.assertEqual(status.get_tooltip_text(), localized("Moniteur de sortie indisponible",
                                                              "Output monitor unavailable"))

    def test_unarmed_known_volume_is_not_an_authorization(self):
        self.window.render(audio.demo("zxr"))
        self.assertGreater(self.window.scale.get_value(), 0)
        self.assertFalse(self.window.scale.get_sensitive())
        self.assertEqual(self.names[self.window.scale], localized("Volume indisponible", "Volume unavailable"))

    def test_search_and_headphone_editor(self):
        self.window.open_help()
        self.assertEqual(self.names.get(self.window.help_search), localized("Rechercher dans l’aide", "Search help"))
        self.window.render(headphones())
        self.window.show_page("playback")
        editor = next(v for v in descendants(self.window.grid)
                      if isinstance(v, Gtk.Expander) and v.get_label() == localized(
                          "Égaliseur paramétrique local du casque", "Local headphone PEQ"))
        editor.set_expanded(True)
        fields = [self.names.get(v) for v in descendants(self.window.grid)
                  if isinstance(v, (Gtk.Entry, Gtk.TextView))]
        self.assertIn(localized("Nom de la courbe", "Curve name"), fields)
        self.assertIn(localized("Filtres APO", "APO filters"), fields)
