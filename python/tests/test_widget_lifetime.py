# SPDX-License-Identifier: GPL-2.0-only
"""Retired GTK panels must release their controls after a refresh (use Xvfb)."""
import gc
import unittest
import weakref
from collections import Counter
from dataclasses import replace

from expected_text import localized
import audio
from overview import Gdk, Gio, GLib, Gtk, Overview


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def settle():
    context = GLib.MainContext.default()
    for _ in range(2):
        gc.collect()
        while context.pending():
            context.iteration(False)


class WidgetLifetimeTest(unittest.TestCase):
    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_eq_and_sbx_observations_keep_panels_and_images(self):
        from test_ae9_dsp import sample, changed
        from unittest.mock import patch
        app = Gtk.Application(application_id="org.openblaster.TestEffectRefresh",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = sample()
        window.render(snap)
        window.present()
        for page in ("overview", "playback", "recording", "mixer", "equalizer", "sbx", "scout"):
            with self.subTest(page=page):
                window.show_page(page)
                window.render(snap)
                panes, art = window.panels, window.card_art
                connector = window.connector_art
                chart = window.eq_chart
                path = window.path_diagram
                for other in (changed(snap, eq_switch=False), sample(False), snap):
                    window.render(other)
                    self.assertIs(window.panels, panes)
                    self.assertIs(window.card_art, art)
                    self.assertIs(window.connector_art, connector)
                    self.assertIs(window.eq_chart, chart)
                    self.assertIs(window.path_diagram, path)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_repeated_observation_confirms_without_layout_or_stale_volume_snapshot(self):
        from test_write_safety import state
        from unittest.mock import patch
        app = Gtk.Application(application_id="org.openblaster.TestRepeatedObservation",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with patch.object(window.playback_meter, "start"):
            window.render(state())
            self.assertIsNone(window.ready_target)
            panels = window.panels
            with patch.object(window, "view_snapshot", wraps=window.view_snapshot) as layout:
                window.render(state())
                self.assertEqual(window.ready_target, state().playback_target())
                layout.assert_not_called()
            old = weakref.ref(window.snapshot)
            window.scale.set_value(73)
            self.assertIsNotNone(window.volume_observation)
            window.discard_volume()
            window.render(state(volume=42))
            self.assertIs(window.panels, panels)
            self.assertIsNone(old())
            self.assertEqual(window.scale.get_value(), 42)
            # A normal refresh can beat the idle callback queued by drag-end.
            window.dragging = True
            window.render(state(volume=45))
            window.dragging = False
            window.render(state(volume=70))
            self.assertIsNone(window.deferred_snapshot)
            window.finish_drag_volume(False)
            self.assertEqual(window.scale.get_value(), 70)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_leaving_help_releases_search_and_topics_without_collecting(self):
        app = Gtk.Application(application_id="org.openblaster.TestHelpLifetime",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        window.open_help()
        window.help_search.set_text("direct")
        self.assertTrue(any(topic.get_visible() for topic in window.help_entries.values()))
        self.assertTrue(any(not topic.get_visible() for topic in window.help_entries.values()))
        search = window.help_search.weak_ref()
        topic = next(iter(window.help_entries.values())).weak_ref()
        window.show_page("overview")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        self.assertIsNone(search())
        self.assertIsNone(topic())
        window.open_help()
        self.assertEqual(window.help_search.get_text(), "")
        self.assertTrue(all(topic.get_visible() for topic in window.help_entries.values()))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_sbx_page_does_not_show_memorized_switch_as_active_without_path(self):
        app = Gtk.Application(application_id="org.openblaster.TestSbxPath",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        snapshot = audio.demo()

        for path, inactive, status in (
                (None, True, localized("Traitement non confirmé", "Processing unconfirmed")),
                (None, False, localized("Traitement non confirmé", "Processing unconfirmed")),
                ("Direct", True, "Direct"),
                ("DSP · SBX actif", False, localized("Actif", "Active"))):
            with self.subTest(path=path, inactive=inactive):
                settings = dict(snapshot.card.settings, sbx_master=audio.Setting(
                    True, (False, True), not inactive, inactive))
                card = replace(snapshot.card, key="ae7", processing=path, settings=settings)
                controls, *_ = window.render_sbx(replace(snapshot, card=card))
                widgets = list(descendants(controls))
                self.assertIn(status, [w.get_label() for w in widgets if isinstance(w, Gtk.Label)])
                toggle = next(w for w in widgets if w.has_css_class("sbx-master"))
                self.assertEqual(toggle.has_css_class("selected"), path == "DSP · SBX actif")

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_refreshed_controls_are_finalized(self):
        app = Gtk.Application(application_id="org.openblaster.TestWidgetLifetime",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()

        for page in ("overview", "playback", "recording", "mixer", "equalizer", "sbx", "scout"):
            with self.subTest(page=page):
                window.show_page(page)
                settle()
                retained = {"overview": window.connector_panel, "playback": window.path_panel,
                            "recording": window.path_panel}.get(page)
                retired = [(type(widget).__name__, widget.weak_ref())
                           for widget in descendants(window.grid)
                           if widget != retained and not (retained and widget.is_ancestor(retained))]
                self.assertTrue(retired)
                window.render(window.snapshot, force=True)
                settle()
                survivors = Counter(name for name, reference in retired if reference() is not None)
                self.assertEqual(survivors, Counter())
                if retained:
                    self.assertIs(window.connector_panel if page == "overview" else window.path_panel, retained)
                    self.assertEqual(retained.get_parent(), window.grid if page == "overview" else window.identity)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_closed_overview_releases_window_and_owned_widgets(self):
        app = Gtk.Application(application_id="org.openblaster.TestClosedOverview",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())

        def close_page(model, page):
            window = Overview(app, True, (1360, 930))
            window.present()
            settle()
            window.show_page("settings")
            window.select_demo_card(model)
            window.show_page("overview")
            window.show_page(page)
            settle()
            refs = [window.weak_ref(), window.shell.weak_ref(), window.footer.weak_ref(),
                    window.grid.weak_ref(), window.nav_buttons["overview"].weak_ref(),
                    window.connector_panel.weak_ref(), *(panel.weak_ref() for panel in window.panels)]
            wrapper = weakref.ref(window)
            window.close()
            self.assertFalse(app.get_windows())
            self.assertTrue(window.audio_writer.closing.is_set())
            return wrapper, refs

        from ui.navigation import NAV_PAGES
        for model in ("ae7", "ae9", "zxr"):
            for page in NAV_PAGES.values():
                with self.subTest(model=model, page=page):
                    collecting = gc.isenabled()
                    gc.disable()
                    try:
                        wrapper, refs = close_page(model, page)
                        context = GLib.MainContext.default()
                        while context.pending():
                            context.iteration(False)
                        # A closed window must not depend on a future cyclic-GC pass.
                        self.assertIsNone(wrapper())
                        self.assertIsNone(refs[0]())
                    finally:
                        if collecting:
                            gc.enable()
                        settle()
                    self.assertTrue(all(ref() is None for ref in refs))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_unpresented_overview_and_direct_destroy_release_resources(self):
        app = Gtk.Application(application_id="org.openblaster.TestUnpresentedOverview",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())

        def close_window(present, method):
            window = Overview(app, True, (1360, 930))
            if present:
                window.present()
                settle()
            ref = weakref.ref(window)
            try:
                if method == "native-destroy":
                    Gtk.Window.destroy(window)
                else:
                    getattr(window, method)()
                self.assertFalse(app.get_windows())
                self.assertTrue(window.audio_writer.closing.is_set())
            finally:
                if window in app.get_windows():
                    Gtk.Window.destroy(window)
            return ref

        for present, method in ((False, "close"), (False, "destroy"), (True, "destroy"),
                                (False, "native-destroy"), (True, "native-destroy")):
            with self.subTest(present=present, method=method):
                reference = close_window(present, method)
                settle()
                self.assertIsNone(reference())

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_close_drains_worker_without_retaining_window_in_completed_future(self):
        from threading import Event
        from unittest.mock import patch

        app = Gtk.Application(application_id="org.openblaster.TestClosedWorker",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        entered, release = Event(), Event()

        def observation(**_):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test observation was not released")
            return audio.demo()

        def close_running():
            window = Overview(app, False, (1360, 930))
            worker, pending = window.worker, window.pending
            self.assertTrue(entered.wait(3))
            window.present()
            settle()
            writer = window.audio_writer
            ref = weakref.ref(window)
            try:
                window.close()
                self.assertFalse(app.get_windows())
                self.assertTrue(writer.closing.is_set())
                self.assertFalse(pending.done())
            finally:
                release.set()
                worker.shutdown(wait=True)
            self.assertIsNotNone(pending.result())
            return ref, pending

        with patch.object(audio, "refresh_ae9_output", observation):
            ref, pending = close_running()
            settle()
            self.assertTrue(pending.done())
            self.assertIsNone(ref())

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_closed_pcm_reader_does_not_keep_overview_alive(self):
        from unittest.mock import patch
        import sys
        import time

        app = Gtk.Application(application_id="org.openblaster.TestClosedReader",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())

        def close_reader():
            window = Overview(app, True, (1360, 930))
            window.present()
            settle()
            meter = window.playback_meter
            target = audio.PlaybackMonitor("fixture", 123, "fixture", 1)
            # Actual Gio child/pipe, but no PipeWire or audio device is touched.
            with patch("recording_meter.meter_arguments", return_value=[
                    sys.executable, "-B", "-c",
                    "import sys,time; sys.stdout.buffer.write(b'\\x00\\x10\\x00\\x08'*2048);"
                    "sys.stdout.buffer.flush(); time.sleep(20)"]):
                meter.start(target)
            process = meter.process
            self.assertIsNotNone(process)
            context = GLib.MainContext.default()
            deadline = time.monotonic() + 2
            initial_data = meter.last_data
            while meter.last_data == initial_data and time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                time.sleep(.005)
            self.assertNotEqual(meter.last_data, initial_data)
            reference = weakref.ref(window)
            window.close()
            self.assertIsNone(meter.process)
            self.assertEqual(meter.watchdog, 0)
            self.assertEqual(meter.retry_timer, 0)
            process.wait(None)
            return reference, meter

        ref, meter = close_reader()
        settle()
        self.assertIsNone(meter.target)
        self.assertIsNone(ref())

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_failed_initialization_releases_partially_created_window(self):
        from unittest.mock import patch

        app = Gtk.Application(application_id="org.openblaster.TestFailedOverview",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        try:
            with patch("ui.frame.install_frame", side_effect=RuntimeError("test frame failure")):
                with self.assertRaisesRegex(RuntimeError, "test frame failure"):
                    Overview(app, True, (1360, 930))
            settle()
            self.assertFalse(app.get_windows())
        finally:
            for window in app.get_windows():
                Gtk.Window.destroy(window)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_close_cancels_pending_confirmation_and_releases_window(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        app = Gtk.Application(application_id="org.openblaster.TestClosedConfirmation",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())

        def close_dialog():
            window = Overview(app, True, (1360, 930))
            window.present()
            settle()
            target = SimpleNamespace(route=SimpleNamespace(output="Casque"))
            with patch.object(window, "queue_request") as queued:
                window.confirm_ae9_action(target, "Confirmation simulée", setting="line_virtual", value=True)
                settle()
                ref = weakref.ref(window)
                window.close()
                settle()
                queued.assert_not_called()
            return ref

        ref = close_dialog()
        settle()
        self.assertFalse(app.get_windows())
        self.assertIsNone(ref())
