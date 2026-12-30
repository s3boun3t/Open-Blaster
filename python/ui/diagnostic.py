# SPDX-License-Identifier: GPL-2.0-only
"""Passive Diagnostic page and shared AE-9 readback fields.

Overview owns observation delivery, live bindings and panel removal.
"""
from collections import Counter
import os
from pathlib import Path
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

import audio
from audio_core.graph import compare_routes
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


def route_name(reading, stream=None):
    if stream is None:
        if reading.default_kind == "optique":
            return "S/PDIF"
        if reading.default_kind == "analogique" and reading.analog:
            return display_text(reading.analog[2])
        return reading.default or tr("Not observed")
    if not stream.nodes:
        return tr("Destination unconfirmed")
    name = display_text(stream.destination)
    return f"{name} · PCM {stream.pcm}" if stream.pcm is not None else name


def route_rows(reading, pair):
    if not reading:
        return ()
    entries = compare_routes(*pair) if pair else ((None, stream, "live") for stream in reading.streams)
    rows = []
    for before, after, state in entries:
        if state in ("new", "live") and not after.confirmed:
            state = "unknown" if after.nodes else "unlinked"
        rows.append((before, after, state))
    return tuple(rows)


def link_history(reading, streams):
    """Describe confirmed interruptions, and never present a gap as silence."""
    if reading is None:
        return (tr("Link history unavailable"),)
    offset = time.time() - time.monotonic()
    rows = []
    for row in reversed(reading.breaks):
        hour = time.strftime("%H:%M:%S", time.localtime(offset + row.restored_ns / 1e9))
        title = streams.get(row.stream)
        title = tr("Audio stream") if title in (None, "Flux audio") else title
        state = tr("Link restored") if row.removed else tr("Link resumed")
        rows.append(f"{hour} · {title} · {row.stream} · {state} · {max(1, (row.restored_ns - row.lost_ns) // 10**6)} ms")
    if not reading.complete:
        rows.append(tr("Link history incomplete"))
    return tuple(rows)


def playback_routes(self, panel):
    history = self.route_history
    view = panel(tr("Outputs by application"), template=True)
    view.add_css_class("diagnostic-routes")
    tools = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6, row_spacing=6,
                        halign=Gtk.Align.START,
                        max_children_per_line=4, activate_on_single_click=False)
    previous = Gtk.Button()
    mark = Gtk.Button()
    changed = Gtk.ToggleButton(label=tr("Changed"))
    missing = Gtk.ToggleButton(label=tr("Unconfirmed links"))
    copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
    copy.add_css_class("identity-copy")
    copy.set_tooltip_text(tr("Copy report"))
    copy.update_property([Gtk.AccessibleProperty.LABEL], [tr("Copy report")])
    heading = box(H, 8)
    view.remove(view.heading)
    view.heading.set_hexpand(True)
    heading.append(view.heading)
    heading.append(copy)
    view.append(heading)
    summary = label("", "ob-subtle", "diagnostic-default")
    view.append(summary)
    rows = box(V, 0)
    view.append(rows)
    for control in (mark, previous, changed, missing):
        tools.append(control)
    view.append(tools)
    details = Gtk.Expander(label=tr("PipeWire links"))
    links = label("", "identity-code")
    links.set_selectable(True)
    technical = box(V, 4)
    technical.append(links)
    recent = label("", "identity-code")
    recent.set_selectable(True)
    technical.append(recent)
    technical.append(label(tr("A link identifies the destination. Check the sound separately."), "ob-subtle"))
    details.set_child(technical)
    view.append(details)
    report = []
    displayed = None
    last = history.last
    showing_pair = False

    def toggle_view(_button):
        nonlocal showing_pair
        showing_pair = not showing_pair
        changed.set_active(False)
        missing.set_active(False)
        update()

    def toggle_reference(_button):
        nonlocal showing_pair, last
        changed.set_active(False)
        missing.set_active(False)
        if history.reference is None:
            history.mark()
            showing_pair = False
        else:
            history.compare()
            last = history.last
            showing_pair = True
        update()

    def filter_rows(button, other):
        if button.get_active():
            other.set_active(False)
        update()

    def update(_snapshot=None):
        nonlocal displayed, last, showing_pair
        if last is not history.last:
            last = history.last
            if showing_pair:
                showing_pair = False
                missing.set_active(False)
        pair = last if showing_pair else None
        if not pair and changed.get_active():
            changed.set_active(False)
        current = pair[1] if pair else history.current
        if not current and missing.get_active():
            missing.set_active(False)
        selected = (current, pair, changed.get_active(), missing.get_active(), bool(history.reference),
                    self.link_reading)
        if selected == displayed:
            return
        displayed = selected
        previous.get_parent().set_visible(bool(last))
        previous.set_label(tr("Current outputs") if pair else tr("Last comparison"))
        mark.set_label(tr("Compare outputs") if history.reference else tr("Save current outputs"))
        heading_text = tr("Last comparison") if pair else tr("Outputs by application")
        view.set_title(heading_text)
        while child := rows.get_first_child():
            rows.remove(child)
        report.clear()
        if not current:
            summary.set_label(tr("PipeWire session unavailable"))
            tools.set_visible(False)
            details.set_visible(False)
            copy.set_sensitive(False)
            return
        copy.set_sensitive(True)
        tools.set_visible(True)
        default = route_name(current)
        if pair and route_name(pair[0]) != default:
            default = f"{route_name(pair[0])} → {default}"
        caption = f"{tr('Default output')} · {default}"
        if history.reference:
            caption += " · " + tr("Reference saved")
        summary.set_label(caption)
        card = self.snapshot.card
        report.extend((f"{card.name} · {APP_VERSION} · {card.driver or tr('Not observed')}", heading_text, caption))
        if self.snapshot.simulated:
            report.append(tr("Reference identifiers. Driver and states are simulated."))
        states = {
            "live": tr("Observed"), "same": tr("Output unchanged"), "changed": tr("Output changed"),
            "new": tr("New stream"), "gone": tr("Stream ended"), "unknown": tr("Destination unconfirmed"),
            "unlinked": tr("No confirmed link"), "missing": tr("Player present · link unconfirmed"),
        }
        problems = ("unknown", "unlinked", "missing")
        paths = []
        entries = route_rows(current, pair)
        changes = ("changed", "new", "gone")
        for control, states_to_show in ((changed, changes), (missing, problems)):
            control.get_parent().set_visible(control.get_active() or any(
                state in states_to_show for _, _, state in entries))
        titles = Counter((after or before).title for before, after, _ in entries)
        sources = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for before, after, state in entries:
            if (changed.get_active() and state not in changes
                    or missing.get_active() and state not in problems):
                continue
            stream = after or before
            title = tr("Audio stream") if stream.title == "Flux audio" else stream.title
            serial = str(stream.serial) if stream.serial is not None else "?"
            name = f"{title} · {serial}" if titles[stream.title] > 1 else title
            start = route_name(pair[0], before) if before else None
            end = route_name(current, after) if after else None
            previous_only = bool(start and (not after or not after.nodes))
            destination = end or start
            if previous_only:
                destination = f"{tr('Before')} · {start}"
            elif start and end and start != end:
                destination = f"{start} → {end}"
            row = box(H, 12, "diagnostic-row")
            source = box(H, 12)
            app = label(name, "ob-value")
            app.set_max_width_chars(24)
            sources.add_widget(app)
            source.append(app)
            arrow = label("→", "diagnostic-arrow")
            arrow.set_opacity(0 if state in problems or state == "gone" else 1)
            source.append(arrow)
            row.append(source)
            target = box(V, 2)
            if previous_only:
                target.append(label(destination, "ob-subtle"))
            elif state not in ("missing", "unlinked"):
                target.append(label(destination, "ob-value"))
            if state not in ("live", "same") and not (state == "changed" and start != end):
                css = "diagnostic-unconfirmed" if state in problems else "ob-subtle"
                target.append(label(states[state], css))
            row.append(target)
            rows.append(row)
            report.append(f"{serial} · {name} · {destination} · {states[state]}")
            observations = (before, after) if pair else (after,)
            nodes = [" / ".join(map(str, item.nodes)) if item and item.nodes else "—"
                     for item in observations]
            paths.append(f"{title} · {serial}   " + " → ".join(nodes))
        if not paths:
            text = (tr("No matching streams") if changed.get_active() or missing.get_active()
                    else tr("No playback stream observed"))
            rows.append(label(text, "ob-subtle"))
            report.append(text)
        transitions = () if self.snapshot.simulated or pair else link_history(
            self.link_reading, {stream.serial: stream.title for stream in current.streams})
        details.set_visible(bool(paths or transitions))
        links.set_visible(bool(paths))
        links.set_label("\n".join(paths))
        recent.set_visible(bool(transitions))
        recent.set_label("\n".join(transitions))
        report.extend((*paths, *transitions))

    def copy_report(button):
        button.get_clipboard().set_content(Gdk.ContentProvider.new_for_value("\n".join(report)))

    self.ui_callbacks.connect(previous, "clicked", toggle_view)
    self.ui_callbacks.connect(changed, "toggled", filter_rows, missing)
    self.ui_callbacks.connect(missing, "toggled", filter_rows, changed)
    self.ui_callbacks.connect(mark, "clicked", toggle_reference)
    self.ui_callbacks.connect(copy, "clicked", copy_report)
    self.live_updates.append(update)
    update()
    return view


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
    route.append(self.detail_grid((
        self.live_stat(tr("Processing"), treatment_summary),
        self.live_stat(tr("PCM format"), lambda snap: playback_format(snap.card)),
        self.live_stat(tr("ALSA output request"), lambda snap:
                       display_text(snap.card.requested_output or "Non confirmée")),
        self.live_stat(tr("ACP port"), lambda snap: display_text(selected_output(snap))),
    ), ((340, 2),)))
    route.append(Gtk.Separator(orientation=H))
    route.append(self.live_stat(tr("PipeWire source"), lambda snap:
                                snap.session.default_capture or tr("Not observed")
                                if snap.session else tr("Not observed")))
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
        # Settings do not measure a cycle, and no cycle source is connected.
        route.append(self.live_stat(tr("Effective quantum"), lambda _snap: tr("Not measured")))
    if card.key == "ae9":
        self.ae9_readbacks(route, (("direct", "Direct"), ("sbx_master", tr("SBX effects")),
                                  ("master_volume", tr("ALSA master level")),
                                  ("master_switch", tr("ALSA playback switch"))))
        self.ae9_readbacks(route, (("monitor_used", tr("Legacy monitor control (constant zero)")),), capture=True)
        route.append(self.live_stat(tr("Mint profile"), lambda snap:
            snap.session.ae9_analog_route.profile_name if snap.session and snap.session.ae9_analog_route
            else tr("Not observed")))
    route.append(Gtk.Separator(orientation=H))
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
    return info, route, playback_routes(self, panel)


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
