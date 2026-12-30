# SPDX-License-Identifier: GPL-2.0-only
"""Connector observations, card illustrations and native ACM presentation."""
import math
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
from cards import ae9 as ae9_card, zxr as zxr_card
from i18n import gettext_text as tr
from ui.text import display_text
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL
ROOT = Path(__file__).resolve().parents[2]
ZXR_CONNECTOR_ART = ROOT / "assets/connectique-v18/zxr-fixation.webp"
AE9_CONNECTOR_ART = ROOT / "assets/connectique-v18/ae9-fixation.png"
AE7_CONNECTOR_ART = ROOT / "assets/connectique-v18/ae7-fixation.png"
# V19.5 crop boxes and jack centres checked on the actual native WebPs.
# Each port records its centre, outer rim half-width in sheet pixels.
CONNECTOR_MAPS = {
    # Measured in the neutral master, from the V19.5 connectivity layout.
    "ae9": (("Carte · arrière", (210, 0, 260, 801), (
        ("acm_link", "Liaison ACM", 350, 136, 27),
        ("front_l", "RCA G", 350, 223, 26),
        ("front_r", "RCA D", 351, 305, 26),
        ("rear", "Arrière", 351, 386, 26),
        ("center", "Centre / sub", 351, 465, 26),
        ("optical_out", "TOSLINK sortie", 351, 545, 29),
        ("optical_in", "TOSLINK entrée", 351, 629, 29),
    )), ("ACM · avant et arrière", (465, 0, 1295, 801), (
        ("acm_combo", "XLR / TRS", 671, 285, 43),
        ("acm_mic", "Micro 3,5 mm", 862, 337, 25),
        ("acm_hp35", "Casque 3,5 mm", 979, 337, 25),
        ("acm_hp63", "Casque 6,35 mm", 1113, 336, 31),
        ("line_l", "Entrée G", 1435, 649, 28),
        ("line_r", "Entrée D", 1544, 649, 28),
    ))),
    "ae7": (("Carte · arrière", (0, 0, 724, 2172), (
        ("mic", "Micro / ligne", 362, 423, 77),
        ("phones", "Casque", 363, 640, 77),
        ("front", "Avant G/D", 361, 855, 77),
        ("rear", "Arrière G/D", 362, 1072, 77),
        ("center", "Centre / caisson", 362, 1290, 77),
        ("optical_out", "S/PDIF", 363, 1508, 70),
    )),),
    "zxr": (("Carte principale", (288, 0, 370, 1024), (
        ("mic", "Micro", 455, 200, 57),
        ("phones", "Casque", 455, 333, 57),
        ("front_l", "RCA G", 455, 459, 48),
        ("front_r", "RCA D", 455, 570, 48),
        ("rear", "Arrière", 455, 674, 37),
        ("center", "Centre / sub", 455, 767, 37),
    )), ("DBpro", (899, 0, 370, 1024), (
        ("line_l", "Entrée G", 1058, 205, 51),
        ("line_r", "Entrée D", 1058, 327, 51),
        ("optical_out", "TOSLINK sortie", 1058, 450, 49),
        ("optical_in", "TOSLINK entrée", 1058, 564, 49),
    ))),
}
CONNECTOR_INPUTS = frozenset(("mic", "optical_in", "line_l", "line_r", "acm_mic", "acm_combo"))
JACK_PRESENCE_TEXT = {True: "Fiche détectée", False: "Fiche absente", None: "Branchement inconnu"}
# Only a translucent seam separates the two ACM views in the source sheet.
AE9_ACM_FRONT_HEIGHT = 510
AE9_ACM_LABEL_BAND = 46
AE9_CONNECTORS_WIDE = 632  # Two columns of 310 px and their 12 px gap.


def ae9_acm_bounds(width, height, art_width, art_height):
    free_height = max(0, height - 2 * AE9_ACM_LABEL_BAND)
    scale = min(width / art_width, free_height / art_height)
    w, h = round(art_width * scale), round(art_height * scale)
    front = round(AE9_ACM_FRONT_HEIGHT * scale)
    left, top = (width - w) // 2, (free_height - h) // 2
    return ((left, top, w, front),
            (left, top + front + AE9_ACM_LABEL_BAND, w, h - front))


def ae9_acm_labels(cr, width, anchors, titles):
    """Keep the text boxes in jack order, spreading close neighbors without crossing their guides."""
    def caption(lines):
        return tuple(lines), 12 + max(cr.text_extents(line).x_advance for line in lines)

    captions = []
    compact = []
    for title in titles:
        words = title.replace(" mm", "\u00a0mm").split(" ")
        lines = [words[0]]
        for word in words[1:]:
            combined = f"{lines[-1]} {word}"
            if cr.text_extents(combined).x_advance <= 65:
                lines[-1] = combined
            else:
                lines.append(word)
        regular = caption(lines)
        captions.append(regular)
        compact.append(min(
            (regular, *(caption((" ".join(words[:i]), " ".join(words[i:])))
                        for i in range(1, len(words)))),
            key=lambda item: item[1]))
    if sum(size for _, size in captions) + len(captions) - 1 > width - 4:
        captions = compact
    content = sum(size for _, size in captions)
    gap = min(6, max(0, (width - 4 - content) / (len(captions) - 1)))
    remaining = content + gap * (len(captions) - 1)
    left = 2
    placed = []
    for anchor, (lines, size) in zip(anchors, captions):
        # Reserve the space of the following captions before clamping to the anchor.
        left = max(left, min(anchor - size / 2, width - 2 - remaining))
        placed.append((left, size, lines))
        left += size + gap
        remaining -= size + gap
    offset = sum(anchor - (x + size / 2) for anchor, (x, size, _) in zip(anchors, placed)) / len(placed)
    # Use any remaining space to shorten the guides as a group.
    offset = max(2 - placed[0][0], min(offset, width - 2 - (left - gap)))
    return tuple((x + offset, size, lines) for x, size, lines in placed)


def zxr_acm_jack_presence(card):
    if not card or card.key != "zxr" or not card.pci or not zxr_card.driver_ready(card):
        return None
    # ZxR5 can keep the read-only bit high even with the ACM unplugged.
    # This observation must not change the separate command preconditions.
    if zxr_card.separate_pcms(card):
        return None
    jack = card.settings.get("jack_headphones")
    # Un faux peut encore provenir du cache initial du pilote.
    return True if jack and jack.value is True and not jack.writable else None


def ae9_acm_artwork(name, crop, *, picture, gtk):
    x, y, width, height = crop
    frame = gtk.Overlay()
    frame.set_child(gtk.Box())
    frame.set_size_request(-1, 248)
    pieces = []
    for start, end in ((0, AE9_ACM_FRONT_HEIGHT), (AE9_ACM_FRONT_HEIGHT, height)):
        art = picture(name, width, end - start, (x, y + start, x + width, y + end))
        art.set_size_request(-1, -1)
        if isinstance(art, gtk.Picture):
            art.set_content_fit(gtk.ContentFit.FILL)  # Both crops use the same scale, rounded to pixels.
        frame.add_overlay(art)
        pieces.append(art)

    def position(container, child, allocation):
        if child not in pieces:
            return False
        bounds = ae9_acm_bounds(container.get_width(), container.get_height(), width, height)
        allocation.x, allocation.y, allocation.width, allocation.height = bounds[pieces.index(child)]
        return True

    frame.connect("get-child-position", position)
    return frame


def size_connector_artwork(self):
    if self.layout and self.connector_art and self.page == "overview":
        height = self.layout.connection_height
        if self.connector_model in CONNECTOR_MAPS:
            height = min(318, max(206, round(self.get_height() * .24))) + 24
        if self.connector_model == "ae9":
            height = min(300, max(224, round(self.get_height() * .22)))
        if self.connector_art.get_size_request()[1] != height:
            self.connector_art.set_size_request(-1, height)


def zxr5_playback(snapshot, switching):
    """Return the selected analog port and independently qualified client use."""
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    if (switching or not zxr_card.driver_ready(card) or not route or not audio.route_identity(route)
            or not route.profile_name or route.node_id != session.analog_node
            or session.zxr_device != (route.device_id, route.device_serial, route.profile)):
        return None, None
    if session.analog_pcm == "1":
        if not zxr_card.direct_stereo(card, session) or audio.requested_processing(card) != "Direct":
            return None, None
    elif (session.analog_pcm != "0" or not zxr_card.zxr_processed_output(card)
          or route.output != card.requested_output):
        return None, None
    if not session.playback_active:
        return route.output, False
    if (not card.pcm_confirmed or not card.pcm or not card.pcm_started
            or card.pcm_endpoint != f"pcm{session.analog_pcm}p"):
        return route.output, None
    # The sink can run for another client. Require the same running stream
    # as the one whose left/right links terminate exclusively on this node.
    for app in session.applications:
        if (app.running is True and app.sink_nodes == (route.node_id,)
                and app.serial is not None and app.serial in session.zxr_linked_streams):
            return route.output, True
    return route.output, None


def zxr_connection_text(card):
    if card and zxr_card.separate_pcms(card):
        return tr("Connection undetermined")
    return display_text(JACK_PRESENCE_TEXT[zxr_acm_jack_presence(card)])


def connector_states(self, model, snapshot=None):
    if model == "ae9":
        return self.ae9_connector_states()
    snapshot = snapshot or self.snapshot
    card, session = snapshot.card, snapshot.session

    def presence(settings, key):
        value = settings.get(key)
        return value.value if value and type(value.value) is bool else None

    if model == "ae7":
        # Only the four jack sensors report physical connections on the AE-7.
        plugs = {
            "mic": presence(card.capture_settings, "mic_jack"),
            "phones": presence(card.settings, "jack_headphones"),
            "front": presence(card.settings, "jack_front"),
            "rear": presence(card.settings, "jack_rear"),
            "center": None,
            "optical_out": None,
            "acm": None,
        }
        return {key: (None, None, plugged, None) for key, plugged in plugs.items()}

    zxr5 = model == "zxr" and zxr_card.separate_pcms(card)
    if zxr5:
        output, analog_used = zxr5_playback(snapshot, self.switching)
    else:
        route = session.playback_route if session else None
        hardware_output = route.output if audio.direct_pcm1(snapshot) else (
            card.requested_output if model == "zxr" else card.output)
        output = (hardware_output if route and route.profile_confirmed and route.output == hardware_output
                  and not self.switching else None)
    monitor = self.playback_meter
    levels = (monitor.levels if output and session.monitor and monitor.target == session.monitor
              and session.playback_active else None)
    target = snapshot.capture_target("mic")
    input_levels = self.meter.levels if target and self.meter.target == target else None

    def signal(measurements):
        return any(math.isfinite(value) for value in measurements) if measurements else None

    def source(key):
        return self.capture_key == key if snapshot.capture_source(key) else None

    def capture_used(key):
        observed = snapshot.capture_source(key)
        if observed and session:
            node = observed.target.node_id
            if key == "line" and node in session.capture_client_nodes:
                return True if node in session.capture_stereo_nodes else None
            return node in session.capture_client_nodes

    def playback_used(selected, *, stereo=False):
        if selected is False:
            return False
        if selected is None or session is None:
            return None
        if zxr5:
            return analog_used
        if not session.playback_active:
            return False
        if stereo and not session.zxr_linked_streams:
            return None
        return True

    front = output in ("Enceintes", audio.RCA_DIRECT) if output else None
    phones = output in ("Casque", audio.zxr_card.ACM_DIRECT) if output else None
    speaker_mode = card.settings.get("speakers")
    multichannel = bool(card.pcm and card.pcm[1] == 6 and session and session.channels == 6)
    layout = None
    if front:
        if audio.requested_processing(card) == "Direct" or card.processing == "Direct":
            layout = "2.0"
        elif speaker_mode:
            layout = speaker_mode.value
    rear = None if front is None or (front and not layout) else (
        multichannel if layout in ("4.0", "4.1", "5.1") else False)
    center = None if front is None or (front and not layout) else (
        layout == "2.1" or (multichannel and layout in ("4.1", "5.1")))
    if model == "zxr" and layout in ("4.0", "4.1") and not multichannel and session.playback_active:
        # The DSP keeps the rear pins enabled even with a stereo input.
        # A 4.1 layout can also derive LFE from the front pair.
        rear = None
        if layout == "4.1":
            redirect = card.settings.get("speaker_redirect")
            stereo = card.pcm_confirmed and card.pcm and card.pcm[1] == session.channels == 2
            if not (stereo and zxr_card.driver_ready(card) and redirect
                    and not redirect.inactive and redirect.value is False):
                center = None
    optical = optical_used = None
    if session and session.optical_node is not None:
        mirror = card.settings.get("mirror")
        optical_used = any(app.running is True and session.optical_node in app.sink_nodes
                           for app in session.applications)
        if zxr5:
            optical_used = not self.switching and zxr_card.driver_ready(card) and audio.optical_active(session)
        if any(session.optical_node in stream.sink_nodes for stream in session.applications):
            optical = True
        elif mirror:
            optical = bool(mirror.value and output)
            if optical:
                optical_used = None
    acm = zxr_acm_jack_presence(card) if model == "zxr" else None
    return {
        # Sélection, signal du flux, branchement, utilisation par un client.
        "mic": (source("mic"), signal(input_levels), presence(card.capture_settings, "mic_jack"),
                capture_used("mic")),
        "phones": (phones, signal(levels) if phones else None, None,
                   playback_used(phones) if zxr5 else False if phones is False else None),
        "acm": (None, None, acm, None),
        "front": (front, signal(levels) if front else None, presence(card.settings, "jack_front"),
                  playback_used(front)),
        "front_l": (front, signal(levels[:1]) if front and levels else None, None,
                    playback_used(front, stereo=True)),
        "front_r": (front, signal(levels[1:2]) if front and levels else None, None,
                    playback_used(front, stereo=True)),
        "rear": (rear, None, presence(card.settings, "jack_rear"), False if rear is False else None),
        "center": (center, None, None, False if center is False else None),
        "line_l": (source("line"), None, None, capture_used("line")),
        "line_r": (source("line"), None, None, capture_used("line")),
        "optical_in": (source("optical"), None, None, capture_used("optical")),
        "optical_out": (optical, None, None, optical_used),
    }


def sync_acm_connector_controls(self):
    snapshot = self.snapshot
    if not snapshot or not snapshot.card or snapshot.card.key != "ae9":
        return
    for key, (button, track) in self.acm_connector_controls.items():
        value = ae9_card.active_value(snapshot.card.settings, key)
        active = value is True
        if track.has_css_class("on") != active:
            (track.add_css_class if active else track.remove_css_class)("on")
        thumb = track.get_first_child()
        if thumb.get_visible() != (type(value) is bool):
            thumb.set_visible(type(value) is bool)
        alignment = Gtk.Align.END if active else Gtk.Align.START
        if thumb.get_halign() != alignment:
            thumb.set_halign(alignment)
        if button.acm_value != value:
            button.acm_value = value
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
        enabled = bool(self.ready_target and not self.command_busy()
                       and audio.choices_for(snapshot, key))
        if button.get_sensitive() != enabled:
            button.set_sensitive(enabled)


def draw_connector_marker(self, cr, x, y, value, color):
    cr.new_path()
    cr.set_line_width(1)
    cr.set_source_rgb(*color if value is not None else self.colors["muted"])
    if value is None:
        cr.move_to(x - 2, y)
        cr.line_to(x + 2, y)
        cr.stroke()
    else:
        radius = 4 if value and color == self.colors["activity"] and self.connector_model == "ae9" else 3
        cr.arc(x, y, radius, 0, math.tau)
        (cr.fill if value else cr.stroke)()


def connector_diagnostics(self, snapshot, *, display_text):
    if snapshot.card.key == "zxr":
        if zxr_card.separate_pcms(snapshot.card):
            output, used = zxr5_playback(snapshot, self.switching)
            if output in ("Casque", zxr_card.ACM_DIRECT) and used:
                return tr("ACM headphones · Active audio stream · Connection undetermined")
            return tr("ACM headphones · Connection undetermined")
        return tr("ACM headphones · {connection} · Unknown usage").format(
            connection=zxr_connection_text(snapshot.card))
    now = self.ae9_connector_states(snapshot)
    facts = []
    if now["analog_pcm"][3]:
        if snapshot.simulated and now["front_l"][3]:
            facts.append(tr("Playback on PCM 0 · front RCA"))
        elif now["acm_playback"][3] and now["acm_hp35"][3] is not True:
            facts.append(tr("Playback on PCM 0 · ACM headphones · jack unconfirmed"))
        elif now["front_l"][3] is None and now["acm_playback"][3] is None:
            facts.append(tr("Playback on PCM 0 · physical output unconfirmed"))
    if now["acm_capture"][3]:
        facts.append(tr("Capture on PCM 0 · ACM microphone · shared input"))
    return "\n".join(facts)


def ae9_connector_states(self, snapshot=None, *, selected_output, speaker_layouts):
    snapshot = snapshot or self.snapshot
    card, session = snapshot.card, snapshot.session
    unknown = (None, None, None, None)
    analog = snapshot.ae9_playback_pcm()
    optical = snapshot.ae9_playback_pcm(optical=True)
    route = session.ae9_analog_route if session else None
    applied = selected_output(snapshot)
    mapped = None
    if route and applied in ae9_card.PORTS.values():
        positions = session.ae9_analog_channels
        if positions == ():
            mapped = ()
        elif (positions and set(positions).issubset(
                ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND else
                ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
              and session.channels == (6 if route.profile_name in ae9_card.ACP_SURROUND else 2)
              and card.pcm_endpoint == "pcm0p" and "pcm0p" in card.ae9_running_pcms
              and card.pcm == (session.node_rate, session.channels) and session.node_rate
              and card.pcm_format and session.node_format
              and card.pcm_format.replace("_", "") == session.node_format.replace("_", "")):
            mapped = positions
    elif snapshot.simulated and analog:
        mapped = ae9_card.STEREO_CHANNELS
    requested = card.requested_output
    front = requested == "Enceintes" if requested in ("Enceintes", "Casque") else None
    virtual = ae9_card.active_value(card.settings, "line_virtual")
    direct = ae9_card.active_value(card.settings, "direct")
    rca = (True if applied == "Enceintes" else
           True if applied == "Casque" and virtual is True and direct is False else
           False if applied == "Casque" and (virtual is False or direct is True) else None)
    if route:
        front = rca if applied in ae9_card.PORTS.values() else None
    configuration = ae9_card.active_value(card.settings, "speakers")
    layout = (ae9_card.SURROUND_CHANNELS if direct is True and route
              and route.profile_name in ae9_card.ACP_SURROUND else speaker_layouts.get(configuration, ()))
    phones = ae9_card.jack_presence(card.settings.get("acm_headphones"))
    microphone = ae9_card.jack_presence(card.capture_settings.get("mic_jack"))

    def used(positions):
        return bool(set(positions).intersection(mapped)) if mapped is not None else None

    def speaker_use(positions):
        if rca is False:
            return False
        if rca is True:
            return used(positions)

    def surround_use(positions):
        if applied == "Casque":
            return False
        if applied == "Enceintes" and layout:
            return speaker_use(tuple(position for position in positions if position in layout))

    def measurements(meter, target):
        return meter.levels if target and meter.target == target else None

    def signal(levels):
        return any(math.isfinite(value) for value in levels) if levels else None

    def capture(key, channel=None):
        target = snapshot.capture_meter_target(key)
        levels = measurements(self.meter, target)
        connected = (snapshot.ae9_passive_capture_pcm(key) or
                     target and self.meter.target == target and self.meter.capture_verified)
        if channel is not None and levels is not None:
            levels = levels[channel:channel + 1]
        selected = self.capture_key == key if snapshot.capture_source(key) else None
        return selected, signal(levels), None, True if connected else None

    levels = measurements(self.playback_meter, analog)

    def channel_signal(positions):
        if levels and analog:
            return signal(tuple(value for channel, value in zip(analog.channels, levels)
                                if channel in positions))

    optical_selected = session.default_output == "optique" if session and session.default_output else None
    optical_used = True if optical else None
    if ae9_card.active_value(card.settings, "optical") is False:
        optical_used = False
    if (session and session.optical_node is not None and not session.optical_running
            and ae9_card.active_value(card.settings, "mirror") is False):
        optical_used = False
    mic_capture = capture("mic")
    hp_path = (True if applied == "Casque" and rca is False else False if rca is True else None)
    acm_playback = used(ae9_card.STEREO_CHANNELS) if hp_path is True else hp_path
    hp_used = acm_playback if route and (phones or acm_playback is False) else None
    hp_signal = signal(levels) if hp_used is True else None
    mic_source = snapshot.capture_source("mic")
    mic_used = (True if mic_capture[3] else False if mic_source and mic_source.state in ("idle", "suspended")
                else None) if microphone else None
    return {
        # Selection/readback, meter reading, physical presence, stream usage.
        "front_l": (front, channel_signal(("FL",)) if speaker_use(("FL",)) else None,
                    None, speaker_use(("FL",))),
        "front_r": (front, channel_signal(("FR",)) if speaker_use(("FR",)) else None,
                    None, speaker_use(("FR",))),
        "rear": (None, channel_signal(("RL", "RR")) if surround_use(("RL", "RR")) else None,
                 None, surround_use(("RL", "RR"))),
        "center": (None, channel_signal(("FC", "LFE")) if surround_use(("FC", "LFE")) else None,
                   None, surround_use(("FC", "LFE"))),
        "optical_out": (optical_selected, signal(measurements(self.optical_meter, optical)),
                        None, optical_used),
        "optical_in": capture("optical"),
        "line_l": capture("line", 0),
        "line_r": capture("line", 1),
        "acm_link": unknown,
        "acm_combo": unknown,
        "acm_mic": (mic_capture[0] if microphone and mic_used else None,
                    None, microphone, mic_used),
        "acm_hp35": (hp_path if route and (phones or hp_path is False) else None, hp_signal, phones, hp_used),
        "acm_hp63": unknown,
        "analog_pcm": (None, None, None, bool(mapped) if mapped is not None else True if analog else None),
        "acm_playback": (None, None, None, acm_playback),
        "acm_capture": mic_capture,
    }


def render_connections(self, card, *, gtk, panel, label, artwork, capped_width, ae9_acm_artwork, display_text, drawing_available):
    model = card.key if card else None
    if self.connector_panel is not None and self.connector_model == model:
        return self.connector_panel
    connections = self.connector_panel = panel("Connectique", template=True)
    self.connector_model = model
    self.connector_art = self.update_connectors = None
    self.acm_connector_controls.clear()
    self.acm_panel = None
    if not model:
        connections.append(label(tr("Waiting for a compatible card"), "ob-subtle"))
        return connections
    if model not in CONNECTOR_MAPS:
        self.connector_art = artwork(f"conn-{model}.webp", 1000, 550)
        connections.append(self.connector_art)
        connections.append(label(tr("Jack connection and usage unverified"), "ob-subtle"))
        return connections

    figures = self.connector_art = gtk.Grid(column_homogeneous=True, column_spacing=12)
    if model == "ae9":
        figures.set_column_homogeneous(False)
        figures.set_row_spacing(6)
    figures.set_vexpand(False)
    figures.set_valign(gtk.Align.START)
    figures.set_hexpand(True)
    # Centre the fixed illustration area, including its jack labels,
    # independently of the height changes in the neighbouring meter.
    limit = 590 if model == "ae9" else 420
    connections.append(capped_width(figures, limit, center=True))
    state = {}
    diagrams = []
    filename = {"zxr": ZXR_CONNECTOR_ART, "ae9": AE9_CONNECTOR_ART, "ae7": AE7_CONNECTOR_ART}[model]
    for column, (title, crop, ports) in enumerate(CONNECTOR_MAPS[model]):
        figure = gtk.Box(orientation=V, spacing=5, focusable=True, accessible_role=gtk.AccessibleRole.GROUP)
        figure.add_css_class("connector-figure")
        figure.help_topic = "connectivity"
        title = display_text(title)
        figure.update_property([gtk.AccessibleProperty.LABEL], [title])
        caption = label(title, "ob-value")
        caption.set_xalign(.5)
        figure.append(caption)
        x, y, width, height = crop
        acm_view = model == "ae9" and column == 1
        if acm_view:
            image = ae9_acm_artwork(filename, crop)
        else:
            image = artwork(filename, width, height, (x, y, x + width, y + height))
            if model == "ae9":
                image.set_size_request(218, 180)
        image.set_vexpand(True)
        figure.append(image)
        overlay = None
        if drawing_available:
            overlay = gtk.DrawingArea(can_target=False)
            self.ui_callbacks.draw(overlay, lambda _area, cr, w, h, crop=crop, ports=ports, acm_view=acm_view:
                                  self.draw_connector_jacks(cr, w, h, crop, ports, state, acm=acm_view))
            image.add_overlay(overlay)
        if model == "ae9":
            figure.set_hexpand(column == 1)
        figures.attach(figure, column, 0, 1, 1)
        diagrams.append((figure, overlay, ports))

    last_driver = None

    def update():
        nonlocal last_driver
        snapshot = self.snapshot
        if model == "ae9" or (model == "zxr" and snapshot.card and zxr_card.separate_pcms(snapshot.card)):
            snapshot = self.deferred_snapshot or snapshot
        if self.page != "overview" or not snapshot.card or snapshot.card.key != model:
            return
        zxr5 = model == "zxr" and zxr_card.separate_pcms(snapshot.card)
        if model == "ae9":
            now = self.ae9_connector_states(snapshot)
        elif zxr5:
            now = self.connector_states(model, snapshot)
        else:
            now = self.connector_states(model)
        changed_driver = model == "zxr" and snapshot.card.driver != last_driver
        last_driver = snapshot.card.driver
        if not changed_driver and now == state:
            return
        for figure, overlay, ports in diagrams:
            if not changed_driver and all(state.get(key) == now[key] for key, *_ in ports):
                continue
            readings = []
            for key, name, *_ in ports:
                selected, measured, plugged, used = now[key]
                jack = display_text(JACK_PRESENCE_TEXT[plugged])
                if model == "ae7":
                    readings.append(f"{display_text(name)} · {jack}")
                    continue
                route = tr("Displayed source") if key in CONNECTOR_INPUTS else tr("Selected route")
                unselected = tr("Not selected")
                if (model == "ae9" and key in ("front_l", "front_r")
                        and (not snapshot.session or not snapshot.session.ae9_analog_route)):
                    route = tr("Speakers requested")
                    unselected = tr("Headphones requested")
                elif model == "ae9" and key == "optical_out":
                    route = tr("Default output")
                selection = route if selected else tr("Unknown selection") if selected is None else unselected
                signal = tr("Signal observed") if measured else tr("Unknown signal") if measured is None else tr("Silence measured")
                if zxr5 and key in ("phones", "front_l", "front_r"):
                    status = (tr("Active audio stream · Connection undetermined") if used else
                              tr("Connection undetermined"))
                    if selected and not used:
                        usage = tr("No active stream") if used is False else tr("Unknown usage")
                        status = f"{status} · {usage}"
                    readings.append(f"{display_text(name)} · {selection} · {status} · {signal}")
                    continue
                usage = (tr("Stream mapped to this port") if model == "ae9" and used else
                         tr("Used by a stream") if used else tr("Unknown usage") if used is None else tr("Unused"))
                if (model == "ae9" and key == "optical_out" and used is None
                        and ae9_card.active_value(snapshot.card.settings, "mirror") is True):
                    usage = tr("Mirroring requested · signal not measured")
                readings.append(f"{display_text(name)} · {selection} · {signal} · {jack} · {usage}")
            description = "\n".join(readings)
            figure.set_tooltip_text(description)
            figure.update_property([gtk.AccessibleProperty.DESCRIPTION], [description])
            # Cairo only paints jack presence and use. Signal changes still
            # update the accessible description and the independent meter.
            if overlay is not None and any(key not in state or state[key][2:] != now[key][2:]
                                           for key, *_ in ports):
                overlay.queue_draw()
        state.update(now)

    self.update_connectors = update
    if model == "ae9":
        self.acm_panel = self.render_acm_controls()
    return connections


def render_acm_controls(self, *, panel):
    controls = panel(tr("ACM settings"), template=True)
    if self.snapshot.card.key == "zxr":
        controls.append(self.live_stat(tr("ACM jack detection"), lambda snap:
            zxr_connection_text(snap.card)))
        controls.append(self.live_stat(tr("ACM 600 Ω relay · requested state"), lambda snap:
            (tr("Enabled") if gain.value else tr("Disabled"))
            if (gain := snap.card.settings.get("acm_gain")) and type(gain.value) is bool
            else tr("Not observed")))
        controls.append(self.live_stat(tr("ACM applied gain"), lambda snap:
            {"Low": tr("Low"), "High": tr("High")}.get(gain.value, tr("Not observed"))
            if (gain := snap.card.settings.get("acm_gain_applied")) else tr("Not observed")))
        return controls
    for key, title in (("acm_display", tr("ACM display")),
                       ("acm_auto", tr("ACM automatic switching")),
                       ("line_virtual", tr("Headphone virtualization on RCA"))):
        face = box(H, 8)
        caption = label(title)
        caption.set_hexpand(True)
        face.append(caption)
        track = box(H, 0, "capture-switch")
        track.set_valign(Gtk.Align.CENTER)
        track.set_hexpand(False)
        thumb = box(H, 0, "capture-switch-thumb")
        thumb.set_valign(Gtk.Align.CENTER)
        thumb.set_hexpand(True)
        track.append(thumb)
        face.append(track)
        button = Gtk.Button(child=face)
        button.add_css_class("capture-effect")
        button.set_name(f"audio-control-connector-{key}")
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        button.acm_value = None

        def changed(widget, key=key):
            if self.page != "overview" or not widget.get_sensitive():
                return
            value = ae9_card.active_value(self.snapshot.card.settings, key)
            if type(value) is bool:
                self.request_setting(key, not value)

        self.ui_callbacks.connect(button, "clicked", changed)
        self.acm_connector_controls[key] = (button, track)
        controls.append(button)
    return controls


def draw_connector_jacks(self, cr, width, height, crop, ports, states, *, acm=False, display_text):
    cr.select_font_face("Noto Sans")
    cr.set_font_size(11)
    if acm:
        self.draw_ae9_acm_jacks(cr, width, height, crop, ports, states)
        return
    x, y, art_width, art_height = crop
    scale = min(width / art_width, height / art_height)
    if not scale:
        return
    left, top = (width - art_width * scale) / 2, (height - art_height * scale) / 2

    for key, title, px, py, rim in ports:
        cx, cy = left + (px - x) * scale, top + (py - y) * scale
        rim *= scale
        _, _, plugged, used = states.get(key, (None, None, None, None))
        if title.startswith("TOSLINK "):
            title = title.replace("TOSLINK ", "Opt. ", 1)
        title = display_text(title)
        label_width = 13 + cr.text_extents(title).width
        offset = rim + 11
        right = cx + offset + label_width + 1 <= width
        end = cx + offset if right else cx - offset
        start = end if right else end - label_width
        if start >= 1:
            cr.new_path()
            cr.set_source_rgb(*self.colors["muted"])
            cr.move_to(cx + rim if right else cx - rim, cy)
            cr.line_to(end, cy)
            cr.set_line_width(1)
            cr.stroke()
            cr.set_source_rgb(*self.colors["text"])
            cr.move_to(start + 13, cy + 4)
            cr.show_text(title)

        if self.connector_model == "ae7":
            marker = start + 5 if start >= 1 else cx + rim + 12
            self.draw_connector_marker(cr, marker, cy, plugged, self.colors["accent"])
            continue
        if self.connector_model == "zxr":
            # Reuse the usage slot beside the label, clear of the metal rim.
            marker = start + 5 if start >= 1 else cx + rim + 12
            color = self.colors["activity" if plugged is True else "blue"] if used else self.colors["muted"]
            if used:
                cr.new_path()
                cr.set_source_rgba(*color, .22)
                cr.arc(marker, cy, 6, 0, math.tau)
                cr.fill()
            self.draw_connector_marker(cr, marker, cy, used, color)
            continue
        if start >= 1:
            self.draw_connector_marker(cr, start + 5, cy, used, self.colors["activity"])
        self.draw_connector_marker(cr, cx - rim - 4 if right else cx + rim + 4, cy,
                                   plugged, self.colors["accent"])


def draw_ae9_acm_jacks(self, cr, width, height, crop, ports, states, *, display_text):
    x, y, art_width, art_height = crop
    bounds = ae9_acm_bounds(width, height, art_width, art_height)
    for (start, end), (left, top, w, h) in zip(
            ((0, AE9_ACM_FRONT_HEIGHT), (AE9_ACM_FRONT_HEIGHT, art_height)), bounds):
        if not w or not h:
            continue
        split_ports = tuple(port for port in ports if start <= port[3] - y < end)
        sx, sy = w / art_width, h / (end - start)
        centers = tuple(left + (port[2] - x) * sx for port in split_ports)
        labels = ae9_acm_labels(cr, width, centers, (display_text(p[1]) for p in split_ports))
        bottom = top + h
        for (key, _, _, py, rim), cx, (label_x, size, lines) in zip(split_ports, centers, labels):
            marker_y = top + (py - y - start + rim) * sy + 5
            label_center = label_x + size / 2
            _, _, plugged, used = states.get(key, (None, None, None, None))
            cr.new_path()
            cr.set_line_width(1)
            cr.set_source_rgb(*self.colors["muted"])
            cr.move_to(cx, marker_y + 4)
            cr.line_to(cx, bottom + 3)
            cr.line_to(label_center, bottom + 15)
            cr.stroke()
            cr.set_source_rgb(*self.colors["panel"])
            cr.arc(cx, marker_y, 4.5, 0, math.tau)
            cr.fill()
            self.draw_connector_marker(cr, cx, marker_y, plugged, self.colors["accent"])
            self.draw_connector_marker(cr, label_x + 5, bottom + 22, used, self.colors["activity"])
            cr.set_source_rgb(*self.colors["text"])
            for index, line in enumerate(lines):
                cr.move_to(label_x + 12, bottom + 26 + 13 * index)
                cr.show_text(line)
