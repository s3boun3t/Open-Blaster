# SPDX-License-Identifier: GPL-2.0-only
"""Assembly and responsive summaries of the overview page."""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
from i18n import gettext_text as tr
from ui.text import treatment_summary
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def render_overview(self, snapshot):
    self.overview_details_pending = True
    playback = self.bound_panel(self.render_overview_playback, snapshot)
    connections = self.render_connections(snapshot.card)
    if snapshot.card and snapshot.card.key == "zxr":
        self.acm_panel = self.render_acm_controls()
    return (playback, connections, self.bound_panel(self.render_overview_capture, snapshot),
            self.bound_panel(self.render_applications, snapshot))


def overview_capture_layout(self, snapshot):
    source = snapshot.capture_source(self.capture_key)
    return (source.title if source else None,
            self.capture_key == "mic" and "capture_bits" in snapshot.card.capture_settings)


def reserve_overview_meter(self, meter):
    stacked = (self.page == "overview" and self.layout and self.layout.columns == 1
               and self.snapshot.card and self.snapshot.card.key == "ae9"
               and any(display is meter for display, _ in self.playback_widgets))
    margin = 0
    if stacked and 0 < len(meter.rails) < 6:
        # One column puts the connector panel below the analog meter.
        # Reserve the channel rows so a profile switch does not move it.
        row = max(widget.measure(V, -1)[1] for widget in
                  (meter.get_child_at(0, 0), meter.rails[0], meter.readouts[0]))
        margin = (6 - len(meter.rails)) * (row + meter.get_row_spacing())
    if meter.get_margin_bottom() != margin:
        meter.set_margin_bottom(margin)


def overview_routes(snapshot):
    session = snapshot.session
    if not session or not snapshot.card:
        return False, False
    if session.optical_path and session.optical_path.native_model:
        # A player pinned to one sink need not follow the configured default.
        active = session.optical_running and any(
            app.running and session.optical_node in app.sink_nodes for app in session.applications)
        analog = session.playback_active
    elif snapshot.card.key == "ae9":
        active = bool(snapshot.ae9_playback_pcm(optical=True))
        analog = bool(snapshot.ae9_playback_pcm())
    elif snapshot.card.key == "zxr":
        active = audio.optical_active(session)
        analog = session.playback_active
    else:
        return False, False
    primary = (session.default_output == "optique" if active == analog else active)
    return primary, bool(active and analog)


def overview_playback_layout(self, snapshot, *, selected_output):
    optical, both = self.overview_routes(snapshot)
    pcm = optical and ((snapshot.session.optical_path and snapshot.session.optical_path.pcm)
                       or audio.optical_playback_pcm(snapshot))
    return optical, both, bool(pcm), selected_output(snapshot) in ("Casque", audio.zxr_card.ACM_DIRECT)


def render_overview_playback(self, snapshot, *, panel, display_text, selected_output, playback_icon, rate_text, playback_format, audio_configuration):
    optical, both = self.overview_routes(snapshot)
    playback = panel(tr("S/PDIF playback") if optical else "Lecture analogique", template=True)

    def output(snap):
        if not optical:
            return display_text(selected_output(snap))
        path = snap.session.optical_path
        pcm = (path and path.pcm) or audio.optical_playback_pcm(snap)
        return display_text("S/PDIF · PCM 4" if pcm else "S/PDIF")

    read_level = audio.optical_level if optical else audio.playback_level
    levels = box(H, 12, "overview-summary")
    icon = (Gtk.Image.new_from_icon_name("media-optical-symbolic") if optical else
            playback_icon("headphone" if selected_output(snapshot) in ("Casque", audio.zxr_card.ACM_DIRECT) else "speaker", 28))
    icon.add_css_class("ob-playback-icon")
    levels.append(icon)
    route = self.live_label(output, "ob-value")
    route.set_hexpand(True)
    levels.append(route)
    levels.append(self.live_label(lambda snap: display_text("Son coupé") if (
        (current := read_level(snap)) and current[1]) else "", "ob-subtle"))
    playback.append(levels)
    def sink_text(snap):
        session = snap.session
        if optical:
            sink = session.optical_sink or tr("Optical output unconfirmed")
            return sink + (tr(" · default") if session.default_output == "optique" else tr(" · non-default"))
        sink = session.analog_sink if session and session.analog_sink else tr("Analog route unconfirmed")
        if session and session.default_output == "optique":
            sink += tr(" · non-default (S/PDIF is the default)")
        return sink

    sink_label = self.live_label(lambda snap: self.output_reading(snap, sink_text(snap)), "ob-subtle")
    def update_sink(snap):
        text = sink_text(snap)
        if sink_label.get_tooltip_text() != text:
            sink_label.set_tooltip_text(text)
    self.live_updates.append(update_sink)
    playback.append(sink_label)
    self.append_playback_meter(playback, optical=optical, paired=both)
    if both:
        self.append_playback_meter(playback, optical=not optical, paired=True)
    playback.append(Gtk.Separator())

    def format_summary(snap):
        if optical:
            path = snap.session.optical_path
            if path and path.passthrough:
                return f"PCM 5 · {rate_text(snap.session.optical_rate)} · {path.passthrough}"
            if path and path.pcm_format and snap.session.optical_rate:
                return f"PCM 4 · {rate_text(snap.session.optical_rate)} · {path.pcm_format}"
            if reading := audio.optical_playback_pcm(snap):
                pcm, encoding = reading
                return f"PCM 4 · {rate_text(pcm[0])} · {encoding}"
            return tr("PCM format unconfirmed")
        rate = snap.session.node_rate if snap.session else None
        return playback_format(snap.card) + (f" · PipeWire {rate_text(rate)}" if rate else "")

    if optical:
        playback.append(self.live_stat("Format et fréquence", format_summary))
    else:
        playback.append(self.detail_grid((
            self.live_stat("Configuration", audio_configuration),
            self.live_stat("Traitement", treatment_summary), self.live_stat("Format et fréquence", format_summary),
        ), ((510, 3), (290, 2))))

    return playback


def render_overview_capture(self, snapshot, *, panel, display_text, capture_labels, column_flow, pcm_text):
    card = snapshot.card
    recording = panel("Enregistrement", template=True)
    source, pcm, fmt, level, state = self.capture_display(snapshot)
    heading = box(H, 12, "overview-summary")
    mic = Gtk.Image.new_from_icon_name("audio-input-microphone-symbolic")
    mic.set_pixel_size(28)
    mic.add_css_class("ob-playback-icon")
    mic.add_css_class("overview-mic")
    heading.append(mic)
    summary = (label(display_text(capture_labels[self.capture_key]), "ob-value") if source
               else self.live_stat(capture_labels[self.capture_key], lambda snap: self.capture_display(snap)[4]))
    if source:
        summary.set_tooltip_text(source.title)
    summary.set_hexpand(True)
    heading.append(summary)
    if source:
        reading = self.live_label(lambda snap: f"{current[0]} %" if (
            (current := audio.capture_level(snap, self.capture_key)) and current[0] is not None)
            else "—", "ob-volume-large")
        heading.append(reading)
    recording.append(heading)
    if source:
        recording.append(self.live_label(lambda snap: self.capture_display(snap)[4], "ob-subtle"))
    recording.append(self.live_label(self.capture_source_note, "ob-subtle"))
    self.append_capture_summary(recording, self.capture_key)
    recording.append(Gtk.Separator())
    rec_facts = column_flow(2)
    def capture_format(snap):
        _, pcm, fmt, _, _ = self.capture_display(snap)
        return f"{pcm_text(pcm)} · {fmt}" if fmt else pcm_text(pcm)

    rec_facts.append(self.live_stat("Format de capture", capture_format))
    bits = card.capture_settings.get("capture_bits") if card and self.capture_key == "mic" else None
    if bits:
        rec_facts.append(self.live_stat(tr("Requested bit depth"), lambda snap:
            str(snap.card.capture_settings["capture_bits"].value or tr("Not observed")).replace("-bit", " bits")))
    recording.append(rec_facts)

    return recording
