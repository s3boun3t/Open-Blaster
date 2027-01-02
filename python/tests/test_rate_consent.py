# SPDX-License-Identifier: GPL-2.0-only
"""Keep the action authorized in GTK consistent with the audio worker."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from expected_text import localized
import audio
from overview import Gtk, Overview, playback_pcm_rate
from test_widget_lifetime import descendants
from rate_preferences import Preference, RatePlan
import test_rate_transitions


class RateConsentTest(unittest.TestCase):
    def setUp(self):
        self.case = test_rate_transitions.RateTransitionTest()
        self.addCleanup(self.case.doCleanups)
        self.driver, self.writer = self.case.set_up_driver(96000)
        self.driver.want_direct = self.driver.actual_direct = False
        self.set_source(192000, 55)
        self.preference = Preference(0)

    def set_source(self, rate, serial):
        self.driver.source_rate = rate
        session = self.driver.sample.session
        application = replace(session.applications[0], rate=rate, serial=serial)
        self.driver.sample = replace(self.driver.sample, session=replace(session, applications=(application,)))

    def dialog(self):
        snapshot = self.driver.observe()
        view = SimpleNamespace(rate_preference=lambda _: self.preference, cancel_rate_preview=Mock(),
                               snapshot=snapshot, ready_target=snapshot.playback_target(),
                               worker=True, request=None, writing=False, active_level=None, queue_request=Mock(),
                               rate_control_target=None, sync_controls=Mock())
        view.command_busy = lambda: Overview.command_busy(view)
        view.rate_preview_context = lambda snap: Overview.rate_preview_context(view, snap)
        plan = Overview.rate_plan_for_preview(view, snapshot)
        with patch.object(Gtk, "AlertDialog") as dialog:
            Overview.show_rate_plan(view, snapshot, plan, "Réglage proposé pour PipeWire")
        return view, dialog

    def approve(self, view, dialog, choice=1):
        widget = dialog.return_value
        widget.choose_finish.return_value = choice
        widget.choose.call_args.args[2](widget, None)
        return view.queue_request.call_args

    def perform(self, request):
        kwargs = dict(request.kwargs)
        preference = kwargs.pop("rate")
        kwargs.pop("authorize_rate", None)
        return self.case.command(self.driver, audio.change_playback_rate, preference, **kwargs)

    def assert_clock_detail(self, dialog, before, after):
        separator = localized(" : ", ": ")
        detail = dialog.call_args.kwargs["detail"]
        for key, old, new in zip(("rate", "quantum"), before, after, strict=True):
            self.assertIn(f"clock.force-{key}{separator}{old} → {new}", detail)

    def test_displayed_rate_and_quantum_are_the_immediate_action(self):
        for source, rate in ((48000, 0), (192000, 96000)):
            with self.subTest(source=source):
                self.set_source(source, 55)
                view, dialog = self.dialog()
                self.assert_clock_detail(dialog, (0, 0), (rate, 0))
                _, error = self.perform(self.approve(view, dialog))
                self.assertIsNone(error)
                self.assertEqual(self.writer.writes, [("rate", rate)] if rate else [])

    def test_changed_or_replaced_stream_refuses_old_confirmation_before_emission(self):
        for rate, serial in ((48000, 55), (192000, 56)):
            with self.subTest(rate=rate, serial=serial):
                self.set_source(192000, 55)
                view, dialog = self.dialog()
                request = self.approve(view, dialog)
                self.set_source(rate, serial)
                _, error = self.perform(request)
                self.assertIsNotNone(error)
                self.assertEqual(self.writer.writes, [])

    def test_cancel_does_not_authorize_or_apply(self):
        view, dialog = self.dialog()
        self.assertIsNone(self.approve(view, dialog, choice=0))
        self.assertIsNone(view.rate_control_target)
        self.assertEqual(self.writer.writes, [])

    def test_consent_during_level_write_submits_the_exact_approved_plan(self):
        view, dialog = self.dialog()
        view.writing = True
        view.active_level = (view.ready_target, "volume")
        request = self.approve(view, dialog)
        self.assertTrue(request.kwargs["authorize_rate"])
        self.assertEqual(request.kwargs["approved_plan"], view.rate_preview_context(view.snapshot))
        _, error = self.perform(request)
        self.assertIsNone(error)
        self.assertEqual(self.writer.writes, [("rate", 96000)])

    def test_auto_rechecks_the_source_between_quantum_and_frequency(self):
        self.preference = Preference(0, 256)
        view, dialog = self.dialog()
        self.assert_clock_detail(dialog, (0, 0), (96000, 256))
        self.writer.after_write = lambda *_: self.set_source(48000, 56)
        _, error = self.perform(self.approve(view, dialog))
        self.assertIsNotNone(error)
        self.assertEqual(self.writer.writes, [("quantum", 256)])

    def test_fixed_direct_displays_and_applies_the_rate_and_quantum(self):
        self.driver.want_direct = self.driver.actual_direct = True
        for rate, quantum in ((192000, 1024), (384000, 2048)):
            with self.subTest(rate=rate):
                initial = self.writer.read_clock(self.driver.observe().playback_target())[1]
                self.preference = Preference(rate)
                view, dialog = self.dialog()
                self.assert_clock_detail(dialog, (initial.rate, initial.quantum), (rate, quantum))
                after, error = self.perform(self.approve(view, dialog))
                self.assertIsNone(error)
                self.assertEqual(self.writer.writes[-2:], [("quantum", quantum), ("rate", rate)])
                self.assertEqual(self.writer.read_clock(after.playback_target())[1], RatePlan(rate, quantum))

    def test_external_quantum_or_a_new_generation_invalidates_the_confirmation(self):
        for change in (
                lambda: self.writer.set_clock("quantum", 512),
                lambda: setattr(self.driver, "sample", replace(self.driver.sample, generation=999))):
            with self.subTest(change=change):
                view, dialog = self.dialog()
                request = self.approve(view, dialog)
                change()
                _, error = self.perform(request)
                self.assertIn("proposition a changé", error)
                self.assertEqual(self.writer.writes, [])

    def test_callback_after_the_dialog_was_cancelled_cannot_submit(self):
        view, dialog = self.dialog()
        token = view.rate_preview[1]
        Overview.cancel_rate_preview(view)
        self.assertTrue(token.is_cancelled())
        self.assertIsNone(self.approve(view, dialog))


@unittest.skipUnless(test_rate_transitions.Gdk.Display.get_default(), "Affichage GTK requis")
class PersistentConsentTest(unittest.TestCase):
    def setUp(self):
        from overview import Gio
        from test_rate_preferences import zxr
        from tempfile import TemporaryDirectory
        import os
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=self.enterContext(TemporaryDirectory())))
        app = Gtk.Application(application_id="org.openblaster." + self._testMethodName, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.view = view = Overview(app, True, (1920, 1080))
        self.addCleanup(view.close)
        self.enterContext(patch.object(view, "worker", Mock()))
        self.enterContext(patch.object(view, "queue_request"))
        view.preferences_writable = True
        sample = zxr()
        self.key = audio.rate_card_key(sample.card)
        self.sample = replace(sample, rate_policy=audio.rates.policy_for(self.key), core_generation=7)
        view.render(self.sample)
        view.render(replace(self.sample))
        view.show_page("playback")
        self.dialog = self.enterContext(patch.object(Gtk, "AlertDialog"))

    def choose(self, choice):
        dialog = self.dialog.return_value
        dialog.choose_finish.return_value = choice
        dialog.choose.call_args.args[2](dialog, None)

    def test_routing_checkbox_requires_confirmation_and_fresh_policy(self):
        view = self.view
        policy = audio.zxr_routing.RoutingPolicy(available=True)
        sample = replace(self.sample, zxr_routing=policy)
        view.render(sample)
        view.render(replace(sample))
        check, = [w for w in descendants(view.grid) if w.get_name() == "audio-control-zxr-routing"]
        self.assertTrue(check.is_sensitive())
        self.assertFalse(check.get_active())
        check.set_active(True)
        self.assertFalse(check.get_active())
        self.choose(0)
        view.queue_request.assert_not_called()
        check.set_active(True)
        self.choose(1)
        view.queue_request.assert_called_once_with(view.ready_target, routing=policy, enabled=True)
        view.queue_request.reset_mock()
        saved = replace(policy, enabled=True)
        view.render(replace(sample, zxr_routing=saved))
        self.assertTrue(check.get_active())
        check.set_active(False)
        self.assertTrue(check.get_active())
        view.render(replace(sample, zxr_routing=replace(saved, revision=(1, 2))))
        self.choose(1)
        view.queue_request.assert_not_called()
        check.set_active(False)
        self.choose(1)
        view.queue_request.assert_called_once_with(view.ready_target, routing=view.snapshot.zxr_routing, enabled=False)
        view.render(replace(sample, zxr_routing=audio.zxr_routing.RoutingPolicy(conflict=True)))
        self.assertFalse(check.is_sensitive())
        current = replace(sample, zxr_routing=replace(saved, available=False),
                          session=replace(sample.session, wireplumber_version="0.6.0"))
        view.render(current)
        view.render(replace(current))
        check, = [w for w in descendants(view.grid) if w.get_name() == "audio-control-zxr-routing"]
        self.assertTrue(check.is_sensitive())
        self.assertEqual(check.get_next_sibling().get_label(), localized(
            "Prise en compte au prochain démarrage de WirePlumber.", "Applies at the next WirePlumber start."))
        unsupported = replace(current, session=replace(current.session, wireplumber_version="0.7.0"))
        view.render(unsupported)
        view.render(replace(unsupported))
        check, = [w for w in descendants(view.grid) if w.get_name() == "audio-control-zxr-routing"]
        self.assertTrue(check.is_sensitive())
        self.assertEqual(check.get_next_sibling().get_label(), localized(
            "Compatibilité non confirmée. Décochez pour retirer la règle.",
            "Compatibility unconfirmed. Uncheck to remove the rule."))
        view.render(replace(current, zxr_routing=replace(saved, outdated=True)))
        check, = [w for w in descendants(view.grid) if w.get_name() == "audio-control-zxr-routing"]
        self.assertEqual(check.get_next_sibling().get_label(), localized(
            "Ancienne règle détectée. Décochez pour la retirer.", "Previous rule found. Uncheck to remove it."))

    def test_speakers_192_automatic_offers_temporary_preparation_beside_layout(self):
        view = self.view
        sample = self.sample
        setting = audio.Setting("2.0", ("2.0", "2.1", "5.1"), True)
        card = replace(sample.card, settings=sample.card.settings | {
            "speakers": setting, "output": replace(sample.card.settings["output"], value="Speakers"),
        }, pcm=(192000, 2), pcm_endpoint="pcm0p", pcm_started="1.2", pcm_format="S32_LE")
        clock = replace(sample.session.graph_clock, forced_quantum=1024)
        high = replace(sample, card=card, session=replace(
            sample.session, graph_clock=clock, graph_rate=48000, node_rate=192000,
            playback_active=True, zxr_linked_streams=(44,)), clock_observation=(8, RatePlan(0, 1024)))
        audio.rates.commit_policy(sample.rate_policy, Preference(0, 512, True),
                                  audio.zxr_rate_scope(high, RatePlan(0, 512)))
        high = replace(high, rate_policy=audio.rates.policy_for(self.key))
        view.render(high)
        view.render(replace(high))

        def find(name):
            return next(widget for widget in test_rate_transitions.descendants(view.grid)
                        if widget.get_name() == name)

        self.assertFalse(find("audio-control-speakers").is_sensitive())
        self.assertTrue(find("speaker-layout-rate-recovery").get_visible())
        self.assertTrue(find("speaker-layout-rate-recovery").is_sensitive())
        find("speaker-layout-rate-recovery").emit("clicked")
        self.assertIn("96000", self.dialog.call_args.kwargs["detail"])
        self.assertIn("1024 → 1024", self.dialog.call_args.kwargs["detail"])
        self.choose(0)
        view.queue_request.assert_not_called()
        find("speaker-layout-rate-recovery").emit("clicked")
        self.choose(1)
        consent = view.queue_request.call_args.kwargs["approved_plan"]
        self.assertEqual(consent.plan, RatePlan(96000, 1024))
        self.assertTrue(consent.replace_forcing)
        self.assertEqual(audio.rates.policy_for(self.key), high.rate_policy)

        view.queue_request.reset_mock()
        view.remember_rate_preference(self.key, "quantum", 256)
        find("speaker-layout-rate-recovery").emit("clicked")
        self.assertIn("1024 → 256", self.dialog.call_args.kwargs["detail"])
        self.choose(1)
        consent = view.queue_request.call_args.kwargs["approved_plan"]
        self.assertEqual(consent.plan, RatePlan(96000, 256))
        forced = replace(high, session=replace(high.session, graph_clock=replace(
            clock, forced_rate=96000, forced_quantum=256)),
                         clock_observation=(9, consent.plan))
        view.render(forced)
        self.assertFalse(find("audio-control-speakers").is_sensitive())
        view.render(replace(forced, card=replace(card, pcm=(96000, 2), processing="DSP"),
                            session=replace(forced.session, graph_rate=96000, node_rate=96000)))
        menu = find("audio-control-speakers")
        self.assertTrue(menu.is_sensitive())
        options = {w.get_name().removeprefix("audio-control-speakers-"): w.is_sensitive()
                   for w in test_rate_transitions.descendants(menu)
                   if isinstance(w, Gtk.Button) and w.get_name().startswith("audio-control-speakers-")}
        self.assertEqual(options, {"2.0": True, "2.1": True})
        self.assertTrue(any(localized("profil à six canaux confirmé", "confirmed six-channel profile") in w.get_label()
                            for w in test_rate_transitions.descendants(view.grid) if isinstance(w, Gtk.Label)))

    def test_cancel_modify_and_confirm_on_the_exact_graph(self):
        view = self.view
        view.remember_rate_preference(self.key, "rate", 192000)
        view.remember_rate_preference(self.key, "quantum", 128)
        self.assertEqual(audio.rates.policy_for(self.key), self.sample.rate_policy)
        view.preview_rate_plan(None)
        self.assertIn(localized("tout le graphe", "entire PipeWire graph"), self.dialog.call_args.kwargs["detail"])
        self.assertIn("128", self.dialog.call_args.kwargs["detail"])
        self.assertIn("96000", self.dialog.call_args.kwargs["detail"])
        self.choose(0)
        view.queue_request.assert_not_called()
        self.assertIsNone(view.rate_preference(self.sample).rate)
        view.remember_rate_preference(self.key, "rate", 96000)
        view.preview_rate_plan(None)
        self.choose(1)
        self.assertEqual(view.queue_request.call_args.kwargs["rate"], Preference(96000, 0, True))
        view.queue_request.reset_mock()
        view.preview_rate_plan(None)
        route = replace(self.sample.session.playback_route, serial=777)
        view.render(replace(self.sample, session=replace(self.sample.session, playback_route=route)))
        self.choose(1)
        view.queue_request.assert_not_called()

    def test_replace_unowned_clock_once_or_cancel_on_revision(self):
        view = self.view
        saved = Preference(48000, 256, True)
        scope = audio.zxr_rate_scope(self.sample, RatePlan(48000, 256))
        audio.rates.commit_policy(self.sample.rate_policy, saved, scope)
        clock = replace(self.sample.session.graph_clock, forced_rate=48000, forced_quantum=256)
        sample = replace(self.sample, rate_policy=audio.rates.policy_for(self.key),
                         session=replace(self.sample.session, graph_clock=clock),
                         clock_observation=(8, RatePlan(48000, 256)))
        view.render(sample)
        self.assertIn(localized("origine non prouvée", "source unverified"), view.zxr_rate_summary(sample))
        view.restore_zxr_rate(sample)
        view.queue_request.assert_not_called()
        for action in ("cancel", "confirm", "changed"):
            view.remember_rate_preference(self.key, "quantum", 512)
            preview = next(w for w, _ in view.capture_widgets if isinstance(w, Gtk.Button)
                           and isinstance(w.get_child(), Gtk.Label) and w.get_child().get_label() == localized("Appliquer…", "Apply…"))
            self.assertTrue(preview.is_sensitive())
            preview.emit("clicked")
            detail = self.dialog.call_args.kwargs["detail"]
            for text in ("48000", "256 → 512", localized("tout le graphe", "entire PipeWire graph")):
                self.assertIn(text, detail)
            if action == "changed":
                view.render(replace(sample, clock_observation=(10, RatePlan(48000, 256))))
            self.choose(int(action != "cancel"))
            if action == "confirm":
                self.assertTrue(view.queue_request.call_args.kwargs["replace_forcing"])
                view.queue_request.reset_mock()
            else:
                view.queue_request.assert_not_called()

    def test_quantum_origin_requires_a_current_owner_and_nominal_is_not_a_measurement(self):
        self.assertEqual(audio.requested_processing(self.sample.card), "DSP")
        clock = replace(self.sample.session.graph_clock, quantum=128)
        nominal = localized("Quantum nominal PipeWire · 128", "PipeWire nominal quantum · 128")
        cases = (
            (96000, 0, localized("Fréquence réglée par Open Blaster", "Sample rate set by Open Blaster"),
             localized("Fréquence · origine non confirmée", "Sample rate · origin unconfirmed")),
            (0, 512, localized("Quantum réglé par Open Blaster", "Quantum set by Open Blaster"),
             localized("Quantum · origine non confirmée", "Quantum · origin unconfirmed")),
            (96000, 512, localized("Fréquence et quantum réglés par Open Blaster", "Sample rate and quantum set by Open Blaster"),
             localized("Fréquence et quantum · origine non confirmée", "Sample rate and quantum · origin unconfirmed")),
        )
        for rate, quantum, confirmed, unknown in cases:
            with self.subTest(rate=rate, quantum=quantum):
                forced = replace(clock, forced_rate=rate, forced_quantum=quantum)
                sample = replace(self.sample, session=replace(self.sample.session, graph_clock=forced),
                                 clock_observation=(7, RatePlan(rate, quantum)))
                owner = audio.rates.ClockOwnership(sample.playback_target(), sample.clock_observation)
                owned = replace(sample, clock_owner=owner)
                stale = replace(owned, clock_observation=(8, sample.clock_observation[1]))
                heading = (localized("Quantum forcé · 512 trames", "Forced quantum · 512 frames")
                           if quantum else localized("Aucun quantum forcé", "No forced quantum"))
                for snap, origin in ((sample, unknown), (owned, confirmed), (stale, unknown)):
                    lines = self.view.quantum_readback(snap).splitlines()
                    self.assertEqual(lines, [heading, nominal, origin])
                    self.assertEqual(self.view.rate_summary(snap).splitlines()[:3], lines)
        auto = replace(self.sample, session=replace(self.sample.session, graph_clock=clock))
        self.assertEqual(self.view.quantum_readback(auto).splitlines(),
                         [localized("Aucun quantum forcé", "No forced quantum"), nominal])

    def test_summary_separates_requested_quantum_and_192_khz_readback(self):
        view = self.view
        pref = Preference(0, 128, True)
        speaker = audio.Setting("2.0", ("2.0", "2.1"), True)
        card = self.sample.card
        card = replace(card, settings=card.settings | {"speakers": speaker}, pcm=(192000, 2),
                       pcm_started="1.2", pcm_format="S32_LE", pcm_endpoint="pcm0p")
        session = self.sample.session
        clock = replace(session.graph_clock, forced_quantum=1024, quantum=256)
        s = replace(self.sample, card=card, session=replace(session, node_rate=192000, playback_active=True,
                    zxr_linked_streams=(44,), graph_clock=clock), clock_observation=(9, RatePlan(0, 1024)))
        view.rate_draft = s.rate_policy, pref
        summary = view.zxr_rate_summary(s)
        self.assertEqual(playback_pcm_rate(s), "192 kHz")
        self.assertEqual(summary.splitlines()[0], localized("Quantum forcé · 1024 trames", "Forced quantum · 1024 frames"))
        for expected in (localized("Demandé · Automatique · quantum 128", "Requested · Automatic · quantum 128"),
                         localized("Quantum nominal PipeWire · 256", "PipeWire nominal quantum · 256"), localized("grésillements ou des coupures", "crackling or dropouts"),
                         localized("Remplacement ponctuel à confirmer · 96000 Hz · quantum 128", "One-time override needs confirmation · 96000 Hz · quantum 128")):
            self.assertIn(expected, summary)
        view.render(s)
        view.render(replace(s))
        view.preview_rate_plan(None)
        self.assertIn("1024 → 128", self.dialog.call_args.kwargs["detail"])
        self.assertIn(localized("grésillements ou des coupures", "crackling or dropouts"), self.dialog.call_args.kwargs["detail"])
        self.choose(1)
        self.assertTrue(view.queue_request.call_args.kwargs["replace_forcing"])

    def test_auto_readback_follows_pcm_without_assuming_the_source_rate(self):
        view = self.view
        sample = self.sample
        card = replace(sample.card, pcm=(96000, 2), pcm_endpoint="pcm0p", pcm_confirmed=True,
                       pcm_started="1.2", pcm_format="S32_LE")
        session = sample.session
        stream = audio.PlaybackApplication("Plex", session.analog_sink, 44100, None,
                                           sink_nodes=(session.analog_node,), running=True)
        session = replace(session, applications=(stream,), playback_active=True, analog_pcm="0", node_rate=96000)
        playing = replace(sample, card=card, session=session)
        view.render(playing)
        view.render(replace(playing))

        def reading(name):
            return next(w for w in descendants(view.grid) if w.get_name() == name).get_last_child().get_label()

        self.assertEqual(reading("playback-clock-readback"), localized("Auto · Aucun forçage", "Auto · No forced rate"))
        self.assertEqual(reading("playback-pcm-readback"), "96 kHz")
        comparison = view.path_status.get_next_sibling()
        self.assertEqual(comparison.get_label(), localized("44,1 → 96 kHz", "44.1 → 96 kHz"))
        self.assertIn("PCM 96 kHz", comparison.get_tooltip_text())
        self.assertTrue(view.auto_rate_note(playing))
        view.render(replace(playing, card=replace(card, pcm_confirmed=False)))
        self.assertEqual(reading("playback-pcm-readback"), localized("PCM non confirmé", "PCM unconfirmed"))
        self.assertEqual(view.path_diagram.stages[2].rate.get_label(), "? kHz")
        self.assertEqual(view.path_status.get_next_sibling().get_label(), "")
        idle = replace(playing, card=replace(card, pcm=None, pcm_released=True),
                       session=replace(session, applications=(), playback_active=False, node_rate=None))
        view.render(idle)
        self.assertEqual(reading("playback-pcm-readback"), localized("PCM au repos", "PCM idle"))
        self.assertFalse(view.auto_rate_note(idle))
        resumed = replace(playing, card=replace(card, pcm=(44100, 2)),
                          session=replace(session, node_rate=44100))
        view.render(resumed)
        self.assertEqual(reading("playback-pcm-readback"), localized("44,1 kHz", "44.1 kHz"))
        self.assertEqual(view.path_status.get_next_sibling().get_label(), "")
        view.render(replace(resumed, session=replace(resumed.session, graph_clock=None)))
        self.assertEqual(view.path_diagram.titles[1].get_label(), "PipeWire")
        self.assertNotIn("Auto", reading("playback-clock-readback"))
        view.queue_request.assert_not_called()

    def test_auto_restores_authorized_surround_limit_on_return_to_pcm0(self):
        view = self.view
        pref = Preference(0, 256, True)
        sample = self.sample
        speakers = audio.Setting("2.1", ("2.0", "2.1", "5.1"), True)
        card = replace(sample.card, settings=sample.card.settings | {"speakers": speakers},
                       pcm_confirmed=True, pcm_released=True)
        surround = replace(sample, card=card)
        plan = RatePlan(96000, 256)
        self.assertEqual(audio.rate_consent(surround, pref).plan, plan)
        audio.rates.commit_policy(sample.rate_policy, pref, audio.zxr_rate_scope(surround, plan))
        surround = replace(surround, rate_policy=audio.rates.policy_for(self.key))
        direct = replace(surround, session=replace(surround.session, analog_pcm="1"))
        active = replace(surround, card=replace(card, pcm=(48000, 2), pcm_released=False,
                          pcm_endpoint="pcm0p", pcm_started="1.2", pcm_format="S32_LE"),
                         session=replace(surround.session, playback_active=True, node_rate=48000,
                                         zxr_linked_streams=(44,)))
        for snapshot in (direct, active, replace(active)):
            view.render(snapshot)
            view.render(replace(snapshot))
            view.restore_zxr_rate(view.snapshot)
        view.queue_request.assert_called_once()
        self.assertEqual(view.queue_request.call_args.kwargs["approved_plan"].plan, plan)
        self.assertTrue(view.queue_request.call_args.kwargs["restoring"])
        self.dialog.assert_not_called()
        view.queue_request.reset_mock()
        view.restore_zxr_rate(view.snapshot)
        view.queue_request.assert_not_called()
        stereo = replace(surround, card=replace(card, settings=card.settings | {
            "speakers": replace(speakers, value="2.0")}))
        for snapshot in (stereo, active, replace(active)):
            view.render(snapshot)
            view.render(replace(snapshot))
            view.restore_zxr_rate(view.snapshot)
        view.queue_request.assert_called_once()
        self.assertEqual(view.queue_request.call_args.kwargs["approved_plan"].plan, plan)

    def test_auto_surround_does_not_restore_another_grant_or_replace_an_external_clock(self):
        view = self.view
        pref = Preference(0, 256, True)
        sample = self.sample
        speakers = audio.Setting("2.1", ("2.0", "2.1"), True)
        card = replace(sample.card, settings=sample.card.settings | {"speakers": speakers},
                       pcm_confirmed=True, pcm_released=True)
        surround = replace(sample, card=card)
        audio.rates.commit_policy(sample.rate_policy, pref, audio.zxr_rate_scope(surround, RatePlan(0, 256)))
        denied = replace(surround, rate_policy=audio.rates.policy_for(self.key))
        view.render(denied)
        view.render(replace(denied))
        view.restore_zxr_rate(view.snapshot)
        view.queue_request.assert_not_called()
        self.assertIn(localized("à confirmer", "needs confirmation"), view.rate_summary(denied))
        self.assertIn(localized("Autorisation à renouveler", "Authorization needs renewal"),
                      view.rate_summary(denied))
        automatic = next(w for w in descendants(view.grid) if w.get_name() == "audio-control-rate-auto")
        automatic.emit("clicked")
        self.assertIn("96000", self.dialog.call_args.kwargs["detail"])
        view.queue_request.assert_not_called()
        self.choose(0)
        self.assertIsNone(view.rate_draft)
        view.queue_request.assert_not_called()
        automatic = next(w for w in descendants(view.grid) if w.get_name() == "audio-control-rate-auto")
        automatic.emit("clicked")
        self.choose(1)
        self.assertEqual(view.queue_request.call_args.kwargs["approved_plan"].plan, RatePlan(96000, 256))
        view.queue_request.reset_mock()
        audio.rates.commit_policy(denied.rate_policy, pref, audio.zxr_rate_scope(surround, RatePlan(96000, 256)))
        allowed = replace(surround, rate_policy=audio.rates.policy_for(self.key), core_generation=8)
        clock = replace(allowed.session.graph_clock, forced_quantum=256)
        external = replace(allowed, session=replace(allowed.session, graph_clock=clock),
                           clock_observation=(9, RatePlan(0, 256)))
        for snapshot in (external, replace(allowed, clock_observation=(10, RatePlan(0, 0)))):
            view.render(snapshot)
            view.render(replace(snapshot))
            view.restore_zxr_rate(view.snapshot)
        view.queue_request.assert_not_called()

    def test_selecting_auto_reuses_the_matching_grant_without_an_apply_click(self):
        view = self.view
        pref = Preference(0, 256, True)
        sample = self.sample
        speakers = audio.Setting("2.1", ("2.0", "2.1"), True)
        sample = replace(sample, card=replace(sample.card, settings=sample.card.settings | {"speakers": speakers}))
        plan = RatePlan(96000, 256)
        audio.rates.commit_policy(sample.rate_policy, pref, audio.zxr_rate_scope(sample, plan))
        sample = replace(sample, rate_policy=audio.rates.policy_for(self.key))
        view.render(sample)
        view.render(replace(sample))
        automatic = next(w for w in descendants(view.grid) if w.get_name() == "audio-control-rate-auto")
        automatic.emit("clicked")
        self.dialog.assert_not_called()
        view.queue_request.assert_called_once()
        self.assertEqual(view.queue_request.call_args.kwargs["approved_plan"].plan, plan)
        self.assertTrue(view.queue_request.call_args.kwargs["restoring"])
        self.assertIsNone(view.rate_draft)

    def test_application_restart_and_new_core_consume_only_one_attempt_each(self):
        view = self.view
        pref = Preference(48000, 256, True)
        scope = audio.zxr_rate_scope(self.sample, RatePlan(48000, 256))
        audio.rates.commit_policy(self.sample.rate_policy, pref, scope)
        first = replace(self.sample, rate_policy=audio.rates.policy_for(self.key))
        for generation, core, calls in ((7, 7, 1), (8, 7, 1), (9, 9, 2)):
            sample = replace(first, generation=generation, core_generation=core)
            for _ in range(3):
                fresh = replace(sample)
                view.render(fresh)
                view.restore_zxr_rate(fresh)
            self.assertEqual(view.queue_request.call_count, calls)
        self.dialog.assert_not_called()
        self.assertTrue(view.queue_request.call_args.kwargs["restoring"])
        self.assertEqual(view.queue_request.call_args.args[0].generation, 9)
        view.queue_request.reset_mock()
        view.remember_rate_preference(self.key, "quantum", 512)
        view.preview_rate_plan(None)
        self.choose(0)
        self.assertEqual(view.rate_preference(view.snapshot), pref)
        view.queue_request.assert_not_called()
        view.remember_rate_preference(self.key, "quantum", 512)
        view.preview_rate_plan(None)
        self.choose(1)
        self.assertEqual(view.queue_request.call_args.kwargs["rate"], Preference(48000, 512, True))

    def test_revoke_local_grant_even_if_route_is_no_longer_qualified(self):
        pref = Preference(48000, 256, True)
        audio.rates.commit_policy(self.sample.rate_policy, pref, audio.zxr_rate_scope(self.sample, RatePlan(48000, 256)))
        snap = replace(self.sample, rate_policy=audio.rates.policy_for(self.key),
                       session=replace(self.sample.session, playback_route=None), clock_observation=None)
        self.view.render(snap)
        self.view.remember_rate_preference(self.key, "rate", None)
        self.dialog.assert_called_once()
        self.choose(1)
        request = self.view.queue_request.call_args
        self.assertIsNone(request.args[0])
        with patch.object(audio, "observe", return_value=snap):
            after, message = self.view.audio_writer.run(audio.change_playback_rate, None, request.kwargs["rate"],
                                                       approved_plan=request.kwargs["approved_plan"])
        self.assertIn(localized("révoquée", "revoked"), message)
        self.assertIsNone(audio.rates.policy_for(self.key).preference.rate)

    def test_deferred_observation_closes_dialog_before_pointer_release(self):
        view = self.view
        view.remember_rate_preference(self.key, "rate", 96000)
        view.preview_rate_plan(None)
        token = view.rate_preview[1]
        view.dragging = True
        view.render(replace(self.sample, clock_observation=(9, RatePlan(0, 0))))
        self.assertTrue(token.is_cancelled())
        self.choose(1)
        view.queue_request.assert_not_called()
