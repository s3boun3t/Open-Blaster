# SPDX-License-Identifier: GPL-2.0-only
"""The overview uses the attested panel while keeping dynamic connector objects."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import audio
from overview import Gdk, Gio, Gtk, Overview
from ui.components.panel import ObPanel
from test_widget_lifetime import settle


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class OverviewPanelTest(unittest.TestCase):
    def test_overview_panels_are_shared_and_keep_connector_instances(self):
        app = Gtk.Application(application_id="org.openblaster.TestOverviewPanel",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1460, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start", side_effect=AssertionError))
        with patch.object(window.audio_writer, "run", side_effect=AssertionError) as send:
            for model in ("ae7", "ae9", "zxr"):
                window.show_page("settings")
                window.select_demo_card(model)
                window.show_page("overview")
                panels = window.panels
                connector, artwork = window.connector_panel, window.connector_art
                self.assertEqual(len(panels), 4)
                self.assertTrue(all(isinstance(panel, ObPanel) for panel in panels))
                self.assertIs(panels[1], connector)
                self.assertIs(connector.get_first_child(), connector.heading)
                acm = window.acm_panel
                if model == "ae9":
                    self.assertIsInstance(acm, ObPanel)
                    self.assertEqual(len(window.acm_connector_controls), 3)
                elif model == "zxr":
                    self.assertIsInstance(acm, ObPanel)
                    self.assertIs(acm.get_parent(), window.identity_column)
                    self.assertFalse(window.acm_connector_controls)
                else:
                    self.assertIsNone(acm)
                states = window.connector_states(model)
                window.render(replace(window.snapshot))
                self.assertEqual(window.connector_states(model), states)
                self.assertIs(window.connector_panel, connector)
                self.assertIs(window.connector_art, artwork)
                self.assertIs(window.acm_panel, acm)
                self.assertIs(window.panels, panels)
                window.show_page("playback")
                self.assertNotIsInstance(window.panels[0], ObPanel)
                self.assertTrue(all(isinstance(panel, ObPanel) for panel in
                                    (window.panels[1].get_first_child(), window.panels[1].get_last_child())))
                window.show_page("overview")
                self.assertIs(window.connector_panel, connector)
            send.assert_not_called()
