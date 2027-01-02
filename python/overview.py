# SPDX-License-Identifier: GPL-2.0-only
"""Open Blaster GTK4 audio workspace."""
import argparse
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
import logging
import math
from pathlib import Path
import shutil
import signal
import sys
import time
from threading import Event, current_thread

from launcher import APP_VERSION

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
try:
    gi.require_foreign("cairo")
except ImportError:
    DRAWING_AVAILABLE = False
else:
    DRAWING_AVAILABLE = True
# PyGObject loads these namespaces dynamically from the installed typelibs.
from gi.repository import Gdk, Gio, GLib, GLibUnix, Gtk, Pango  # pyright: ignore[reportAttributeAccessIssue]

from appearance import Appearance, THEMES, set_svg
import i18n
import preferences
from ui.navigation import NAV_PAGES


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets/runtime"
SCOUT_MODIFIERS = {
    "Ctrl + Alt": Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK,
    "Alt + Maj": Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SHIFT_MASK,
    "Ctrl + Maj": Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
}
SCOUT_KEYS = tuple("SJLM1234")
METER_INTERVALS = {"fluid": 125_000, "balanced": 250_000, "eco": 500_000}


def read_application_preferences(path):
    return preferences.read_preferences(path, themes=THEMES, meter_rates=METER_INTERVALS,
        pages=NAV_PAGES.values(), scout_modifiers=SCOUT_MODIFIERS, scout_keys=SCOUT_KEYS)


from PIL import Image

import audio
from pipewire_native import require_pipewire
from commands import CommandController, LIVE_SETTINGS, command_state, drain_worker
from cards import ae9 as ae9_card, common
import help_text
from i18n import gettext_text as tr, ngettext_text as _n, pgettext_text as _p
import rate_preferences as rates
import sbx_profiles
import peq
from recording_meter import MeterDisplay, RecordingMeter, dbfs
from signal_path import SignalPathDiagram
from ui import connections as ui_connections, overview_page as ui_overview
from ui.connections import (
    ZXR_CONNECTOR_ART, AE9_CONNECTOR_ART, AE7_CONNECTOR_ART, CONNECTOR_MAPS, CONNECTOR_INPUTS,
    JACK_PRESENCE_TEXT, AE9_ACM_FRONT_HEIGHT, AE9_ACM_LABEL_BAND, AE9_CONNECTORS_WIDE,
    ae9_acm_bounds, ae9_acm_labels, zxr_acm_jack_presence,
)
from ui import footer as ui_footer, identity as ui_identity, layout as ui_layout, navigation as ui_navigation
from ui.widgets import UiCallbacks, box, label, playback_heading, playback_icon
from ui.text import display_text, RATE_SAVE_ERROR, zxr_pcm0_view
from ui.channel_plan import ChannelPlan, SPEAKER_NAMES, SPEAKER_POSITIONS, SPEAKER_LAYOUTS
from ui import playback as ui_playback
from ui import capture as ui_capture, recording_page as ui_recording
from ui import mixer as ui_mixer, level_controls as ui_levels
from ui import equalizer as ui_equalizer, peq_editor as ui_peq_editor
from ui import sbx as ui_sbx, scout as ui_scout
from ui import diagnostic as ui_diagnostic
from audio_core.graph import RouteHistory
from ui import settings as ui_settings
from ui import help_page as ui_help
from ui.layout import Layout, NAV_COMPACT_BELOW, NAV_COMPACT_WIDTH


LOG = logging.getLogger("open_blaster")
MINIMUM_DRIVER_TEXT = ".".join(map(str, common.MINIMUM_DRIVER))
H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL
PATH_OUTPUTS = {"analog": "analogique", "optical": "optique"}
CAPTURE_LABELS = {"mic": "Microphone", "what_u_hear": "What U Hear",
                  "line": "Entrée ligne RCA", "optical": "Entrée optique"}
FADER_INTERVAL_MS = 60
LINK_NOTICE_NS = 10 * 10**9
# Cinnamon can deliver successive allocations a little more than 33 ms apart
# during a continuous drag. Resume on the first frame after this quiet period.
RESIZE_QUIET_US = 40_000
LIVE_CAPTURE_SETTINGS = frozenset(("mic_gain", "capture_bits", "mic_eq", "morph",
                                   "voice", "echo", "noise", "smart"))


def panel(title, *, template=False):
    if template:
        from ui.components.panel import ObPanel

        return ObPanel(display_text(title))
    widget = box(V, 10, "ob-card", "overview-panel")
    widget.append(label(display_text(title), "ob-heading"))
    return widget


def column_flow(count):
    return Gtk.FlowBox(min_children_per_line=1, max_children_per_line=count,
                       homogeneous=True, column_spacing=8, row_spacing=8,
                       selection_mode=Gtk.SelectionMode.NONE)


def select_face(text):
    face = box(H, 8)
    value = label(text)
    value.set_hexpand(True)
    face.append(value)
    face.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
    return face


def scout_dial(active):
    return ui_scout.scout_dial(active, drawing_available=DRAWING_AVAILABLE, set_svg=set_svg)


@lru_cache(maxsize=16)
def texture(name, width, height, crop=None):
    with Image.open(ASSETS / name) as original:
        rgba = (original.crop(crop) if crop else original).convert("RGBA")
    rgba.thumbnail((width, height), Image.Resampling.LANCZOS)
    stride = rgba.width * 4
    return Gdk.MemoryTexture.new(
        rgba.width, rgba.height, Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(rgba.tobytes()), stride,
    )


@lru_cache(maxsize=32)
def installed_application_icon(desktop_id, title):
    desktop = desktop_id.removesuffix(".desktop") + ".desktop" if desktop_id else None
    applications = Gio.AppInfo.get_all()
    matches = ([app for app in applications if app.get_id() == desktop] if desktop else
               [app for app in applications if app.get_display_name().casefold() == title.casefold()])
    if len(matches) == 1:
        return matches[0].get_icon()


def usable_application_icon(icon, theme):
    if isinstance(icon, Gio.ThemedIcon):
        return any(theme.has_icon(name) for name in icon.get_names())
    if not isinstance(icon, Gio.FileIcon) or not (filename := icon.get_file().get_path()):
        return False
    path = Path(filename)
    if not path.is_absolute() or ".." in path.parts:
        return False
    for data in (GLib.get_user_data_dir(), *GLib.get_system_data_dirs()):
        for directory in ("icons", "pixmaps"):
            root = Path(data) / directory
            if not path.is_relative_to(root):
                continue
            try:
                resolved = path.resolve(strict=True)
                return resolved.is_relative_to(root.resolve(strict=True)) and resolved.is_file()
            except (OSError, RuntimeError):
                return False
    return False


def displayed_playback_applications(session):
    if session is None:
        return ()
    if session.applications:
        return tuple(entry for entry in session.applications if not entry.system_sound)
    return tuple(audio.PlaybackApplication(title, route, None, None) for title, route in session.streams)


def application_image(entry, size):
    image = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
    theme = Gtk.IconTheme.get_for_display(image.get_display())
    if entry.icon_name and "/" not in entry.icon_name and theme.has_icon(entry.icon_name):
        image.set_from_icon_name(entry.icon_name)
    else:
        icon = installed_application_icon(entry.desktop_id, entry.title)
        if usable_application_icon(icon, theme):
            image.set_from_gicon(icon)
        elif not icon and not entry.desktop_id:
            # Only theme names. Never interpret a stream title as a filename.
            name = entry.title.casefold()
            if name and "/" not in name and theme.has_icon(name):
                image.set_from_icon_name(name)
    image.set_pixel_size(size)
    image.set_valign(Gtk.Align.CENTER)
    return image


def picture(name, width, height, crop=None):
    try:
        artwork = texture(name, width, height, crop)
    except OSError as error:
        print(f"Illustration indisponible ({name}): {error}", file=sys.stderr)
        return label(tr("Illustration unavailable"), "ob-subtle")
    widget = Gtk.Picture.new_for_paintable(artwork)
    widget.set_content_fit(Gtk.ContentFit.CONTAIN)
    widget.set_size_request(min(width, 188), height)
    return widget

def capped_width(child, limit, *, center=False):
    """Apply the width cap during allocation, without feeding old margins into the next frame."""
    def position(container, _child, allocation):
        width = container.get_width()
        allocation.width = min(width, limit)
        allocation.x = (width - allocation.width) // 2 if center else 0
        allocation.y = 0
        allocation.height = container.get_height()
        return True

    frame = Gtk.Overlay()
    frame.add_overlay(child)
    frame.set_measure_overlay(child, True)
    frame.connect("get-child-position", position)
    return frame


def artwork(name, width, height, crop=None):
    # The illustration is contained by its allocation. Its intrinsic size
    # must not determine a column's width or cause horizontal scrolling.
    frame = Gtk.Overlay()
    frame.set_child(Gtk.Box())
    art = picture(name, width, height, crop)
    art.set_size_request(-1, -1)
    frame.add_overlay(art)
    return frame


def ae9_acm_artwork(name, crop):
    return ui_connections.ae9_acm_artwork(name, crop, picture=picture, gtk=Gtk)


def stat(title, value, *, translate_title=True):
    item = box(V, 4)
    item.append(label(display_text(title) if translate_title else title, "ob-subtle"))
    item.append(label(value, "ob-value"))
    return item


def decimal_text(value):
    return f"{value:g}".replace(".", _p("decimal separator", "."))


def rate_text(rate):
    return tr("{} kHz").format(decimal_text(rate / 1000))


def playback_clock_text(snapshot):
    clock = snapshot.session.graph_clock if snapshot.session else None
    if not clock:
        return tr("PipeWire clock unconfirmed.")
    if clock.forced_rate:
        return tr("Forced rate · {rate}").format(rate=rate_text(clock.forced_rate))
    return tr("Auto · No forced rate")


def playback_pcm_name(card):
    if card and card.pcm_confirmed and card.pcm and card.pcm_endpoint:
        return f"PCM {card.pcm_endpoint[3:-1]}"
    return "PCM"


def playback_pcm_rate(snapshot):
    card = snapshot.card
    if not card or not card.pcm_confirmed:
        return tr("PCM unconfirmed")
    if card.pcm:
        return rate_text(card.pcm[0])
    return tr("PCM idle") if card.pcm_released else tr("No PCM format observed")


def pcm_text(pcm):
    if pcm is None:
        return tr("No PCM format observed")
    rate, channels = pcm
    count = _n("{count} channel", "{count} channels", channels).format(count=channels)
    return f"{rate_text(rate)} · {count}"


@dataclass(frozen=True)
class ProcessingView:
    reported: str | None
    requested: str | None
    zxr: bool
    ae9: bool = False

    @classmethod
    def from_card(cls, card):
        return cls(audio.processing_mode(card),
                   audio.ae9_processing_selection(card) if card and card.key == "ae9" else audio.requested_processing(card),
                   bool(card and card.key == "zxr"), bool(card and card.key == "ae9"))

    def shows_effect_mode(self, mode):
        # Suspend effect controls even while the PCM is reopening.
        return self.reported == mode or ((self.zxr or self.ae9) and self.requested == mode)

    def selectable(self, supported):
        return tuple(mode for mode in supported if mode != self.reported or mode != self.requested)


def selected_output(snapshot):
    card, session = snapshot.card, snapshot.session
    if audio.direct_pcm1(snapshot):
        return session.playback_route.output
    if not card:
        return "Non confirmée"
    if card.key == "ae9":
        if snapshot.simulated and card.output in ("Casque", "Enceintes") and snapshot.ae9_playback_pcm():
            return card.output
        route = session.ae9_analog_route if session else None
        if route and snapshot.ae9_observation_ready():
            return route.output if route.output == card.requested_output else "Bascule en cours"
        return "Non confirmée"
    if card.key == "zxr":
        if observed := zxr_pcm0_view(snapshot):
            return observed.output
        if audio.uses_pcm1(snapshot):
            return "PCM 1 · sortie non confirmée"
        route = session.playback_route if session else None
        if route and route.profile_name and audio.zxr_processed_output(card):
            return route.output if route.output == card.requested_output else "Bascule en cours"
        return f"{card.requested_output} · consigne ALSA" if card.requested_output else "Non confirmée"
    if card.key == "ae7" and session and session.playback_route:
        if card.output and card.output != session.playback_route.output:
            return "Bascule en cours"
    return card.output or "Non confirmée"


def audio_configuration(snapshot):
    if audio.direct_pcm1(snapshot):
        return tr("Stereo 2.0 · PCM 1")
    card, session = snapshot.card, snapshot.session
    channels = card.pcm[1] if card and card.pcm else (session.channels if session else None)
    stream = tr("Stereo") if channels == 2 else (_n("{count} channel", "{count} channels", channels).format(count=channels) if channels else None)
    if card and selected_output(snapshot) == "Enceintes" and (card.processing or "").startswith("DSP"):
        speakers = card.settings.get("speakers")
        if speakers:
            return tr("Speakers {layout} · {stream}").format(layout=speakers.value, stream=stream) if stream else tr("Speakers {layout}").format(layout=speakers.value)
    return stream or tr("Not confirmed")


def playback_format(card):
    if not card:
        return pcm_text(None)
    pcm = pcm_text(card.pcm)
    return f"{pcm} · {card.pcm_format}" if card.pcm_format else pcm


def watch_x11_configure(surface, prepare):
    """Prepare responsive styles before GTK's style pass on X11.

    GDK publishes the new surface width in the layout phase, after GTK has
    already resolved CSS for that frame. Observe ConfigureNotify only for
    our toplevel. Never consume an event or retain its borrowed pointer.
    """
    display = surface.get_display()
    if display.__gtype__.name != "GdkX11Display":
        return 0
    import ctypes as c
    try:
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11
    except (ImportError, ValueError):
        return 0

    if not isinstance(surface, GdkX11.X11Surface):
        return 0

    class Configure(c.Structure):
        # Xlib.h XConfigureEvent through height, using the native ABI.
        _fields_ = [
            ("type", c.c_int), ("serial", c.c_ulong), ("send_event", c.c_int),
            ("display", c.c_void_p), ("event", c.c_ulong), ("window", c.c_ulong),
            ("x", c.c_int), ("y", c.c_int), ("width", c.c_int), ("height", c.c_int),
        ]

    xid = surface.get_xid()
    last_size = surface.get_width(), surface.get_height()

    def xevent(_display, pointer):
        nonlocal last_size
        if pointer and c.c_int.from_address(pointer).value == 22:  # ConfigureNotify
            event = Configure.from_address(pointer)
            if event.window == xid and event.width > 0 and event.height > 0:
                scale = surface.get_scale_factor()
                size = event.width // scale, event.height // scale
                # Several configurations can arrive before a single GTK layout,
                # including a return to the original size. Ignore moves only.
                if min(size) > 0 and size != last_size:
                    last_size = size
                    prepare(*size)
        return False

    return display.connect("xevent", xevent)


def nav_tooltip(button, text):
    ui_navigation.nav_tooltip(button, text, DRAWING_AVAILABLE)


def sidebar(navigate, nav_buttons, captions, callbacks=None):
    from ui.components.navigation import ObNavigation

    logo = picture(ROOT / "assets/icons/open-blaster-128.png", 50, 50)
    return ObNavigation(navigate, nav_buttons, captions, logo, display_text, nav_tooltip, callbacks)


class Overview(Gtk.ApplicationWindow):
    # Compatibility aliases; command state is stored only in the controller.
    audio_writer = command_state("audio_writer")
    worker = command_state("worker")
    pending = command_state("pending")
    level_intents = command_state("level_intents")
    active_level = command_state("active_level")
    request_level = command_state("request_level")
    level_event_snapshot = command_state("level_event_snapshot")
    level_readback = command_state("level_readback")
    request = command_state("request")
    writing = command_state("writing")
    switching = command_state("switching")
    output_pending = command_state("output_pending")
    processing_request = command_state("processing_request")
    processing_feedback = command_state("processing_feedback")
    write_message = command_state("write_message")
    rate_authorization = command_state("rate_authorization")

    def __init__(self, app, demonstrated, size):
        from ui.resources import register

        register()
        super().__init__(application=app, title="Open Blaster")
        self.ui_callbacks = UiCallbacks()
        self.dialogs = set()
        self.output_revision = 0
        self._closed = False
        try:
            self.initialize(demonstrated, size)
            self.ui_callbacks.connect(app, "window-removed", self.application_window_removed)
        except BaseException:
            self.abort_initialization()
            raise

    def initialize(self, demonstrated, size):
        self.set_default_size(*size)
        self.snapshot = None
        self.route_history = RouteHistory()
        self.link_reading = self.link_notice = None
        self.logged_audio_state = None
        self.logged_capture_state = None
        self.page = "overview"
        self.help_entries = {}
        self.help_search = self.help_filter = None
        self.nav_buttons = {}
        self.nav_captions = []
        self.preferences_file = Path(GLib.get_user_config_dir()) / "open-blaster" / "preferences.json"
        self.demonstrated = demonstrated
        self.preferences = {} if demonstrated else self.load_preferences()
        self.preferences_writable = not demonstrated
        self.sbx_profile_choice = None
        i18n.configure(self.preferences.get("language", "system"))
        self.appearance = Appearance(self, self.preferences.get("theme", "system"))
        self.rate_startup_pending = not demonstrated
        self.rate_core = self.rate_draft = None
        self.zxr_auto_return = None
        self.rate_preview = None
        self.rate_control_target = None
        self.system_animations = Gtk.Settings.get_default().get_property("gtk-enable-animations")
        self.setting_widgets = []
        self.capture_key = "mic"
        self.zxr_capture_expanded = False
        self.capture_widgets = []
        self.capture_source_buttons = {}
        self.path_buttons = {}
        self.detail_grids = []
        self.panel_layout_pending = False
        self.overview_details_pending = False
        self.mixer_strips = ()
        self.mixer_instruments = []
        self.level_timers = {}
        self.level_observations = {}
        self.volume_observation = None
        self.master_mixer_scale = None
        self.level_drag = None
        self.deferred_snapshot = None
        self.command_focus = None
        self.follow_capture = True
        self.capture_preference_card = None
        self.selected_mix_card = None
        self.capture_paused = False
        self.live_updates = []
        self.last_capture = {}
        self.capture_history_paths = None
        self.meter_widgets = None
        self.optical_display = self.optical_caption = self.optical_plan = None
        self.playback_widgets = []
        self.capture_summaries = []
        self.update_connectors = None
        self.connector_panel = self.connector_art = self.connector_model = None
        self.acm_connector_controls = {}
        self.acm_panel = None
        self.context_panels = ()
        self.scout_keycode = None
        self.capture_waiting = False
        self.capture_monitor_target = None
        self.capture_retry_at = 0
        self.resize_surface = None
        self.configure_handler = 0
        self.resize_layout_handler = 0
        self.resize_geometry = None
        self.resize_animation_at = None
        self.pending_meter_presentations = set()
        self.meter = RecordingMeter(self.meter_changed)
        self.optical_meter = RecordingMeter(self.optical_meter_changed)
        self.sample_optical = self.ready_optical = None
        self.playback_meter = RecordingMeter(self.playback_meter_changed)
        self.apply_preferences()
        self.path_view = "analog"
        self.path_panel = self.path_diagram = self.path_update = self.path_status = None
        self.identity_state = None
        self.identity_art_model = None
        self.analog_parts = None
        self.channel_plan = None
        self.channel_selection = "FL"
        self.test_notice = None
        self.test_banner = None
        self.dismissed_test = None
        self.test_notice_timer = 0
        self.test_active = None
        self.test_cancel = None
        self.listen_cancel = None
        self.listen_mode = None
        self.test_timer = 0
        self.balance = {}
        self.balance_controls = None
        self.eq_chart = None
        self.eq_scales = []
        self.layout = None
        self.layout_size = None
        self.frame_layout_geometry = None
        self.observation_date_widgets = None
        self.commands = CommandController(demonstrated)
        self.refresh_id = 0
        self.sample_target = self.ready_target = None
        self.target_observation = None
        self.dragging = False
        self.drag_target = self.volume_target = None
        self.volume_timer = 0
        self.volume_sent = None
        self.syncing_volume = False

        from ui.frame import install_frame

        install_frame(self)
        self.set_typography(size[0])
        self.navigation.set_child(sidebar(self.show_page, self.nav_buttons, self.nav_captions, self.ui_callbacks))
        self.ui_callbacks.connect(self.navigation.get_vadjustment(), "changed", self.navigation_bounds_changed)
        self.sync_navigation()
        self.build_footer()

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.ui_callbacks.connect(keys, "key-pressed", self.cancel_key)
        self.ui_callbacks.connect(keys, "key-pressed", self.scout_key_pressed)
        self.ui_callbacks.connect(keys, "key-pressed", self.help_key_pressed)
        self.ui_callbacks.connect(keys, "key-released", self.scout_key_released)
        self.add_controller(keys)
        self.ui_callbacks.connect(self, "notify::is-active", self.scout_focus_changed)
        self.ui_callbacks.connect(self, "close-request", self.close_overview)
        self.ui_callbacks.connect(self, "map", self.watch_resize_animations)
        self.ui_callbacks.connect(self, "unmap", self.unwatch_resize_animations)
        self.layout_tick = 0
        self.radar = None
        self.presentation_suspended = False
        self.ui_callbacks.connect(self.scroll.get_vadjustment(), "value-changed", self.sync_path_visibility)
        if demonstrated:
            self.render(audio.demo())
        else:
            self.render(audio.Snapshot(None, tr("Looking for a Creative sound card…")))
            self.refresh()
            self.refresh_id = GLib.timeout_add(200, self.refresh)
            action = Gio.SimpleAction.new("refresh", None)
            self.ui_callbacks.connect(action, "activate", lambda *_: self.refresh(force=True))
            self.add_action(action)
        self.apply_layout(Layout.for_window(size[0]))
        if self.preferences.get("startup") == "last":
            last = self.preferences.get("last_page")
            if last in self.nav_buttons and last != "settings":
                self.show_page(last)

    def abort_initialization(self):
        """Release only resources acquired before window construction failed."""
        self._closed = True
        if hasattr(self, "commands"):
            self.audio_writer.stop_admission()
            pending, self.pending = self.pending, None
            worker, self.worker = self.worker, None
            drain_worker(worker, pending, self.audio_writer, self.get_application)
        if getattr(self, "refresh_id", 0):
            GLib.source_remove(self.refresh_id)
            self.refresh_id = 0
        for name in ("meter", "optical_meter", "playback_meter"):
            if (meter := getattr(self, name, None)) is not None:
                meter.close()
        self.release_presentation()
        super().destroy()

    def release_presentation(self):
        """Release both native registrations and Python-owned page bindings."""
        self.ui_callbacks.close()
        for name in (*self.PANEL_BINDINGS, "panel_bindings"):
            if (bindings := getattr(self, name, None)) is not None:
                bindings.clear()
        self.update_connectors = self.path_update = None

    def close(self):
        # GTK ignores close() on an unpresented window. Explicit closure
        # must also release an application window that has not been mapped.
        if self.get_visible():
            super().close()
        else:
            self.destroy()

    def destroy(self):
        self.close_overview()
        super().destroy()

    def application_window_removed(self, application, window):
        if window is self:
            self.close_overview(application=application)

    def close_overview(self, *_, application=None):
        if self._closed:
            return False
        self._closed = True
        self.stop_listen()
        self.audio_writer.stop_admission()
        self.clear_help()
        self.cancel_rate_preview()
        self.cancel_dialogs()
        self.discard_volume()
        self.discard_balance()
        self.output_pending = None
        self.request = self.request_level = self.active_level = None
        self.level_event_snapshot = self.level_readback = None
        self.level_intents.clear()
        self.cancel_capture()
        self.level_drag = self.deferred_snapshot = None
        self.meter.close()
        self.optical_meter.close()
        self.playback_meter.close()
        self.stop_channel_test()
        self.set_test_notice(None)
        if self.refresh_id:
            GLib.source_remove(self.refresh_id)
            self.refresh_id = 0
        worker, self.worker = self.worker, None
        pending, self.pending = self.pending, None
        get_application = self.get_application if application is None else lambda: application
        drain_worker(worker, pending, self.audio_writer, get_application)
        # The unmap handler is among the registrations about to be released.
        self.unwatch_resize_animations()
        self.release_presentation()
        return False

    def cancel_dialogs(self):
        pending, self.dialogs = self.dialogs, set()
        for token in pending:
            token.cancel()

    def choose_dialog(self, dialog, callback):
        token = Gio.Cancellable()
        self.dialogs.add(token)

        def finished(dialog, result):
            self.dialogs.discard(token)
            if self._closed:
                try:
                    dialog.choose_finish(result)
                except GLib.Error:
                    pass
                return
            callback(dialog, result)

        dialog.choose(self, token, finished)

    def start_worker(self, operation, *args, **kwargs):
        self.commands.start_worker(self, operation, *args, **kwargs)

    def dispatch_result(self, future):
        self.commands.publish_if_open(self.deliver_result, future)

    def deliver_result(self, future):
        if future is self.pending:
            self.refreshed(future)

    def refresh(self, *, force=False):
        return self.commands.refresh(self, force=force)

    def level_gesture_active(self):
        return bool(self.dragging or self.level_drag)

    def report_playback(self, snapshot):
        self.commands.publish_if_open(self.playback_progress, snapshot, self.pending)

    def playback_progress(self, snapshot, pending):
        if (pending is self.pending and not self.output_pending and self.worker and self.writing and self.switching
                and snapshot.card is not None and snapshot.session is not None):
            self.render(snapshot, intermediate=True)
        return GLib.SOURCE_REMOVE

    def refreshed(self, future):
        previous_message = self.write_message
        completed = self.commands.take_result(future, self.test_cancel)
        if completed is None:
            return GLib.SOURCE_REMOVE
        snapshot, processing, finished_write, active_level, finished_test = completed
        observed = snapshot
        if self.rate_authorization:
            if (self.rate_authorization == snapshot.playback_target()
                    and (self.write_message in (None, audio.RATE_AWAITING_PCM)
                         or self.write_message.startswith(audio.RATE_PCM_INCOMPLETE))):
                self.rate_control_target = self.rate_authorization
            self.rate_authorization = None
        if finished_write and self.listen_cancel is not None:
            self.listen_cancel = self.listen_mode = None
        test_result = None
        if finished_test is not None:
            cancelled = finished_test.is_set()
            self.test_cancel = None
            self.test_active = None
            if snapshot.card and snapshot.status != audio.CARD_LOST:
                if self.page == "playback" and finished_test is not self.dismissed_test:
                    test_result = self.write_message or (tr("Test stopped.") if cancelled else tr("Test sent to player."))
                    test_target = self.sample_target
                self.write_message = previous_message
            self.dismissed_test = None
        if (self.write_message and snapshot.card
                and (processing or isinstance(self.write_message, audio.PlaybackContinued))):
            self.processing_feedback = self.processing_context(snapshot)
        self.commands.reconcile_level(snapshot, active_level, self.deferred_snapshot or self.snapshot)
        if self.volume_target or self.level_timers or self.level_drag is not None:
            if (snapshot.playback_target() != self.snapshot.playback_target()
                    or audio.optical_target(snapshot) != audio.optical_target(self.snapshot)):
                self.discard_volume()
                self.cancel_capture()
                self.deferred_snapshot = None
        # A second distinct observation is still required to confirm a target.
        # Once confirmed, an identical background sample needs no GTK updates.
        if (not finished_write and snapshot == self.snapshot
                and (snapshot is self.snapshot or self.ready_target == self.sample_target
                     and self.ready_optical == self.sample_optical)
                and not (self.request or self.dragging or self.level_drag or self.level_intents
                         or self.deferred_snapshot or self.rate_startup_pending)):
            # A reader may have exited since the preceding identical sample.
            if self.capture_waiting and not self.meter.retiring and snapshot is not self.snapshot:
                self.sync_capture_meter(snapshot)
            # The ZxR node inventory deliberately does not participate in Snapshot equality.
            current = self.route_history.current
            if current and snapshot.session and snapshot.session.zxr_playback_nodes != current.inventory:
                self.route_history.observe(snapshot)
                if self.page == "diagnostic":
                    for update in self.live_updates:
                        update(snapshot)
            snapshot = self.snapshot
        else:
            self.render(snapshot)
        self.follow_links(observed)
        if test_result:
            self.set_test_notice(test_result, target=test_target)
            self.sync_channel_plan()
        if snapshot.card and snapshot.card.key == "zxr":
            self.restore_zxr_rate(snapshot)
        elif (self.rate_startup_pending and self.snapshot is snapshot and self.ready_target
                and self.ready_target == snapshot.playback_target()
                and snapshot.session and snapshot.session.graph_clock):
            self.rate_startup_pending = False
            plan = audio.startup_rate_plan(snapshot, self.rate_preference(snapshot))
            if plan:
                self.show_rate_plan(snapshot, plan, tr("Saved startup rate"))
        if self.request is None:
            focus, self.command_focus = self.command_focus, None
            if focus and focus[0] == self.page and not self.get_focus():
                controls = [widget for widget, _ in (*self.capture_widgets, *self.setting_widgets)]
                for widget in (*controls, *self.mode_buttons.values(), self.scale, self.mute):
                    if widget.is_sensitive() and widget.get_name() == focus[1]:
                        widget.grab_focus()
                        break
        self.start_request()
        return GLib.SOURCE_REMOVE

    def build_footer(self):
        ui_footer.build_footer(self, display_text=display_text)

    def mute_button(self, action, scope, *, context=None):
        button = Gtk.Button(child=Gtk.Image(), valign=Gtk.Align.CENTER)
        button.add_css_class("mute-icon-button")
        button._mute_context = context
        self.ui_callbacks.connect(button, "clicked", action)
        self.set_mute_icon(button, None, scope)
        return button

    @staticmethod
    def set_mute_icon(button, muted, scope):
        state = muted, scope
        if getattr(button, "_mute_state", None) == state:
            return
        button._mute_state = state
        capture = scope == "entrée"
        icon = ("microphone-sensitivity-muted-symbolic" if muted else "audio-input-microphone-symbolic") if capture else (
            "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic")
        button.get_child().set_from_icon_name(icon)
        (button.add_css_class if muted else button.remove_css_class)("capture-muted")
        scope = tr("input") if capture else tr("output") if scope == "sortie" else scope
        text = tr("Unmute ({scope})").format(scope=scope) if muted else tr("Mute ({scope})").format(scope=scope)
        if muted is None:
            text = tr("Mute unavailable ({scope})").format(scope=scope)
        button.set_tooltip_text(text)
        context = getattr(button, "_mute_context", None)
        button.update_property([Gtk.AccessibleProperty.LABEL], [f"{text} · {context}" if context else text])
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if muted else Gtk.AccessibleTristate.FALSE),
        ])

    @staticmethod
    def processing_context(snapshot):
        card = snapshot.card
        context = (audio.processing_mode(card), audio.requested_processing(card),
                   card.pcm if card else None, snapshot.playback_target())
        if card and card.key == "zxr" and snapshot.session:
            return (*context, card.pcm_started, snapshot.session.playback_active,
                    snapshot.session.zxr_linked_streams)
        return context

    command_busy = CommandController.command_busy

    def available_processing(self, snapshot):
        if self.command_busy():
            return ()
        if self.optical_default():
            return ("Direct",) if self.ready_optical and self.ready_optical == audio.optical_rca_target(snapshot) else ()
        if not self.ready_target:
            return ()
        return ProcessingView.from_card(snapshot.card).selectable(audio.processing_choices(snapshot))

    def request_processing(self, mode):
        available = self.available_processing(self.snapshot)
        if mode in available:
            if audio.direct_pcm1(self.snapshot):
                self.confirm_mint_output("processed_mode", mode)
                return
            if mode == "Direct" and (self.optical_default() or audio.zxr_speaker_direct(self.snapshot.card)):
                self.request_output(None, audio.RCA_DIRECT)
                return
            if audio.rate_card_key(self.snapshot.card) or self.ready_target.model == "ae9":
                self.confirm_mint_output("processing", mode)
                return
            self.discard_volume()
            self.queue_request(self.ready_target, processing=mode, preference=None)
        else:
            LOG.debug("Demande %s ignorée · cible confirmée=%s · écriture=%s · modes disponibles=%s.",
                      mode, self.ready_target is not None, self.writing, available)

    def optical_default(self):
        snap = self.snapshot
        return bool(snap and snap.card and snap.card.key == "zxr" and snap.session
                    and snap.session.default_output == "optique")

    @staticmethod
    def optical_gain_hint(snapshot):
        levels = snapshot.session.optical_levels if snapshot.session else None
        if levels and levels.software != levels.advertised:
            return (tr("S/PDIF software volume differs from the system volume. Adjusting it synchronizes both while preserving software balance."))
        return tr("S/PDIF software volume")

    def footer_volume_target(self):
        if self.optical_default():
            return self.ready_optical if audio.optical_level(self.snapshot) else None
        if self.ready_target and self.ready_target.model == "ae9" and (
                not self.snapshot.session or self.snapshot.session.default_output != "analogique"):
            return None
        return self.ready_target

    def sync_controls(self):
        snapshot = self.snapshot
        if snapshot is None:
            return
        card, session = snapshot.card, snapshot.session
        busy = self.command_busy()
        if self.path_buttons:
            self.sync_path_buttons(snapshot, busy)
        target = None if busy else self.ready_target
        active_output, output_choices, direct, live_target = ui_footer.sync_footer(
            self, snapshot, busy, target, selected_output=selected_output, processing_view=ProcessingView)
        if (target and direct and ui_footer.output_choice(snapshot, "Enceintes") == "Enceintes"
                and audio.clock_consent(snapshot, mode="DSP")):
            master = card.settings.get("sbx_master")
            mode = "SBX" if master and master.value else "DSP"
            self.output_buttons["Enceintes"].set_sensitive(
                bool(master and master.value is not None and mode in audio.processing_choices(snapshot)))
        for widget, key in self.setting_widgets:
            if isinstance(key, tuple):
                name, value = key
                if name == "output":
                    selected = value == active_output
                    if value == audio.RCA_DIRECT:
                        (widget.add_css_class if selected else widget.remove_css_class)("current-mode")
                    (widget.add_css_class if selected else widget.remove_css_class)("selected")
                    widget.update_state([Gtk.AccessibleState.PRESSED], [
                        int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
                    ])
                    widget.set_sensitive(value in output_choices)
                    self.output_hint(widget, value, output_choices)
                else:
                    widget.set_sensitive(bool(target and value in audio.choices_for(snapshot, name)))
            elif key == "sbx_master":
                enabled = self.sbx_state(snapshot)[4]
                mode = "DSP" if enabled else "SBX"
                available = bool(target and (not enabled) in audio.choices_for(snapshot, key)
                                 and mode in self.available_processing(snapshot))
                widget.set_sensitive(available)
                hint = widget.help_tooltip
                if self.optical_default():
                    hint = tr("S/PDIF is the default output. Select Analog in Playback to change SBX.")
                elif target and not available:
                    hint = tr("Control unavailable for this output.")
                if widget.get_tooltip_text() != hint:
                    widget.set_tooltip_text(hint)
                    widget.update_property([Gtk.AccessibleProperty.DESCRIPTION], [hint])
            else:
                confirmed = live_target if isinstance(widget, (Gtk.Scale, Gtk.Entry)) else target
                widget.set_sensitive(bool(confirmed and audio.choices_for(snapshot, key)))
        for widget, allowed in self.capture_widgets:
            enabled = allowed(snapshot) if callable(allowed) else allowed
            level_edit = isinstance(widget, Gtk.Scale) and not self.switching
            cancel_listen = widget.get_name() == "audio-control-mic-monitoring" and self.listen_cancel is not None
            widget.set_sensitive(bool(enabled) and (level_edit or cancel_listen or not busy))
        self.sync_acm_connector_controls()
        self.sync_balance(live_target)
        self.sync_channel_plan()
        pending_mode = self.processing_request or (self.request[1].get("processing") if self.request else None)
        if self.write_message:
            status = display_text(self.write_message)
        elif self.test_banner:
            status = self.test_banner[1]
        elif self.output_pending:
            status = tr("Switching to {mode}…").format(mode=display_text(self.output_pending))
        elif pending_mode:
            status = tr("Switching to {mode}…").format(mode=pending_mode)
        elif busy:
            status = tr("Switching…") if self.switching else tr("Verifying the setting…")
        elif snapshot.simulated:
            status = "Simulation"
        elif card and card.key in ("ae7", "ae9") and (card.module != audio.ae9.DRIVER or not card.driver):
            status = tr("Creative driver or version unconfirmed")
        elif card and card.key in ("ae7", "ae9") and not common.driver_supported(card.key, card.driver):
            status = tr("Stable Creative driver {minimum} or newer required (0.x series)").format(
                minimum=MINIMUM_DRIVER_TEXT)
        elif card and card.key == "zxr" and not audio.zxr_card.driver_ready(card):
            if not audio.zxr_card.meets_minimum_driver(card):
                status = tr("ZxR driver {minimum} or a newer compatible version · temporary exception {exception}").format(
                    minimum=f"{MINIMUM_DRIVER_TEXT}-zxrN", exception=common.ZXR_EXCEPTION)
            else:
                status = tr("ZxR controls unavailable · driver or DMA state unconfirmed")
        elif direct:
            status = f"{display_text(selected_output(snapshot))} · PCM 1"
        elif card and card.key == "ae7" and snapshot.generation is None:
            status = tr("Writes unavailable · PipeWire connection unconfirmed")
        elif target and not audio.route_binding(target):
            status = tr("Writes unavailable · route or profile unconfirmed")
        elif card and card.key == "ae7" and not target:
            route = session.playback_route if session else None
            if route and card.mixer_readable:
                status = tr("Switch in progress") if route.output != card.output else tr("Verifying AE-7 output…")
                if snapshot.playback_target() is None and route.output == card.output:
                    status = tr("AE-7 controls unavailable")
            else:
                status = tr("AE-7 controls unavailable")
        elif card and card.key == "ae9" and active_output == "Bascule en cours":
            status = tr("ACP port and ALSA request differ")
        elif card and card.key == "ae9" and session and session.ae9_route_levels and not audio.ae9_levels_agree(snapshot):
            status = tr("ACP and ALSA levels differ")
        else:
            status = "" if session else tr("Audio connection unavailable")
        rate_hint = ""
        if target:
            plan = audio.pending_dsp_rate_plan(snapshot, self.rate_preference(snapshot))
            if plan:
                rate_hint = tr("Compatible {rate} setting in Playback.").format(rate=rate_text(plan.rate))
            elif not self.write_message and audio.dsp_waiting_rate(card):
                rate_hint = tr("DSP is waiting for a compatible PCM.")
            elif (not self.write_message and not self.test_banner and audio.rate_card_key(card)
                  and not audio.clock_consent(snapshot, mode="DSP")):
                rate_hint = tr("Clock unconfirmed. Check the PCM, profile and allowed rates.")
        status = " · ".join(filter(None, (status, rate_hint)))
        success = isinstance(self.write_message, audio.PlaybackContinued)
        (self.session_status.add_css_class if success else
         self.session_status.remove_css_class)("ob-success")
        (self.session_status.add_css_class if self.write_message and not success else
         self.session_status.remove_css_class)("ob-error")
        self.session_status.set_label(status or "\u00a0")
        self.session_status.set_opacity(1 if status else 0)

    def discard_volume(self):
        if self.volume_timer:
            GLib.source_remove(self.volume_timer)
            self.volume_timer = 0
        self.drag_target = self.volume_target = None
        self.volume_observation = None
        self.dragging = False
        self.volume_sent = None

    def volume_drag_begin(self, gesture, x, _y):
        self.discard_volume()
        self.dragging = True
        self.drag_target = self.footer_volume_target()
        gesture.get_widget().grab_focus()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.preview_volume(x)

    def volume_drag_update(self, gesture, offset, _y):
        started, x, _ = gesture.get_start_point()
        if started and self.drag_target:
            self.preview_volume(x + offset)

    def preview_volume(self, x):
        rect = self.scale.get_range_rect()
        if self.drag_target and rect.width > 0:
            fraction = (x - rect.x) / rect.width
            self.scale.set_value(round(100 * min(1, max(0, fraction))))

    def volume_drag_end(self, *_):
        if not self.dragging:
            return
        self.dragging = False
        self.drag_target = None
        self.ui_callbacks.idle(self.finish_drag_volume, True)

    def finish_drag_volume(self, commit):
        latest, self.deferred_snapshot = self.deferred_snapshot, None
        if latest is not None and self.worker:
            self.render(latest)
        if commit and self.volume_target and not self.volume_timer:
            self.volume_timer = GLib.timeout_add(FADER_INTERVAL_MS, self.finish_volume)
        return GLib.SOURCE_REMOVE

    def volume_drag_cancel(self, *_):
        self.dragging = False
        self.discard_volume()
        self.ui_callbacks.idle(self.finish_drag_volume, False)
        self.sync_controls()

    def cancel_key(self, _controller, key, *_):
        if key == Gdk.KEY_Escape and (
            self.dragging or self.volume_target or self.level_drag is not None or self.level_timers
            or self.request or self.test_cancel or self.test_timer or self.listen_cancel
        ):
            self.discard_volume()
            self.cancel_capture()
            self.discard_balance()
            self.stop_channel_test()
            self.stop_listen()
            self.request = self.request_level = None
            self.level_intents.clear()
            self.sync_controls()
            return True
        return False

    def volume_changed(self, *_):
        if self.syncing_volume or self.switching:
            return
        target = self.drag_target if self.dragging else self.footer_volume_target()
        if (not target or target != self.footer_volume_target()
                or not isinstance(target, audio.OpticalPath) and not target.volume):
            self.sync_controls()
            return
        self.volume_target = target
        self.volume_observation = self.deferred_snapshot or self.snapshot
        self.cancel_level_timer(self.master_mixer_scale)
        self.percent.set_label(f"{round(self.scale.get_value())} %")
        if not self.volume_timer:
            self.volume_timer = GLib.timeout_add(FADER_INTERVAL_MS, self.finish_volume)

    def finish_volume(self):
        self.volume_timer = 0
        target = self.volume_target
        observation = self.volume_observation
        if target and self.deferred_snapshot and (
                audio.optical_target(self.deferred_snapshot) if isinstance(target, audio.OpticalPath)
                else self.deferred_snapshot.playback_target()) != target:
            self.discard_volume()
            self.finish_drag_volume(False)
            return GLib.SOURCE_REMOVE
        if not self.dragging:
            self.volume_target = None
            self.volume_observation = None
        if target and target == self.footer_volume_target():
            value = round(self.scale.get_value())
            if value != self.volume_sent:
                self.volume_sent = value if self.dragging else None
                self.submit_level(lambda level: self.queue_request(target, percent=level), value, observation)
        return GLib.SOURCE_REMOVE

    def toggle_mute(self, *_):
        if self.optical_default():
            self.toggle_optical_mute()
            return
        if self.footer_volume_target():
            self.toggle_analog_mute()

    def toggle_analog_mute(self):
        target = self.ready_target
        level = audio.playback_level(self.snapshot) if self.snapshot else None
        if target and target.mute and level and level[1] is not None:
            self.queue_request(target, muted=not level[1])

    def optical_mute_available(self, snapshot):
        return (not self.command_busy()
                and audio.level_readback(snapshot, self.ready_optical, "mute") is not None)

    def toggle_optical_mute(self, *_):
        if self.optical_mute_available(self.snapshot):
            _, muted = audio.optical_level(self.snapshot)
            self.queue_request(self.ready_optical, muted=not muted)

    level_key = staticmethod(CommandController.level_key)

    def submit_level(self, submit, value, observation):
        self.commands.submit_level(submit, value, observation)

    def invalidate_level_intents(self, snapshot):
        self.commands.invalidate_level_intents(snapshot)

    def refuse_ae9_request(self, latest, target, change):
        return self.commands.refuse_ae9_request(self, latest, target, change)

    def queue_request(self, target, **change):
        self.commands.queue_request(self, target, **change)

    def present_stale_level(self):
        self.sync_controls()
        for update in self.live_updates:
            update(self.snapshot)

    def prepare_command(self, key):
        if not key:
            self.discard_balance()
        focus = self.get_focus()
        while focus and not focus.get_name().startswith("audio-control-"):
            focus = focus.get_parent()
        self.command_focus = (self.page, focus.get_name()) if focus else None

    def present_switching(self):
        self.sync_playback_meter()
        self.update_signal_activity(self.snapshot)
        if self.connector_model == "zxr" and self.update_connectors:
            self.update_connectors()

    def invalidate_playback_confirmation(self):
        self.sample_target = self.ready_target = None

    def start_request(self):
        self.commands.start_request(self)

    @property
    def resize_animations_paused(self):
        return self.resize_animation_at is not None

    def watch_resize_animations(self, *_):
        surface = self.get_surface()
        if surface is not None and self.resize_surface is None:
            self.resize_surface = surface
            self.resize_geometry = surface.get_width(), surface.get_height()
            self.configure_handler = watch_x11_configure(surface, self.prepare_window_layout)
            self.resize_layout_handler = surface.connect("layout", self.observe_resize_geometry)
            self.state_handler = surface.connect("notify::state", self.window_state_changed)
            self.window_state_changed(surface)
            self.request_layout_frame()

    def sync_path_visibility(self, *_):
        radar = self.radar() if self.radar else None
        if radar and radar.get_mapped():
            ok, rect = radar.compute_bounds(self.scroll)
            visible = ok and rect.get_y() < self.scroll.get_height() and rect.get_y() + rect.get_height() > 0
            radar.sync_radar(radar, visible and not self.presentation_suspended)
        if self.path_diagram:
            self.path_diagram.sync_animation()
        if self.channel_plan and self.channel_plan.room:
            self.channel_plan.room.sync_animation()
        if self.optical_plan:
            self.optical_plan.sync_animation()

    def window_state_changed(self, surface, *_):
        hidden = Gdk.ToplevelState.MINIMIZED | Gdk.ToplevelState.SUSPENDED
        presentation_suspended = bool(surface.get_state() & hidden)
        if self.presentation_suspended == presentation_suspended:
            if self.page == "playback" and self.analog_parts:
                self.frame_layout_geometry = None
                self.request_layout_frame()
            return
        self.presentation_suspended = presentation_suspended
        self.sync_path_visibility()
        if presentation_suspended:
            self.stop_listen()
            self.cancel_layout_frame()
        else:
            self.restore_mixer_offset()
            self.request_layout_frame()

    def cancel_layout_frame(self):
        if self.layout_tick:
            self.remove_tick_callback(self.layout_tick)
            self.layout_tick = 0

    def request_layout_frame(self):
        # Muffin can allocate the children after the top level. Coalesce
        # requests and keep ticking only during the resize quiet period.
        if self.resize_surface and not self.presentation_suspended and not self.layout_tick:
            self.layout_tick = self.add_tick_callback(self.finish_layout)

    def finish_layout(self, *_):
        self.on_frame()
        self.sync_path_visibility()
        if self.resize_animations_paused:
            return GLib.SOURCE_CONTINUE
        self.layout_tick = 0
        return GLib.SOURCE_REMOVE

    def unwatch_resize_animations(self, *_):
        if self.resize_surface is not None:
            if self.configure_handler:
                self.resize_surface.get_display().disconnect(self.configure_handler)
                self.configure_handler = 0
            self.cancel_layout_frame()
            self.resize_surface.disconnect(self.state_handler)
            self.resize_surface.disconnect(self.resize_layout_handler)
            self.resize_surface = None
            self.resize_layout_handler = 0
        self.resize_geometry = None
        self.resize_animation_at = None
        if self.meter.capture_token:
            self.capture_monitor_target = None
            self.meter.stop()
        if self.snapshot and self.snapshot.card and self.snapshot.card.key == "ae9":
            self.playback_meter.stop()
            self.optical_meter.stop()
        if self.audio_writer.closing.is_set():
            self.pending_meter_presentations.clear()

    prepare_window_layout = ui_layout.prepare_window_layout

    def restore_mixer_offset(self):
        if self.mixer_offset is None or self.presentation_suspended:
            return
        height = self.panels[0].get_height()
        if height > 0:
            offset, self.mixer_offset = self.mixer_offset, None
            self.scroll.get_vadjustment().set_value(offset + height)

    def observe_resize_geometry(self, _surface, width, height):
        self.request_layout_frame()
        geometry = width, height
        if min(geometry) > 0 and geometry != self.resize_geometry:
            self.resize_geometry = geometry
            self.resize_animation_at = GLib.get_monotonic_time()
            # The tick can precede this allocation. Reflow before its first paint.
            self.sync_window_layout(self.get_width(), self.get_height())

        # Keep visible strips anchored when the application list above them
        # grows or shrinks. At the top, leave the new applications in view.
        self.restore_mixer_offset()
        # A second allocation in this frame can change the available width
        # of the detail rows after their parent has changed columns.
        if self.panel_layout_pending:
            # Newly bound controls have their first real widths now. Apply
            # responsive requests in GTK's layout phase, before it paints.
            self.panel_layout_pending = False
            self.overview_details_pending = False
            allocated_width = self.get_width()
            self.reflow_allocated_panels(allocated_width)
            self.size_meter_rails(allocated_width)
        elif self.overview_details_pending and self.page == "overview":
            # A short-lived desktop sound can arrive after the resize pause.
            # Lay out new application rows in their first allocated frame.
            self.overview_details_pending = False
            self.place_detail_grids()
        elif self.resize_animations_paused or self.mixer_strips:
            self.reflow_allocated_panels(self.get_width())

    def reflow_signal_path(self, width):
        if self.path_diagram is not None:
            stacked = self.layout.columns == 1
            height = self.scroll.get_height() if stacked else -1
            if self.identity_column.get_size_request()[1] != height:
                self.identity_column.set_size_request(-1, height)
            self.reflow_path_stages()

    def reflow_path_stages(self):
        style = self.identity.get_style_context()
        padding, border = style.get_padding(), style.get_border()
        available = self.layout.identity - padding.left - padding.right - border.left - border.right
        self.path_diagram.reflow(max(1, available))

    sync_window_layout = ui_layout.sync_window_layout

    def defer_meter_presentation(self, source, initial):
        if self.audio_writer.closing.is_set():
            return True
        if self.presentation_suspended or (self.resize_animations_paused and not initial):
            self.pending_meter_presentations.add(source)
            return True
        return False

    def resume_resize_animations(self):
        if self.resize_animations_paused:
            if GLib.get_monotonic_time() - self.resize_animation_at < RESIZE_QUIET_US:
                return
            self.resize_animation_at = None
            if self.path_diagram is not None:
                self.path_diagram.sync_animation()
            if self.meter_widgets:
                self.pending_meter_presentations.add("capture")
        if self.pending_meter_presentations:
            pending, self.pending_meter_presentations = self.pending_meter_presentations, set()
            for source, changed in (("playback", self.playback_meter_changed),
                                    ("optical", self.optical_meter_changed),
                                    ("capture", self.meter_changed)):
                if source in pending:
                    changed()

    def on_frame(self, *_):
        self.resume_resize_animations()
        width = self.get_width()
        if width > 0:
            self.sync_window_layout(width, self.get_height())
            if (self.snapshot and self.snapshot.card and self.snapshot.card.key == "ae9"
                    and self.page in ("overview", "playback", "mixer", "recording")):
                # A frame tick is needed for Muffin's delayed child allocations.
                # Run the costly GTK measurements only when the geometry or
                # a readback affecting the layout has actually changed.
                widgets = [self, self.grid, self.scroll, *self.panels,
                           self.identity_column, self.identity, *self.context_panels,
                           *(grid for grid, *_ in self.detail_grids), *self.mixer_strips]
                if self.connector_art and self.page == "overview":
                    widgets.extend((self.connector_art, self.connector_art.get_parent()))
                if self.path_diagram:
                    widgets.append(self.path_diagram)
                geometry = tuple((widget.get_width(), widget.get_height()) for widget in widgets)
                if geometry == self.frame_layout_geometry:
                    return GLib.SOURCE_CONTINUE
                self.frame_layout_geometry = geometry
            # Children may still be allocating after a page, theme or font change.
            self.size_connector_artwork()
            self.reflow_allocated_panels(width)
            self.size_meter_rails(width)
        return GLib.SOURCE_CONTINUE

    def reflow_allocated_panels(self, width):
        # Strip alignment measures the instruments. Update their requests first.
        self.size_mixer_instruments()
        self.place_analog_parts()
        self.place_detail_grids()
        self.reflow_signal_path(width)
        self.size_equalizer()

    def size_meter_rails(self, width):
        for display, _ in self.playback_widgets:
            display.size_rails(width)
            self.reserve_overview_meter(display)
        if self.page in ("overview", "playback") and self.optical_display:
            self.optical_display.size_rails(width)
        for _, display, _ in self.capture_summaries:
            display.size_rails(width)
        if self.meter_widgets:
            display = self.meter_widgets[4]
            display.size_rails(width)

    set_typography = ui_layout.set_typography

    navigation_bounds_changed = ui_navigation.navigation_bounds_changed

    reveal_navigation_focus = ui_navigation.reveal_navigation_focus

    apply_layout = ui_layout.apply_layout

    def render_card_identity(self, snapshot):
        ui_identity.render_card_identity(self, snapshot, artwork=artwork, display_text=display_text)

    def connector_diagnostics(self, snapshot):
        return ui_connections.connector_diagnostics(self, snapshot,
            display_text=display_text)

    def render_diagnostic(self, snapshot):
        return ui_diagnostic.render_diagnostic(self, snapshot, panel=panel,
            selected_output=selected_output, playback_format=playback_format, rate_text=rate_text)

    def size_artwork(self):
        layout = self.layout
        if layout and self.card_art:
            width = layout.artwork_width
            height = round(width * .75)
            if self.card_art.get_size_request()[1] != height:
                self.card_art.set_size_request(-1, height)
        self.size_connector_artwork()

    size_connector_artwork = ui_connections.size_connector_artwork

    sync_navigation = ui_navigation.sync_navigation

    def show_page(self, page):
        if self.page != page:
            self.stop_channel_test()
            self.dismissed_test = self.test_cancel
            self.stop_listen()
            self.cancel_capture()
            self.level_intents.clear()
            if self.request_level:
                self.request = self.request_level = None
            current = self.deferred_snapshot or self.snapshot
            self.level_drag = self.deferred_snapshot = None
            self.set_test_notice(None)
            if self.path_panel and self.path_panel.get_parent() == self.identity:
                self.identity.remove(self.path_panel)
            self.path_panel = self.path_diagram = self.path_update = self.path_status = None
            self.path_buttons = {}
            self.page = page
            if (self.preferences_writable and self.preferences.get("startup") == "last"
                    and page != "settings" and page != self.preferences.get("last_page")):
                self.save_preference("last_page", page)
            self.sync_navigation()
            self.render(current, force=True)
            self.scroll.get_vadjustment().set_value(0)

    size_context_panels = ui_layout.size_context_panels

    place_panels = ui_layout.place_panels

    place_footer = ui_layout.place_footer

    def view_snapshot(self, snapshot):
        """Keep topology and control availability in the layout comparison."""
        card, session = snapshot.card, snapshot.session
        if session:
            applications = displayed_playback_applications(session) if self.page in ("overview", "mixer") else ()
            system_serials = {entry.serial for entry in session.applications if entry.system_sound}
            session = replace(
                session, optical_levels=(audio.OpticalLevels((1., 1.), (1., 1.), False, False)
                                         if session.optical_levels else None),
                volume=(0, False) if session.volume else None, playback_active=False,
                graph_rate=None, graph_clock=None, default_capture=None, node_rate=None, node_format=None,
                capture_apps=tuple(replace(entry, volumes=(1,) if entry.volumes else (),
                                           muted=False if entry.muted is not None else None)
                                   for entry in session.capture_apps) if self.page == "mixer" else (),
                capture_client_nodes=(), capture_stereo_nodes=(), ae9_capture_readers=(),
                ae9_route_levels=(((), False, session.ae9_route_levels[2]) if session.ae9_route_levels else None),
                ae9_analog_channels=None,
                ae9_defaults=(),
                optical_rate=None, optical_format=None, optical_running=False, optical_silent=False,
                zxr_linked_streams=() if self.page not in ("overview", "mixer") else tuple(
                    serial for serial in session.zxr_linked_streams if serial not in system_serials),
                stereo_gains=self.gain_shape(session.stereo_gains),
                ae7_surround=self.gain_shape(session.ae7_surround),
                speaker_test_output=self.gain_shape(session.speaker_test_output), speaker_test_stream=(),
                inputs={key: replace(source, gains=self.gain_shape(source.gains),
                                     state="", node_format=(None, None, None),
                                     muted=False if source.muted is not None else None)
                        for key, source in session.inputs.items()},
                # The application rows already represent the legacy list when needed.
                streams=(),
                applications=tuple(
                    replace(entry, volumes=(1,) if entry.volumes else (), running=None, media_role=None,
                            muted=False if entry.muted is not None else None)
                    for entry in applications),
            )
        if card and card.key == "ae7" and self.page == "overview":
            # PCM activity and monitor lifetime are live observations. Keep
            # route, channel configuration and control bindings in the key.
            card = replace(card, pcm=None, pcm_started=None, pcm_released=False)
            if session:
                session = replace(session, monitor=None)
        if card and card.key == "ae9":
            # Opening or closing a capture PCM changes readings, not the page.
            card = replace(card, capture=None, ae9_running_pcms=frozenset(),
                           capture_formats=dict.fromkeys(card.capture_formats, (None, None)))
            if session:
                # The profile and channel count determine the instruments.
                # A monitor can be renewed without replacing those instruments.
                clock = snapshot.session.graph_clock
                # Only changes to the available menu entries affect the layout.
                if self.page == "playback" and clock:
                    session = replace(session, graph_clock=replace(clock, forced_rate=0, forced_quantum=0,
                                                                   quantum=None))
                session = replace(session, monitor=None, ae9_optical_monitor=None)
        if card:
            settings = {
                key: replace(value, value=0) if value.value is not None and (
                    key in LIVE_SETTINGS or key in audio.EQ_GAINS
                    or (card.key == "ae9" and key in ae9_card.SETUP_RANGES)
                    or (card.key == "ae9" and key in ("master_volume", "master_switch", "filter", "playback_bits"))
                    or (key.startswith("sbx_") and key.endswith("_level"))
                    or (card.key == "ae9" and self.page == "sbx" and key.startswith("sbx_")
                        and key.endswith("_switch") and not value.inactive)
                    or (card.key == "zxr" and key in audio.ZXR_INTEGER_RANGES)
                ) else value for key, value in card.settings.items()
            }
            for key, reading in settings.items():
                effect = key.startswith("sbx_") or key.startswith("eq_")
                live = (key in LIVE_SETTINGS or key in ("line_virtual", "virtual", "mirror") or card.key == "ae9" and (
                    key in ae9_card.SETUP_CONTROLS and key not in ("speakers", "headphone_profile")
                    or key in ("acm_headphones", "master_volume", "master_switch", "playback_bits")))
                if not effect and not live:
                    continue
                settings[key] = replace(reading, value=0 if reading.value is not None else None,
                                        writable=False, inactive=reading.inactive if reading.value is None else None)
            capture = {key: replace(value, value=0) if value.value is not None and (
                       key in LIVE_CAPTURE_SETTINGS or card.key == "ae9" and key in ("monitor", "mic_jack")) else value
                       for key, value in card.capture_settings.items() if key != "mic_volume"}
            if self.page not in ("recording", "mixer", "diagnostic"):
                capture = {key: replace(value, value=0 if value.value is not None else None,
                                        writable=False, inactive=None)
                           for key, value in capture.items()}
            elif card.key == "ae9":
                for key in (*LIVE_CAPTURE_SETTINGS, "monitor", "mic_jack"):
                    if key in capture:
                        capture[key] = replace(capture[key], writable=False, inactive=None)
            if card.key == "zxr":
                if self.page == "playback":
                    settings.pop("jack_headphones", None)
                # The menu and faders handle these readbacks and editability in place.
                for key in ("morph", *audio.ZXR_MIC_BANDS):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0, writable=False, inactive=None)
                for key in ("morph_enabled", "mic_eq_switch"):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0)
                for key in ("noise_level", "smart_level", "focus_angle", "monitor_level"):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0)
            card = replace(card, processing="DSP" if card.processing == "DSP · SBX actif" else card.processing,
                           master_raw=None, master_enabled=None,
                           ae9_diagnostics=(), driver_observed_date=None,
                           optical_pcm=(None, None) if card.optical_pcm is not None else None,
                           master_channels=(0,) * len(card.master_channels),
                           mic_channels=(0,) * len(card.mic_channels), mic_enabled=None, settings=settings,
                           capture_settings=capture, pcm_format=None,
                           pcm=(0, card.pcm[1]) if card.pcm else None)
        return replace(snapshot, card=card, session=session, clock_observation=None, clock_owner=None,
                       zxr_routing=None)

    @staticmethod
    def gain_shape(gains):
        return (1.,) * len(gains) if gains is not None else None

    def live_label(self, text, *classes):
        widget = label(text(self.snapshot), *classes)
        def update(snapshot):
            value = text(snapshot)
            if value != widget.get_label():
                widget.set_label(value)
        self.live_updates.append(update)
        return widget

    def live_stat(self, title, text):
        item = box(V, 4)
        item.append(label(display_text(title), "ob-subtle"))
        item.append(self.live_label(text, "ob-value"))
        return item

    def log_audio_state(self, snapshot):
        card, session = snapshot.card, snapshot.session
        if session and LOG.isEnabledFor(logging.DEBUG):
            raw = card.capture_settings.get("mic_volume") if card else None
            inputs = tuple((key, source.target.node_id, audio.capture_level(snapshot, key),
                            raw.value if key == "mic" and raw else None)
                           for key, source in session.inputs.items())
            capture_state = (session.default_capture, inputs)
            if capture_state != self.logged_capture_state:
                self.logged_capture_state = capture_state
                for key, node, level, alsa in inputs:
                    LOG.debug("Entrée %s · défaut Cinnamon=%s · nœud=%s · PipeWire=%r · Capture Volume ALSA=%r.",
                              key, key == session.default_capture, node, level, alsa)
        route = (session.ae9_analog_route if card and card.key == "ae9" else
                 session.playback_route) if session else None
        controls = tuple(card.settings.get(key) if card else None
                         for key in ("direct", "sbx_master", "eq_switch", "sbx_scout"))
        identity = (card.name, card.alsa, card.driver, card.pci, card.mixer_readable) if card else None
        mode = card.processing if card else None
        playing = session.playback_active if session else None
        port = card.output if card else None
        # Trace les changements de contexte, sans répéter chaque relevé périodique.
        summary = (snapshot.status, identity, port, mode)
        node_format = (session.node_rate, session.node_format) if session else None
        ae9_levels = (audio.ae9_master_basis(snapshot), card.master_writable, card.switch_writable,
                      snapshot.playback_target(), session.default_output, session.ae9_analog_channels
                      ) if card and card.key == "ae9" and session else None
        state = (summary, playing, controls, route.name if route else None,
                 route.serial if route else None, self.ready_target is not None, card.pcm if card else None,
                 card.pcm_format if card else None, node_format, snapshot.generation, ae9_levels)
        previous = self.logged_audio_state
        if state == previous:
            return
        self.logged_audio_state = state
        if not card:
            LOG.info("%s", snapshot.status)
            return

        if previous is None or summary != previous[0]:
            _, sbx, eq, _ = controls
            LOG.info("Carte %s · pilote %s · sortie %s · traitement %s.",
                     card.name, card.driver or "inconnu", port or "non confirmée", mode or "non confirmé")
            if mode == "Direct":
                LOG.info("Le chemin Direct contourne SBX et l’Égaliseur.")
            elif card.key != "ae9" and sbx and sbx.value is False and eq and not eq.writable:
                LOG.info("Égaliseur suspendu. Activer le maître dans Effets SBX.")
        LOG.debug("État · ALSA=%s · PCI=%s · mixeur lisible=%s · route PipeWire=%s · "
                  "nœud=%s · série=%s · format du nœud=%s · PCM=%s %s · lecture active=%s · "
                  "cible confirmée=%s · génération=%s.",
                  card.alsa, card.pci, card.mixer_readable, route.name if route else "non confirmée",
                  route.node_id if route else None, route.serial if route else None, node_format,
                  card.pcm, card.pcm_format, playing, self.ready_target is not None, snapshot.generation)
        if ae9_levels:
            (levels, raw, enabled), writable, switch, target, default, channels = ae9_levels
            LOG.debug("AE-9 · Master ALSA=%r · switch=%r · route ACP=%r · droits ALSA=%s/%s · "
                      "volume admis=%s · défaut=%s · blocage=%s · concordance=%s · PCM=%s · canaux liés=%s.",
                      raw, enabled, levels, writable, switch, bool(target and target.volume),
                      default, snapshot.ae9_command_blocker(snapshot, "playback"),
                      audio.ae9_levels_agree(snapshot), card.pcm_endpoint, channels)
        for key, reading in zip(("Direct", "SBX", "EQ", "Scout"), controls):
            if reading is None:
                LOG.debug("Contrôle %s non relevé.", key)
            else:
                LOG.debug("Contrôle %s · valeur relue=%s · écriture ALSA=%s · inactif=%s.",
                          key, self.dsp_unavailable(reading) or ("activé" if reading.value else "désactivé"),
                          reading.writable, reading.inactive)

    # Panels own the callbacks registered during their construction. Replacing
    # one removes just those callbacks and keeps sibling GTK widgets mapped.
    PANEL_BINDINGS = ("live_updates", "setting_widgets", "capture_widgets", "detail_grids")

    def bound_panel(self, build, snapshot):
        offsets = [len(getattr(self, name)) for name in self.PANEL_BINDINGS]
        widget = build(snapshot)
        self.panel_bindings[widget] = tuple(
            getattr(self, name)[offset:] for name, offset in zip(self.PANEL_BINDINGS, offsets))
        return widget

    def release_panel_bindings(self, old):
        for name, bindings in zip(self.PANEL_BINDINGS, self.panel_bindings.pop(old)):
            registered = getattr(self, name)
            for binding in bindings:
                registered.remove(binding)

    def replace_bound_panel(self, index, build, snapshot):
        self.release_panel_bindings(self.panels[index])
        new = self.bound_panel(build, snapshot)
        self.panels = (*self.panels[:index], new, *self.panels[index + 1:])

    @staticmethod
    def same_device(before, now, model):
        if not (before.card and now.card and before.card.key == now.card.key == model
                and before.session and now.session and before.generation == now.generation
                and before.simulated == now.simulated):
            return False
        fields = ("name", "alsa", "pci", "pci_id", "subsystem_id", "driver",
                  "module", "module_srcversion", "module_build_id")
        return all(getattr(before.card, field) == getattr(now.card, field) for field in fields)

    application_layout = ui_mixer.application_layout

    def capture_layout(self, snapshot, normalized):
        # Targets are captured by the fader and microphone callbacks. A new
        # input binding must renew those controls, even on the same card.
        return (normalized.session.inputs, normalized.card.capture_formats,
                normalized.card.capture_settings, "mic_volume" in snapshot.card.capture_settings,
                snapshot.capture_target(self.capture_key), snapshot.capture_target("mic"),
                audio.capture_session_controls(snapshot, self.capture_key),
                audio.capture_session_controls(snapshot, self.capture_key, "mute"),
                self.microphone_session_is_hardware(snapshot))

    def overview_playback_layout(self, snapshot):
        return ui_overview.overview_playback_layout(self, snapshot,
            selected_output=selected_output)

    overview_capture_layout = ui_overview.overview_capture_layout

    def playback_analog_layout(self, snapshot, normalized):
        return ui_playback.playback_analog_layout(self, snapshot, normalized,
            selected_output=selected_output)

    playback_format_layout = ui_playback.playback_format_layout

    def mixer_playback_layout(self, snapshot):
        return ui_mixer.mixer_playback_layout(self, snapshot, selected_output=selected_output)

    def mixer_capture_layout(self, snapshot, normalized):
        return ui_mixer.mixer_capture_layout(self, snapshot, normalized, capture_labels=CAPTURE_LABELS)

    def refresh_existing_view(self, previous, snapshot):
        if (self.page == "encoder" and previous.card and snapshot.card
                and previous.card.key == snapshot.card.key == "zxr"):
            return previous.card.name == snapshot.card.name
        before, now = self.view_snapshot(previous), self.view_snapshot(snapshot)
        if (self.page == "mixer" and before.card and now.card and before.card.key == now.card.key == "zxr"
                and before.session and now.session):
            # Optical controls follow client activity live. The source identity
            # (including its binding) is still compared in session.inputs.
            if any(previous.capture_target(key) != snapshot.capture_target(key)
                   for key in CAPTURE_LABELS if key != "optical"):
                return False
            if before.card.capture_formats.keys() == now.card.capture_formats.keys():
                card = replace(now.card, capture_formats=before.card.capture_formats,
                               capture=before.card.capture, mix_pcm_closed=before.card.mix_pcm_closed,
                               zxr_capture_running=before.card.zxr_capture_running)
                session = replace(now.session, zxr_test_levels=before.session.zxr_test_levels,
                                  zxr_test_format=before.session.zxr_test_format,
                                  zxr_test_stream=before.session.zxr_test_stream)
                now = replace(now, card=card, session=session)
        # A desktop sound can open PCM 1 and then disappear before the PCM
        # closes. On the same Direct route these are live readings, not a
        # change to the effect or capture grids. Compare only layout copies.
        if (now.card and now.card.key == "zxr" and self.ready_target
                and previous.playback_target() == snapshot.playback_target() == self.ready_target
                and before.session.channels == now.session.channels == 2
                and audio.optical_destination(previous) == audio.optical_destination(snapshot)
                and ((self.page == "playback" and self.channel_plan and self.channel_plan.room)
                     or (self.page in ("sbx", "equalizer", "recording", "scout")
                         and audio.direct_pcm1(previous) and audio.direct_pcm1(snapshot)))):
            card = replace(now.card, pcm=before.card.pcm, pcm_endpoint=before.card.pcm_endpoint,
                           pcm_started=before.card.pcm_started, pcm_released=before.card.pcm_released,
                           processing=before.card.processing)
            session = replace(now.session, zxr_test_format=before.session.zxr_test_format,
                              zxr_test_stream=before.session.zxr_test_stream, zxr_test_levels=before.session.zxr_test_levels)
            now = replace(now, card=card, session=session)
        mic_volume_changed = (self.page == "recording" and self.same_device(previous, snapshot, "ae9")
                              and ("mic_volume" in previous.card.capture_settings) !=
                                  ("mic_volume" in snapshot.card.capture_settings))
        shared_volume_changed = (self.page == "recording" and
                                 self.microphone_session_is_hardware(previous) !=
                                 self.microphone_session_is_hardware(snapshot))
        if before == now and not mic_volume_changed and not shared_volume_changed and not (
                self.page == "overview" and self.overview_routes(previous) != self.overview_routes(snapshot)):
            return True
        zxr = self.same_device(previous, snapshot, "zxr")
        if zxr and self.page == "settings":
            return True
        if self.page == "diagnostic" and snapshot.card and self.same_device(previous, snapshot, snapshot.card.key):
            # The remaining route and driver readings are live labels.
            def diagnostic_layout(snap):
                card = snap.card
                return (card.kernel_release, card.mixer_readable, snap.session.wireplumber_seen,
                        card.optical_pcm is not None, card.settings.keys(), card.capture_settings.keys())

            return diagnostic_layout(previous) == diagnostic_layout(snapshot)
        if zxr and self.page == "recording":
            return self.capture_layout(previous, before) == self.capture_layout(snapshot, now)
        if zxr and self.page in ("equalizer", "sbx", "scout"):
            # A change of PCM updates the output, status and permissions in place.
            # Rebuild if the available controls or preset choices change.
            prefix = "eq_" if self.page == "equalizer" else "sbx_"

            def inventory(card):
                return {key: setting for key, setting in card.settings.items() if key.startswith(prefix)}

            return inventory(before.card) == inventory(now.card)
        old_panels = self.panels
        adjustment = self.scroll.get_vadjustment()
        scroll_position = adjustment.get_value()
        focus = self.get_focus()
        while focus and not focus.get_name().startswith("audio-control-"):
            focus = focus.get_parent()
        focus_name = focus.get_name() if focus and focus.is_ancestor(self.workspace) else None

        # Profile and mode transitions also renew observations that
        # individual panels don't consume. Compare the dependencies of each
        # panel, including the targets held by callbacks.
        if self.same_device(previous, snapshot, "ae9") or (zxr and self.page == "overview"):
            if self.page == "recording":
                return self.capture_layout(previous, before) == self.capture_layout(snapshot, now)
            if self.page == "overview":
                if self.overview_playback_layout(previous) != self.overview_playback_layout(snapshot):
                    self.playback_widgets = []
                    self.optical_display = self.optical_caption = self.optical_plan = None
                    self.replace_bound_panel(0, self.render_overview_playback, snapshot)
                if self.overview_capture_layout(previous) != self.overview_capture_layout(snapshot):
                    self.capture_summaries = []
                    self.replace_bound_panel(2, self.render_overview_capture, snapshot)
                if self.application_layout(previous, before) != self.application_layout(snapshot, now):
                    self.replace_bound_panel(3, self.render_applications, snapshot)
                self.overview_details_pending = True
            elif self.page == "playback":
                if self.playback_analog_layout(previous, before) != self.playback_analog_layout(snapshot, now):
                    self.discard_balance()
                    self.balance_controls = self.analog_parts = None
                    self.replace_bound_panel(0, self.render_analog, snapshot)
                    if self.analog_parts is None:
                        self.channel_plan = None
                if self.playback_format_layout(previous, before) != self.playback_format_layout(snapshot, now):
                    self.playback_widgets = []
                    self.optical_display = self.optical_caption = self.optical_plan = None
                    self.replace_bound_panel(1, self.render_playback_formats, snapshot)
            elif self.page == "mixer":
                if self.application_layout(previous, before) != self.application_layout(snapshot, now):
                    self.replace_bound_panel(0, self.render_applications, snapshot)
                if self.mixer_playback_layout(previous) != self.mixer_playback_layout(snapshot):
                    capture_strips = self.mixer_strips[2:]
                    self.mixer_instruments = [entry for entry in self.mixer_instruments if entry[0] == self.panels[2]]
                    self.playback_widgets = []
                    self.optical_display = None
                    self.replace_bound_panel(1, self.render_mixer_playback, snapshot)
                    self.mixer_strips = (*self.mixer_strips, *capture_strips)
                if self.mixer_capture_layout(previous, before) != self.mixer_capture_layout(snapshot, now):
                    self.mixer_instruments = [entry for entry in self.mixer_instruments if entry[0] == self.panels[1]]
                    self.capture_summaries = []
                    self.capture_source_buttons = {}
                    self.replace_bound_panel(2, self.render_mixer_capture, snapshot)
                if (selected_output(previous) != selected_output(snapshot)
                        or audio.ae9_channel_names(previous) != audio.ae9_channel_names(snapshot)):
                    self.discard_balance()
                    self.balance_controls = None
                    self.replace_bound_panel(3, self.render_mixer_channels, snapshot)
            elif self.page in ("sbx", "equalizer", "scout"):
                prefix = "eq_" if self.page == "equalizer" else "sbx_"
                if self.page == "scout":
                    keys = ("sbx_scout",)
                else:
                    keys = tuple(key for key in before.card.settings.keys() | now.card.settings.keys()
                                 if key.startswith(prefix))
                def inventory(snap):
                    return tuple((key, snap.card.settings.get(key)) for key in keys)
                return (inventory(before) == inventory(now)
                        and selected_output(previous) == selected_output(snapshot))
            elif self.page == "encoder":
                return previous.session.optical_sink == snapshot.session.optical_sink
            elif self.page == "settings":
                return True
            else:
                return False
        else:
            if self.page not in ("overview", "mixer") or not before.session or not now.session:
                return False
            clients_changed = (self.page == "mixer" and self.mixer_clients is not None
                               and before.session.capture_apps != now.session.capture_apps)
            session = replace(now.session, applications=before.session.applications,
                              zxr_linked_streams=before.session.zxr_linked_streams,
                              capture_apps=before.session.capture_apps if clients_changed else now.session.capture_apps)
            if replace(now, session=session) != before:
                return False
            if clients_changed:
                # The strips keep their node bindings, focus and scroll position.
                self.release_panel_bindings(self.mixer_clients)
                old_clients = self.mixer_clients
                self.mixer_clients = self.bound_panel(self.render_capture_clients, snapshot)
                self.panels[2].remove(old_clients)
                self.panels[2].append(self.mixer_clients)
                self.sync_controls()
            if (before.session.applications != now.session.applications
                    or before.session.zxr_linked_streams != now.session.zxr_linked_streams):
                index = 3 if self.page == "overview" else 0
                # Several snapshots can replace an unallocated panel before the next frame.
                if self.mixer_clients is not None and self.mixer_offset is None:
                    height = self.panels[0].get_height()
                    if 0 < height < scroll_position:
                        self.mixer_offset = scroll_position - height
                self.replace_bound_panel(index, self.render_applications, snapshot)
                self.overview_details_pending = self.page == "overview"

        if self.panels is not old_panels:
            self.frame_layout_geometry = None
            self.place_panels()
            self.panel_layout_pending = True
            self.request_layout_frame()
            self.sync_controls()
            if focus_name and not self.get_focus():
                for widget, _ in (*self.capture_widgets, *self.setting_widgets):
                    if widget.get_name() == focus_name and widget.is_sensitive():
                        widget.grab_focus()
                        break
            if scroll_position and adjustment.get_value() != scroll_position:
                adjustment.set_value(scroll_position)
        return True

    def render(self, snapshot, force=False, *, intermediate=False):
        if not force:
            previous = self.deferred_snapshot or self.snapshot
            if self.dialogs and previous and previous.card:
                # A return to the initial selection cannot renew a stale consent.
                model = previous.card.key
                native = model in ("ae7", "ae9") and self.default_output_selector(previous)
                if ((model == "zxr" or native)
                        and audio.optical_context(previous) != audio.optical_context(snapshot)
                        or native and model == "ae9"
                        and audio.ae9_switch_basis(previous) != audio.ae9_switch_basis(snapshot)):
                    self.output_revision += 1
            if self.commands.cancel_stale_output(self, snapshot):
                self.sync_controls()
        if not snapshot.card and self.snapshot and self.snapshot.card:
            self.discard_volume()
            self.cancel_capture()
            self.discard_balance()
            self.level_intents.clear()
            self.request = self.request_level = self.level_readback = None
            self.stop_channel_test()
            self.set_test_notice(None)
            self.stop_listen()
            self.ready_optical = self.sample_optical = None
            self.ready_target = self.sample_target = None
            self.switching = False
        self.invalidate_level_intents(snapshot)
        if self.rate_draft and (self.rate_draft[0] != snapshot.rate_policy
                                or (audio.uses_pcm1(snapshot) and self.rate_draft[1].rate is not None)):
            self.rate_draft = None
        if self.rate_preview and self.rate_preview[0] != self.rate_preview_context(
                snapshot, prepare_speaker_layout=self.rate_preview[0].prepare_speaker_layout):
            self.rate_draft = None
            self.cancel_rate_preview()
            self.write_message = audio.RATE_PREVIEW_CHANGED
        if (self.level_drag is not None or self.dragging) and not force:
            # Keep the widget under the pointer until GTK completes the gesture.
            self.deferred_snapshot = snapshot
            self.sync_capture_meter(snapshot)
            self.sync_playback_meter(snapshot)
            if self.update_connectors and snapshot.card and snapshot.card.key in ("ae9", "zxr"):
                self.update_connectors()
            if self.path_update:
                self.path_update(snapshot)
            return
        if not force:
            # A fresh observation may arrive before the idle drag-end handler.
            self.deferred_snapshot = None
        # Only distinct observations confirm the target. Page redraws reuse state.
        if (not intermediate and not force and not self.writing
                and snapshot is not self.target_observation):
            self.target_observation = snapshot
            digital = audio.optical_target(snapshot)
            self.ready_optical = digital if digital == self.sample_optical else None
            if digital != self.sample_optical:
                if isinstance(self.volume_target, audio.OpticalPath):
                    self.discard_volume()
                self.sample_optical = digital
            target = snapshot.playback_target()
            self.ready_target = target if target == self.sample_target else None
            if target != self.sample_target:
                # A missing route may return before the final report was painted.
                if not self.test_banner or target != self.test_banner[0]:
                    self.set_test_notice(None)
                self.discard_volume()
                self.discard_balance()
                self.stop_channel_test()
                if self.request and isinstance(self.request[0], audio.PlaybackTarget):
                    self.write_message = tr("Request canceled: the output changed.")
                    self.request = self.request_level = None
                    self.switching = False
            self.sample_target = target
        if self.processing_feedback and self.processing_context(snapshot) != self.processing_feedback:
            self.write_message = self.processing_feedback = None
        previous = self.snapshot
        self.snapshot = snapshot
        if not intermediate and (not force or previous is not snapshot):
            self.route_history.observe(snapshot)
        self.render_card_identity(snapshot)
        ui_diagnostic.update_observation_date(self, snapshot)
        if self.rate_control_target and self.rate_control_target != snapshot.playback_target():
            self.rate_control_target = None
        self.log_audio_state(snapshot)
        previous_capture = self.capture_key
        identity = self.capture_identity(snapshot)
        if identity != self.capture_preference_card:
            self.capture_preference_card = identity
            self.follow_capture = True
            self.capture_key = "mic"
            self.selected_mix_card = None
            self.capture_paused = False
        if self.follow_capture or not self.capture_available(snapshot, self.capture_key):
            self.follow_capture = True
            preferences = self.preferences.get("capture_inputs", {})
            saved = preferences.get(identity) if identity and isinstance(preferences, dict) else None
            default = snapshot.session.default_capture if snapshot.session else None
            available = [key for key in CAPTURE_LABELS if self.capture_available(snapshot, key)]
            if saved in available:
                self.capture_key = saved
            elif default in available:
                self.capture_key = default
            else:
                self.capture_key = available[0] if available else "mic"
        if previous and (previous_capture != self.capture_key
                         or previous.capture_target(self.capture_key) != snapshot.capture_target(self.capture_key)):
            self.cancel_capture()
        self.sync_capture_meter(snapshot, redraw=force and previous_capture == self.capture_key)
        self.sync_playback_meter()
        self.sync_controls()
        if not force and self.page == "help" and self.help_entries:
            self.render_card_identity(snapshot)
            self.size_artwork()
            return
        if (not force and self.page == "settings" and self.demonstrated and snapshot.simulated
                and previous and previous.simulated):
            # Keep the selector, its focus and the Settings scroll position while readings change.
            self.render_card_identity(snapshot)
            self.size_artwork()
            for update in self.live_updates:
                update(snapshot)
            return
        if (not force and previous and previous_capture == self.capture_key
                and (self.page != "overview" or self.same_device(previous, snapshot, "ae9")
                     or self.overview_routes(snapshot) == self.overview_routes(previous))
                and (snapshot == previous or self.refresh_existing_view(previous, snapshot))):
            for update in self.live_updates:
                update(snapshot)
            self.meter_changed()
            self.playback_meter_changed()
            # A PCM can open or close without a meter callback.
            if (self.optical_display and not self.optical_meter.requested and snapshot.session
                    and snapshot.session.optical_path and snapshot.session.optical_path.native_model):
                self.optical_meter_changed()
            return
        self.frame_layout_geometry = None
        adjustment = self.scroll.get_vadjustment()
        scroll_position = adjustment.get_value()
        self.clear_help()
        self.live_updates.clear()
        self.panel_bindings = {}
        self.mixer_clients = self.mixer_offset = None
        self.observation_date_widgets = None
        self.setting_widgets = []
        self.capture_widgets = []
        self.capture_source_buttons = {}
        self.detail_grids = []
        self.overview_details_pending = False
        self.mixer_strips = ()
        self.master_mixer_scale = None
        self.mixer_instruments = []
        self.meter_widgets = None
        self.capture_history_paths = None
        self.optical_display = self.optical_caption = self.optical_plan = None
        self.playback_widgets = []
        self.capture_summaries = []
        self.discard_balance()
        self.balance_controls = None
        self.analog_parts = None
        # A ZxR PCM change rebuilds the panels. The diagram holds channel
        # names only, never the old target. Reuse it if the layout agrees.
        if not (self.page == "playback" and previous and previous.card and snapshot.card
                and previous.card.key == snapshot.card.key == "zxr"
                and previous.card.pci == snapshot.card.pci):
            self.channel_plan = None
        self.eq_chart = None
        self.eq_scales = []
        if self.page == "playback":
            self.panels = self.render_playback(snapshot)
            if self.analog_parts is None:
                self.channel_plan = None
        elif self.page == "recording":
            self.panels = self.render_capture(snapshot)
        elif self.page == "mixer":
            self.panels = self.render_mixer(snapshot)
        elif self.page == "sbx":
            self.panels = self.render_sbx(snapshot)
        elif self.page == "equalizer":
            self.panels = self.render_equalizer(snapshot)
        elif self.page == "scout":
            self.panels = self.render_scout(snapshot)
        elif self.page == "encoder":
            self.panels = self.render_encoder(snapshot)
        elif self.page == "diagnostic":
            self.panels = self.render_diagnostic(snapshot)
        elif self.page == "settings":
            self.panels = self.render_settings(snapshot)
        elif self.page == "help":
            self.panels = (self.render_help(),)
        else:
            self.panels = self.render_overview(snapshot)
        self.size_artwork()
        self.place_panels()
        self.panel_layout_pending = bool(snapshot.card and (
            snapshot.card.key == "zxr" or self.page in ("overview", "playback", "mixer", "recording")))
        self.sync_controls()
        for update in self.live_updates:
            update(snapshot)
        if not force and scroll_position:
            page = self.page

            def restore_scroll():
                if self.page == page:
                    adjustment.set_value(scroll_position)
                return GLib.SOURCE_REMOVE

            self.ui_callbacks.idle(restore_scroll)
        self.playback_meter_changed(initial=True)
        self.meter_changed(initial=True)

    @staticmethod
    def output_reading(snapshot, name):
        card, session = snapshot.card, snapshot.session
        if name and card and session:
            model = card.name.removeprefix("Sound Blaster ")
            if name == session.analog_sink:
                return f"{model} · {tr('Analog')}"
            if name == session.optical_sink:
                return f"{model} · S/PDIF"
        return name

    overview_routes = staticmethod(ui_overview.overview_routes)

    render_overview = ui_overview.render_overview

    def render_overview_playback(self, snapshot):
        return ui_overview.render_overview_playback(self, snapshot,
            panel=panel, display_text=display_text, selected_output=selected_output, playback_icon=playback_icon, rate_text=rate_text, playback_format=playback_format, audio_configuration=audio_configuration)

    def render_overview_capture(self, snapshot):
        return ui_overview.render_overview_capture(self, snapshot,
            panel=panel, display_text=display_text, capture_labels=CAPTURE_LABELS, column_flow=column_flow, pcm_text=pcm_text)

    def sync_playback_meter(self, snapshot=None):
        snapshot = snapshot or self.snapshot
        session = snapshot.session if snapshot and not snapshot.simulated else None
        measuring_path = self.page == "playback" and (
            self.path_view == "analog" and self.path_flow(snapshot, False)[0]
            or snapshot and snapshot.card and snapshot.card.key == "zxr" and self.playback_widgets)
        target = (session.monitor if session and session.playback_active
                  and (measuring_path or self.page in ("overview", "mixer")) and not self.switching else None)
        if target and snapshot.card and snapshot.card.key == "zxr" and (
                not self.ready_target or snapshot.playback_target() != self.ready_target
                or target.generation != self.ready_target.generation
                or target.serial != self.ready_target.route.serial):
            target = None
        path = audio.optical_target(snapshot)
        monitor = None
        if session and snapshot.card and snapshot.card.key == "ae9":
            target = None
            if not self.switching and shutil.which("pw-record"):
                levels_visible = (self.page in ("overview", "playback", "mixer")
                                  and (self.get_mapped() or self.demonstrated)
                                  and not self.audio_writer.closing.is_set())
                if levels_visible:
                    target = snapshot.ae9_playback_monitor()
                    monitor = snapshot.ae9_playback_monitor(optical=True)
        if (self.page in ("overview", "playback", "mixer") and not self.switching and path and not path.native_model
                and path == self.ready_optical and path.optical):
            if path.pcm and audio.optical_active(session):
                monitor = audio.PlaybackMonitor(path.pci, path.optical[1], "optical_out", path.profile, path.generation)
            # Pinned analog playback can outlive a default change. Monitoring grants no control.
            route = path.analog_route
            if (session.default_output == "optique" and session.playback_active and route
                    and audio.route_identity(route) and session.analog_node == route.node_id
                    and session.channels == 2 and snapshot.card.pcm_endpoint == "pcm0p"
                    and snapshot.card.pcm and snapshot.card.pcm[1] == 2):
                target = audio.PlaybackMonitor(path.pci, route.serial, route.name, route.profile, path.generation)
        self.playback_meter.follow(target)
        self.optical_meter.follow(monitor)
        self.sync_speaker_levels()

    def sync_speaker_levels(self):
        if self.page != "playback":
            return
        plan = self.channel_plan
        snapshot = self.deferred_snapshot or self.snapshot
        live = (snapshot and snapshot.card and snapshot.session and not snapshot.simulated
                and not self.switching and not self.audio_writer.closing.is_set())
        if plan and plan.room:
            meter = self.playback_meter
            target = meter.requested
            measuring = (live and target and not self.test_cancel and not self.test_timer
                         and (selected_output(snapshot) == "Enceintes" or audio.rca_direct(snapshot))
                         and snapshot.generation == target.generation and snapshot.card.pci == target.pci
                         and (snapshot.card.key != "zxr" or snapshot.session.default_output == "optique"
                              or snapshot.session.monitor == target)
                         and (snapshot.ae9_playback_monitor() == target if snapshot.card.key == "ae9"
                              else snapshot.session.playback_active))
            plan.room.present_levels(meter if measuring else None, self.test_active)
        if self.optical_plan:
            meter = self.optical_meter
            target = meter.requested
            path = audio.optical_target(snapshot) if live else None
            qualified = bool(live and target and target.channels == ("FL", "FR")
                             and ae9_card.active_value(snapshot.card.settings, "optical") is not False
                             and (snapshot.ae9_playback_monitor(optical=True) == target
                                  if snapshot.card.key == "ae9" else path and path == self.ready_optical
                                  and path.pcm and not path.passthrough and path.optical
                                  and target.serial == path.optical[1] and target.generation == path.generation
                                  and audio.optical_active(snapshot.session)))
            self.optical_plan.set_visible(qualified)
            self.optical_plan.present_levels(meter if qualified else None)

    def optical_meter_changed(self, *, initial=False):
        if self.connector_model == "ae9" and self.update_connectors:
            self.update_connectors()
        if self.page == "playback":
            self.update_signal_activity(self.deferred_snapshot or self.snapshot)
        self.sync_speaker_levels()
        meter = self.optical_meter
        if self.optical_display and not self.defer_meter_presentation("optical", initial or meter.levels is None):
            self.optical_display.set_levels(meter.levels, meter.peaks)
            snapshot = self.deferred_snapshot or self.snapshot
            disabled = (snapshot and snapshot.card and snapshot.card.key in ("ae9", "zxr")
                        and ae9_card.active_value(snapshot.card.settings, "optical") is False)
            path = snapshot.session.optical_path if snapshot and snapshot.session else None
            message = (tr("Optical output disabled") if disabled else meter.message if meter.requested else
                       f"{path.passthrough} · {tr('Measurement unavailable')}" if path and path.passthrough else
                       tr("Measurement unavailable") if snapshot and audio.optical_playback_pcm(snapshot) else
                       tr("No confirmed optical PCM stream"))
            if self.optical_caption and self.optical_caption.get_label() != message:
                self.frame_layout_geometry = None
                self.optical_caption.set_label(message)
            if self.optical_display.get_tooltip_text() != message:
                self.optical_display.set_tooltip_text(message)

    def playback_meter_changed(self, *, initial=False):
        if self.update_connectors:
            self.update_connectors()
        self.update_signal_activity(self.deferred_snapshot or self.snapshot)
        self.sync_speaker_levels()
        if self.defer_meter_presentation("playback", initial or self.playback_meter.levels is None):
            return
        snapshot = self.deferred_snapshot or self.snapshot
        session = snapshot.session if snapshot else None
        monitor = session.monitor if session and (not snapshot.card or snapshot.card.key != "ae9") else None
        unavailable = not session or not (monitor or self.playback_meter.requested)
        if unavailable:
            status = tr("Output monitor unavailable")
        elif not session.playback_active:
            status = tr("No playback signal observed")
        else:
            status = self.playback_meter.message
        summary = tr("Monitor unavailable") if unavailable and self.page == "mixer" else status
        for meter, caption in self.playback_widgets:
            meter.set_levels(self.playback_meter.levels, self.playback_meter.peaks)
            if caption.get_label() != summary:
                self.frame_layout_geometry = None
                caption.set_label(summary)
            if caption.get_tooltip_text() != status:
                caption.set_tooltip_text(status)

    @staticmethod
    def playback_measure_status():
        status = label("", "ob-subtle")
        status.set_wrap(False)
        status.set_ellipsize(Pango.EllipsizeMode.END)
        return status

    @staticmethod
    def playback_channel_names(snapshot, optical=False, *, vertical=False):
        stereo = (_p("left channel", "L"), _p("right channel", "R"))
        if optical or not snapshot.card or snapshot.card.key not in ("ae7", "ae9") or not snapshot.session:
            return stereo
        monitor = snapshot.ae9_playback_pcm() if snapshot.card.key == "ae9" else snapshot.session.monitor
        layout = (monitor.channels if monitor else
                  ae9_card.SURROUND_CHANNELS if snapshot.session.channels == 6 else ae9_card.STEREO_CHANNELS)
        if layout == ae9_card.SURROUND_CHANNELS:
            if vertical:
                return layout
            return tuple(display_text(SPEAKER_NAMES[channel]) for channel in layout)
        return stereo

    reserve_overview_meter = ui_overview.reserve_overview_meter

    def update_meter_channels(self, meter, names):
        if tuple(names) != meter.names:
            meter.set_channel_names(names)
            if not meter.vertical:
                meter.size_rails(self.get_width())
                self.reserve_overview_meter(meter)
            self.frame_layout_geometry = None
            self.request_layout_frame()

    def append_playback_meter(self, parent, *, optical=False, paired=False):
        console = box(V, 8, "capture-console", "overview-meter")
        title = tr("S/PDIF level") if optical else tr("Analog level") if paired else tr("Output level")
        if paired:
            route = "optique" if optical else "analogique"
            title += tr(" · default") if self.snapshot.session.default_output == route else tr(" · non-default")
        console.append(label(title, "ob-value"))
        display = MeterDisplay(self.playback_channel_names(self.snapshot, optical), DRAWING_AVAILABLE)
        console.append(display)
        if not optical:
            self.live_updates.append(lambda snap:
                self.update_meter_channels(display, self.playback_channel_names(snap)))
        status = self.playback_measure_status()
        console.append(status)
        console.set_tooltip_text(tr("Signal measured in PipeWire, before the converter."))
        parent.append(console)
        if optical:
            self.optical_display, self.optical_caption = display, status
            self.optical_meter_changed(initial=True)
        else:
            self.playback_widgets.append((display, status))
            display.size_rails(self.get_width())
            self.reserve_overview_meter(display)

    @staticmethod
    def capture_names(snapshot, key, *, vertical=False):
        source = snapshot.capture_source(key)
        if snapshot.card and snapshot.card.key == "ae9" and source:
            names = source.target.channels
            if len(names) == 6:
                return names if vertical else tuple(display_text(SPEAKER_NAMES[name]) for name in names)
            if len(names) == 2:
                return (_p("left channel", "L"), _p("right channel", "R"))
        return ("Max",) if key == "mic" else (_p("left channel", "L"), _p("right channel", "R"))

    def append_capture_summary(self, parent, key):
        console = box(V, 8, "capture-console", "overview-meter")
        console.append(label(tr("Peak channel level"), "ob-value"))
        names = self.capture_names(self.snapshot, key) if self.snapshot.card and self.snapshot.card.key == "ae9" else ("Max",)
        meter = MeterDisplay(names, DRAWING_AVAILABLE)
        console.append(meter)
        if self.snapshot.card and self.snapshot.card.key == "ae9":
            self.live_updates.append(lambda snap: self.update_meter_channels(meter, self.capture_names(snap, key)))
        status = label("", "ob-subtle")
        console.append(status)
        parent.append(console)
        self.capture_summaries.append((key, meter, status))

    connector_states = ui_connections.connector_states

    def ae9_connector_states(self, snapshot=None):
        return ui_connections.ae9_connector_states(self, snapshot,
            selected_output=selected_output, speaker_layouts=SPEAKER_LAYOUTS)

    def render_connections(self, card):
        return ui_connections.render_connections(self, card,
            gtk=Gtk, panel=panel, label=label, artwork=artwork, capped_width=capped_width, ae9_acm_artwork=ae9_acm_artwork, display_text=display_text, drawing_available=DRAWING_AVAILABLE)

    def render_acm_controls(self):
        return ui_connections.render_acm_controls(self,
            panel=panel)

    sync_acm_connector_controls = ui_connections.sync_acm_connector_controls

    draw_connector_marker = ui_connections.draw_connector_marker

    def draw_connector_jacks(self, cr, width, height, crop, ports, states, *, acm=False):
        return ui_connections.draw_connector_jacks(self, cr, width, height, crop, ports, states, acm=acm,
            display_text=display_text)

    def draw_ae9_acm_jacks(self, cr, width, height, crop, ports, states):
        return ui_connections.draw_ae9_acm_jacks(self, cr, width, height, crop, ports, states,
            display_text=display_text)

    def output_hint(self, button, port, choices):
        if self.optical_default():
            hint = (tr("Select the RCA Direct stereo profile · PCM 1.") if port == audio.RCA_DIRECT and port in choices else
                    tr("Return to analog, then select {port}.").format(port=display_text(port)) if port in choices else
                    tr("Return unavailable: PCM 0 target or port unconfirmed. See Playback."))
            button.set_tooltip_text(hint)
        elif self.snapshot.card and self.snapshot.card.key == "ae9":
            button.set_tooltip_text(tr("Port available in the active ACP profile") if port in choices else
                                    tr("Port unavailable in the active ACP profile"))
        elif button.get_tooltip_text():
            button.set_tooltip_text(None)

    def request_output(self, _button, port):
        card = self.snapshot.card
        if port == audio.RCA_DIRECT:
            self.confirm_mint_output("output", port)
        elif self.optical_default():
            if port in audio.optical_return_ports(self.snapshot):
                self.confirm_default(_button, port)
        elif audio.direct_pcm1(self.snapshot):
            choice = ui_footer.output_choice(self.snapshot, port)
            if choice == "Enceintes":
                master = card.settings.get("sbx_master")
                if master and master.value is not None:
                    self.request_processing("SBX" if master.value else "DSP")
                else:
                    self.write_message = tr("Control unavailable for this output.")
                    self.sync_controls()
                return
            self.confirm_mint_output("output", choice)
        elif port != (card.requested_output if card and card.key == "zxr" else selected_output(self.snapshot)):
            self.request_setting("output", port)

    def confirm_default(self, button, port=None):
        path = self.ready_optical
        destination = audio.optical_destination(self.snapshot)
        if not path or not destination or path != audio.optical_target(self.snapshot) or self.command_busy():
            return
        revision = self.output_revision
        context = audio.optical_context(self.snapshot)
        name = "S/PDIF" if destination == "optique" else tr("analog")
        if port:
            name += f" · {display_text(port)}"
        detail = "" if path.optical else (tr("The combined profile preserves inputs but may interrupt playback and capture. "))
        if destination == "analogique":
            detail += tr("The sample rate is preserved. If needed, check the clock in Playback after returning.") + "\n\n"

        def closed(dialog, result):
            try:
                if dialog.choose_finish(result) != 1:
                    return
            except GLib.Error:
                return
            if (revision != self.output_revision or self.command_busy() or self.ready_optical != path
                    or audio.optical_context(self.deferred_snapshot or self.snapshot) != context):
                self.write_message = tr("Switch canceled: the output or session changed.")
                self.sync_controls()
                return
            self.discard_volume()
            self.queue_request(path, destination=destination, context=context, port=port)

        self.choose_dialog(Gtk.AlertDialog(message=tr("Set {output} as the default output?").format(output=name),
                        detail=detail + tr("Volume may differ. Pinned streams keep their destination."),
                        buttons=[tr("Cancel"), _p("confirm selection", "Select")], cancel_button=0, default_button=0), closed)

    def confirm_mint_output(self, key, value):
        optical = self.optical_default() and key == "output" and value == audio.RCA_DIRECT
        target = self.ready_optical if optical else self.ready_target
        if not target or self.command_busy():
            return
        if (target != audio.optical_rca_target(self.snapshot) if optical
                else value not in (audio.processing_choices(self.snapshot) if key == "processing"
                                   else audio.choices_for(self.snapshot, key))):
            return
        self.discard_volume()
        self.discard_balance()
        ae9 = not optical and target.model == "ae9"
        read_context = audio.ae9_switch_basis if ae9 else audio.optical_context if optical else audio.mint_context
        if ae9 and key == "processing":
            read_context = lambda snap: audio.ae9_processing_basis(snap, value)
        mode = (value if key in ("processing", "processed_mode") else
                "Direct" if key == "output" and value == audio.RCA_DIRECT and not optical
                and not audio.direct_pcm1(self.snapshot) else None)
        approved = audio.clock_consent(self.snapshot, mode=mode) if mode else None
        if mode and not approved and audio.rate_card_key(self.snapshot.card):
            self.write_message = tr("Clock unconfirmed. Check the PCM, profile and allowed rates.")
            self.sync_controls()
            return
        revision = self.output_revision
        context = read_context(self.snapshot)
        port_change = key == "output" and value in audio.DIRECT_PORTS and audio.direct_pcm1(self.snapshot)
        if key == "processing":
            destination = value
        elif value in audio.DIRECT_PORTS:
            destination = f"{display_text(value)} · PCM 1"
        else:
            destination = f"{display_text(value)} · PCM 0"
        if key == "stream_layout":
            destination = (tr("Stereo (2.0)") if value == 2 else "5.1") + " · PCM 0"
        route = target.analog_route if optical else target.route
        stops_optical = (value == audio.RCA_DIRECT and "+output:optical_out" in route.profile_name
                         and "+output:optical_out" not in (route.alternate_profile_name or ""))
        if key == "processed_mode":
            destination = tr("Speakers · PCM 0, then {mode}").format(mode=value)

        offer_auto = (not optical and not ae9 and key == "output" and value == audio.RCA_DIRECT
                      and audio.zxr_offer_direct_auto(self.snapshot))

        def closed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            if not accepted:
                return
            if (revision != self.output_revision or self.command_busy()
                    or (self.ready_optical if optical else self.ready_target) != target
                    or read_context(self.deferred_snapshot or self.snapshot) != context
                    or approved and approved != audio.clock_consent(self.deferred_snapshot or self.snapshot, mode=mode)):
                self.write_message = tr("Switch canceled: the output or session has changed.")
                self.sync_controls()
                return
            self.discard_volume()
            if approved and key in ("processing", "processed_mode") and (not ae9 or mode != "Direct" or clock_detail):
                self.queue_request(target, processing=mode, mint_expected=context, approved_mode=approved)
            elif key == "processing":
                self.queue_request(target, processing=destination, mint_expected=context)
            else:
                options = {"release_direct_rate": True} if offer_auto else {}
                if approved and mode == "Direct" and not offer_auto and self.snapshot.session.graph_clock.forced_rate:
                    options["approved_mode"] = approved
                self.queue_request(target, setting=key, value=value, mint_expected=context, **options)

        if key == "output" and not optical and target.route.name == ae9_card.UPSTREAM_OUTPUT_PORT:
            self.choose_dialog(Gtk.AlertDialog(
                message=f"{display_text(value)} ?",
                detail=tr("Volume may differ. Pinned streams keep their destination."),
                buttons=[tr("Cancel"), _p("confirm selection", "Select")], cancel_button=0, default_button=0), closed)
            return
        if port_change:
            self.choose_dialog(Gtk.AlertDialog(
                message=f"{destination} ?",
                detail=tr("Both Direct outputs share the same software volume. Check the level before switching."),
                buttons=[tr("Cancel"), _p("confirm selection", "Select")], cancel_button=0, default_button=0), closed)
            return
        title = (f"{display_text('Traitement')} · {destination} ?" if key == "processing" else
                 tr("Switch the output profile to {destination}?").format(destination=destination))
        clock_detail = ""
        if optical:
            clock_detail = "\n\n" + tr("The sample rate is preserved. If needed, check the clock in Playback after returning.")
        elif approved and mode != "Direct":
            clock = self.snapshot.session.graph_clock
            clock_detail = "\n\n" + tr(
                "For the entire PipeWire graph, including other streams and devices, "
                "force the rate from {old} to {new} Hz. Keep the forced quantum at {quantum} frames "
                "(0 = automatic). Saved settings are unchanged.").format(
                    old=clock.forced_rate, new=approved.plan.rate, quantum=clock.forced_quantum)
            if clock.forced_rate and approved.replace_forcing and clock.forced_rate != approved.plan.rate:
                clock_detail += "\n" + tr("Setting origin unconfirmed") + "\n" + tr("Replace the current forced rate for this session only.")
        elif not optical and key == "output" and value == audio.RCA_DIRECT and audio.zxr_auto_direct_release(self.snapshot):
            message = tr("In Direct, Open Blaster will release its {rate} limit for the entire PipeWire graph "
                         "and keep the quantum. The rate may change only after playback stops.")
            clock_detail = "\n\n" + message.format(rate=rate_text(self.snapshot.session.graph_clock.forced_rate))
        elif offer_auto or approved and mode == "Direct" and self.snapshot.session.graph_clock.forced_rate:
            clock_detail = "\n\n" + self.direct_auto_detail(self.snapshot)
        confirm = (tr("Direct + Auto") if offer_auto or approved and mode == "Direct" and clock_detail else
                   destination if key == "processing" else tr("Switch profile"))
        self.choose_dialog(Gtk.AlertDialog(message=title,
                        detail=(tr("This RCA Direct profile removes the S/PDIF output. ") if stops_optical else "")
                        + tr("Playback and capture may be interrupted. The new output may have a different volume. Open Blaster will leave pinned streams in place.")
                        + clock_detail,
                        buttons=[tr("Cancel"), confirm], cancel_button=0, default_button=0
                        ), closed)

    def request_setting(self, key, value):
        target = self.ready_target
        if target and value in audio.choices_for(self.snapshot, key):
            if key == "sbx_master":
                self.request_processing("SBX" if value else "DSP")
                return
            if target.model == "ae9" and key == "line_virtual" and value:
                self.confirm_ae9_action(target, tr("Lower the headphone volume first. The headphone mix will play through the RCA speakers at headphone volume and mute the headphone jack."), setting=key, value=value)
                return
            if target.model in ("ae7", "ae9") and (
                    key == "stream_layout" or key == "output" and target.route.name == ae9_card.UPSTREAM_OUTPUT_PORT):
                self.confirm_mint_output(key, value)
                return
            if type(value) is not int:
                self.discard_volume()
            self.queue_request(target, setting=key, value=value)
        else:
            LOG.debug("Réglage %s indisponible · cible confirmée=%s.", key, target is not None)

    def audio_select(self, title, current, values, permitted, show, choose, read=None, *,
                     readback_only=(), immediate=False, reapply=False):
        button = Gtk.MenuButton()
        button.add_css_class("playback-select")
        face = select_face(show(current))
        button.set_child(face)
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        popover = Gtk.Popover(has_arrow=False, position=Gtk.PositionType.BOTTOM)
        popover.add_css_class("audio-options")
        options = box(V, 2)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                     max_content_height=260, propagate_natural_height=True)
        buttons = {}
        last_state = None
        button_ref = button.weak_ref()

        def submit(value):
            menu = button_ref()
            if menu is not None and menu.is_ancestor(self.grid):
                choose(value)
            return GLib.SOURCE_REMOVE

        def picked(option, value):
            menu = option.get_ancestor(Gtk.Popover)
            if menu is not None:
                menu.popdown()
                if reapply or value != current:
                    if immediate:
                        submit(value)
                    else:
                        self.ui_callbacks.idle(submit, value)

        for value in dict.fromkeys(values if current is None else (*values, current)):
            if value in readback_only:
                continue
            text = label(show(value))
            text.set_wrap(False)
            text.set_ellipsize(Pango.EllipsizeMode.END)
            option = Gtk.Button(child=text, sensitive=value in permitted)
            option.set_tooltip_text(show(value))
            option.add_css_class("audio-option")
            buttons[value] = option
            self.ui_callbacks.connect(option, "clicked", picked, value)
            options.append(option)

        def update(value, allowed, paused=False):
            nonlocal current, last_state
            state = (value, allowed, paused)
            if state == last_state:
                return
            current = value
            last_state = state
            face.get_first_child().set_label(show(value))
            if paused:
                button.set_tooltip_text(tr("Saved setting: {value}").format(value=show(value)))
            elif getattr(button, "help_topic", None):
                button.set_tooltip_text(button.help_tooltip)
            for item, option in buttons.items():
                (option.add_css_class if item == value else option.remove_css_class)("selected")
                option.update_state([Gtk.AccessibleState.PRESSED], [
                    int(Gtk.AccessibleTristate.TRUE if item == value else Gtk.AccessibleTristate.FALSE),
                ])
                option.set_sensitive(item in allowed)

        if read:
            self.live_updates.append(lambda snap: update(*read(snap)))
        update(*(read(self.snapshot) if read else (current, permitted)))

        owner = button.weak_ref()

        def open_menu(_popover):
            menu = owner()
            if menu is None:
                return
            width = max(215, menu.get_width() - 12)
            if scroller.get_size_request()[0] != width:
                scroller.set_size_request(width, -1)
            selected = buttons.get(current)
            if selected and selected.is_sensitive():
                selected.grab_focus()

        self.ui_callbacks.connect(popover, "show", open_menu)
        scroller.set_child(options)
        popover.set_child(scroller)
        button.set_popover(popover)
        return button

    def setting_control(self, parent, snapshot, key, title, labels=None, note=None, analog=False):
        card = snapshot.card
        setting = card.settings.get(key) if card else None
        parent.append(label(title, "ob-value" if analog else "ob-subtle"))
        if setting is None:
            parent.append(label(tr("Unavailable in this configuration"), "ob-subtle"))
            return
        names = labels or {}
        manual_eq = card.key == "zxr" and key == "eq_preset"

        def show(value):
            if value is None:
                return tr("Value unavailable")
            if manual_eq and value == "Custom":
                return tr("Manual setting")
            return names.get(value, tr(str(value)))
        choices = audio.choices_for(snapshot, key)
        values = (audio.headphone_profiles(setting.choices) if key == "headphone_profile" and card.key != "ae9"
                  else setting.choices)
        read = lambda snap: (snap.card.settings[key].value, audio.choices_for(snap, key))
        button = self.audio_select(title, setting.value, values, choices, show,
                                   lambda value: self.request_setting(key, value), read,
                                   readback_only=("Custom",) if manual_eq else (),
                                   reapply=card.key == "ae9" and key == "eq_preset")
        button.set_name(f"audio-control-{key}")
        topic = {"filter": "pcm", "speakers": "speakers", "eq_preset": "eq",
                 "sbx_smart_mode": "sbx", "optical": "optical", "mirror": "optical"}.get(key)
        if topic:
            help_text.attach_help(button, topic)
        parent.append(button)
        self.setting_widgets.append((button, key))
        if analog and note:
            parent.append(label(note, "ob-subtle"))

    def render_headphone_gain(self, parent, snapshot):
        title = tr("Headphone gain · ALSA")
        parent.append(label(title, "ob-value"))
        setting = snapshot.card.settings.get("gain")
        if setting is None:
            parent.append(label(tr("Headphone gain unavailable"), "ob-subtle"))
            return
        names = {"Low": "Low (IEM) · 16–31 Ω", "Normal": "Normal · 32–149 Ω",
                 "High": "High · 150–600 Ω"}
        choices = audio.choices_for(snapshot, "gain")
        select = self.audio_select(title, setting.value, setting.choices, choices,
                                   lambda value: names.get(value, value),
                                   lambda value: self.request_setting("gain", value),
                                   lambda snap: (snap.card.settings["gain"].value, audio.choices_for(snap, "gain")))
        select.set_name("audio-control-gain")
        self.setting_widgets.append((select, "gain"))
        parent.append(select)
        parent.append(label(
            tr("Low, Normal and High are hardware Headphone Gain settings exposed by ALSA. Choose the setting that matches your headphones."),
            "ob-subtle",
        ))

    def available_channels(self):
        snapshot = self.snapshot
        if not self.channel_plan or self.command_busy() or self.test_cancel:
            return ()
        if snapshot is None or snapshot.card is None:
            return ()
        if snapshot.simulated:
            limit = ("FL", "FR") if snapshot.card.key == "ae7" else self.channel_plan.names
            return tuple(channel for channel in self.channel_plan.names
                         if channel in limit and snapshot.card.key != "zxr")
        if self.ready_target and self.ready_target == snapshot.playback_target() and audio.can_test_channels(snapshot):
            return tuple(c for c in audio.testable_channels(snapshot) if c in self.channel_plan.names)
        return ()

    def set_test_notice(self, message, *, target=None):
        if self.test_notice_timer:
            GLib.source_remove(self.test_notice_timer)
            self.test_notice_timer = 0
        previous_banner = self.test_banner
        self.test_banner = (target, message) if message and not self.channel_plan else None
        self.test_notice = None if self.test_banner else message
        if message:
            self.test_notice_timer = GLib.timeout_add(5000, self.expire_test_notice)
        if (previous_banner or self.test_banner) and not self._closed:
            self.sync_controls()

    def expire_test_notice(self):
        self.test_notice_timer = 0
        self.set_test_notice(None)
        self.sync_channel_plan()
        return GLib.SOURCE_REMOVE

    def sync_channel_plan(self):
        self.sync_speaker_levels()
        plan = self.channel_plan
        snapshot = self.snapshot
        if not plan or snapshot is None:
            return
        selected = self.channel_selection
        title = plan.names[selected]
        simulated = snapshot.simulated
        available = self.available_channels()
        if self.test_active:
            status = f"{tr("Simulated test") if simulated else tr("Test running")} · {title}"
        elif self.test_cancel:
            status = tr("Test stopped.") if self.test_cancel.is_set() else tr("Preparing test…")
        else:
            blocker = (audio.zxr_test_blocker(snapshot) if not simulated and snapshot.card
                       and snapshot.card.key == "zxr" else None)
            status = self.test_notice or blocker or (tr("Select a channel to test it.") if selected in available
                                          else tr("Test unavailable for the selected channel."))
        plan.sync(selected, self.test_active, available, bool(self.test_cancel or self.test_timer), status)

    def choose_channel(self, _button, channel):
        self.channel_selection = channel
        self.set_test_notice(None)
        if channel in self.available_channels():
            self.run_channel_test((channel,))
        self.sync_channel_plan()

    def start_channel_test(self, _button):
        self.run_channel_test(self.available_channels())

    def run_channel_test(self, channels):
        snapshot = self.snapshot
        if not channels or snapshot is None:
            return
        self.set_test_notice(None)
        if snapshot.simulated:
            remaining = iter(channels)

            def step():
                self.test_timer = 0
                self.test_active = next(remaining, None)
                if self.test_active:
                    self.channel_selection = self.test_active
                    self.test_timer = GLib.timeout_add(1100, step)
                else:
                    self.set_test_notice(tr("Simulated test complete."))
                self.sync_channel_plan()
                return GLib.SOURCE_REMOVE

            step()
        elif self.ready_target:
            self.discard_volume()
            detail = tr("Check the connections and lower the volume before testing {channels}.")
            self.confirm_ae9_action(self.ready_target, detail.format(channels=", ".join(channels)), channels=channels)

    def show_active_channel(self, token, channel):
        if token is self.test_cancel and not token.is_set() and self.channel_plan:
            self.channel_selection = self.test_active = channel
            self.sync_channel_plan()
        return GLib.SOURCE_REMOVE

    def stop_channel_test(self, *_):
        if self.test_timer:
            GLib.source_remove(self.test_timer)
            self.test_timer = 0
            self.set_test_notice(tr("Simulated test stopped."))
        if self.test_cancel:
            self.test_cancel.set()
            if self.request and "channels" in self.request[1]:
                self.request = None
                self.test_cancel = None
                self.set_test_notice(tr("Test canceled."))
        self.test_active = None
        self.sync_channel_plan()

    def render_balance(self, parent, snapshot, output, *, compact=False):
        if not compact:
            parent.append(Gtk.Separator())
        title = tr("Left/right balance")
        if snapshot.card.key == "ae9" and len(audio.ae9_channel_names(snapshot)) == 6:
            title += " · FL / FR"
        parent.append(label(title, "ob-value"))
        row = box(H, 10)
        setting = Gtk.Scale.new_with_range(H, -100, 100, 1)
        setting.set_name("audio-control-playback-balance")
        setting.add_css_class("ob-volume-fader")
        setting.add_css_class("playback-balance")
        setting.set_draw_value(False)
        setting.set_hexpand(True)
        setting.update_property([Gtk.AccessibleProperty.LABEL], [title])
        center = Gtk.Button(child=label(tr("Center")))
        center.add_css_class("playback-button")
        for widget in (label(_p("left channel", "L")), setting, label(_p("right channel", "R"))):
            row.append(widget)
        if not compact:
            row.append(center)
        parent.append(row)
        if compact:
            parent.append(center)
        status = label("", "ob-subtle")
        if self.page == "mixer" and not snapshot.simulated:
            # Reserve both wrapped warnings at the current font and width.
            messages = Gtk.Stack()
            messages.add_child(status)
            messages.add_child(label(tr("Per-channel balance unconfirmed"), "ob-subtle"))
            messages.add_child(label(tr("Raise the volume to adjust the balance."), "ob-subtle"))
            parent.append(messages)
        else:
            parent.append(status)
        setting.set_sensitive(snapshot.simulated)
        center.set_sensitive(snapshot.simulated)
        if snapshot.simulated:
            key = snapshot.card.key, output
            setting.set_value(self.balance.get(key, 0))

            def display(slider):
                value = round(slider.get_value())
                self.balance[key] = value
                status.set_label(self.balance_text(value))

            self.ui_callbacks.connect(setting, "value-changed", display)
            self.ui_callbacks.connect(center, "clicked", lambda *_: setting.set_value(0))
            display(setting)
            return

        self.balance_controls = setting, center, status

        def read(snap):
            return audio.playback_balance(snap)

        def submit(value):
            if audio.can_balance(self.snapshot, self.ready_target):
                self.queue_request(self.ready_target, balance=value)

        value = read(snapshot)
        setting.set_value(value or 0)
        status.set_label(self.balance_text(value))
        self.bind_level_slider(setting, submit, lambda value: status.set_label(self.balance_text(value)), read=read)
        self.ui_callbacks.connect(center, "clicked", lambda *_: setting.set_value(0))

    @staticmethod
    def balance_text(value):
        if not value:
            return tr("Centered")
        side = tr("Left") if value < 0 else tr("Right")
        return f"{side} · {abs(value)} %"

    def discard_balance(self):
        if self.balance_controls:
            scale = self.balance_controls[0]
            self.cancel_level_timer(scale)
            if self.level_drag is scale:
                self.level_drag = None

    def sync_balance(self, target):
        if not self.balance_controls or self.snapshot is None:
            return
        setting, center, status = self.balance_controls
        enabled = audio.can_balance(self.snapshot, target)
        setting.set_sensitive(enabled)
        center.set_sensitive(enabled)
        if not enabled:
            gains = audio.playback_gains(self.snapshot)
            status.set_label(tr("Raise the volume to adjust the balance.") if gains and not max(gains[:2])
                             else tr("Per-channel balance unconfirmed"))
        elif setting not in self.level_timers and self.level_drag is not setting:
            status.set_label(self.balance_text(round(setting.get_value())))

    place_analog_parts = ui_playback.place_analog_parts

    def detail_grid(self, items, breakpoints, spans=None, *, initial_width=0):
        grid = Gtk.Grid(column_homogeneous=True, column_spacing=10, row_spacing=10)
        columns = next((count for minimum, count in breakpoints if initial_width >= minimum), 1)
        for index, item in enumerate(items):
            item.set_hexpand(True)
            grid.attach(item, index % columns, index // columns, 1, 1)
        self.detail_grids.append((grid, items, breakpoints, spans))
        return grid

    def place_detail_grids(self):
        mixer_columns = 1
        if self.mixer_strips:
            layout = self.layout
            # A wide strip row can hold the shell wider than the viewport.
            mixer_width = layout.panel_width(self.get_width())
            proportional = layout.mixer_wide and layout.sidebar == 250
            if proportional:
                inputs = len(self.mixer_strips) - 2
                pitch = (mixer_width + layout.gap) / (inputs + 2)
                mixer_width = round(inputs * pitch - layout.gap)
            elif layout.mixer_wide:
                mixer_width = (mixer_width - layout.gap) // 2
            playback = self.panels[1]
            allocated, bounds = playback.compute_bounds(self.grid)
            if allocated:
                mixer_width -= round(bounds.get_width()) - playback.get_width()
            strip_width = max(strip.measure(H, -1)[0] for strip in self.mixer_strips)
            spacing = self.mixer_strips[0].get_parent().get_column_spacing()
            inputs = len(self.mixer_strips) - 2
            for count, threshold in ((inputs, 780 if inputs == 4 else 610), (2, 440)):
                if mixer_width >= max(threshold, count * strip_width + (count - 1) * spacing):
                    mixer_columns = count
                    break
        for grid, items, breakpoints, spans in self.detail_grids:
            effects = grid.has_css_class("sbx-effects")
            width = self.grid.get_width() if effects else grid.get_width()
            if self.page == "equalizer":
                # The previous row may still force the shell wider than the
                # window. Only count space the grid will keep after reflow.
                width -= max(0, self.shell.get_width() - self.get_width())
                if items and items[0].has_css_class("eq-band"):
                    spacing = grid.get_column_spacing()
                    minimum = max(item.measure(H, -1)[0] for item in items)
                    breakpoints = tuple((max(limit, count * (minimum + spacing) - spacing), count)
                                        for limit, count in breakpoints)
            if not width and (grid.has_css_class("mixer-app-row")
                              or items and items[0].has_css_class("mixer-app-row")):
                # The replacement has not received its first allocation yet.
                continue
            if grid.has_css_class("recording-mic-options") and width:
                gap = self.layout.gap
                if grid.get_column_spacing() != gap:
                    grid.set_column_spacing(gap)
            if items and items[0] in self.mixer_strips:
                columns = min(mixer_columns, len(items))
                spacing = grid.get_column_spacing()
                if proportional and mixer_columns == len(self.mixer_strips) - 2:
                    # Account for the two panel borders/paddings and their
                    # different number of inter-strip gaps.
                    pitches = ((self.panels[1].get_width() + spacing) / 2,
                               (self.panels[2].get_width() + spacing) / mixer_columns)
                    margin = max(0, round((grid.get_parent().get_width() + spacing
                                           - columns * min(pitches)) / 2)) if min(pitches) > spacing else 0
                elif columns < mixer_columns and not proportional:
                    # Center the two outputs on the same strip pitch as the inputs.
                    available = min(mixer_width, grid.get_parent().get_width()) + spacing
                    margin = (available * (mixer_columns - columns)) // (2 * mixer_columns)
                else:
                    margin = 0
                if grid.get_margin_start() != margin:
                    grid.set_margin_start(margin)
                    grid.set_margin_end(margin)
            else:
                columns = next((count for minimum, count in breakpoints if width >= minimum), 1)
            manager = grid.get_layout_manager()
            visible_items = (item for item in items if item.get_visible()) if grid.has_css_class("help-grid") else items
            for index, item in enumerate(visible_items):
                cell = manager.get_layout_child(item)
                wide = spans and columns == len(items)
                column = sum(spans[:index]) if wide else index % columns
                row = index // columns
                span = spans[index] if wide else 1
                if effects and columns == 2:
                    column, span = (1 if index == len(items) - 1 else column * 2), 2
                if cell.get_column() != column or cell.get_row() != row or cell.get_column_span() != span:
                    cell.set_column(column)
                    cell.set_row(row)
                    cell.set_column_span(span)
        if self.mixer_strips:
            self.align_mixer_strips(self.mixer_strips)

    ae9_readbacks = ui_diagnostic.ae9_readbacks

    def ae9_calibration(self, snapshot, parent, configuration):
        expander = Gtk.Expander(label=tr("Speaker calibration"))
        body = box(V, 8)
        expander.set_child(body)
        parent.append(expander)
        if configuration in ("2.0", "4.0"):
            body.append(label(tr("No subwoofer in this layout. Redirection reduces bass."), "ob-subtle"))
        for key, title in (("speaker_redirect", tr("Bass redirection")),
                           ("speaker_crossover", tr("Cutoff (Hz)")),
                           ("speaker_sub_boost", tr("Subwoofer boost"))):
            self.detail_control(body, snapshot, key, title)
        channels = []
        for i, code in enumerate(ae9_card.SURROUND_CHANNELS):
            row = box(V, 4)
            row.append(label(f"{code} · {display_text(SPEAKER_NAMES[code])}", "ob-value"))
            self.detail_control(row, snapshot, f"speaker_level_{i}", tr("Level (dB)"))
            self.detail_control(row, snapshot, f"speaker_distance_{i}", tr("Distance (cm)"))
            row.set_valign(Gtk.Align.START)
            channels.append(row)
        body.append(self.detail_grid(channels, ((520, 2),)))
        return expander

    def local_peq(self, parent):
        return ui_peq_editor.local_peq(self, parent, engine=peq, drawing_available=DRAWING_AVAILABLE)

    def confirm_ae9_action(self, target, detail, **change):
        basis = audio.channel_test_basis if "channels" in change else audio.ae9_setup_basis
        expected = basis(self.snapshot)
        page = self.page

        def closed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            if not accepted or self.page != page or self.command_busy() or self.ready_target != target:
                return
            latest = self.deferred_snapshot or self.snapshot
            if expected != basis(latest):
                self.write_message = tr("Switch canceled: the output or session has changed.")
                self.sync_controls()
                return
            if "channels" in change:
                if not all(c in self.available_channels() for c in change["channels"]):
                    return
                self.test_cancel = Event()
            self.queue_request(target, mint_expected=expected, **change)

        self.choose_dialog(Gtk.AlertDialog(message=display_text(target.route.output), detail=detail,
                        buttons=[tr("Cancel"), tr("Continue")], cancel_button=0, default_button=0
                        ), closed)

    def render_analog(self, snapshot):
        return ui_playback.render_analog(self, snapshot,
            panel=panel, selected_output=selected_output, stat=stat, display_text=display_text,
            audio_configuration=audio_configuration, playback_heading=playback_heading,
            Gtk=Gtk, box=box, label=label)

    def append_profile_choices(self, parent, snapshot):
        return ui_playback.append_profile_choices(self, parent, snapshot,
            playback_icon=playback_icon)

    def append_speaker_choices(self, parent, snapshot, title, note=None):
        ui_playback.append_speaker_choices(self, parent, snapshot, title, note,
            playback_icon=playback_icon)

    speaker_configuration = staticmethod(ui_playback.speaker_configuration)

    def append_analog_plan(self, analog, settings, snapshot, output, configuration, names, *, calibration=None):
        return ui_playback.append_analog_plan(self, analog, settings, snapshot, output, configuration, names,
            display_text=display_text, ChannelPlan=ChannelPlan, calibration=calibration, drawing=DRAWING_AVAILABLE)

    render_playback = ui_playback.render_playback

    def render_playback_formats(self, snapshot):
        return ui_playback.render_playback_formats(self, snapshot,
            panel=panel, stat=stat, pcm_text=pcm_text, drawing_available=DRAWING_AVAILABLE)

    def build_signal_path(self):
        path = box(V, 8, "identity-signal-path")
        path.set_vexpand(True)
        path_modes = Gtk.Box(orientation=V, spacing=4, homogeneous=True, halign=Gtk.Align.FILL)
        path_modes.add_css_class("signal-path-toggle")
        for key, title in (("analog", tr("Analog")), ("optical", "S/PDIF")):
            button = Gtk.Button(label=title)
            button.add_css_class("playback-button")
            button.update_state([Gtk.AccessibleState.PRESSED], [int(Gtk.AccessibleTristate.FALSE)])
            self.ui_callbacks.connect(button, "clicked", self.select_signal_path, key)
            self.path_buttons[key] = button
            path_modes.append(button)
        path.append(path_modes)
        path.append(Gtk.Separator())

        diagram = self.add_signal_diagram(path, (
            (tr("Incoming stream"), "media-playback-start-symbolic"),
            ("PipeWire", "pipewire-symbolic"),
            ("ALSA", "alsa-symbolic"),
            (tr("Card and output"), "audio-card-symbolic"),
        ))
        incoming_stage, graph_stage, pcm_stage, last = diagram.stages
        output_icon = last.output
        output_kind = None

        comparison = label("", "ob-subtle")
        comparison.set_wrap(False)
        comparison.set_width_chars(10)
        comparison.set_max_width_chars(10)
        comparison.set_ellipsize(Pango.EllipsizeMode.END)
        comparison.set_hexpand(True)
        readings = box(V, 4)
        readings.append(self.path_status)
        readings.append(comparison)
        path.append(readings)

        def update(snap):
            nonlocal output_kind
            if self.default_output_selector(snap):
                # A pinned stream can keep playing on the non-default sink.
                self.path_view = "optical" if self.overview_routes(snap)[0] else "analog"
            optical = self.path_view == "optical"
            session, card = snap.session, snap.card
            sink = (session.optical_sink if optical else session.analog_sink) if session else None
            sink_id = (session.optical_node if optical else session.analog_node) if session else None
            unavailable = self.path_unavailable(snap, optical)
            entries = () if unavailable else session.applications
            flows = {}
            linked_apps = {}
            path_rates = set()
            for entry in entries:
                if sink_id in entry.sink_nodes:
                    path_rates.add(entry.rate)
                    if not entry.system_sound:
                        flows.setdefault(entry.title, set()).add(entry.rate)
                        linked_apps[entry.title, entry.desktop_id, entry.icon_name] = entry
            sources = []
            for title, observed_rates in flows.items():
                frequencies = [rate_text(rate) for rate in sorted(r for r in observed_rates if r)]
                if None in observed_rates:
                    frequencies.append(tr("Unknown sample rate"))
                sources.append(f"{title} · {' / '.join(frequencies)}")

            rate = (session.optical_rate if optical else session.node_rate) if session else None
            encoding = (session.optical_format if optical else session.node_format) if session else None
            node = tr("Output unconfirmed")
            if sink:
                node = tr("Optical output") if optical else tr("Analog output")
                node += "\n" + (rate_text(rate) if rate else tr("Unknown sample rate"))
                if encoding:
                    node += f" · {encoding}"

            clock = session.graph_clock if session else None
            mode = (tr("Forced") if clock.forced_rate else tr("Auto")) if clock else ""
            diagram.set_stage_title(1, f"PipeWire · {mode}" if mode else "PipeWire", wrap=bool(mode))
            graph_stage.format_values(rate if sink else None, rate_text, encoding if sink else None)
            pcm_rate = pcm_encoding = None
            observed = None if optical else zxr_pcm0_view(snap)
            pcm_title = observed.pcm if observed and card.pcm and card.pcm_confirmed else "ALSA"
            if not optical and card and card.key == "zxr" and card.pcm_endpoint == "pcm1p" and card.pcm_confirmed:
                pcm_title = playback_pcm_name(card)
            diagram.set_stage_title(2, pcm_title)
            pcm = observed.pcm if observed else tr("PCM format not observed")
            if optical and session and session.optical_path and session.optical_path.pcm and session.optical_running:
                pcm_rate = session.optical_rate
                pcm_encoding = session.optical_path.pcm_format
            elif optical and (reading := audio.optical_playback_pcm(snap)):
                (pcm_rate, _), pcm_encoding = reading
            if optical and pcm_rate:
                pcm = tr("PCM 4 · {rate}\nStereo · {format}").format(
                    rate=rate_text(pcm_rate), format=pcm_encoding or tr("Unknown format"))
            elif optical and session and session.optical_path and session.optical_path.passthrough:
                pcm_rate = session.optical_rate
                pcm_encoding = session.optical_path.passthrough
                pcm = f"PCM 5 · {rate_text(pcm_rate)}\n{pcm_encoding}"
            if card and card.pcm and card.pcm_confirmed and not optical:
                pcm_rate, channels = card.pcm
                pcm_encoding = card.pcm_format
                name = "ALSA" if observed else playback_pcm_name(card)
                channels_text = tr("Stereo") if channels == 2 else _n("{count} channel", "{count} channels", channels).format(count=channels)
                pcm = f"{name} · {rate_text(pcm_rate)}\n{channels_text} · {card.pcm_format or tr("Unknown format")}"

            output = ("S/PDIF" if sink else tr("S/PDIF unconfirmed")) if optical else selected_output(snap)
            port = audio.DIRECT_PORTS.get(output, output)
            destination_details = display_text(output)
            treatment = tr("Output")
            if card:
                destination_details = f"{card.name}\n{display_text(output)}"
                if not optical:
                    display = observed.summary if observed else audio.treatment_display(card)
                    treatment = observed.sbx if observed else display.removesuffix(tr(" · effective path unconfirmed"))
                    if treatment == tr("Processing unconfirmed"):
                        treatment = tr("Unknown mode")
                    destination_details += f"\n{display}"

            app = next(iter(linked_apps.values())) if len(linked_apps) == 1 else None
            fallback = "media-playback-start-symbolic"
            if flows:
                count = len(linked_apps)
                heading = app.title if app else _n("{count} app", "{count} apps", count).format(count=count)
                detail = "\n".join(sources)
            elif unavailable:
                heading, detail = tr("Unknown state"), unavailable
            elif (session.optical_running if optical else session.playback_active):
                heading = tr("Unknown app")
                detail = tr("Output active · application not identified")
                fallback = "signal-unknown-app"
            else:
                heading, detail = tr("No stream"), tr("No stream identified")
            incoming_stage.application(app, application_image, fallback)
            diagram.set_stage_title(0, heading, wrap=not flows)
            if flows:
                rates = set().union(*flows.values())
                incoming_stage.stream_rates(rates, rate_text)
            else:
                incoming_stage.badges.set_visible(False)
            pcm_stage.format_values(pcm_rate, rate_text, pcm_encoding)
            diagram.set_stage_title(3, output if optical else treatment,
                                    wrap=not optical and treatment == tr("Unknown mode"))
            diagram.set_stage_reading(0, detail)
            graph_detail = f"{sink}\n{node}" if sink else node
            diagram.set_stage_reading(1, f"{graph_detail}\n{playback_clock_text(snap)}")
            diagram.set_stage_reading(2, pcm)
            diagram.set_stage_reading(3, destination_details)
            direct = treatment == "Direct"
            processed = treatment in ("DSP", "SBX") or treatment.startswith("DSP ·")
            mode = DRAWING_AVAILABLE and not optical and (direct or processed)
            last.mode.set_visible(mode)
            last.icon.set_visible(not mode)
            if last.mode.has_css_class("direct") != direct:
                (last.mode.add_css_class if direct else last.mode.remove_css_class)("direct")
                last.mode.queue_draw()
            symbol = "media-optical-symbolic" if optical else "audio-card-symbolic"
            if last.icon.get_icon_name() != symbol:
                last.icon.set_from_icon_name(symbol)
            kind = None if optical else {"Casque": "headphone", "Enceintes": "signal-speakers"}.get(port)
            if kind != output_kind:
                output_icon.set_visible(bool(kind))
                if kind:
                    set_svg(output_icon, kind)
                output_kind = kind
            differences = sorted(rate for rate in path_rates if rate and pcm_rate and rate != pcm_rate)
            text = detail = ""
            if differences:
                incoming = " / ".join(map(rate_text, differences))
                detail = tr("Sample rate mismatch · stream {stream_rate} → PCM {pcm_rate}").format(stream_rate=incoming, pcm_rate=rate_text(pcm_rate))
                text = (f"{decimal_text(differences[0] / 1000)} → {rate_text(pcm_rate)}"
                        if len(differences) == 1 else detail)
            if comparison.get_label() != text or comparison.get_tooltip_text() != (detail or None):
                comparison.set_label(text)
                comparison.set_tooltip_text(detail or None)
                comparison.update_property([Gtk.AccessibleProperty.DESCRIPTION], [detail])
            self.update_signal_activity(snap)

        self.path_update = update
        return path

    def add_signal_diagram(self, panel, steps):
        diagram = self.path_diagram = SignalPathDiagram(steps, DRAWING_AVAILABLE)
        # Navigation can create a diagram without a resize. Set the badge
        # styles before GTK measures the new stages for their first paint.
        if self.layout is not None:
            self.reflow_path_stages()
        diagram.set_vexpand(True)
        panel.append(diagram)
        self.path_status = label("", "ob-subtle")
        self.path_status.set_wrap(False)
        self.path_status.set_width_chars(10)
        self.path_status.set_max_width_chars(10)
        self.path_status.set_ellipsize(Pango.EllipsizeMode.END)
        return diagram

    def build_capture_signal_path(self):
        return ui_recording.build_capture_signal_path(self,
            display_text=display_text, capture_labels=CAPTURE_LABELS, rate_text=rate_text, pcm_text=pcm_text)

    def update_capture_signal_activity(self, snapshot):
        if self.page != "recording" or self.path_diagram is None:
            return
        key = self.capture_key
        source, pcm, _, _, status = self.capture_display(snapshot, key)
        target = snapshot.capture_meter_target(key)
        measuring = target is not None and target == self.meter.target
        if measuring and target.model == "ae9":
            measuring = self.meter.capture_verified
        linked = source is not None and source.target.node_id in snapshot.session.capture_client_nodes
        destination = (tr("Connected application") if linked else tr("Open Blaster level meter") if measuring
                       else tr("No link") if source else tr("Not confirmed"))
        apps = [app for app in snapshot.session.capture_apps if app.target and app.target.capture
                and app.target.capture == source.target] if linked else []
        if apps:
            destination = " / ".join(dict.fromkeys(app.title for app in apps))
        meter = measuring and not linked
        stage = self.path_diagram.stages[3]
        stage.application(apps[0] if len(apps) == 1 else None, application_image,
                          "signal-graph" if meter else "audio-x-generic-symbolic")
        title = destination
        if meter:
            title = tr("Level meter")
        elif linked and not apps:
            title = tr("Linked app")
        elif not source:
            title = tr("Link unverified")
        self.path_diagram.set_stage_title(3, title, wrap=not source)
        self.path_diagram.set_stage_reading(3, destination)
        active = False
        if source and source.state == "running" and status == tr("Capturing") and pcm:
            if measuring and self.meter.levels:
                active = any(math.isfinite(value) for value in self.meter.levels)
                status = tr("Signal measured in PipeWire") if active else tr("Silence measured")
            elif linked:
                active, status = True, tr("Capturing · unmetered")
            elif measuring:
                status = tr("Waiting for measurement")
        self.path_diagram.set_active(active)
        if self.path_status.get_label() != status:
            self.path_status.set_label(status)
            self.path_status.set_tooltip_text(status)

    @staticmethod
    def path_unavailable(snapshot, optical):
        session = snapshot.session if snapshot else None
        if session is None or not snapshot.card:
            return tr("Output unconfirmed")
        if not optical and (observed := zxr_pcm0_view(snapshot)) and observed.output == "Non confirmée":
            return tr("Output unconfirmed")
        settings = snapshot.card.settings
        optical_switch = settings.get("optical") if optical else None
        if optical_switch and optical_switch.value is False:
            return tr("Optical output disabled")
        sink_id = session.optical_node if optical else session.analog_node
        mirror = settings.get("mirror") if optical else None
        if sink_id is None:
            return tr("Mirroring requested · signal not measured") if mirror and mirror.value else tr("Output unconfirmed")
        return None

    @classmethod
    def path_flow(cls, snapshot, optical):
        if reason := cls.path_unavailable(snapshot, optical):
            return False, reason
        session = snapshot.session
        sink_id = session.optical_node if optical else session.analog_node
        mirror = snapshot.card.settings.get("mirror") if optical else None
        entries = [entry for entry in session.applications if sink_id in entry.sink_nodes]
        running = [entry for entry in entries if entry.running]
        output_active = session.optical_running if optical else session.playback_active
        if not output_active or not running:
            if mirror and mirror.value:
                return False, tr("Mirroring requested · signal not measured")
            # A running sink alone cannot authorize a pulse or a meter.
            if output_active:
                return False, tr("Output active")
            uncertain = any(entry.running is None for entry in entries)
            return False, tr("Stream activity unknown") if uncertain else tr("No streams playing")
        level = audio.playback_level(snapshot) if not optical else None
        if ((session.optical_silent if optical else level and (level[1] or level[0] == 0))
                or all(entry.muted is True or entry.volumes and not any(entry.volumes) for entry in running)):
            return False, tr("Muted")
        return True, tr("Streaming · unmetered")

    def recent_link_break(self, snapshot, optical):
        """The last link lost and restored on the displayed path, for a short time."""
        session = snapshot.session if snapshot else None
        if not session or not self.link_reading:
            return None
        sink = session.optical_node if optical else session.analog_node
        streams = {app.serial for app in session.applications
                   if app.serial is not None and not app.system_sound and sink in app.sink_nodes}
        oldest = time.monotonic_ns() - LINK_NOTICE_NS
        return next((row for row in reversed(self.link_reading.breaks) if row.removed
                     and row.restored_ns > oldest and row.stream in streams
                     and (sink, row.after) in self.link_reading.sinks), None)

    def follow_links(self, snapshot):
        """Show confirmed transitions that leave no trace in the current reading."""
        previous = self.link_reading
        self.link_reading = snapshot.session.link_history if snapshot.session else None
        if self.page == "playback":
            if self.recent_link_break(self.snapshot, self.path_view == "optical") != self.link_notice:
                self.update_signal_activity(self.snapshot)
        elif self.page == "diagnostic" and self.link_reading != previous:
            for update in self.live_updates:
                update(self.snapshot)

    def update_signal_activity(self, snapshot):
        if self.path_diagram is None or self.page != "playback":
            return
        optical = self.path_view == "optical"
        active, status = self.path_flow(snapshot, optical)
        if self.switching or snapshot and not optical and selected_output(snapshot) == "Bascule en cours":
            active, status = False, tr("Switch in progress")
        elif active:
            meter = self.optical_meter if optical else self.playback_meter
            target = (snapshot.ae9_playback_monitor(optical=optical) if snapshot.card and snapshot.card.key == "ae9"
                      else snapshot.session.monitor if not optical else None)
            if target and meter.target == target and meter.levels:
                active = any(math.isfinite(value) for value in meter.levels)
                status = tr("Signal measured") if active else tr("Silence measured")
        detail = tr("Signal measured in PipeWire, before the converter.") if status == tr("Signal measured") else status
        notice, previous = self.recent_link_break(snapshot, optical) if active else None, self.link_notice
        self.link_notice = notice
        if notice:
            status = tr("Link restored")
            detail = "\n".join((tr("The PipeWire link was lost, then restored after {duration} ms. Check the sound "
                                   "separately.").format(duration=max(1, (notice.restored_ns - notice.lost_ns) // 10**6)),
                                detail))
            if notice != previous:
                self.path_diagram.restart()
        self.path_diagram.set_active(active)
        if self.path_status.get_label() != status or self.path_status.get_tooltip_text() != detail:
            self.path_status.set_label(status)
            self.path_status.set_tooltip_text(detail)

    @staticmethod
    def default_output_selector(snapshot):
        return bool(snapshot and not snapshot.simulated and snapshot.card and (
            snapshot.card.key == "zxr" or snapshot.card.key in ("ae7", "ae9")
            and ae9_card.single_port_driver(snapshot.card.driver)))

    def sync_path_buttons(self, snapshot, busy):
        routing = self.default_output_selector(snapshot)
        default = snapshot.session.default_output if snapshot.session else None
        destination = audio.optical_destination(snapshot) if routing and self.ready_optical and not busy else None
        for key, button in self.path_buttons.items():
            output = PATH_OUTPUTS[key]
            selected = default == output if routing else self.path_view == key
            button.set_sensitive(not routing or selected or destination == output)
            if routing:
                hint = tr("Default output") if selected else (
                    tr("Select S/PDIF") if key == "optical" else tr("Return to analog"))
                if snapshot.card.key != "zxr" and not selected and not audio.optical_destination(snapshot):
                    if not snapshot.session or not snapshot.session.wireplumber_seen:
                        hint = tr("WirePlumber not detected")
                    elif (snapshot.session.optical_path and snapshot.session.optical_path.native_model
                          and default is None and snapshot.session.default_sink):
                        hint = tr("The default output is on another device.")
                    elif key == "analog":
                        hint = tr("Analog route unconfirmed")
                    elif ae9_card.active_value(snapshot.card.settings, "optical") is False:
                        hint = tr("Optical output disabled")
                    elif not snapshot.session.optical_path:
                        hint = tr("No confirmed optical output")
                    else:
                        hint = (audio.native_optical_blocker(snapshot.card, snapshot.session)
                                or tr("Output unconfirmed"))
            else:
                hint = tr("Show the {path} signal path and keep the current output.").format(path=button.get_label())
            if button.get_tooltip_text() != hint:
                button.set_tooltip_text(hint)
            if button.has_css_class("capture-selected") != selected:
                (button.add_css_class if selected else button.remove_css_class)("capture-selected")
                button.update_state([Gtk.AccessibleState.PRESSED], [
                    int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
                ])

    def select_signal_path(self, button, key):
        if self.default_output_selector(self.snapshot):
            if audio.optical_destination(self.snapshot) == PATH_OUTPUTS[key]:
                self.confirm_default(button)
            return
        if self.path_view != key and self.path_update:
            self.path_view = key
            self.sync_path_buttons(self.snapshot, self.command_busy())
            self.sync_playback_meter()
            self.path_update(self.snapshot)

    @staticmethod
    def capture_identity(snapshot):
        card = snapshot.card if snapshot and not snapshot.simulated else None
        if card and card.pci and card.alsa:
            return f"{card.key}:{card.pci}:{card.alsa}"

    @staticmethod
    def capture_available(snapshot, key):
        return bool(snapshot.capture_source(key) or
                    snapshot.card and key in snapshot.card.capture_formats)

    def mixer_selected(self, key):
        return (key == self.capture_key and not self.capture_paused
                and (key != "what_u_hear" or not self.snapshot.card or self.snapshot.card.key != "zxr"
                     or self.selected_mix_card == (self.snapshot.card.alsa, self.snapshot.card.pci)))

    def select_capture(self, _button, key):
        current = self.deferred_snapshot or self.snapshot
        if key not in CAPTURE_LABELS or not self.capture_available(current, key):
            return
        card = current.card
        mixer = self.page == "mixer" and card and card.key == "zxr"
        if mixer and (self.capture_identity(current) != self.capture_identity(self.snapshot)
                      or _button is not None and self.capture_source_buttons.get(key) is not _button):
            return
        self.follow_capture = False
        self.capture_paused = bool(mixer and key != "line" and self.mixer_selected(key))
        identity = self.capture_identity(current)
        if identity and not self.capture_paused:
            self.save_preference("capture_inputs", key, card_key=identity)
        self.selected_mix_card = ((card.alsa, card.pci) if card and card.key == "zxr"
                                  and key == "what_u_hear" else None)
        if mixer:
            # The four strips already own their controls. Switch only the reader.
            self.capture_key = key
            if self.capture_paused:
                self.last_capture.pop(key, None)
            self.sync_capture_meter(current)
            for update in self.live_updates:
                update(current)
            self.meter_changed(initial=True)
            return
        if key == self.capture_key:
            self.sync_capture_meter(current)
            return
        self.stop_listen()
        self.cancel_capture()
        if card and card.key == "ae9":
            self.capture_monitor_target = None
        self.capture_key = key
        current = self.deferred_snapshot or self.snapshot
        self.render(current, force=True)
        if current.card and current.card.key == "ae9":
            self.sync_capture_meter(current)
        if key in self.capture_source_buttons:
            self.capture_source_buttons[key].grab_focus()

    def cancel_level_timer(self, scale):
        self.level_observations.pop(scale, None)
        if timer := self.level_timers.pop(scale, 0):
            GLib.source_remove(timer)

    def cancel_capture(self):
        for scale in tuple(self.level_timers):
            self.cancel_level_timer(scale)
        self.level_observations.clear()
        self.level_drag = None
        self.commands.cancel_capture_intents()

    def capture_request(self, key, value, target=None):
        snapshot = self.snapshot
        if snapshot is None:
            return
        target = target or snapshot.capture_target(self.capture_key)
        if (target and self.page in ("recording", "mixer")
                and (self.page == "mixer" or self.capture_key == target.source)
                and snapshot.capture_target(target.source) == target):
            expected = ({"voice_expected": audio.ae9_voice_basis(snapshot)}
                        if target.model == "ae9" and key in (*ae9_card.VOICE_CHOICES, "monitor") else {})
            self.queue_request(target, capture_key=key, value=value, **expected)

    def capture_mute(self, target):
        snapshot = self.snapshot
        if not target or not snapshot or snapshot.capture_target(target.source) != target:
            return
        key = target.source
        level = audio.capture_level(snapshot, key)
        if level and audio.capture_session_controls(snapshot, key, "mute"):
            self.capture_request("mute", not level[1], target)

    def capture_source_note(self, snapshot):
        return ui_capture.capture_source_note(self, snapshot,
            display_text=display_text, capture_labels=CAPTURE_LABELS)

    capture_display = ui_capture.capture_display

    capture_control = ui_capture.capture_control

    render_zxr_mic_equalizer = ui_capture.render_zxr_mic_equalizer

    capture_slider = ui_capture.capture_slider

    level_slider = ui_levels.level_slider

    def bind_level_slider(self, scale, submit, show_value, *, read=None, stream_target=None):
        return ui_levels.bind_level_slider(self, scale, submit, show_value, read=read,
                                           fader_interval_ms=FADER_INTERVAL_MS, stream_target=stream_target)

    def sync_ae9_capture_meter(self, snapshot, *, redraw):
        meter = self.meter
        visible = (self.page in ("overview", "recording", "mixer") and self.get_mapped()
                   and not self.audio_writer.closing.is_set())
        target = snapshot.capture_meter_target(self.capture_key) if visible else None
        if not target or not shutil.which("pw-record"):
            reason = snapshot.ae9_capture_reason(self.capture_key) if visible and not snapshot.simulated else None
            if not visible or reason == tr("Input muted"):
                self.capture_monitor_target = None
            message = reason or tr("Measurement unavailable")
            if meter.target or meter.message != message:
                meter.stop(message)
            return
        if meter.target and meter.target != target:
            meter.stop(tr("Waiting for measurement"))
        self.capture_waiting = bool(meter.retiring)
        if meter.target == target:
            meter.confirm_capture(snapshot.ae9_capture_reader_state(target, meter.capture_token))
        elif not redraw and not meter.retiring and target != self.capture_monitor_target:
            # One attempt per qualified selection. A redraw only retires stale readers.
            self.capture_monitor_target = target
            meter.start(target)

    def sync_capture_meter(self, snapshot, *, redraw=False):
        self.capture_waiting = False
        if snapshot.card and snapshot.card.key == "ae9":
            self.sync_ae9_capture_meter(snapshot, redraw=redraw)
            return
        if self.meter.capture_token:
            self.meter.stop(tr("Measurement unavailable"))
        source, _, _, level, _ = self.capture_display(snapshot)
        capture = snapshot.capture_meter_target(self.capture_key)
        needs_selection = (capture is not None and capture.model == "zxr" and capture.source == "what_u_hear"
                           and self.selected_mix_card != (capture.alsa, capture.pci))
        if needs_selection or self.capture_paused:
            capture = None
        self.meter.select_history_target(capture)
        target = (capture
                  if source and not source.muted and not (level and level[1])
                  and shutil.which("pw-record") else None)
        now = GLib.get_monotonic_time()
        if target != self.capture_monitor_target:
            self.capture_monitor_target = target
            self.capture_retry_at = 0
        if target and self.meter.target and self.meter.target != target:
            self.meter.stop(tr("Waiting for measurement"))
        self.capture_waiting = bool(target and self.meter.retiring)
        if target and self.meter.target != target and not self.capture_waiting and now >= self.capture_retry_at:
            self.capture_retry_at = now + 10_000_000
            self.meter.start(target)
        elif not target:
            optical_muted = (self.capture_key == "optical" and source and source.muted
                             and snapshot.capture_target("optical"))
            message = (tr("Measurement stopped") if self.capture_paused else
                       tr("Select What U Hear to measure its signal") if needs_selection else
                       tr("Input muted") if optical_muted or capture and source and (source.muted or level and level[1])
                       else tr("Measurement unavailable"))
            if self.meter.target or self.meter.message != message:
                self.meter.stop(message)

    def meter_changed(self, *, initial=False):
        snapshot = self.deferred_snapshot or self.snapshot
        if snapshot is None:
            return
        self.update_capture_signal_activity(snapshot)
        if self.update_connectors:
            self.update_connectors()
        levels = self.meter.levels
        if not self.meter.target:
            self.capture_history_paths = None
            for key, (target, _) in tuple(self.last_capture.items()):
                if target.model == "ae9":
                    del self.last_capture[key]
        if levels and self.meter.target:
            self.last_capture[self.meter.target.source] = self.meter.target, max(levels)
        if self.defer_meter_presentation("capture", initial):
            return
        for key, display, status in self.capture_summaries:
            source = snapshot.capture_source(key)
            last = self.last_capture.get(key)
            showing_current = key == self.capture_key
            if showing_current and self.meter.target and self.meter.target == snapshot.capture_meter_target(key):
                pair = len(display.rails) > 1
                display.set_levels((levels if pair else (max(levels),)) if levels else None,
                                   self.meter.peaks if pair else (self.meter.peak,))
                text = self.meter.message
            elif last and last[0] == snapshot.capture_meter_target(key):
                display.set_levels((last[1],) if len(display.rails) == 1 else None)
                text = tr("Last measurement · {level}").format(level=dbfs(last[1]))
                if showing_current:
                    text = f"{self.meter.message} · {text}"
            else:
                display.set_levels(None)
                text = self.meter.message if showing_current else tr("Input not selected") if source else tr("Measurement unavailable")
            if status.get_label() != text:
                self.frame_layout_geometry = None
                status.set_label(text)
        if not self.meter_widgets:
            return
        readout, peak, status, clear, meter, chart, signal = self.meter_widgets
        current = self.meter.target is not None and self.meter.target == snapshot.capture_meter_target(self.capture_key)
        levels = levels if current else None
        peak_value = self.meter.peak if current else None
        live = bool(levels and max(levels) > -math.inf)
        signal.get_last_child().set_label(tr("Signal present") if live else self.capture_display(snapshot)[4])
        dot = signal.get_first_child()
        if dot.has_css_class("active") != live:
            (dot.add_css_class if live else dot.remove_css_class)("active")
        readout.set_label(dbfs(max(levels)) if levels else "— dBFS")
        peak.set_label(tr("Peak  ") + dbfs(peak_value))
        saturated = current and self.meter.saturated
        status.set_label(tr("Clipping detected") if saturated else self.meter.message
                         if current or self.meter.target is None else tr("Waiting for measurement"))
        if saturated:
            status.add_css_class("capture-muted")
        else:
            status.remove_css_class("capture-muted")
        mono = len(meter.rails) == 1
        meter.set_levels((max(levels),) if mono and levels else levels,
                         (peak_value,) if mono else self.meter.peaks if current else None)
        clear.set_sensitive(peak_value is not None)
        chart.queue_draw()

    def draw_history(self, _area, cr, width, height):
        cr.set_source_rgba(*self.colors["muted"], .28)
        for index in (1, 2, 3):
            y = height * index / 4
            cr.move_to(0, y)
            cr.line_to(width, y)
        cr.stroke()
        if not self.resize_animations_paused or self.capture_history_paths is None:
            snapshot = self.deferred_snapshot or self.snapshot
            if self.meter.trace_target and self.meter.trace_target == snapshot.capture_meter_target(self.capture_key):
                self.capture_history_paths = self.meter.history_paths(GLib.get_monotonic_time())
            else:
                self.capture_history_paths = ()
        if self.capture_history_paths:
            cr.set_line_width(2)
            for points in self.capture_history_paths:
                cr.set_source_rgb(*self.colors["activity"])
                if len(points) == 1:
                    x, db = points[0]
                    cr.arc(x * width, height * min(1, max(0, -db / 60)), 1.5, 0, 2 * math.pi)
                    cr.fill()
                    continue
                for x, db in points:
                    cr.line_to(x * width, height * min(1, max(0, -db / 60)))
                trace = cr.copy_path()
                cr.line_to(points[-1][0] * width, height)
                cr.line_to(points[0][0] * width, height)
                cr.close_path()
                cr.set_source_rgba(*self.colors["activity"], .17)
                cr.fill()
                cr.append_path(trace)
                cr.set_source_rgb(*self.colors["activity"])
                cr.stroke()

    capture_read_only = staticmethod(ui_capture.capture_read_only)

    capture_effect_switch = ui_capture.capture_effect_switch

    def render_zxr_microphone(self, details, snapshot):
        return ui_capture.render_zxr_microphone(self, details, snapshot,
            capped_width=capped_width)

    ae9_voice_status = ui_capture.ae9_voice_status

    def listen_started(self, mode):
        if self.listen_cancel and not self.listen_cancel.is_set():
            self.listen_mode = mode
            self.sync_controls()
            for update in self.live_updates:
                update(self.snapshot)
        return GLib.SOURCE_REMOVE

    def listen_progress(self, cancel, snapshot):
        if self.worker and cancel is self.listen_cancel and not cancel.is_set():
            self.render(snapshot, intermediate=True)
        return GLib.SOURCE_REMOVE

    def stop_listen(self, *_):
        if self.listen_cancel:
            self.listen_cancel.set()
            if self.request and "listen" in self.request[1]:
                self.request = None
                self.listen_cancel = self.listen_mode = None

    def request_listen(self, mode):
        snapshot = self.snapshot
        expected = audio.ae9_listen_basis(snapshot)
        if (self.page != "recording" or self.capture_key != "mic" or not expected
                or self.writing or self.command_busy() or mode not in audio.ae9_listen_modes(snapshot)):
            return
        page, source = self.page, self.capture_key

        def confirmed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            latest = self.deferred_snapshot or self.snapshot
            if (not accepted or not self.worker or self.page != page or self.capture_key != source
                    or self.writing or self.command_busy() or self.presentation_suspended
                    or audio.ae9_listen_basis(latest) != expected or mode not in audio.ae9_listen_modes(latest)):
                return
            self.listen_cancel = Event()
            self.queue_request(expected[0], listen=mode, listen_expected=expected)

        self.choose_dialog(Gtk.AlertDialog(message=tr("Microphone monitoring"),
                        detail=tr("Use isolated headphones at low volume. Keep the microphone away from the headphones."),
                        buttons=[tr("Cancel"), tr("Continue")], default_button=0, cancel_button=0
                        ), confirmed)

    render_ae9_listen = ui_capture.render_ae9_listen

    microphone_session_is_hardware = ui_capture.microphone_session_is_hardware

    def render_capture(self, snapshot):
        return ui_recording.render_capture(self, snapshot,
            panel=panel, stat=stat, display_text=display_text, capture_labels=CAPTURE_LABELS, pcm_text=pcm_text, rate_text=rate_text, column_flow=column_flow, drawing_available=DRAWING_AVAILABLE, meter_display=MeterDisplay)


    def render_capture_clients(self, snapshot):
        return self.render_applications(snapshot, capture=True)

    def render_applications(self, snapshot, *, capture=False):
        return ui_mixer.render_applications(self, snapshot, capture=capture, panel=panel, stat=stat,
            application_image=application_image, displayed_playback_applications=displayed_playback_applications, rate_text=rate_text)

    size_mixer_instruments = ui_mixer.size_mixer_instruments

    mixer_instrument = staticmethod(ui_mixer.mixer_instrument)

    align_mixer_strips = staticmethod(ui_mixer.align_mixer_strips)

    def mixer_capture_strip(self, snapshot, key, title, panel):
        return ui_mixer.mixer_capture_strip(self, snapshot, key, title, panel, stat=stat, meter_display=MeterDisplay, drawing_available=DRAWING_AVAILABLE)

    render_mixer = ui_mixer.render_mixer

    def render_mixer_playback(self, snapshot):
        return ui_mixer.render_mixer_playback(self, snapshot, panel=panel, stat=stat, selected_output=selected_output,
            meter_display=MeterDisplay, drawing_available=DRAWING_AVAILABLE)

    def render_mixer_capture(self, snapshot):
        return ui_mixer.render_mixer_capture(self, snapshot, panel=panel)

    def render_mixer_channels(self, snapshot):
        return ui_mixer.render_mixer_channels(self, snapshot, panel=panel, selected_output=selected_output)

    def render_mixer_listen(self, snapshot):
        return ui_mixer.render_mixer_listen(self, snapshot, panel=panel, stat=stat, selected_output=selected_output)

    @staticmethod
    def dsp_unavailable(setting):
        if setting and setting.value is None:
            return tr("Inactive · value unavailable") if setting.inactive else tr("Value unavailable")
        return None

    @classmethod
    def equalizer_status(cls, card):
        return ui_equalizer.equalizer_status(cls, card, processing_view=ProcessingView)

    @staticmethod
    def treatment_switch(checked, active):
        track = box(H, 0, "treatment-switch")
        track.set_valign(Gtk.Align.CENTER)
        if active:
            track.add_css_class("active")
        thumb = box(H, 0, "treatment-thumb")
        thumb.set_hexpand(True)
        thumb.set_valign(Gtk.Align.CENTER)
        thumb.set_halign(Gtk.Align.END if checked else Gtk.Align.START)
        if checked is not None:
            track.append(thumb)
        return track

    @staticmethod
    def treatment_status(text, active):
        status = box(H, 5)
        dot = Gtk.Box(valign=Gtk.Align.CENTER)
        dot.add_css_class("sbx-status-dot")
        if active:
            dot.add_css_class("active")
        status.append(dot)
        status.append(label(text, "ob-value"))
        return status

    @staticmethod
    def sync_treatment_status(widget, text, active):
        dot = widget.get_first_child()
        if dot.has_css_class("active") != active:
            (dot.add_css_class if active else dot.remove_css_class)("active")
        caption = widget.get_last_child()
        if caption.get_label() != text:
            caption.set_label(text)

    @staticmethod
    def sync_treatment_switch(track, checked, active):
        if track.has_css_class("active") != active:
            (track.add_css_class if active else track.remove_css_class)("active")
        thumb = track.get_first_child()
        if thumb:
            thumb.set_halign(Gtk.Align.END if checked else Gtk.Align.START)

    equalizer_band_label = staticmethod(ui_equalizer.equalizer_band_label)

    equalizer_gain = ui_equalizer.equalizer_gain

    def detail_control(self, parent, snapshot, key, title, *, capture=False):
        readings = snapshot.card.capture_settings if capture else snapshot.card.settings
        reading = readings.get(key)
        if not reading:
            return
        if unavailable := self.dsp_unavailable(reading):
            parent.append(stat(title, unavailable))
            return
        setup = snapshot.card.key == "ae9" and key in ae9_card.SETUP_RANGES
        if not (setup or key in audio.ZXR_INTEGER_RANGES) or len(reading.choices) < 2:
            labels = {True: tr("Enabled"), False: _p("masculine state", "Off")} if type(reading.value) is bool else None
            if capture:
                self.capture_control(parent, snapshot, key, title, labels)
            else:
                self.setting_control(parent, snapshot, key, title, labels, analog=True)
            return
        field = box(V, 4)
        parent.append(field)
        multiplier = 10 if key == "sbx_bass_crossover" else 1
        step = ae9_card.SETUP_RANGES[key][2] if setup else 1
        reading_row = stat(title, f"{reading.value * multiplier:g}")
        field.append(reading_row)
        number = reading_row.get_last_child()
        scale = Gtk.Scale.new_with_range(H, reading.choices[0] / step, reading.choices[-1] / step, 1)
        scale.set_value(reading.value / step)
        scale.set_draw_value(False)
        scale.set_name(f"audio-control-{'capture-' if capture else ''}{key}")
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        scale.add_css_class("ob-volume-fader")
        allowed = audio.capture_choices if capture else audio.choices_for
        if capture:
            self.capture_widgets.append((scale, lambda snap: allowed(snap, key)))
            target = snapshot.capture_target("mic")

            def submit(value):
                if target:
                    self.capture_request(key, value, target)
        else:
            self.setting_widgets.append((scale, key))

            def submit(value):
                # The panel may outlive the route. request_setting uses the
                # confirmed target and queue_request checks the gesture's observation.
                self.request_setting(key, value * step)

        def read(snap):
            item = (snap.card.capture_settings if capture else snap.card.settings).get(key)
            return item.value // step if item and item.value is not None else None

        self.bind_level_slider(scale, submit, lambda value: number.set_label(f"{value * multiplier * step:g}"),
                               read=read)
        field.append(scale)

    @staticmethod
    def draw_equalizer(_area, cr, width, height, bands, pregain, applied):
        return ui_equalizer.draw_equalizer(_area, cr, width, height, bands, pregain, applied,
            band_label=Overview.equalizer_band_label)

    def render_equalizer(self, snapshot):
        return ui_equalizer.render_equalizer(self, snapshot, processing_view=ProcessingView, panel=panel,
            selected_output=selected_output, select_face=select_face, drawing_available=DRAWING_AVAILABLE)

    size_equalizer = ui_equalizer.size_equalizer

    def sbx_state(self, snapshot):
        return ui_sbx.sbx_state(self, snapshot, processing_view=ProcessingView)

    def render_sbx(self, snapshot):
        return ui_sbx.render_sbx(self, snapshot, panel=panel, stat=stat, selected_output=selected_output,
            display_text=display_text, profiles_module=sbx_profiles)

    request_profile = ui_sbx.request_profile

    def save_profile(self, name, feedback):
        return ui_sbx.save_profile(self, name, feedback, profiles_module=sbx_profiles)

    scout_shortcut_value = ui_scout.scout_shortcut_value

    scout_focus_changed = ui_scout.scout_focus_changed

    scout_key_released = ui_scout.scout_key_released

    def scout_key_pressed(self, controller, keyval, keycode, state):
        return ui_scout.scout_key_pressed(self, controller, keyval, keycode, state,
            scout_modifiers=SCOUT_MODIFIERS, scout_keys=SCOUT_KEYS)

    toggle_scout = ui_scout.toggle_scout

    def scout_shortcuts(self, snapshot):
        return ui_scout.scout_shortcuts(self, snapshot, panel=panel, display_text=display_text,
            scout_modifiers=SCOUT_MODIFIERS, scout_keys=SCOUT_KEYS)

    scout_status_row = staticmethod(ui_scout.scout_status_row)

    def scout_state(self, snapshot):
        return ui_scout.scout_state(self, snapshot, processing_view=ProcessingView)

    def render_scout(self, snapshot):
        return ui_scout.render_scout(self, snapshot, panel=panel, selected_output=selected_output,
            display_text=display_text, scout_dial=scout_dial)

    help_key_pressed = ui_help.help_key_pressed

    open_help = ui_help.open_help

    clear_help = ui_help.clear_help

    def render_help(self):
        return ui_help.render_help(self, panel=panel)

    def render_encoder(self, snapshot):
        from ui.components.panel import ObPanel

        card, session = snapshot.card, snapshot.session
        if card and card.key == "zxr":
            return self.render_zxr_encoder(card)
        encoder = ObPanel(display_text("Encodage temps réel"))
        encoder.append(stat("Format", "Dolby Digital / DTS"))
        encoder.append(label(tr("Encoding control is not integrated for AE-7.") if card and card.key == "ae7"
                             else tr("Encoding capability is not confirmed."), "ob-subtle"))
        route = ObPanel(display_text("Conditions de sortie"))
        route.append(stat(tr("Optical output"), session.optical_sink if session and session.optical_sink
                          else tr("No confirmed route")))
        signal = ObPanel(display_text("Chemin du signal envisagé"))
        signal.append(stat(tr("Encoded stream"), tr("No output")))
        signal.append(stat("Destination", tr("S/PDIF optical output")))
        support = ObPanel(display_text("Prise en charge"))
        support.append(stat("Carte", card.name if card else tr("Not identified")))
        support.append(stat("DTS Neo:PC", tr("Unavailable")))
        return encoder, route, signal, support

    def render_zxr_encoder(self, card):
        from ui.components.panel import ObPanel

        def stream_format(snap):
            session = snap.session
            if session and session.optical_sink and not session.optical_running:
                return tr("No streams playing")
            if not audio.optical_active(session):
                return tr("Not observed")
            codec = session.optical_path.passthrough
            name = "Dolby Digital (AC-3)" if codec == "AC-3" else codec or "PCM"
            return f"{name} · {rate_text(session.optical_rate)}" if session.optical_rate else name

        def encoded_stream(snap):
            if not audio.optical_active(snap.session):
                return tr("Not observed")
            return tr("Passthrough") if snap.session.optical_path.passthrough else tr("None · stereo PCM")

        def source(snap):
            session = snap.session
            if not audio.optical_active(session):
                return tr("No stream identified")
            return " / ".join(sorted({app.title for app in session.applications
                                      if app.running and session.optical_node in app.sink_nodes}))

        def destination(snap):
            if not snap.session or not snap.session.optical_sink:
                return tr("No confirmed route")
            if not audio.optical_active(snap.session):
                return tr("S/PDIF optical output")
            return "S/PDIF · PCM 5" if snap.session.optical_path.passthrough else "S/PDIF · PCM 4"

        playback = ObPanel(tr("S/PDIF playback"))
        playback.append(self.live_stat("Format et fréquence", stream_format))
        playback.append(self.live_stat(tr("Encoded stream"), encoded_stream))
        route = ObPanel(display_text("Conditions de sortie"))
        route.append(self.live_stat(tr("Optical output"), lambda snap:
            snap.session.optical_sink if snap.session and snap.session.optical_sink else tr("No confirmed route")))
        signal = ObPanel(display_text("Chemin du signal"))
        signal.append(self.live_stat(tr("Source"), source))
        signal.append(self.live_stat("Destination", destination))
        support = ObPanel(display_text("Prise en charge"))
        support.append(stat("Carte", card.name))
        support.append(stat("Encodage temps réel", tr("Not integrated in Open Blaster")))
        support.append(stat("DTS Neo:PC", tr("Unavailable")))
        return playback, route, signal, support

    def read_preferences(self):
        return read_application_preferences(self.preferences_file)

    def load_preferences(self):
        return preferences.load_preferences(self.read_preferences)

    def save_preference(self, key, value, *, card_key=None, expected=None):
        if not self.preferences_writable:
            return False
        updated = preferences.save_preference(self.preferences_file, self.read_preferences,
            key, value, card_key=card_key, expected=expected)
        if updated is None:
            return False
        self.preferences = updated
        return True

    def restore_zxr_rate(self, snapshot):
        core = snapshot.core_generation
        policy = snapshot.rate_policy
        auto = bool(policy and policy.scope and policy.preference.rate == 0
                    and policy.preference.restore_at_start and not policy.conflict and not policy.pending_removal)
        session = snapshot.session
        if not self.preferences_writable or core is None or self.snapshot is not snapshot:
            return
        if audio.uses_pcm1(snapshot) or (session and session.default_output == "optique"):
            self.rate_core = core
            # Only an authorized Auto ceiling may follow a return to PCM 0.
            self.zxr_auto_return = ((core, policy) if auto and session and session.analog_pcm == "1"
                                    and session.default_output != "optique" and snapshot.clock_observation
                                    and snapshot.clock_observation[1] == rates.RatePlan(0, 0) else None)
            return
        if (not self.ready_target or not session or not session.graph_clock
                or snapshot.playback_target() != self.ready_target or not snapshot.clock_observation
                or not policy):
            return
        if not auto or self.zxr_auto_return != (core, policy):
            self.zxr_auto_return = None
        if (auto and snapshot.card.requested_output == "Enceintes"
                and snapshot.clock_observation[1] == rates.RatePlan(0, 0)
                and audio.zxr_card.speaker_layout(snapshot.card) == "2.0"):
            self.zxr_auto_return = (core, policy)
        returning = (self.zxr_auto_return is not None
                     and audio.requested_processing(snapshot.card) in ("DSP", "SBX")
                     and audio.zxr_card.automatic_layout_limit(snapshot.card, session.graph_clock))
        if core == self.rate_core and not returning:
            return
        # A card invalidation can change the target generation without a new Core.
        # Consume this opportunity even when someone else controls the clock.
        self.rate_core = core
        if returning:
            self.zxr_auto_return = None
        if self.request or self.writing or self.rate_draft or self.rate_preview:
            return
        pref = policy.preference
        if audio.startup_rate_plan(snapshot, pref):
            self.queue_request(self.ready_target, rate=pref, approved_plan=audio.rate_consent(snapshot, pref),
                               restoring=True)

    def zxr_rate_summary(self, snapshot):
        policy, session = snapshot.rate_policy, snapshot.session
        clock = session.graph_clock if session else None
        lines = [self.quantum_readback(snapshot)]
        if audio.uses_pcm1(snapshot):
            lines.append(tr("Direct · PCM 1"))
            if not audio.clock_consent(snapshot, quantum=0):
                lines.append(tr("Route or clock unconfirmed"))
            return "\n".join(lines)
        if not policy:
            lines.append(tr("Persistent configuration unavailable."))
            return "\n".join(lines)
        saved = policy.preference
        mode = audio.requested_processing(snapshot.card)
        supported = audio.playable_now(snapshot.card, 2, mode)
        limit = rate_text(max(supported)) if supported else tr("not observed")
        state = (tr("Authorization needs renewal") if saved.rate is not None and not policy.scope else
                 tr("Persistent management authorized") if policy.scope else tr("Management disabled"))
        if self.rate_draft:
            state = tr("Draft · not applied or saved")
        if not clock:
            return tr("{state} · clock unconfirmed").format(state=state)
        requested = self.rate_preference(snapshot)
        proposal = audio.rate_consent(snapshot, requested)
        plan = proposal.plan if requested.rate is not None or self.rate_draft else None
        needs_approval = bool(plan and policy.scope and not self.rate_draft
                              and policy.scope != audio.zxr_rate_scope(snapshot, plan))
        if needs_approval:
            state = tr("Authorization needs renewal")
        if policy.pending_removal:
            state = tr("Authorization revoked · file removal still pending")
        lines.extend((state, tr("{mode} · limit {rate}").format(mode=mode or tr("Unknown mode"), rate=limit)))
        if requested.rate is not None:
            lines.append(tr("Requested · {rate} · quantum {quantum}").format(
                rate=rate_text(requested.rate) if requested.rate else tr("Automatic"),
                quantum=requested.quantum or tr("Automatic")))
        active_quantum = clock.forced_quantum or clock.quantum or 0
        warning = self.quantum_warning(snapshot, plan or rates.RatePlan(0, requested.quantum or active_quantum))
        if warning:
            lines.append(warning)
        if mode in ("DSP", "SBX") and (reason := audio.zxr_processing_clock_block(snapshot)):
            lines.append(reason)
        if policy.conflict:
            lines.append(tr("Conflicting configuration · file retained"))
        elif (clock.forced_rate or clock.forced_quantum) and not snapshot.clock_owner:
            if (policy.scope and snapshot.playback_target() and snapshot.clock_observation
                    and policy.scope == audio.zxr_rate_scope(snapshot, snapshot.clock_observation[1])):
                lines.append(tr("Values match the saved authorization · source unverified."))
            if proposal.replace_forcing:
                lines.append(tr("One-time override needs confirmation · {rate} Hz · quantum {quantum}").format(rate=proposal.plan.rate, quantum=proposal.plan.quantum))
            elif not snapshot.clock_observation or not audio.zxr_rate_ready(snapshot):
                lines.append(tr("PCM 0 route or clock revision unconfirmed."))
            else:
                lines.append(tr("Choose different compatible values that preserve the existing override."))
        elif not snapshot.clock_observation:
            lines.append(tr("Route or clock unconfirmed"))
        elif plan:
            rate = rate_text(plan.rate) if plan.rate else "Auto"
            applied = ((plan.rate, plan.quantum) == (clock.forced_rate, clock.forced_quantum)
                       and audio.zxr_rate_reconfirmed(snapshot, plan))
            caption = tr("Observed setting") if applied and not self.rate_draft else tr("Suggested setting")
            text = f"{caption} · {rate} · quantum {plan.quantum or 'Auto'}"
            if plan.rate and plan.rate not in clock.allowed_rates:
                text += tr(" when PipeWire next starts")
            elif needs_approval:
                text += tr(" · needs confirmation")
            lines.append(text)
        elif self.rate_preference(snapshot).rate is not None:
            lines.append(tr("Setting incompatible with the current graph"))
        return "\n".join(lines)

    def zxr_rate_detail(self, snapshot, preference, plan):
        policy = snapshot.rate_policy
        clock = snapshot.session.graph_clock if snapshot.session else None
        warning = (tr("These settings affect the entire PipeWire graph. They may interrupt or change audio for other applications and devices.\n\n"))
        if preference.rate is None:
            detail = tr("Revoke restoration for this card. Only overrides still owned by Open Blaster will be released.")
            if not snapshot.clock_owner:
                detail += tr(" Overrides will stay as they are.")
                if clock:
                    plan = rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            if policy.owned:
                detail += tr(" The Open Blaster rate list will be removed if no other card uses it.")
        else:
            detail = (tr("ZxR · {address} · {mode} · {output}\n"
                          "Request · {rate} Hz · quantum {quantum}\n"
                          "Persistent authorization for this card and these values. The settings are restored at "
                          "startup and after PipeWire restarts if the output, mode and clock permit it.").format(
                          address=snapshot.card.pci,
                          mode=audio.requested_processing(snapshot.card),
                          output=display_text(snapshot.card.requested_output),
                          rate=preference.rate or 'Auto',
                          quantum=preference.quantum or 'Auto'))
            if preference.rate != plan.rate:
                detail += tr("\nThe effective sample rate is limited to {rate}.").format(rate=rate_text(plan.rate))
            if not preference.quantum and plan.quantum:
                detail += "\n" + tr("Recommended automatic quantum · {quantum} frames.").format(quantum=plan.quantum)
            if not policy.allowed:
                detail += tr("\nCreate 90-openblaster-rates.conf to allow 44.1 / 48 / 88.2 / 96 / 192 kHz.")
            else:
                detail += tr("\nPersistent rate list preserved.")
            if plan.rate and plan.rate not in clock.allowed_rates:
                detail += tr("\nThis setting will apply when PipeWire next starts.")
        if not clock:
            return warning + detail
        return (warning + detail + f"\n\nclock.force-rate · {clock.forced_rate} → {plan.rate} Hz"
                f"\nclock.force-quantum · {clock.forced_quantum} → {plan.quantum}"
                + tr("\n0 lets PipeWire decide."))

    def rate_preference(self, snapshot):
        if snapshot.card and snapshot.card.key == "zxr":
            if self.rate_draft and self.rate_draft[0] == snapshot.rate_policy:
                return self.rate_draft[1]
            return snapshot.rate_policy.preference if snapshot.rate_policy else rates.Preference()
        return rates.for_card(self.preferences, audio.rate_card_key(snapshot.card))

    def remember_rate_preference(self, card_key, field, value):
        if (self.command_busy() or not self.snapshot
                or not card_key or audio.rate_card_key(self.snapshot.card) != card_key
                or (field == "rate" and value and value not in audio.rate_choices(self.snapshot.card))):
            return
        if self.snapshot.card.key == "zxr":
            if (not self.preferences_writable or not self.snapshot.rate_policy or self.rate_preview
                    or (audio.uses_pcm1(self.snapshot) and value is not None)):
                return
            pref = self.rate_preference(self.snapshot)
            revoke = field == "rate" and value is None
            draft = rates.Preference() if revoke else replace(pref, rate=pref.rate or 0, restore_at_start=True)
            self.rate_draft = self.snapshot.rate_policy, replace(draft, **{field: value})
            if revoke:
                self.show_rate_plan(self.snapshot, rates.RatePlan(0, 0), tr("Revoke persistent management"))
            else:
                self.render(self.snapshot, force=True)
                if field == "rate" and value == 0:
                    self.select_zxr_auto()
            return
        if self.save_preference(field, value, card_key=card_key):
            if self.write_message == RATE_SAVE_ERROR:
                self.write_message = None
            self.render(self.snapshot, force=True)
            if field in ("rate", "quantum"):
                self.rate_control_target = None
        else:
            self.write_message = RATE_SAVE_ERROR
            self.render(self.snapshot, force=True)

    def select_zxr_auto(self):
        snapshot = self.snapshot
        if not self.ready_target or snapshot.playback_target() != self.ready_target:
            return
        preference = self.rate_preference(snapshot)
        context = audio.rate_consent(snapshot, preference)
        if not context.plan:
            return
        if (not context.replace_forcing and preference == snapshot.rate_policy.preference
                and snapshot.rate_policy.scope == audio.zxr_rate_scope(snapshot, context.plan)):
            if audio.startup_rate_plan(snapshot, preference) == context.plan:
                self.rate_draft = None
                self.rate_core = snapshot.core_generation
                self.queue_request(self.ready_target, rate=preference, approved_plan=context, restoring=True)
                return
            if snapshot.clock_observation and snapshot.clock_observation[1] == context.plan:
                self.rate_draft = None
                self.render(snapshot, force=True)
                return
        self.preview_rate_plan(None)

    def rate_preference_select(self, parent, snapshot, title, field, choices, show):
        card_key = audio.rate_card_key(snapshot.card)
        current = getattr(self.rate_preference(snapshot), field)
        select = self.audio_select(title, current, choices, choices, show,
                                   lambda value: self.remember_rate_preference(card_key, field, value))
        select.set_name(f"audio-control-rate-{field}")
        self.capture_widgets.append((select, self.rate_editable))
        parent.append(select)

    def rate_editable(self, snapshot):
        return self.preferences_writable and snapshot.card is not None and not audio.uses_pcm1(snapshot) and (
            snapshot.card.key != "zxr" or snapshot.rate_policy is not None)

    def render_rate_choices(self, parent, snapshot, preference):
        card_key = audio.rate_card_key(snapshot.card)
        choices = audio.rate_choices(snapshot.card, snapshot.session.channels if snapshot.session else None)
        if snapshot.card.key == "ae9":
            clock = snapshot.session.graph_clock if snapshot.session else None
            choices = tuple(rate for rate in choices if clock and rate in clock.allowed_rates
                            and rates.quantum_allowed(clock, rates.quantum_for(rate)))
        parent.append(label(tr("Requested sample rate mode"), "ob-value"))
        modes = box(H, 4)
        modes.add_css_class("linked")
        modes.add_css_class("rate-mode")
        fixed = preference.rate or rates.last_fixed(self.preferences, card_key)
        if fixed not in choices:
            fixed = 48000 if 48000 in choices else next(iter(choices), 48000)
        for title, name, value, selected in (
                (tr("Automatic"), "auto", 0, preference.rate == 0),
                (tr("Fixed"), "fixe", fixed, bool(preference.rate))):
            button = Gtk.Button(label=title, sensitive=self.preferences_writable and bool(choices),
                                hexpand=True)
            button.add_css_class("playback-button")
            button.set_name(f"audio-control-rate-{name}")
            if selected:
                button.add_css_class("selected")
            button.update_state([Gtk.AccessibleState.PRESSED],
                                [int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE)])
            self.ui_callbacks.connect(button, "clicked", lambda _, value=value:
                           self.remember_rate_preference(card_key, "rate", value))
            self.capture_widgets.append((button, lambda snap: self.rate_editable(snap) and bool(choices)))
            modes.append(button)
        parent.append(modes)
        if preference.rate:
            parent.append(label(tr("Requested sample rate"), "ob-value"))
            self.rate_preference_select(parent, snapshot, tr("Requested sample rate"), "rate", choices, rate_text)

    @staticmethod
    def quantum_readback(snapshot):
        clock = snapshot.session.graph_clock if snapshot.session else None
        if not clock:
            return tr("PipeWire quantum unavailable")
        nominal = (tr("PipeWire nominal quantum · {quantum}").format(quantum=clock.quantum)
                   if clock.quantum else tr("PipeWire nominal quantum unavailable"))
        # Neither metadata value measures the current node's cycle.
        forced = (tr("Forced quantum · {quantum} frames").format(quantum=clock.forced_quantum)
                  if clock.forced_quantum else tr("No forced quantum"))
        lines = [forced, nominal]
        if clock.forced_rate or clock.forced_quantum:
            owner = rates.confirmed_owner(snapshot.clock_owner, snapshot.playback_target(),
                                          snapshot.clock_observation, clock)
            if clock.forced_rate and clock.forced_quantum:
                lines.append(tr("Sample rate and quantum set by Open Blaster") if owner
                             else tr("Sample rate and quantum · origin unconfirmed"))
            elif clock.forced_rate:
                lines.append(tr("Sample rate set by Open Blaster") if owner else tr("Sample rate · origin unconfirmed"))
            else:
                lines.append(tr("Quantum set by Open Blaster") if owner else tr("Quantum · origin unconfirmed"))
        return "\n".join(lines)

    def render_quantum(self, parent, snapshot):
        title = tr("Session quantum")
        parent.append(label(title, "ob-value"))

        def read(snap):
            clock = snap.session.graph_clock if snap.session else None
            if not clock:
                return None, ()
            return clock.forced_quantum, tuple(q for q in rates.QUANTA if rates.quantum_allowed(clock, q))

        def show(value):
            if value is None:
                return tr("Unavailable")
            return str(value) if value else tr("Automatic")

        current, choices = read(snapshot)
        select = self.audio_select(title, current, rates.QUANTA, choices, show, self.confirm_quantum, read=read)
        select.set_name("audio-control-rate-quantum")
        self.capture_widgets.append((select, lambda snap: bool(
            self.ready_target and self.ready_target == snap.playback_target()
            and audio.clock_consent(snap, quantum=0))))
        parent.append(select)

    def confirm_quantum(self, quantum):
        snapshot = self.snapshot
        consent = audio.clock_consent(snapshot, quantum=quantum)
        if (self.command_busy() or not consent or self.ready_target != consent.target
                or consent.plan == snapshot.clock_observation[1]):
            return
        clock = snapshot.session.graph_clock
        detail = tr("Change only the quantum for the entire PipeWire graph, including other streams and devices. "
                    "Playback and capture may be interrupted.\n\n"
                    "Forced quantum · {old} → {new}\nForced rate unchanged · {rate} Hz\n"
                    "0 lets PipeWire decide. Saved settings are unchanged.").format(
                        old=clock.forced_quantum, new=quantum, rate=clock.forced_rate)
        if clock.forced_quantum and consent.replace_forcing:
            detail += "\n\n" + tr("Setting origin unconfirmed") + "\n" + tr("Replace the current quantum for this session only.")
        if warning := self.quantum_warning(snapshot, consent.plan):
            detail += "\n\n" + warning
        revision = self.output_revision

        def closed(dialog, result):
            try:
                if dialog.choose_finish(result) != 1:
                    return
            except GLib.Error:
                return
            if (self.command_busy() or revision != self.output_revision or self.ready_target != consent.target
                    or consent != audio.clock_consent(self.deferred_snapshot or self.snapshot, quantum=quantum)):
                self.write_message = audio.RATE_PREVIEW_CHANGED
                self.sync_controls()
                return
            self.queue_request(consent.target, quantum=quantum, approved_plan=consent)

        self.choose_dialog(Gtk.AlertDialog(message=tr("Change the session quantum?"), detail=detail,
                           buttons=[tr("Cancel"), tr("Apply")], cancel_button=0, default_button=0), closed)

    def render_rate_preferences(self, parent, snapshot):
        card_key = audio.rate_card_key(snapshot.card)
        preference = self.rate_preference(snapshot)
        zxr = snapshot.card.key == "zxr"
        read_only = audio.uses_pcm1(snapshot)
        self.append_rate_readback(parent)
        if not read_only:
            self.render_rate_choices(parent, snapshot, preference)
        self.render_quantum(parent, snapshot)
        if not zxr:
            parent.append(self.live_label(self.quantum_readback, "ob-subtle"))
        parent.append(self.live_label(self.rate_summary, "ob-subtle"))
        actions = box(H, 4)
        if read_only:
            auto = Gtk.Button(child=label(tr("Restore Auto…")))
            auto.set_name("audio-control-direct-auto")
            auto.add_css_class("playback-button")
            self.ui_callbacks.connect(auto, "clicked", self.confirm_direct_auto)
            self.capture_widgets.append((auto, lambda snap: bool(self.ready_target and audio.zxr_direct_auto_ready(snap))))
            self.live_updates.append(lambda snap: auto.set_visible(audio.zxr_direct_auto_ready(snap)))
            auto.set_visible(audio.zxr_direct_auto_ready(snapshot))
            actions.append(auto)
        if not read_only:
            preview = Gtk.Button(child=label(tr("Apply…") if zxr else tr("Session setting")), halign=Gtk.Align.START)
            preview.add_css_class("playback-button")
            self.ui_callbacks.connect(preview, "clicked", self.preview_rate_plan)
            self.capture_widgets.append((preview, lambda snap: bool(self.ready_target and self.rate_plan_for_preview(snap))))
            actions.append(preview)
        saved = snapshot.rate_policy.preference if zxr and snapshot.rate_policy else preference
        pending_removal = zxr and snapshot.rate_policy and snapshot.rate_policy.pending_removal
        if (saved.rate is not None or zxr and snapshot.clock_owner or pending_removal) and self.preferences_writable:
            forget = Gtk.Button(child=label(tr("Revoke…") if zxr else tr("Clear selection")))
            forget.add_css_class("flat")
            self.ui_callbacks.connect(forget, "clicked", lambda *_: self.remember_rate_preference(card_key, "rate", None))
            self.capture_widgets.append((forget, lambda _snap: self.preferences_writable))
            actions.append(forget)
        if actions.get_first_child():
            parent.append(actions)

    @staticmethod
    def direct_auto_detail(snapshot):
        return tr("Release the {rate} override for all PipeWire applications and devices. "
                  "The quantum stays unchanged. The current rate may persist until playback stops.").format(
                      rate=rate_text(snapshot.session.graph_clock.forced_rate))

    def confirm_direct_auto(self, _button):
        snapshot, target = self.snapshot, self.ready_target
        if self.command_busy() or not target or not audio.zxr_direct_auto_ready(snapshot):
            return
        context = audio.mint_context(snapshot)
        revision = self.output_revision

        def closed(dialog, result):
            try:
                if dialog.choose_finish(result) != 1:
                    return
            except GLib.Error:
                return
            if (self.command_busy() or revision != self.output_revision or target != self.ready_target
                    or audio.mint_context(self.deferred_snapshot or self.snapshot) != context):
                self.write_message = tr("Switch canceled: the output or session has changed.")
                self.sync_controls()
                return
            self.queue_request(target, setting="direct_auto", value=True, mint_expected=context)

        self.choose_dialog(Gtk.AlertDialog(message=tr("Restore Auto in Direct?"),
                           detail=self.direct_auto_detail(snapshot), buttons=[tr("Cancel"), tr("Restore Auto")],
                           cancel_button=0, default_button=0), closed)

    def append_rate_readback(self, parent):
        readings = box(H, 12)
        readings.set_homogeneous(True)
        clock = self.live_stat("PipeWire", playback_clock_text)
        clock.set_name("playback-clock-readback")
        pcm = box(V, 4)
        pcm.set_name("playback-pcm-readback")
        pcm.append(self.live_label(
            lambda snap: tr("{pcm} · Actual rate").format(pcm=playback_pcm_name(snap.card)), "ob-subtle"))
        pcm.append(self.live_label(playback_pcm_rate, "ob-value"))
        readings.append(clock)
        readings.append(pcm)
        parent.append(readings)
        note = self.live_label(self.auto_rate_note, "ob-subtle")
        note.set_visible(bool(note.get_label()))
        note.connect("notify::label", lambda widget, _: widget.set_visible(bool(widget.get_label())))
        parent.append(note)

    @staticmethod
    def auto_rate_note(snapshot):
        clock = snapshot.session.graph_clock if snapshot.session else None
        if (clock and not clock.forced_rate and snapshot.session.playback_active
                and snapshot.card and snapshot.card.pcm_confirmed and snapshot.card.pcm):
            return tr("PipeWire may keep the current rate until playback stops.")
        return ""

    @staticmethod
    def quantum_warning(snapshot, plan):
        card, session = snapshot.card, snapshot.session
        rate = max(plan.rate, audio.zxr_card.observed_rate(card, session))
        if 0 < plan.quantum < max(256, rates.quantum_for(rate)):
            return tr("At {rate}, {quantum} frames is below the recommended value. "
                      "A low quantum may cause crackling or dropouts.").format(
                          rate=rate_text(rate), quantum=plan.quantum)
        return ""

    def speaker_layout_quantum(self, snapshot):
        if self.rate_draft and self.rate_draft[0] == snapshot.rate_policy:
            saved, draft = self.rate_draft
            if draft.quantum != saved.preference.quantum:
                return draft.quantum
        return 0

    def append_speaker_layout_recovery(self, parent):
        message = tr("Speaker layout is locked while playback exceeds 96 kHz. Confirm a compatible clock "
                     "or stop playback until PCM 0 is released.")
        hint = label(message, "ob-subtle")
        button = Gtk.Button(child=label(tr("Review compatible sample rate…")), halign=Gtk.Align.START)
        button.set_name("speaker-layout-rate-recovery")

        self.ui_callbacks.connect(button, "clicked", self.preview_rate_plan, True)
        self.capture_widgets.append((button, lambda snap: bool(self.ready_target and self.ready_target == snap.playback_target())))

        def update(snapshot):
            plan, reason = audio.zxr_speaker_layout_preparation(snapshot, self.speaker_layout_quantum(snapshot))
            hint.set_visible(bool(plan or reason))
            hint.set_label(message + ("\n" + reason if reason else ""))
            button.set_visible(bool(plan))

        self.live_updates.append(update)
        parent.append(hint)
        parent.append(button)

    def rate_plan_for_preview(self, snapshot):
        if audio.uses_pcm1(snapshot):
            return None
        preference = self.rate_preference(snapshot)
        if snapshot.card and snapshot.card.key == "zxr" and preference.rate is None and not self.rate_draft:
            return None
        return audio.rate_consent(snapshot, preference).plan

    def rate_summary(self, snapshot):
        if snapshot.card and snapshot.card.key == "zxr":
            return self.zxr_rate_summary(snapshot)
        preference = self.rate_preference(snapshot)
        if snapshot.clock_observation and snapshot.clock_observation[1] != rates.RatePlan(0, 0) and not snapshot.clock_owner:
            return audio.observed_clock_text(snapshot)
        if audio.dsp_waiting_rate(snapshot.card) and not audio.pending_dsp_rate_plan(snapshot, preference):
            return tr("DSP waiting · no shared sample rate confirmed with the graph.")
        plan = self.rate_plan_for_preview(snapshot)
        if not plan:
            if preference.rate is None:
                return tr("No preference saved. PipeWire keeps the session setting.")
            return tr("Preference saved · no suggested setting for the current graph or profile.")
        clock = snapshot.session.graph_clock
        if plan.rate == clock.forced_rate and plan.quantum == clock.forced_quantum:
            return tr("The suggested setting is already active in PipeWire.")
        value = rate_text(plan.rate) if plan.rate else tr("Automatic")
        if snapshot.playback_target() and snapshot.playback_target() == self.rate_control_target:
            return tr("Suggested setting: {rate}. Clock control is authorized for this session.").format(rate=value)
        return tr("Suggested setting: {rate}. Clock control requires authorization for this session.").format(rate=value)

    def preview_rate_plan(self, _button, for_speaker_layout=False):
        snapshot = self.snapshot
        if (self.command_busy() or self.audio_writer.closing.is_set()
                or not self.ready_target or snapshot.playback_target() != self.ready_target):
            return
        if for_speaker_layout:
            context = self.rate_preview_context(snapshot, prepare_speaker_layout=True)
            if context.plan:
                self.show_rate_plan(snapshot, context.plan, tr("Prepare a speaker layout change?"), context=context)
        elif plan := self.rate_plan_for_preview(snapshot):
            self.show_rate_plan(snapshot, plan, tr("Suggested PipeWire setting"))

    def rate_preview_context(self, snapshot, *, prepare_speaker_layout=False):
        if prepare_speaker_layout:
            preference = rates.Preference(quantum=self.speaker_layout_quantum(snapshot))
            return audio.rate_consent(snapshot, preference, prepare_speaker_layout=True)
        return audio.rate_consent(snapshot, self.rate_preference(snapshot))

    def cancel_rate_preview(self):
        if self.rate_preview:
            _, cancellable = self.rate_preview
            self.rate_preview = None
            cancellable.cancel()

    @staticmethod
    def session_rate_detail(snapshot, preference, plan):
        clock = snapshot.session.graph_clock
        detail = (tr("This authorization applies to this output for the current Open Blaster session. Rate and "
                      "quantum changes affect the entire PipeWire graph, including other streams and devices.\n"
                      "\n"
                      "clock.force-rate: {old_rate} → {rate}\n"
                      "clock.force-quantum: {old_quantum} → {quantum}\n"
                      "\n"
                      "0 lets PipeWire decide. The list of allowed sample rates is preserved.").format(
                      old_rate=clock.forced_rate,
                      rate=plan.rate,
                      old_quantum=clock.forced_quantum,
                      quantum=plan.quantum))
        waiting = audio.dsp_waiting_rate(snapshot.card)
        if waiting:
            detail += tr("\n\nDSP or SBX activation is waiting for a compatible PCM.")
            if audio.pending_dsp_rate_plan(snapshot, preference):
                detail += (tr(" Authorizing here leaves the clock unchanged. Select DSP or SBX again to adjust the clock to the conditions observed at that time."))
            if preference.rate is None:
                detail += tr(" Also select Automatic or a fixed sample rate in Playback.")
        return detail

    def show_rate_plan(self, snapshot, plan, title, *, context=None):
        context = context or self.rate_preview_context(snapshot)
        preference = context.preference
        preparing = context.prepare_speaker_layout
        waiting = audio.dsp_waiting_rate(snapshot.card)
        zxr = snapshot.card.key == "zxr"
        approve = tr("Authorize for this session")
        if context.replace_forcing or preparing:
            clock = snapshot.session.graph_clock
            detail = ""
            if context.replace_forcing:
                if not preparing:
                    title = tr("Replace the current override once?")
                approve = tr("Replace once")
                detail = tr("Setting origin unconfirmed") + "\n" + tr("This instance does not own the current override. ")
            detail += (tr("The change affects the entire PipeWire graph and may interrupt other streams.\n"
                          "\n"
                          "Forced sample rate · {old_rate} → {rate} Hz\n"
                          "Forced quantum · {old_quantum} → {quantum}\n"
                          "\n"
                          "This change is temporary. Existing authorizations are preserved.").format(
                          old_rate=clock.forced_rate,
                          rate=plan.rate,
                          old_quantum=clock.forced_quantum,
                          quantum=plan.quantum))
            if preparing:
                detail += "\n\n" + tr("Choose the layout separately after PCM 0 confirms a compatible rate or is released.")
        elif zxr and snapshot.clock_owner and snapshot.clock_owner.session_quantum and preference.rate is not None:
            detail = Overview.session_rate_detail(snapshot, preference, plan)
            approve = tr("Apply")
        elif zxr:
            detail = self.zxr_rate_detail(snapshot, preference, plan)
            approve = tr("Revoke") if preference.rate is None else tr("Authorize and save")
        else:
            detail = Overview.session_rate_detail(snapshot, preference, plan)
        if warning := Overview.quantum_warning(snapshot, plan):
            detail += "\n\n" + warning
        self.cancel_rate_preview()
        token = Gio.Cancellable()
        local_revoke = zxr and not preparing and preference.rate is None and not snapshot.clock_owner
        self.rate_preview = context, token

        def closed(dialog, result):
            try:
                choice = dialog.choose_finish(result)
            except GLib.Error:
                choice = 0
            if not self.rate_preview or self.rate_preview[1] != token:
                return
            self.rate_preview = None
            fresh_context = (self.rate_preview_context(self.snapshot, prepare_speaker_layout=True)
                             if preparing else self.rate_preview_context(self.snapshot))
            if (choice == 1 and self.worker and not self.command_busy()
                    and (local_revoke or self.ready_target and self.ready_target == self.snapshot.playback_target())
                    and context == fresh_context):
                if zxr:
                    if not preparing and not context.replace_forcing:
                        self.rate_draft = None
                    self.rate_core = snapshot.core_generation
                    self.queue_request(context.target, rate=preference, approved_plan=context,
                                       replace_forcing=context.replace_forcing)
                elif snapshot.card.key == "ae9":
                    self.queue_request(context.target, rate=preference, approved_plan=context)
                elif waiting:
                    self.rate_control_target = self.ready_target
                    self.sync_controls()
                elif context.plan == plan:
                    self.rate_control_target = None
                    self.queue_request(self.ready_target, rate=preference, approved_plan=context, authorize_rate=True)
            elif zxr and not preparing:
                self.rate_draft = None
                self.render(self.snapshot, force=True)

        Gtk.AlertDialog(message=title, detail=detail, buttons=[tr("Close"), approve],
                        cancel_button=0, default_button=0).choose(self, token, closed)

    def apply_preferences(self):
        reduced = self.preferences.get("motion") == "reduce"
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-enable-animations", False if reduced else self.system_animations)
        interval = METER_INTERVALS.get(self.preferences.get("meter_rate"), METER_INTERVALS["fluid"])
        self.meter.sample_interval = self.playback_meter.sample_interval = self.optical_meter.sample_interval = interval

    def select_demo_card(self, model):
        if (not self.demonstrated or self.page != "settings" or not self.snapshot.simulated
                or self.audio_writer.closing.is_set() or model not in audio.DEMO_CARDS
                or (self.snapshot.card and model == self.snapshot.card.key)):
            return
        self.discard_volume()
        self.cancel_capture()
        self.stop_channel_test()
        self.cancel_rate_preview()
        self.level_intents.clear()
        self.output_pending = None
        self.request = self.request_level = self.active_level = None
        self.level_event_snapshot = self.level_readback = None
        self.deferred_snapshot = self.command_focus = None
        self.rate_draft = self.rate_control_target = None
        self.write_message = self.processing_request = self.processing_feedback = None
        self.ready_target = self.sample_target = self.ready_optical = self.sample_optical = None
        self.target_observation = None
        self.capture_key = "mic"
        self.follow_capture = True
        self.selected_mix_card = None
        self.capture_paused = False
        self.zxr_capture_expanded = False
        self.path_view = "analog"
        self.channel_selection = "FL"
        self.set_test_notice(None)
        self.sbx_profile_choice = None
        self.balance.clear()
        self.last_capture.clear()
        self.pending_meter_presentations.clear()
        self.connector_panel = self.connector_art = self.connector_model = self.update_connectors = None
        self.acm_panel = None
        self.acm_connector_controls.clear()
        for meter in (self.meter, self.optical_meter, self.playback_meter):
            meter.select_history_target(None)
            meter.stop()
        self.render(audio.demo(model))

    def render_settings(self, snapshot):
        return ui_settings.render_settings(self, snapshot, panel=panel, stat=stat, rate_text=rate_text)

    mixer_channel_level = staticmethod(ui_mixer.mixer_channel_level)

    def mixer_trim(self, target, channel, value):
        snapshot = self.snapshot
        session = snapshot.session if snapshot else None
        if session is None or target != self.ready_target or not audio.can_balance(snapshot, target):
            return
        self.queue_request(target, trims=(value, 100) if channel == 0 else (100, value))


class SoundWindow(Gtk.ApplicationWindow):
    """Short-lived window with no main-window startup actions or meters."""
    def __init__(self, app, demo):
        from ui.sound import SoundPanel, SoundSession

        super().__init__(application=app, title="Open Blaster", decorated=False, resizable=False)
        self.preferences_file = Path(GLib.get_user_config_dir()) / "open-blaster" / "preferences.json"
        prefs = {} if demo else preferences.load_preferences(lambda: read_application_preferences(self.preferences_file))
        i18n.configure(prefs.get("language", "system"))
        self.appearance = Appearance(self, prefs.get("theme", "system"))
        self.panel = SoundPanel(self.submit, self.open_main, artwork, Overview.set_mute_icon, FADER_INTERVAL_MS)
        self.set_child(self.panel)
        self.demo = demo
        self.session = SoundSession(self.panel, self.get_application, demo)
        self.commands = self.session.commands
        self.connect("close-request", self.stop)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key_pressed)
        self.add_controller(keys)
        self.connect("notify::is-active", self.focus_changed)
        self.session.start()

    def key_pressed(self, controller, key, *_):
        if key == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def focus_changed(self, *_):
        if not self.is_active() and self.get_visible():
            self.close()

    def open_main(self):
        args = [str(ROOT / "open-blaster")]
        if self.demo:
            args.append("--demo")
        try:
            Gio.Subprocess.new(args, Gio.SubprocessFlags.NONE)
        except GLib.Error as error:
            self.panel.open_button.set_tooltip_text(str(error))
            return
        self.close()

    def submit(self, *args):
        self.session.submit(*args)

    def stop(self, *_):
        return self.session.stop()


def main():
    parser = argparse.ArgumentParser(description=tr("Open Blaster, a Creative audio interface"))
    parser.add_argument("--version", action="version", version=f"Open Blaster {APP_VERSION}")
    parser.add_argument("--demo", action="store_true", help=tr("show a simulated sound card and audio session (AE-9 by default)"))
    parser.add_argument("--sound", action="store_true", help=tr("show the standalone sound controls"))
    parser.add_argument("--releve", action="store_true", help=tr("print the audio snapshot as JSON"))
    parser.add_argument("--debug", action="store_true", help=tr("enable detailed audio logging"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    if args.debug:
        LOG.setLevel(logging.DEBUG)

    try:
        require_pipewire()
    except OSError as error:
        print(error, file=sys.stderr)
        return 1

    if args.releve:
        report = asdict(audio.demo() if args.demo else audio.observe())
        report.pop("zxr_routing", None)
        if card := report["card"]:
            card.pop("ae9_running_pcms")
            card.pop("ae9_optical_pcm_audio")
            if card["key"] == "zxr":
                card["zxr_capture_running"] = sorted(card["zxr_capture_running"])
            else:
                for key in ("zxr_dma_state", "zxr_dma_quiesce", "zxr_capture_running"):
                    card.pop(key)
            if card["optical_pcm"] is None:
                card.pop("optical_pcm")
        if report["session"] is not None:
            if not card or card["key"] != "zxr":
                report["session"].pop("zxr_profile_name")
            # Keep internal write capabilities out of the historical report.
            report["session"].pop("rca_mute_available", None)
            report["session"].pop("optical_path", None)
            report["session"].pop("optical_levels", None)
            report["session"].pop("zxr_device", None)
            report["session"].pop("ae7_device", None)
            report["session"].pop("zxr_playback_nodes", None)
            report["session"].pop("wireplumber_version", None)
            report["session"].pop("zxr_routing_identity", None)
            report["session"].pop("link_history", None)
            for key in ("zxr_test_levels", "zxr_test_format", "zxr_test_stream"):
                report["session"].pop(key, None)
            report["session"].pop("configured_sinks", None)
            report["session"].pop("ae9_optical_monitor", None)
            if route := report["session"]["playback_route"]:
                route.pop("alternate_profile_name", None)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if not Gtk.init_check() or not Gdk.Display.get_default():
        print(tr("No GTK4 display available."), file=sys.stderr)
        return 1
    from ui.resources import register

    try:
        register()
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    # Python 3.14 also sets the Linux process name when renaming the main thread.
    current_thread().name = "open-blaster"
    app = Gtk.Application(application_id="org.openblaster.OpenBlaster.Sound" if args.sound else "org.openblaster.OpenBlaster",
                          flags=Gio.ApplicationFlags.DEFAULT_FLAGS if args.sound and not args.demo
                          else Gio.ApplicationFlags.NON_UNIQUE)
    app.set_accels_for_action("win.refresh", ["F5"])
    LOG.info("Open Blaster · GTK %d.%d.%d · %s.",
             Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version(),
             "simulation" if args.demo else "audio de la session")

    def activate(application):
        if args.sound:
            window = next(iter(application.get_windows()), None) or SoundWindow(application, args.demo)
        else:
            window = Overview(application, args.demo, (1360, 900))
        window.present()

    def interrupt(signum):
        nonlocal interrupted
        if interrupted is None:
            interrupted = signum
            LOG.info("Signal %s reçu. Fermeture d’Open Blaster.", signum.name)
            for window in app.get_windows():
                window.close()
        return GLib.SOURCE_CONTINUE

    app.connect("activate", activate)
    interrupted = None
    sources = [GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, interrupt, signum)
               for signum in (signal.SIGINT, signal.SIGTERM)]
    try:
        status = app.run([])
    finally:
        for source in sources:
            GLib.source_remove(source)
    return 128 + interrupted if interrupted is not None else status


if __name__ == "__main__":
    sys.exit(main())
