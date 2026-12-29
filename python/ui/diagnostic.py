# SPDX-License-Identifier: GPL-2.0-only
"""Passive Diagnostic page and shared AE-9 readback fields.

Overview owns observation delivery, live bindings and panel removal.
"""
import os
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

import audio
from cards import ae9 as ae9_card
from i18n import gettext_text as tr, pgettext_text as _p
from launcher import APP_VERSION
from ui import playback as ui_playback
from ui.connections import JACK_PRESENCE_TEXT
from ui.text import display_text, treatment_summary
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def coexisting_installations(user, system):
    """Check installed payloads without invoking either launcher or reading its manifest."""
    return (user.resolve() != system.resolve() and (user / ".installed-files.json").is_file()
            and all((root / name).is_file() for root in (user, system) for name in ("VERSION", "open-blaster")))


def render_diagnostic(self, snapshot, *, panel, selected_output, playback_format, rate_text):
    card, session = snapshot.card, snapshot.session
    info = panel(tr("Card information") if card else display_text(snapshot.status), template=True)
    root = Path(__file__).resolve().parents[2]
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    user = root if (root / ".installed-files.json").is_file() else data / "open-blaster"
    fields = [(tr("Open Blaster version"), APP_VERSION), (tr("Application path"), str(root / "open-blaster"))]
    if card:
        fields.extend(((tr("ALSA card"), card.alsa), (tr("PCI address"), card.pci), (tr("PCI ID"), card.pci_id),
                       (tr("Subsystem ID"), card.subsystem_id),
                       (tr("Loaded module version"), card.driver), (tr("Bound module"), card.module),
                       ("Srcversion", card.module_srcversion), ("Build ID", card.module_build_id),
                       (tr("Running kernel"), card.kernel_release), (tr("Observation date"), card.driver_observed_date)))
    for title, value in fields:
        entry = box(V, 3)
        entry.append(label(title, "ob-subtle"))
        row = box(H, 5)
        reading = label(value or tr("Not observed"), "identity-code")
        reading.set_hexpand(True)
        if title == tr("PCI ID") and card.pci:
            reading.set_tooltip_text(tr("PCI address: {address}").format(address=card.pci))
        row.append(reading)
        date = title == tr("Observation date")
        if value or date:
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
            copy.add_css_class("identity-copy")
            copy.set_tooltip_text(tr("Copy: {field}").format(field=title))
            copy.update_property([Gtk.AccessibleProperty.LABEL], [tr("Copy: {field}").format(field=title)])
            if date:
                self.ui_callbacks.connect(copy, "clicked", lambda button, reading=reading: button.get_clipboard().set_content(
                    Gdk.ContentProvider.new_for_value(reading.get_label())))
                copy.set_visible(bool(value))
                self.observation_date_widgets = reading, copy
            else:
                self.ui_callbacks.connect(copy, "clicked", lambda button, value=value: button.get_clipboard().set_content(
                    Gdk.ContentProvider.new_for_value(value)))
            row.append(copy)
        entry.append(row)
        info.append(entry)
    if coexisting_installations(user, Path("/usr/lib/open-blaster")):
        info.append(label(tr("User and system installations detected"), "ob-subtle"))
    if not card:
        return (info,)
    services = ["ALSA"]
    if session:
        services.append("PipeWire")
        if session.wireplumber_seen:
            services.append("WirePlumber")
    status = box(V, 3)
    status.append(label(tr("Audio state"), "ob-subtle"))
    status.append(label(" · ".join(services)))
    if not card.mixer_readable:
        status.append(label(tr("ALSA controls unavailable"), "ob-subtle"))
    info.append(status)
    if snapshot.simulated:
        info.append(label(tr("Reference identifiers. Driver and states are simulated."), "ob-subtle"))

    route = panel(tr("Audio state"), template=True)
    route.append(self.live_stat(tr("Processing"), treatment_summary))
    route.append(self.live_stat(tr("ALSA output request"), lambda snap:
                                display_text(snap.card.requested_output or "Non confirmée")))
    route.append(self.live_stat(tr("ACP port"), lambda snap:
                                display_text(selected_output(snap))))
    route.append(self.live_stat(tr("PipeWire source"), lambda snap:
                                snap.session.default_capture or tr("Not observed")
                                if snap.session else tr("Not observed")))
    route.append(self.live_stat(tr("PCM format"), lambda snap: playback_format(snap.card)))
    route.append(self.live_stat(tr("Analog output"), lambda snap:
                                snap.session.analog_sink or tr("Not observed") if snap.session else tr("Not observed")))
    route.append(self.live_stat(tr("Optical output"), lambda snap:
                                snap.session.optical_sink or tr("Not observed") if snap.session else tr("Not observed")))
    route.append(self.live_stat(tr("Selected input"), lambda snap:
                                source.title if (source := snap.capture_source(self.capture_key)) else tr("Not observed")))
    if card.key in ("ae7", "ae9"):
        route.append(self.live_stat("Capture Volume · ALSA", lambda snap:
            str(value.value) if (value := snap.card.capture_settings.get("mic_volume"))
            and value.value is not None else tr("Not observed")))
    if card.key == "zxr":
        route.append(self.live_stat("Capture Volume · ALSA", lambda snap:
            " / ".join(map(str, snap.card.mic_channels)) or tr("Not observed")))
        route.append(self.live_stat("Master Playback Volume · ALSA", lambda snap:
            " / ".join(map(str, snap.card.master_channels)) or tr("Not observed")))
        route.append(self.live_stat("Master Playback Switch · ALSA", lambda snap:
            tr("Switch on") if snap.card.master_enabled is True else tr("Switch off")
            if snap.card.master_enabled is False else tr("Not observed")))
        route.append(self.live_stat(tr("Mint profile"), lambda snap:
            snap.session.zxr_profile_name or tr("Not observed") if snap.session else tr("Not observed")))
        route.append(self.live_stat("DMA", lambda snap: snap.card.zxr_dma_state or tr("Not observed")))
        route.append(self.live_stat("dma_quiesce", lambda snap:
            tr("Observed") if snap.card.zxr_dma_quiesce else tr("Not observed")))
        self.ae9_readbacks(route, (("card_answering", "Card Answering"),))
        if card.optical_pcm is not None:
            route.append(self.live_stat(tr("Optical output · PCM 4"), lambda snap:
                f"{rate_text(snap.card.optical_pcm[0][0])} · {snap.card.optical_pcm[0][1]} ch · {snap.card.optical_pcm[1]}"
                if snap.card.optical_pcm and snap.card.optical_pcm[0] else tr("PCM format not observed")))
        def capture_format(snap):
            source = snap.capture_source(self.capture_key)
            rate, channels, encoding = source.node_format if source else (None, None, None)
            return f"{rate_text(rate)} · {channels} ch · {encoding}" if rate and channels and encoding else tr("Not negotiated")

        route.append(self.live_stat(tr("Capture node format"), capture_format))
        route.append(self.live_stat(tr("Forced quantum"), lambda snap:
            str(snap.session.graph_clock.forced_quantum) if snap.session and snap.session.graph_clock
            else tr("Not observed")))
        route.append(self.live_stat(tr("Nominal quantum"), lambda snap:
            str(snap.session.graph_clock.quantum) if snap.session and snap.session.graph_clock
            and snap.session.graph_clock.quantum else tr("Not observed")))
    if card.key == "ae9":
        self.ae9_readbacks(route, (("direct", "Direct"), ("sbx_master", tr("SBX effects")),
                                  ("master_volume", tr("ALSA master level")),
                                  ("master_switch", tr("ALSA playback switch"))))
        self.ae9_readbacks(route, (("monitor_used", tr("Legacy monitor control (constant zero)")),), capture=True)
        route.append(self.live_stat(tr("Mint profile"), lambda snap:
            snap.session.ae9_analog_route.profile_name if snap.session and snap.session.ae9_analog_route
            else tr("Not observed")))
    route.append(self.live_stat(tr("PipeWire sample rate"), lambda snap:
                                rate_text(rate) if (rate := ui_playback.default_format(snap)[0])
                                else tr("Not observed")))
    route.append(self.live_stat(tr("PipeWire format"), lambda snap:
                                ui_playback.default_format(snap)[1] or tr("Not negotiated")))
    route.append(self.live_stat(tr("Graph sample rate"), lambda snap:
                                rate_text(snap.session.graph_rate) if snap.session and snap.session.graph_rate
                                else tr("No reading")))
    if card.key in ("ae9", "zxr"):
        details = self.live_label(self.connector_diagnostics, "ob-subtle")
        details.set_visible(bool(details.get_label()))
        self.live_updates.append(lambda _snap: details.set_visible(bool(details.get_label())))
        route.append(details)
    return info, route


def ae9_readbacks(self, parent, fields, *, capture=False):
    def value(snapshot, key):
        settings = (snapshot.card.capture_settings if capture else snapshot.card.settings) if snapshot.card else {}
        reading = settings.get(key)
        if not reading:
            return tr("Control not observed")
        if key in ("acm_headphones", "mic_jack"):
            return display_text(JACK_PRESENCE_TEXT[ae9_card.jack_presence(reading)])
        if unavailable := self.dsp_unavailable(reading):
            return unavailable
        if reading.inactive:
            return tr("Inactive")
        if type(reading.value) is bool:
            return tr("On") if reading.value else _p("masculine state", "Off")
        if key == "mic_gain":
            return f"{reading.value * 10:+d} dB"
        if key == "master_volume":
            return f"{(reading.value - 254) / 2:g} dB"
        return str(reading.value)

    settings = self.snapshot.card.capture_settings if capture else self.snapshot.card.settings
    for key, title in fields:
        if key in settings:
            parent.append(self.live_stat(title, lambda snap, key=key: value(snap, key)))


def update_observation_date(self, snapshot):
    if self.page == "diagnostic" and self.observation_date_widgets and snapshot.card:
        reading, copy = self.observation_date_widgets
        value = snapshot.card.driver_observed_date or tr("Not observed")
        if reading.get_label() != value:
            reading.set_label(value)
            copy.set_visible(bool(snapshot.card.driver_observed_date))
