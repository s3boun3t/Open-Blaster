# SPDX-License-Identifier: GPL-2.0-only
"""GTK presentation of application preferences and card routing."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
from appearance import THEMES
from i18n import gettext_text as tr
import rate_preferences as rates
from ui.text import display_text
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL


def render_settings(self, snapshot, *, panel, stat, rate_text):
    display = panel("Apparence et accessibilité", template=True)
    display.append(stat("Police de l’interface", display_text("Police du système")))
    startup = panel("Ouverture de session", template=True)
    routing = panel("Carte et routage", template=True)
    demo = self.demonstrated and snapshot.simulated
    if demo:
        title = tr("Simulated card")
        cards = audio.DEMO_CARDS
        routing.append(label(title, "ob-value"))
        selector = self.audio_select(title, snapshot.card.key if snapshot.card else None, cards, cards,
                                     lambda key: cards.get(key, tr("Not identified")), self.select_demo_card,
                                     lambda snap: (snap.card.key if snap.card else None, cards),
                                     immediate=True)
        selector.set_name("demo-card-selector")
        routing.append(selector)
    routing.append(self.live_stat(tr("Simulated default output") if demo else "Sortie système par défaut",
                                  lambda snap: snap.session.default_sink
                                  if snap.session and snap.session.default_sink
                                  else display_text("Non identifiée")))
    reference = self.live_stat("Fréquence de référence PipeWire", lambda snap:
                               rate_text(snap.session.graph_rate)
                               if snap.session and snap.session.graph_rate else tr("No reading"))
    reference.set_tooltip_text(tr("The session’s reference or forced sample rate. Each output may negotiate a different format."))
    routing.append(reference)
    if not demo and audio.rate_card_key(snapshot.card) and snapshot.card.key == "ae7":
        routing.append(label(tr("Preferred quantum"), "ob-value"))
        self.rate_preference_select(routing, snapshot, tr("Preferred quantum"), "quantum", rates.QUANTA,
                                    lambda value: tr("{count} samples").format(count=value) if value else tr("Let PipeWire decide"))
        card_key = audio.rate_card_key(snapshot.card)
        restore = Gtk.Switch(active=self.rate_preference(snapshot).restore_at_start,
                             sensitive=self.preferences_writable, valign=Gtk.Align.CENTER)
        restore.set_name("audio-control-rate-restore_at_start")
        restore.update_property([Gtk.AccessibleProperty.LABEL], [tr("Suggest the sample rate at startup")])
        self.ui_callbacks.connect(restore, "notify::active", lambda widget, _: self.remember_rate_preference(
            card_key, "restore_at_start", widget.get_active()))
        restore_row = box(H, 8)
        restore_title = label(tr("Suggest the sample rate at startup"), "ob-value")
        restore_title.set_hexpand(True)
        restore_row.append(restore_title)
        restore_row.append(restore)
        routing.append(restore_row)
    files = panel("Sauvegarde et entretien", template=True)
    if demo:
        files.append(label(tr("Changes in demonstration mode are temporary."), "ob-subtle"))
    else:
        files.append(stat("Fichier local", str(self.preferences_file)))
    feedback = label("", "ob-subtle")
    files.append(feedback)
    fields = (
        (display, "Apparence", "theme", THEMES),
        (display, "Animations", "motion", {"system": "Suivre le système", "reduce": "Réduire les animations"}),
        (display, "Actualisation des vumètres", "meter_rate",
         {"fluid": "Fluide · 8/s", "balanced": "Standard · 4/s", "eco": "Économie · 2/s"}),
        (startup, "Page à l’ouverture", "startup", {"overview": "Vue d’ensemble", "last": "Dernier onglet audio"}),
    )
    for parent, title, key, options in fields:
        parent.append(label(display_text(title), "ob-value"))
        current = self.preferences.get(key)
        if not isinstance(current, str) or current not in options:
            current = next(iter(options))

        def changed(value, key=key):
            if key == "theme" and not self.preferences_writable:
                self.preferences[key] = value  # Temporary preview in simulation.
            elif not self.save_preference(key, value):
                feedback.add_css_class("ob-error")
                feedback.set_label(tr("Could not save preferences."))
                return
            feedback.set_label("")
            if key == "theme":
                self.appearance.apply(self, value)
                for update in self.live_updates:
                    update(self.snapshot)
            else:
                self.apply_preferences()
                self.render(self.snapshot, force=True)

        def read(_snapshot, key=key, options=options):
            return self.preferences.get(key, next(iter(options))), options

        select = self.audio_select(display_text(title), current, options, options,
                                   lambda value, options=options: display_text(options.get(value, value)), changed, read)
        select.set_sensitive(self.preferences_writable or key == "theme")
        parent.append(select)
    languages = {"system": tr("System"), "fr": "Français", "en": "English"}
    display.append(label(tr("Language"), "ob-value"))
    language = self.preferences.get("language", "system")
    def change_language(value):
        if self.save_preference("language", value):
            feedback.set_label(tr("Restart Open Blaster to apply the language."))
            for update in self.live_updates:
                update(self.snapshot)
        else:
            feedback.set_label(tr("Could not save preferences."))
    language_select = self.audio_select(
        tr("Language"), language, languages, languages, languages.get, change_language,
        lambda _snapshot: (self.preferences.get("language", "system"), languages))
    language_select.set_sensitive(self.preferences_writable)
    display.append(language_select)
    startup.append(label(display_text("Démarrage automatique indisponible."), "ob-subtle"))
    return display, startup, routing, files

