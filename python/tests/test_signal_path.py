# SPDX-License-Identifier: GPL-2.0-only
"""Audio path dynamics on GTK with simulated nodes and samples."""
from dataclasses import replace
import gc
import math
import time
import unittest
from unittest.mock import patch

from expected_text import localized
import audio
import audio_types
from overview import DRAWING_AVAILABLE, ROOT, Gdk, Gio, Gtk, Overview, application_image
from test_gtk_resize import pump_until
from test_widget_lifetime import descendants
from test_write_safety import state


@unittest.skipUnless(DRAWING_AVAILABLE and Gdk.Display.get_default(), "GTK et Cairo requis")
class SignalPathTest(unittest.TestCase):
    def test_linked_stream_icon_without_desktop_and_explicit_priority(self):
        entry = audio.PlaybackApplication("Audio-Card-Symbolic", "Analog", 48000, None)
        with patch("overview.installed_application_icon", return_value=None):
            self.assertEqual(application_image(entry, 24).get_icon_name(), "audio-card-symbolic")
            explicit = replace(entry, icon_name="media-optical-symbolic")
            self.assertEqual(application_image(explicit, 24).get_icon_name(), explicit.icon_name)
            for name in ("../audio-card-symbolic", "/tmp/file.svg", "unknown-app-ob-test"):
                invalid = replace(entry, title=name, icon_name=name)
                self.assertEqual(application_image(invalid, 24).get_icon_name(), "audio-x-generic-symbolic")

    def test_path_depth_requires_an_explicit_format(self):
        from signal_path import sample_bits
        for expected, names in ((24, ("S24_LE", "S24_3LE", "S24_32LE", "S24LE")),
                                (32, ("S32_LE", "S32LE", "F32LE")), (16, ("S16_LE", "S16LE")),
                                (None, (None, "", "DSD_U32_BE", "S24?", "unknown"))):
            for name in names:
                self.assertEqual(sample_bits(name), expected, name)

    def test_only_linked_non_system_apps_contribute_to_the_name_and_rate(self):
        app = Gtk.Application(application_id="org.openblaster.TestStreamBadges",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        base = state()
        first = audio.PlaybackApplication("Player", "A", 44100, None, sink_nodes=(21,),
                                          icon_name="media-optical-symbolic")
        second = replace(first, title="Browser", rate=96000, icon_name="audio-card-symbolic")
        session = replace(base.session, analog_node=21, analog_sink="A", node_format="S24_32LE",
                          applications=(first, replace(second, sink_nodes=(25,)),
                                        replace(second, media_role="event")))
        window.render(replace(base, session=session))
        window.show_page("playback")
        source, graph = window.path_diagram.stages[:2]
        self.assertEqual(source.heading.get_label(), first.title)
        self.assertEqual(source.icon.get_icon_name(), first.icon_name)
        self.assertTrue(source.rate.get_parent().has_css_class("rate-44100"))
        self.assertEqual(graph.bits.get_label(), "24 b")
        self.assertTrue(graph.bits.get_parent().has_css_class("bits-24"))
        self.assertEqual(source.get_accessible_role(), Gtk.AccessibleRole.GROUP)
        window.render(replace(base, session=replace(session, applications=(first, second), node_format=None)))
        self.assertEqual(graph.bits.get_label(), "? b")
        self.assertEqual(source.heading.get_label(), localized("2 applis", "2 apps"))
        self.assertEqual(source.rate.get_label(), "≠ kHz")
        self.assertNotEqual(source.icon.get_icon_name(), first.icon_name)
        for entry in (first, second):
            self.assertIn(entry.title, source.get_tooltip_text())

        idle = replace(session, applications=(), streams=(), playback_active=False)
        window.render(replace(base, session=idle))
        self.assertEqual(source.heading.get_label(), localized("Aucun flux", "No stream"))
        self.assertEqual(source.get_tooltip_text(), localized("Aucun flux identifié", "No stream identified"))
        for active in (replace(idle, playback_active=True),
                       replace(idle, playback_active=True, applications=(replace(first, media_role="event"),))):
            window.render(replace(base, session=active))
            self.assertEqual(source.heading.get_label(), localized("Appli inconnue", "Unknown app"))
            self.assertEqual(source.icon.ob_svg, ("signal-unknown-app", False))
            self.assertEqual(source.get_tooltip_text(), localized("Sortie active · application non identifiée",
                                                                  "Output active · application not identified"))
            self.assertEqual(window.path_status.get_label(), localized("Sortie active", "Output active"))
            self.assertFalse(window.path_diagram.active)
        for missing in (replace(idle, analog_node=None), replace(session, analog_node=None), None):
            window.render(replace(base, session=missing))
            stage = window.path_diagram.stages[0]
            self.assertEqual(stage.heading.get_label(), localized("État inconnu", "Unknown state"))
            self.assertEqual(stage.get_tooltip_text(), localized("Sortie non confirmée", "Output unconfirmed"))
            self.assertIsNone(getattr(stage.icon, "ob_svg", None))
        window.render(replace(base, session=session))
        source = window.path_diagram.stages[0]
        self.assertEqual(source.icon.get_icon_name(), first.icon_name)
        self.assertFalse(source.heading.get_wrap())
        self.assertEqual(source.heading.get_label(), first.title)

        window.render(audio.demo("ae9"))
        self.assertEqual(window.path_diagram.titles[3].get_label(), localized("Mode inconnu", "Unknown mode"))
        window.render(audio.Snapshot(None, "Unavailable"))
        window.show_page("recording")
        self.assertEqual(window.path_diagram.titles[3].get_label(), localized("Lien non vérifié", "Link unverified"))

    def test_unknown_app_optical_state_and_icon_fallback(self):
        app = Gtk.Application(application_id="org.openblaster.TestUnknownApp",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1080, 780))
        self.addCleanup(window.close)
        base = state()
        session = replace(base.session, analog_node=21, optical_sink="Digital", optical_node=25,
                          playback_active=False, optical_running=True)
        window.render(replace(base, session=session))
        window.show_page("playback")
        window.present()
        window.path_buttons["optical"].emit("clicked")
        stage = window.path_diagram.stages[0]
        pump_until(stage.icon.get_mapped)
        self.assertEqual(stage.heading.get_label(), localized("Appli inconnue", "Unknown app"))
        self.assertFalse(window.path_diagram.active)
        from appearance import refresh_svg
        with patch("appearance.svg", side_effect=FileNotFoundError):
            refresh_svg(stage.icon)
            self.assertEqual(stage.icon.get_icon_name(), "audio-x-generic-symbolic")
        refresh_svg(stage.icon)
        self.assertIsNotNone(stage.icon.get_paintable())
        window.path_buttons["analog"].emit("clicked")
        self.assertEqual(stage.heading.get_label(), localized("Aucun flux", "No stream"))
        self.assertIsNone(stage.icon.ob_svg)
        window.render(audio.Snapshot(None, "Unavailable"))
        self.assertEqual(window.path_diagram.titles[0].get_label(), localized("État inconnu", "Unknown state"))

    def test_playback_distinguishes_requested_processing_and_reported_direct(self):
        app = Gtk.Application(application_id="org.openblaster.TestSignalProcessing",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        base = state()
        card = replace(base.card, key="zxr", processing=None)
        window.show_page("playback")
        diagram = window.path_diagram
        for selected, master, expected in (("Direct Stereo", False, localized("Direct demandé", "Direct requested")),
                                           ("Speakers", False, localized("DSP demandé", "DSP requested")),
                                           ("Speakers", True, localized("SBX demandé", "SBX requested"))):
            with self.subTest(selected=selected, master=master):
                settings = card.settings | {"output": audio.Setting(selected, (), True),
                                            "sbx_master": audio.Setting(master, (), True)}
                window.render(replace(base, card=replace(card, settings=settings), simulated=True))
                self.assertIs(window.path_diagram, diagram)
                self.assertEqual(diagram.titles[-1].get_label(), expected)
                self.assertIn(localized("chemin effectif non confirmé", "effective path unconfirmed"), diagram.stages[-1].get_tooltip_text())
        window.render(replace(base, card=replace(card, processing="Direct"), simulated=True))
        self.assertEqual(diagram.titles[-1].get_label(), "Direct")
        window.path_buttons["optical"].emit("clicked")
        self.assertIn("S/PDIF", diagram.titles[-1].get_label())

    def test_capture_path_tracks_the_selected_source_and_qualified_activity(self):
        app = Gtk.Application(application_id="org.openblaster.TestCaptureSignalPath",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        self.enterContext(patch.object(window.meter, "start"))
        base = state()
        mic_target = audio.CaptureTarget("ZxR", base.card.pci, "mic", 31, 1000, base.generation,
                                        audio.CaptureBinding(86, 18, 3, 5, 6, "analog-input"), "zxr")
        mix_target = replace(mic_target, source="what_u_hear", node_id=32, serial=1001)
        mic = audio.CaptureSource(mic_target, "ZxR Stéréo", "running", (1., 1.), False,
                                  node_format=(48000, 2, "S32LE"))
        mix = replace(mic, target=mix_target, title="ZxR What U Hear")
        card = replace(base.card, key="zxr", alsa=mic_target.alsa, capture_formats={
            "mic": ((48000, 2), "S32_LE"), "line": (None, None),
            "optical": (None, None), "what_u_hear": ((48000, 2), "S32_LE"),
        })
        snapshot = replace(base, card=card, session=replace(
            base.session, inputs={"mic": mic, "what_u_hear": mix}, capture_client_nodes=(32,)))
        window.render(snapshot)
        window.show_page("recording")
        diagram = window.path_diagram
        self.assertEqual([title.get_label() for title in diagram.titles],
                         ["Microphone", "ALSA", "PipeWire", localized("Aucune liaison", "No link")])
        self.assertEqual(diagram.stages[1].bits.get_label(), "32 b")
        self.assertTrue(diagram.stages[2].bits.get_parent().has_css_class("bits-32"))
        self.assertIn("PCM 0 · 48 kHz", self.details(diagram))
        self.assertFalse(diagram.active)
        window.meter.target = mic_target
        window.meter.levels = (-20., -math.inf)
        window.meter_changed()
        self.assertTrue(diagram.active)
        self.assertEqual(diagram.titles[-1].get_label(), localized("Vumètre", "Level meter"))
        self.assertIn(localized("Vumètre Open Blaster", "Open Blaster level meter"), self.details(diagram))
        window.meter.levels = (-math.inf, -math.inf)
        window.meter_changed()
        self.assertFalse(diagram.active)
        self.assertEqual(window.path_status.get_label(), localized("Silence mesuré", "Silence measured"))

        for key, title, pcm_label in (("line", localized("Entrée ligne RCA", "RCA line input"), "PCM 6"),
                                     ("optical", localized("Entrée optique", "Optical input"), "PCM 3"),
                                     ("what_u_hear", "What U Hear", "PCM 2 · 48 kHz")):
            window.capture_source_buttons[key].emit("clicked")
            self.assertIs(window.path_diagram, diagram)
            self.assertEqual(diagram.titles[0].get_label(), title)
            self.assertIn(pcm_label, self.details(diagram))
            self.assertEqual(diagram.active, key == "what_u_hear")
        self.assertIn(localized("Application reliée", "Connected application"), self.details(diagram))
        self.assertEqual(window.path_status.get_label(), localized("Capture sans mesure", "Capturing · unmetered"))
        window.render(replace(snapshot, session=replace(snapshot.session, capture_client_nodes=())))
        self.assertFalse(diagram.active)
        self.assertIn(localized("Aucune liaison", "No link"), self.details(diagram))

        line = replace(mic, target=replace(mic_target, source="line", node_id=33, serial=1002))
        muted_card = replace(card, capture_formats=card.capture_formats | {"line": ((48000, 2), "S32_LE")},
                             capture_settings=card.capture_settings | {"line_mute": audio.Setting(True, (), True)})
        window.render(replace(snapshot, card=muted_card, session=replace(
            snapshot.session, inputs=snapshot.session.inputs | {"line": line}, capture_client_nodes=(33,))))
        window.capture_source_buttons["line"].emit("clicked")
        self.assertFalse(diagram.active)
        self.assertEqual(window.path_status.get_label(), localized("Son coupé", "Muted"))
        diagram.reflow(600)
        self.assertFalse(diagram.horizontal)
        window.show_page("overview")
        self.assertIsNone(window.path_diagram)
        self.assertFalse(diagram.tick_id)

    def test_path_updates_in_place_and_animates_the_observed_output_only(self):
        app = Gtk.Application(application_id="org.openblaster.TestSignalPath", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-enable-animations",
                        settings.get_property("gtk-enable-animations"))
        display = Gdk.Display.get_default()
        style = Gtk.CssProvider()
        style.load_from_path(str(ROOT / "data/style.css"))
        Gtk.StyleContext.add_provider_for_display(display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, style)

        def wait_for_path(window, diagram, size, horizontal, *, animated=False):
            def ready():
                if animated and diagram.get_height() and not diagram.track_visible():
                    scroll = window.scroll.get_vadjustment()
                    valid, bounds = diagram.compute_bounds(window.workspace)
                    if valid:
                        scroll.set_value(bounds.get_y())
                return (diagram.get_mapped()
                        and (window.get_width(), window.get_height()) == size
                        and diagram.get_width() > 0 and diagram.get_height() > 0
                        and diagram.horizontal is horizontal
                        and diagram.nodes and diagram.nodes[0] is horizontal
                        and len(diagram.nodes[1]) == 4
                        and not window.resize_animations_paused
                        and (not animated or (diagram.tick_id and diagram.phase > 0)))

            try:
                # The first allocation, reflow and paint can land in different frames.
                pump_until(ready, timeout=8)
            except AssertionError as error:
                raise AssertionError(
                    f"Signal path at {size}, horizontal={horizontal}, animated={animated} did not settle. "
                    f"Window={window.get_width()}x{window.get_height()}, mapped={diagram.get_mapped()}, "
                    f"diagram={diagram.get_width()}x{diagram.get_height()}, horizontal={diagram.horizontal}, "
                    f"painted nodes={diagram.nodes}, paused={window.resize_animations_paused}, "
                    f"tick={diagram.tick_id}, phase={diagram.phase}"
                ) from error

        for model in ("ae7", "zxr"):
            with self.subTest(model=model):
                window = Overview(app, True, (1920, 1080))
                self.addCleanup(window.close)
                base = state()
                monitor = audio.PlaybackMonitor(base.card.pci, 85, "fixture", 1)
                stream = audio.PlaybackApplication("Plex", "Analogique", 192000, None, sink_nodes=(21,), running=True)
                card = replace(base.card, key=model, pcm=(192000, 2), pcm_endpoint="pcm0p", pcm_format="S32_LE")
                session = replace(base.session, analog_node=21, optical_node=25, analog_sink="Analogique",
                                  optical_sink="Sortie optique", playback_active=True, optical_running=True,
                                  applications=(stream,), monitor=monitor)
                playing = replace(base, card=card, session=session, simulated=True)
                resting = replace(playing, card=replace(card, pcm=None, pcm_format=None),
                                  session=replace(session, applications=(), playback_active=False))
                window.render(resting)
                window.show_page("playback")
                window.present()
                settings.set_property("gtk-enable-animations", True)
                diagram = window.path_diagram
                wait_for_path(window, diagram, (1920, 1080), False)
                self.assertFalse(diagram.horizontal)
                bounds = diagram.get_width(), diagram.get_height()
                nodes = diagram.nodes
                window.render(playing)
                wait_for_path(window, diagram, (1920, 1080), False, animated=True)
                self.assertIs(window.path_diagram, diagram)
                self.assertEqual((diagram.get_width(), diagram.get_height()), bounds)
                self.assertEqual(diagram.nodes, nodes)
                first, second, third, last = diagram.nodes[1]
                self.assertAlmostEqual(first[0], third[0], delta=1)
                self.assertAlmostEqual(second[0], last[0], delta=1)
                self.assertGreater(second[0] - first[0], 20)
                self.assertLess(first[1], second[1])
                self.assertLess(second[1], third[1])
                self.assertLess(third[1], last[1])
                # The pulse samples the flattened path, including the curves.
                self.assertGreater(len(diagram.points), 4)
                self.assert_clear_track(diagram)
                self.assertGreater(diagram.distances[-1], last[1] - first[1])
                self.assertEqual(diagram.stages[-1].get_width(), diagram.stages[0].get_width())
                self.assertTrue(diagram.tick_id)
                self.assertGreater(diagram.phase, 0)
                self.assertGreater(diagram.distances[-1], 0)
                self.assertEqual(len(diagram.marker_distances), 4)
                self.assertEqual(diagram.marker_distances[-1], diagram.distances[-1])
                self.assertEqual(diagram.titles[0].get_label(), stream.title)
                self.assertEqual(diagram.stages[0].rate.get_label(), "192 kHz")
                self.assertNotIn("PCM 0 · 192 kHz", self.labels(diagram))
                self.assertIn("Plex · 192 kHz", self.details(diagram))
                self.assertIn("PCM 0 · 192 kHz", self.details(diagram))
                self.assertIn(localized("Stéréo · S32_LE", "Stereo · S32_LE"), self.details(diagram))
                self.assertNotIn(card.name.removeprefix("Sound Blaster "), self.labels(window.footer))

                window.playback_meter.target = monitor
                window.playback_meter.levels = (-math.inf, -math.inf)
                window.playback_meter_changed()
                self.assertFalse(diagram.tick_id)
                self.assertEqual(window.path_status.get_label(), localized("Silence mesuré", "Silence measured"))
                window.playback_meter.levels = (-24., -math.inf)
                window.playback_meter_changed()
                self.assertTrue(diagram.tick_id)

                new_stream = replace(stream, title="Firefox", icon_name="media-optical-symbolic", rate=None, running=False)
                paused = replace(playing, session=replace(session, applications=(new_stream,), zxr_linked_streams=(999,)))
                panels = window.panels
                window.render(paused)
                self.assertIs(window.panels, panels)
                del panels
                self.assertFalse(diagram.tick_id)
                self.assertEqual(diagram.stages[0].icon.get_icon_name(), new_stream.icon_name)
                self.assertEqual(diagram.stages[0].rate.get_label(), "? kHz")
                self.assertIn(localized("Firefox · Fréquence inconnue", "Firefox · Unknown sample rate"), self.details(diagram))

                new_stream = replace(new_stream, sink_nodes=(25,), running=True)
                window.render(replace(playing, session=replace(session, applications=(new_stream,))))
                self.assertFalse(diagram.tick_id)
                self.assertFalse(diagram.stages[0].badges.get_visible())
                window.path_buttons["optical"].emit("clicked")
                self.assertEqual(diagram.stages[0].icon.get_icon_name(), new_stream.icon_name)
                self.assertTrue(diagram.tick_id)
                self.assertIn(localized("Format PCM non relevé", "PCM format not observed"), self.details(diagram))
                self.assertEqual(window.path_status.get_label(), localized("Flux actif sans mesure", "Streaming · unmetered"))

                moved = replace(playing, session=replace(session, optical_node=26, optical_silent=True,
                                applications=(replace(new_stream, sink_nodes=(26,)),)))
                window.render(moved)
                self.assertIs(window.path_diagram, diagram)
                self.assertFalse(diagram.tick_id)
                self.assertEqual(window.path_status.get_label(), localized("Son coupé", "Muted"))
                window.render(replace(moved, session=replace(moved.session, optical_silent=False)))
                settings.set_property("gtk-enable-animations", False)
                self.assertFalse(diagram.tick_id)
                settings.set_property("gtk-enable-animations", True)
                window.set_default_size(700, 960)
                wait_for_path(window, diagram, (700, 960), False, animated=True)
                self.assert_clear_track(diagram)
                self.assertFalse(diagram.horizontal)
                self.assertTrue(diagram.tick_id)
                window.show_page("overview")
                self.assertFalse(diagram.tick_id)
                self.assertFalse(diagram.settings_handler)
                retained = [widget.weak_ref() for widget in (diagram, diagram.track, diagram.pulse)]
                del diagram
                def released():
                    gc.collect()
                    return all(reference() is None for reference in retained)
                pump_until(released)
                window.close()

    def test_restored_link_restarts_the_pulse_then_returns_to_the_measured_state(self):
        app = Gtk.Application(application_id="org.openblaster.TestLinkNotice", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        base = state()
        stream = audio.PlaybackApplication("Player", "A", 44100, None, sink_nodes=(21,), serial=61, running=True)
        now = time.monotonic_ns()
        restored = audio_types.LinkBreak(61, 44, 44, now - 60 * 10**6, now, True)

        def snapshot(*breaks, applications=(stream,), sinks=frozenset({(21, 44)})):
            return replace(base, session=replace(
                base.session, analog_node=21, analog_sink="A", applications=applications,
                playback_active=True, link_history=audio_types.LinkReading(breaks, True, sinks)))

        def show(snap):
            window.render(snap)
            window.follow_links(snap)
            return window.path_status.get_label()

        window.show_page("playback")
        streaming = localized("Flux actif sans mesure", "Streaming · unmetered")
        notice = localized("Lien rétabli", "Link restored")
        plain = snapshot()
        self.assertEqual(show(plain), streaming)
        diagram = window.path_diagram
        self.assertEqual(plain.session, snapshot(restored).session)
        for ignored in (replace(restored, removed=False), replace(restored, stream=99), replace(restored, after=45),
                        replace(restored, restored_ns=now - 11 * 10**9)):
            self.assertEqual(show(snapshot(ignored)), streaming)
        diagram.phase = .5
        self.assertEqual(show(snapshot(restored)), notice)
        self.assertEqual(diagram.phase, 0)
        self.assertTrue(diagram.active)
        self.assertIn("60 ms", window.path_status.get_tooltip_text())
        diagram.phase = .5
        self.assertEqual(show(snapshot(restored)), notice)
        self.assertEqual(diagram.phase, .5)
        self.assertNotEqual(show(snapshot(restored, applications=(replace(stream, running=False),))), notice)
        with patch("overview.time.monotonic_ns", return_value=now + 11 * 10**9):
            self.assertEqual(show(snapshot(restored)), streaming)

    def test_diagnostic_tells_an_incomplete_history_without_any_stream_or_break(self):
        app = Gtk.Application(application_id="org.openblaster.TestLinkGap", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        base = replace(state(), simulated=False)
        incomplete = localized("Historique des liens incomplet", "Link history incomplete")

        def lines(reading):
            snap = replace(base, session=replace(base.session, applications=(), link_history=reading))
            window.render(snap)
            window.follow_links(snap)
            details = next(widget for widget in descendants(window) if isinstance(widget, Gtk.Expander)
                           and widget.get_label() == localized("Liaisons PipeWire", "PipeWire links"))
            return details.get_visible(), [widget.get_label() for widget in descendants(details.get_child())
                                           if isinstance(widget, Gtk.Label) and widget.get_visible()]

        window.show_page("diagnostic")
        self.assertFalse(lines(audio_types.LinkReading((), True, frozenset()))[0])
        visible, texts = lines(audio_types.LinkReading((), False, frozenset()))
        self.assertTrue(visible)
        self.assertIn(incomplete, texts)
        self.assertFalse(lines(audio_types.LinkReading((), True, frozenset()))[0])

    def assert_clear_track(self, diagram):
        for stage in diagram.stages:
            valid, rect = stage.compute_bounds(diagram)
            self.assertTrue(valid)
            self.assertFalse(any(rect.get_x() - 8 <= x <= rect.get_x() + rect.get_width() + 8 and
                                 rect.get_y() - 8 <= y <= rect.get_y() + rect.get_height() + 8
                                 for x, y in diagram.points))

    @staticmethod
    def details(diagram):
        return [line for stage in diagram.stages for line in stage.get_tooltip_text().splitlines()]

    @staticmethod
    def labels(diagram):
        return [widget.get_label() for widget in descendants(diagram) if isinstance(widget, Gtk.Label)]
