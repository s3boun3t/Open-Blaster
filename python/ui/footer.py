# SPDX-License-Identifier: GPL-2.0-only
"""Static footer construction and publication of its observed controls."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

import audio
import help_text
from i18n import gettext_text as tr
from ui.text import zxr_pcm0_view

RESOURCE = "shell/footer.ui"
BINDINGS = {
    "volume_adjustment": Gtk.Adjustment,
    "output": Gtk.Box,
    "headphones": Gtk.Button,
    "headphones_face": Gtk.Box,
    "headphones_icon": Gtk.Image,
    "headphones_title": Gtk.Label,
    "speakers": Gtk.Button,
    "speakers_face": Gtk.Box,
    "speakers_icon": Gtk.Image,
    "speakers_title": Gtk.Label,
    "level": Gtk.Box,
    "mute": Gtk.Button,
    "mute_icon": Gtk.Image,
    "scale": Gtk.Scale,
    "percent": Gtk.Label,
    "signal_slot": Gtk.Box,
    "signal": Gtk.Box,
    "process": Gtk.Box,
    "mode_spacer": Gtk.Label,
    "modes": Gtk.Box,
    "mode_dsp": Gtk.Button,
    "mode_sbx": Gtk.Button,
    "mode_direct": Gtk.Button,
    "requested": Gtk.Label,
    "optical": Gtk.Box,
    "optical_dot": Gtk.Box,
    "optical_title": Gtk.Label,
}


def load_footer():
    """Load the attested native roots, retaining the Builder until attachment."""
    from ui.resources import PREFIX, verify_lookup

    path = f"{PREFIX}/{RESOURCE}"
    verify_lookup(path)
    builder = Gtk.Builder()
    try:
        builder.add_from_resource(path)
    except GLib.Error as error:
        raise RuntimeError(f"Invalid Open Blaster footer: {error}") from error
    for name, kind in BINDINGS.items():
        if type(builder.get_object(name)) is not kind:
            raise RuntimeError(f"Invalid footer binding: {name} requires {kind.__name__}")
    return builder


def build_footer(self, *, display_text):
    builder = load_footer()
    get = builder.get_object
    output = get("output")
    output.update_property([Gtk.AccessibleProperty.LABEL], [tr("Analog output")])
    self.output_buttons = {}
    for port, name in (("Casque", "headphones"), ("Enceintes", "speakers")):
        get(f"{name}_title").set_label(display_text(port))
        button = get(name)
        button.update_property([Gtk.AccessibleProperty.LABEL], [display_text(port)])
        self.ui_callbacks.connect(button, "clicked", self.request_output, port)
        self.output_buttons[port] = button
    self.footer_output = output

    self.mute = get("mute")
    self.ui_callbacks.connect(self.mute, "clicked", self.toggle_mute)
    self.set_mute_icon(self.mute, None, "sortie")
    self.scale = get("scale")
    self.footer_volume_label = None
    self.ui_callbacks.connect(self.scale, "value-changed", self.volume_changed)
    self.percent = get("percent")

    pointer = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
    pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    self.ui_callbacks.connect(pointer, "drag-begin", self.volume_drag_begin)
    self.ui_callbacks.connect(pointer, "drag-update", self.volume_drag_update)
    self.ui_callbacks.connect(pointer, "drag-end", self.volume_drag_end)
    self.ui_callbacks.connect(pointer, "cancel", self.volume_drag_cancel)
    self.scale.add_controller(pointer)

    self.footer_signal = get("signal")
    self.mode_buttons = {}
    for mode in audio.PROCESSING_MODES:
        button = get(f"mode_{mode.lower()}")
        button.set_label(mode)
        button.set_name(f"audio-control-mode-{mode}")
        help_text.attach_help(button, "quick",
                              tr("Direct suspends SBX, Equalizer and Scout.") if mode == "Direct" else
                              tr("DSP with the SBX master enabled.") if mode == "SBX" else
                              tr("DSP with the SBX master disabled."))
        self.ui_callbacks.connect(button, "clicked", lambda _, value=mode: self.request_processing(value))
        self.mode_buttons[mode] = button
    self.footer_requested = get("requested")
    get("optical_title").set_label("S/PDIF")
    self.footer_optical = get("optical")
    self.footer_zones = (output, get("level"), get("signal_slot"))
    self.place_footer()


def output_choice(snapshot, port):
    if audio.direct_pcm1(snapshot):
        route = snapshot.session.playback_route
        if any(r.output == audio.zxr_card.ACM_DIRECT for r in route.routes):
            return next((name for name, physical in audio.DIRECT_PORTS.items() if physical == port), port)
    return port


def sync_footer(self, snapshot, busy, target, *, selected_output, processing_view):
    card, session = snapshot.card, snapshot.session
    volume = audio.optical_level(snapshot) if self.optical_default() else audio.playback_level(snapshot)
    if card and (card.key == "ae9" and (not session or session.default_output != "analogique")
                 or card.key == "ae7" and session and session.default_output == "optique"):
        volume = None
    observed = zxr_pcm0_view(snapshot)
    if observed:
        active_output = observed.output
    elif card and card.key == "zxr" and not audio.uses_pcm1(snapshot):
        active_output = card.requested_output
    else:
        active_output = selected_output(snapshot)
    output_choices = audio.choices_for(snapshot, "output") if target else ()
    if self.optical_default():
        active_output = None
        output_choices = audio.optical_return_ports(snapshot) if self.ready_optical and not busy else ()
        if "Direct" in self.available_processing(snapshot):
            output_choices += (audio.RCA_DIRECT,)
    for port, button in self.output_buttons.items():
        choice = output_choice(snapshot, port)
        active = choice == active_output
        # Keep the active Direct port visible while its repeat action is disabled.
        current = active and choice in audio.DIRECT_PORTS
        (button.add_css_class if current else button.remove_css_class)("current-mode")
        if active:
            button.add_css_class("selected")
        else:
            button.remove_css_class("selected")
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE),
        ])
        button.set_sensitive(choice in output_choices)
        self.output_hint(button, port, output_choices)
    processing = card.processing if card else None
    view = processing_view.from_card(card)
    mode, requested_mode = view.reported, view.requested
    direct = audio.direct_pcm1(snapshot)
    selected_mode = requested_mode if view.zxr or view.ae9 and mode is None else mode
    if observed and observed.master is None:
        selected_mode = None
    if (selected_mode == "Direct" and view.zxr
            and card.requested_output != "Casque" and not direct):
        # Output Select alone does not confirm the dedicated Mint sink.
        selected_mode = None
    supported_modes = (self.available_processing(snapshot) if self.optical_default()
                       else audio.processing_choices(snapshot) if target else ())
    choices = view.selectable(supported_modes)
    treatment = (tr("Direct suspends SBX, Equalizer and Scout.") if mode == "Direct" else
                 tr("DSP · SBX off") if mode == "DSP" else processing or tr("Processing unconfirmed"))
    display = observed.summary if observed else audio.treatment_display(card)
    if view.zxr or view.ae9:
        treatment = display
    elif card and mode == "Direct" and display != processing:
        treatment = display + tr(" · SBX and equalizer suspended")
    if card and "eq_switch" in card.settings and mode != "Direct" and requested_mode != "Direct":
        eq_status, eq_active, scout_eq = self.equalizer_status(card)
        if eq_active or scout_eq or card.settings["eq_switch"].value is None:
            treatment += f" · EQ {eq_status[0].lower()}{eq_status[1:]}"
    if self.optical_default():
        selected_mode = None
        treatment = tr("Analog setting only · {processing}").format(processing=treatment)
    requested_only = requested_mode and (requested_mode != mode or
                                         view.zxr and selected_mode is None or
                                         card.key == "ae7" and not audio.ae7_reported_path(card))
    caption = ""
    if observed and not self.optical_default():
        caption = tr("Output unconfirmed") if observed.output == "Non confirmée" else observed.compact
    elif self.optical_default() and requested_mode:
        caption = tr("Analog · {mode}").format(mode=requested_mode)
    elif requested_only:
        caption = tr("{mode} requested").format(mode=requested_mode)
    self.footer_requested.set_label(caption or "\u00a0")
    self.footer_requested.set_opacity(1 if requested_only or observed and not self.optical_default() else 0)
    self.footer_requested.set_tooltip_text(display if observed else None)
    for name, button in self.mode_buttons.items():
        selected = name == selected_mode
        # The current mode needs no repeat command, but remains a valid choice.
        current = selected and (name in supported_modes or direct)
        (button.add_css_class if current else button.remove_css_class)("current-mode")
        (button.add_css_class if selected else button.remove_css_class)("selected")
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
        ])
        button.set_sensitive(name in choices)
        description = button.help_tooltip
        if name in ("DSP", "SBX") and direct:
            description += "\n" + (audio.processed_mode_block(snapshot)
                                     or tr("Return to Speakers on PCM 0, then select {mode}.").format(mode=name))
        elif name in ("DSP", "SBX") and not self.optical_default():
            if reason := audio.zxr_processing_clock_block(snapshot):
                description += "\n" + reason
        if name == "Direct" and (self.optical_default() or audio.zxr_speaker_direct(card)) and not direct:
            description += (tr("\nSelect Mint’s RCA Direct stereo profile · PCM 1.")
                            if audio.RCA_DIRECT in output_choices else
                            tr("\nRCA Direct unavailable: PCM 1 profile or port unconfirmed."))
        if selected or selected_mode is None:
            description += "\n" + treatment
        if button.get_tooltip_text() != description:
            button.set_tooltip_text(description)
            button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
    optical_available = bool(session and session.optical_sink)
    optical_hint = tr("Optical output available") if optical_available else tr("Optical output unavailable")
    used = (audio.optical_active(session) if view.zxr else
            bool(snapshot.ae9_playback_pcm(optical=True)) if card and card.key == "ae9" else
            bool(session and session.optical_running))
    if used:
        optical_hint = tr("Optical output playing")
    if session and session.default_output == "optique":
        optical_hint += tr(" · default")
    if self.footer_optical.get_tooltip_text() != optical_hint:
        dot = self.footer_optical.get_first_child()
        (dot.add_css_class if used else dot.remove_css_class)("active")
        self.footer_optical.set_tooltip_text(optical_hint)
        self.footer_optical.update_property([Gtk.AccessibleProperty.DESCRIPTION], [optical_hint])
    keep_volume = self.volume_target is not None or (self.footer_volume_target(), "volume") in self.level_intents
    if not keep_volume and not (self.request or self.writing):
        self.syncing_volume = True
        self.scale.set_value(min(volume[0], 100) if volume and volume[0] is not None else 0)
        self.syncing_volume = False
    self.set_mute_icon(self.mute, volume[1] if volume else None, "sortie")
    if not keep_volume and not (self.request or self.writing):
        self.percent.set_label(f"{volume[0]}\u00a0%" if volume and volume[0] is not None else "—")
    self.percent.set_tooltip_text(self.optical_gain_hint(snapshot) if self.optical_default() and volume else
                                  tr("S/PDIF volume unavailable") if self.optical_default() else
                                  tr("Software volume") if direct
                                  else tr("ALSA volume for the requested output") if (
                                      card and card.key == "ae9" and volume and not audio.ae9_session_level(snapshot))
                                  else tr("ALSA master scale") if view.zxr
                                  else None if volume else tr("Volume unavailable"))
    live_target = None if self.switching else self.ready_target
    volume_target = self.drag_target if self.dragging else None if self.switching else self.footer_volume_target()
    self.scale.set_sensitive(bool(isinstance(volume_target, audio.OpticalPath)
                                  or volume_target and volume_target.volume and audio.route_binding(volume_target)))
    if isinstance(volume_target, audio.OpticalPath):
        volume_label = tr("S/PDIF software volume")
    elif self.scale.get_sensitive():
        volume_label = tr("Analog volume")
    elif self.optical_default():
        volume_label = tr("S/PDIF volume unavailable")
    else:
        volume_label = tr("Volume unavailable")
    if volume_label != self.footer_volume_label:
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [volume_label])
        self.footer_volume_label = volume_label
    self.mute.set_sensitive(self.optical_mute_available(snapshot) if self.optical_default() else
                            bool(target and self.footer_volume_target() == target
                                 and target.mute and audio.route_binding(target)))
    return active_output, output_choices, direct, live_target
