# SPDX-License-Identifier: GPL-2.0-only
"""GTK layout and Cairo drawing for the four stages of an audio path."""
from bisect import bisect_right
from math import hypot, tau
from weakref import ref

import gi

gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk, Pango  # pyright: ignore[reportAttributeAccessIssue]

from appearance import set_svg
from i18n import gettext_text as tr


PERIOD = 4_000_000  # The four-second cycle in outputs/lecture.gif.
FRAME_INTERVAL = 1_000_000 // 24


def sample_bits(encoding):
    """Report only widths specified by the negotiated ALSA or SPA format."""
    if encoding in ("S16_LE", "S16_BE", "S16LE", "S16BE", "S16"):
        return 16
    if encoding in ("S24_LE", "S24_BE", "S24_3LE", "S24_3BE", "S24LE", "S24BE",
                    "S24_32LE", "S24_32BE", "S24", "S24_32"):
        return 24
    if encoding in ("S32_LE", "S32_BE", "S32LE", "S32BE", "S32", "F32LE", "F32BE",
                    "F32", "FLOAT_LE", "FLOAT_BE"):
        return 32
    return None


def draw_symbol(widget, cr, width, height, symbol):
    color = widget.get_color()
    cr.set_source_rgb(color.red, color.green, color.blue)
    size = min(width, height)
    cr.translate(width / 2, height / 2)
    cr.scale(size / 12, size / 12)
    cr.set_line_cap(1)
    cr.set_line_join(1)
    if symbol == "alsa-symbolic":
        cr.set_line_width(1.2)
        cr.move_to(-2.2, 4)
        cr.line_to(0, -4)
        cr.line_to(2.2, 4)
        cr.move_to(-1.5, 1.5)
        cr.line_to(1.5, 1.5)
    elif symbol == "pipewire-symbolic":
        cr.set_line_width(.8)
        cr.move_to(-2, -3)
        cr.line_to(-2, 3)
        cr.move_to(-2, .5)
        cr.line_to(2, -1.3)
        cr.line_to(2, -3)
        for x, y in ((-2, -3.6), (2, -3.6), (-2, 3.6)):
            cr.new_sub_path()
            cr.arc(x, y, .85, 0, tau)
    elif symbol == "rate":
        cr.set_line_width(1.5)
        for i, y in enumerate((0, -3, 4, -4, 3, 0)):
            cr.line_to(-5 + 2 * i, y)
    elif symbol == "bits":
        cr.set_line_width(1.6)
        for x in (-3, 0, 3):
            cr.move_to(x, 4)
            cr.line_to(x, -3 - x / 3)
    else:
        cr.set_line_width(.9)
        for x, length in zip((-5, -2.5, 0, 2.5, 5), (1, 2.6, 4.7, 2.6, 1)):
            if widget.has_css_class("direct"):
                if x < length - 1:
                    cr.move_to(x, -length)
                    cr.line_to(x, min(length, -x - 1))
                if -x < length - 1:
                    cr.move_to(x, max(-length, -x + 1))
                    cr.line_to(x, length)
            else:
                cr.move_to(x, -length)
                cr.line_to(x, length)
        if widget.has_css_class("direct"):
            cr.move_to(-5.5, 5.5)
            cr.line_to(5.5, -5.5)
    cr.stroke()


class SignalStage(Gtk.Grid):
    """A stable row with an optional second line of measured values."""

    def __init__(self, title, symbol, drawing):
        super().__init__(column_spacing=7, row_spacing=3, hexpand=True, vexpand=True,
                         valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.GROUP)
        self.add_css_class("playback-path-stage")
        self.icon = Gtk.Image(icon_name=symbol, pixel_size=30)
        mark = symbol in ("alsa-symbolic", "pipewire-symbolic")
        if symbol == "audio-input-microphone-symbolic":
            self.icon.add_css_class("input")
        self.icon.add_css_class("signal-path-icon")
        self.attach(self.icon, 0, 0, 1, 2)
        self.mode = Gtk.DrawingArea(visible=False)
        self.mode.add_css_class("signal-mark")
        self.attach(self.mode, 0, 0, 1, 2)
        if drawing:
            self.mode.set_draw_func(draw_symbol, symbol if mark else "mode")
        if mark:
            self.icon.add_css_class(symbol)
            self.mode.add_css_class(symbol)
            if not Gtk.IconTheme.get_for_display(self.get_display()).has_icon(symbol):
                self.icon.set_visible(not drawing)
                self.mode.set_visible(drawing)
                self.icon.set_from_icon_name("audio-card-symbolic" if symbol == "alsa-symbolic"
                                             else "network-wired-symbolic")
        self.heading = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                 max_width_chars=1, hexpand=True)
        self.heading.add_css_class("ob-value")
        self.output = Gtk.Image(pixel_size=20, visible=False)
        header = Gtk.Box(spacing=8, hexpand=True, vexpand=True, valign=Gtk.Align.CENTER)
        header.append(self.heading)
        header.append(self.output)
        self.attach(header, 1, 0, 1, 1)
        self.badges = Gtk.Box(spacing=5, visible=False)
        self.attach(self.badges, 1, 1, 1, 1)
        self.rate, self.bits = Gtk.Label(), Gtk.Label()
        for value, kind in ((self.rate, "rate"), (self.bits, "bits")):
            pill = Gtk.Box(spacing=4)
            if drawing:
                mark = Gtk.DrawingArea(content_width=12, content_height=12)
                mark.set_draw_func(draw_symbol, kind)
                pill.append(mark)
            pill.append(value)
            self.badges.append(pill)
        self.app_key = self.accessible_title = None
        self.container = False

    def compact(self, narrow):
        for widget in (self.icon, self.mode):
            self.get_layout_manager().get_layout_child(widget).set_row_span(1 if narrow else 2)
        cell = self.get_layout_manager().get_layout_child(self.badges)
        cell.set_column(0 if narrow else 1)
        cell.set_column_span(2 if narrow else 1)
        size = 23 if narrow else 32
        self.icon.set_pixel_size(size)
        self.mode.set_size_request(size, size)

    def application(self, app, image_factory, fallback):
        key = (app.title, app.desktop_id, app.icon_name) if app else fallback
        if key == self.app_key:
            return
        self.app_key = key
        if getattr(self.icon, "ob_svg", None):
            self.icon.ob_svg = None
        if app:
            image = image_factory(app, self.icon.get_pixel_size())
            if image.get_gicon():
                self.icon.set_from_gicon(image.get_gicon())
                return
            fallback = image.get_icon_name()
        if fallback in ("signal-graph", "signal-unknown-app"):
            set_svg(self.icon, fallback)
        else:
            self.icon.set_from_icon_name(fallback)

    @staticmethod
    def badge(label, text, style):
        if label.get_label() != text:
            label.set_label(text)
            label.get_parent().set_css_classes(["signal-badge", style])

    def stream_rates(self, rates, rate_text):
        self.badges.set_visible(True)
        self.bits.get_parent().set_visible(False)
        rate = next(iter(rates)) if len(rates) == 1 else None
        text = rate_text(rate) if rate else "≠ kHz" if len(rates) > 1 and None not in rates else "? kHz"
        self.badge(self.rate, text, f"rate-{rate}")

    def format_values(self, rate, rate_text, encoding=None):
        bits = sample_bits(encoding)
        self.badges.set_visible(True)
        self.badge(self.rate, rate_text(rate) if rate else "? kHz", f"rate-{rate}")
        detail = encoding if encoding in ("AC-3", "IEC958") else tr("{bits} b").format(bits=bits or "?")
        self.badge(self.bits, detail, f"bits-{bits}")
        self.container = bits == 32


class SignalPulse(Gtk.Widget):
    def do_snapshot(self, snapshot):
        self.get_parent().draw_pulse(snapshot)


class SignalPathDiagram(Gtk.Overlay):
    def __init__(self, steps, drawing):
        super().__init__()
        self.stages = [SignalStage(title, symbol, drawing) for title, symbol in steps]
        self.titles = [stage.heading for stage in self.stages]
        self.grid = Gtk.Grid(row_spacing=42, row_homogeneous=True)
        self.set_child(self.grid)
        self.gap = Gtk.Box(can_target=False, hexpand=True)
        self.grid.attach(self.gap, 0, 0, 1, len(self.stages))
        for index, stage in enumerate(self.stages):
            stage.set_margin_start(28 if index % 2 == 0 else 6)
            stage.set_margin_end(28 if index % 2 else 6)
            self.grid.attach(stage, 0, index, 1, 1)
        self.horizontal = False
        self.layout_width = None
        self.track = self.pulse = None
        self.active = False
        self.tick_id = self.settings_handler = 0
        self.origin = self.next_frame = self.last_frame = 0
        self.phase = 0.
        self.points = self.distances = ()
        self.nodes = ()
        self.geometry = None
        self.marker_distances = ()
        if drawing:
            owner = ref(self)

            def draw(widget, cr, width, height):
                diagram = owner()
                if diagram is not None:
                    diagram.draw_track(widget, cr, width, height)

            self.track = Gtk.DrawingArea(can_target=False)
            self.track.set_draw_func(draw)
            self.add_overlay(self.track)
            self.pulse = SignalPulse(can_target=False)
            self.add_overlay(self.pulse)
            self.connect("map", SignalPathDiagram.mapped)
            self.connect("unmap", SignalPathDiagram.unmapped)
        self.reflow(0)

    def set_stage_title(self, index, title, *, wrap=False):
        heading = self.titles[index]
        # Fixed status phrases can use two lines. Keep application names on one.
        if heading.get_wrap() != wrap:
            heading.set_lines(2 if wrap else -1)
            heading.set_wrap(wrap)
        if heading.get_label() != title:
            heading.set_label(title)
            if index == 3:
                compact = title in ("Direct", "DSP", "SBX")
                heading.set_hexpand(not compact)
                heading.set_max_width_chars(8 if compact else 1)

    def set_stage_reading(self, index, detail):
        stage = self.stages[index]
        if stage.container:
            detail += "\n" + tr("32-bit container")
        title = stage.heading.get_label()
        if stage.get_tooltip_text() != detail or stage.accessible_title != title:
            stage.set_tooltip_text(detail)
            stage.accessible_title = title
            stage.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  [title, detail])

    def reflow(self, width):
        if width == self.layout_width:
            return
        self.layout_width = width
        for stage in self.stages:
            stage.compact(width < 220)
            if width < 196:
                stage.add_css_class("tight")
            else:
                stage.remove_css_class("tight")
        self.invalidate_geometry()

    def invalidate_geometry(self):
        if self.track is not None:
            self.track.queue_draw()

    def mapped(self, *_):
        self.settings_handler = self.get_settings().connect("notify::gtk-enable-animations", self.sync_animation)
        self.sync_animation()

    def unmapped(self, *_):
        self.get_settings().disconnect(self.settings_handler)
        self.settings_handler = 0
        self.stop_animation()

    def set_active(self, active):
        if active != self.active:
            self.active = active
            self.sync_animation()

    def restart(self):
        """Send the pulse from the source again. The path itself has not changed."""
        self.phase = 0.
        self.origin = self.next_frame = 0

    def track_visible(self):
        root = self.get_root()
        viewport = getattr(root, "scroll", None)
        if not viewport or not self.gap.get_height():
            return True
        valid, bounds = self.gap.compute_bounds(viewport)
        # Include the halo around the path, even at the edge of a scroll.
        return not valid or (-14 - bounds.get_height() < bounds.get_y() < viewport.get_height() + 14)

    def sync_animation(self, *_):
        if (self.pulse is None or not self.get_mapped()
                or getattr(self.get_root(), "presentation_suspended", False)
                or not self.get_settings().get_property("gtk-enable-animations")):
            self.stop_animation()
        elif not getattr(self.get_root(), "resize_animations_paused", False):
            if not self.active or not self.track_visible():
                self.stop_animation()
            elif not self.tick_id:
                self.origin = self.next_frame = self.last_frame = 0
                # The animation has its own 24 Hz cadence. A permanent GTK
                # tick also wakes the compositor on every unused display frame.
                self.tick_id = GLib.timeout_add(round(FRAME_INTERVAL / 1000), self.tick, self.pulse, None)

    def stop_animation(self):
        if self.tick_id:
            GLib.source_remove(self.tick_id)
            self.tick_id = 0
            self.pulse.queue_draw()

    def tick(self, widget, clock):
        now = clock.get_frame_time() if clock else GLib.get_monotonic_time()
        previous, self.last_frame = self.last_frame, now
        if getattr(self.get_root(), "resize_animations_paused", False):
            if self.origin and previous:
                self.origin += now - previous
            self.next_frame = 0
            return GLib.SOURCE_CONTINUE
        if not self.origin:
            self.origin = now - round(self.phase * PERIOD)
        if now >= self.next_frame:
            elapsed = now - self.origin
            self.next_frame = now + FRAME_INTERVAL - elapsed % FRAME_INTERVAL
            self.phase = elapsed % PERIOD / PERIOD
            widget.queue_draw()
        return GLib.SOURCE_CONTINUE

    def draw_track(self, _widget, cr, _width, _height):
        nodes, stems, rectangles = [], [], []
        for index, stage in enumerate(self.stages):
            allocated, rect = stage.compute_bounds(self)
            if not allocated:
                return
            rectangles.append(rect)
            first_side = index % 2 == 0
            edge = rect.get_x() if first_side else rect.get_x() + rect.get_width()
            x = edge + (-16 if first_side else 16)
            y = rect.get_y() + rect.get_height() / 2
            nodes.append((x, y))
            stems.append((edge, y))
        node_key = tuple(nodes), tuple((rect.get_y(), rect.get_height()) for rect in rectangles)
        rebuild = self.geometry != node_key
        samples, marker_indexes = [], [0]
        colors = self.get_root().colors
        for index, (start, end) in enumerate(zip(nodes, nodes[1:])):
            # Flatten the same curve as the track for constant-speed movement.
            cr.move_to(*start)
            top = rectangles[index].get_y() + rectangles[index].get_height()
            bottom = rectangles[index + 1].get_y()
            mid = (top + bottom) / 2
            # Keep even the moving 8 px halo clear of the badges in short rows.
            cr.line_to(start[0], top + 8)
            cr.curve_to(start[0], mid, end[0], mid, end[0], bottom - 8)
            cr.line_to(*end)
            self.stroke_segment(cr, colors["pulse"], samples if rebuild else None)
            if rebuild:
                marker_indexes.append(len(samples) - 1)
        if rebuild:
            self.nodes = self.horizontal, tuple(nodes)
            self.geometry = node_key
            self.points, self.distances = tuple(samples), self.arc_lengths(samples)
            self.marker_distances = tuple(self.distances[index] for index in marker_indexes)
        for (x, y), (sx, sy) in zip(nodes, stems):
            cr.set_source_rgba(*colors["pulse"], .35)
            cr.set_line_width(1)
            cr.move_to(sx, sy)
            cr.line_to(x, y)
            cr.stroke()
            cr.arc(x, y, 7, 0, tau)
            cr.set_source_rgb(*colors["panel"])
            cr.fill_preserve()
            cr.set_source_rgb(*colors["pulse"])
            cr.set_line_width(2.5)
            cr.stroke()

    def stroke_segment(self, cr, color, samples):
        if samples is not None:
            flat = list(cr.copy_path_flat())
            if samples:
                flat = flat[1:]  # The segments share their endpoints.
            samples.extend(point for _, point in flat)
        cr.set_source_rgba(*self.get_root().colors["pulse"], .40)
        cr.set_line_width(6)
        cr.stroke_preserve()
        cr.set_source_rgb(*color)
        cr.set_line_width(3.5)
        cr.stroke()


    @staticmethod
    def arc_lengths(points):
        distances = [0.]
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            distances.append(distances[-1] + hypot(x2 - x1, y2 - y1))
        return tuple(distances)

    def draw_pulse(self, snapshot):
        if not self.tick_id or not self.distances or not self.distances[-1]:
            return
        colors = self.get_root().colors
        total = self.distances[-1]
        head = self.phase * total
        segment = min(bisect_right(self.distances, head), len(self.points) - 1)
        start, end = self.distances[segment - 1:segment + 1]
        fraction = (head - start) / (end - start) if end > start else 0
        x1, y1 = self.points[segment - 1]
        x2, y2 = self.points[segment]
        center = x1 + fraction * (x2 - x1), y1 + fraction * (y2 - y1)

        glows = []
        for (x, y), distance in zip(self.nodes[1], self.marker_distances):
            proximity = 1 - abs(head - distance) / (.045 * total)
            if proximity > 0:
                glows.append((x, y, proximity * proximity))
        # Restrict the animated Cairo node to the moving point and the nearby halo.
        xs, ys = zip(center, *((x, y) for x, y, _ in glows))
        left, top = min(xs) - 14, min(ys) - 14
        bounds = Graphene.Rect().init(left, top, max(xs) + 14 - left, max(ys) + 14 - top)
        cr = snapshot.append_cairo(bounds)

        # A marker peaks when the head reaches it and fades on either side.
        for x, y, glow in glows:
            cr.set_source_rgba(*colors["pulse"], .32 * glow)
            cr.arc(x, y, 9.5 + 2.5 * glow, 0, tau)
            cr.fill()
            cr.set_source_rgb(*colors["panel"])
            cr.arc(x, y, 7 + 3 * glow, 0, tau)
            cr.fill_preserve()
            cr.set_source_rgb(*colors["pulse"])
            cr.set_line_width(2.5)
            cr.stroke()
        cr.set_source_rgba(*colors["pulse"], .30)
        cr.arc(*center, 8, 0, tau)
        cr.fill()
        cr.set_source_rgb(*colors["pulse"])
        cr.arc(*center, 4.8, 0, tau)
        cr.fill()
        cr.set_source_rgba(*colors["panel"], .60)
        cr.arc(*center, 2.2, 0, tau)
        cr.fill()
