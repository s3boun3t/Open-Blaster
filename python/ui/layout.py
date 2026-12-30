# SPDX-License-Identifier: GPL-2.0-only
"""Responsive window layout and placement, operating on the window's existing widgets.

The window owns all GTK objects, observations and lifecycle callbacks. These
functions preserve the existing method interface; calls between placement
operations resolve on that window, including dynamic test substitutions.
"""
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


NAV_COMPACT_BELOW = 1000
NAV_COMPACT_WIDTH = 64


@dataclass(frozen=True)
class Layout:
    sidebar: int
    padding: int
    gap: int
    inset: int
    identity: int
    columns: int
    mixer_wide: bool
    record_columns: int
    sbx_wide: bool
    bar_columns: int
    bar_output_width: int
    bar_height: int
    artwork_width: int
    connection_height: int

    def panel_width(self, width):
        return width - self.sidebar - 2 * (self.padding + self.inset) - self.identity - self.gap

    @classmethod
    def for_window(cls, width):
        # The identity column stays on the left. Only the audio panels reflow.
        sidebar, padding = (250, 32) if width >= 2560 else (
            (230, 28) if width >= 1600 else ((210, 24) if width >= NAV_COMPACT_BELOW else (NAV_COMPACT_WIDTH, 10))
        )
        gap = max(16, min(round(width / 100), 24))
        available = max(1, width - sidebar - 2 * padding)
        workspace = min(available, 2720)
        identity = min(max(248, min(round(workspace * .13), 330)), max(128, workspace // 4))
        # Reserve the conventional scrollbar width before choosing a pair
        # in a scrollable window at the minimum two-column width.
        panel_width = workspace - identity - gap
        columns = 2 if panel_width >= 2 * 384 + gap + 15 else 1
        record_columns = 3 if panel_width >= 1045 else (2 if panel_width >= 635 else 1)
        bar_width = workspace - 38
        # Three equal zones need room for the unwrapped mode buttons
        # and S/PDIF even with the wider DejaVu Sans metrics.
        bar_columns = 3 if bar_width >= 1104 else (2 if bar_width >= 480 else 1)
        # Match the kit’s 340 px cap for the output buttons.
        bar_output_width = min(340, (bar_width - 24) // 3) if bar_columns == 3 else 0
        art_width = min(identity - (28 if identity < 180 else 44), 270)
        return cls(
            sidebar, padding, gap, (available - workspace) // 2, identity, columns,
            panel_width >= 1120, record_columns, workspace >= 1500,
            bar_columns, bar_output_width,
            (72 if workspace == 2720 else 76) if sidebar >= 230 else -1,
            art_width, 275 if width >= 2560 else (216 if width >= 1600 else 184),
        )



def prepare_window_layout(self, width, height):
    self.set_typography(width, height)
    self.apply_layout(Layout.for_window(width))
    # Compact signal badges change CSS metrics. Prepare them before the
    # style pass, just like the window typography.
    self.reflow_signal_path(width)


def sync_window_layout(self, width, height):
    size = width, height
    if width <= 0 or height <= 0 or self.layout_size == size:
        return
    self.layout_size = size
    self.set_typography(width)
    layout = Layout.for_window(width)
    if layout == self.layout:
        # A height-only resize can still change the connector illustration.
        self.size_connector_artwork()
    else:
        self.apply_layout(layout)
    self.size_meter_rails(width)


def set_typography(self, width, height=None):
    for size, name in ((1600, "font-desktop"), (2560, "font-ultrawide")):
        if self.shell.has_css_class(name) != (width >= size):
            (self.shell.add_css_class if width >= size else self.shell.remove_css_class)(name)
    tall = width >= 1600 and (self.get_height() if height is None else height) >= 1150
    if self.shell.has_css_class("recording-tall") != tall:
        (self.shell.add_css_class if tall else self.shell.remove_css_class)("recording-tall")


def apply_layout(self, layout):
    old = self.layout
    if layout == old:
        return

    self.layout = layout
    compact = layout.sidebar == NAV_COMPACT_WIDTH
    if old is None or compact != (old.sidebar == NAV_COMPACT_WIDTH):
        (self.navigation.add_css_class if compact else self.navigation.remove_css_class)("compact")
        for caption in self.nav_captions:
            caption.set_visible(not compact)
            row = caption.get_parent()
            if row.has_css_class("ob-brand") or isinstance(row.get_parent(), Gtk.Button):
                row.set_halign(Gtk.Align.CENTER if compact else Gtk.Align.FILL)
    self.navigation.set_size_request(layout.sidebar, -1)
    margin = layout.padding + layout.inset
    self.main_area.set_margin_start(margin)
    self.main_area.set_margin_end(margin)
    self.main_area.set_margin_top(layout.padding)
    self.main_area.set_margin_bottom(layout.padding)
    self.main_area.set_spacing(8 if compact else 12)
    self.footer.set_size_request(-1, layout.bar_height)
    grouped = layout.bar_output_width > 0
    self.footer_output.set_halign(Gtk.Align.CENTER if grouped else Gtk.Align.FILL)
    self.footer_output.set_size_request(layout.bar_output_width or -1, -1)
    self.footer_signal.set_orientation(H if layout.bar_columns > 1 else V)
    self.footer_signal.set_halign(Gtk.Align.CENTER if layout.bar_columns > 1 else Gtk.Align.FILL)
    (self.footer.add_css_class if layout.bar_height == 72 else
     self.footer.remove_css_class)("footer-ultrawide")
    self.workspace.set_row_spacing(layout.gap)
    self.workspace.set_column_spacing(layout.gap)
    self.identity_column.set_spacing(layout.gap)
    self.size_context_panels(self.context_panels)
    self.identity.set_size_request(layout.identity, -1)
    if layout.identity < 180:
        self.identity.add_css_class("overview-identity-compact")
    else:
        self.identity.remove_css_class("overview-identity-compact")
    self.grid.set_column_spacing(layout.gap)
    self.grid.set_row_spacing(layout.gap)
    if self.page == "playback":
        self.panels[1].set_spacing(layout.gap)
    self.size_artwork()
    if (old is None or old.columns != layout.columns or old.mixer_wide != layout.mixer_wide
            or old.record_columns != layout.record_columns or old.sbx_wide != layout.sbx_wide
            or self.page == "mixer" and old.sidebar != layout.sidebar):
        self.place_panels()
    if old is None or old.bar_columns != layout.bar_columns:
        self.place_footer()


def size_context_panels(self, panels):
    # The left column's width comes from Layout. Wrapping labels in
    # contextual panels must not feed their unwrapped natural width
    # back into the workspace's column negotiation.
    width = self.layout.identity if self.layout else 248
    for panel in panels:
        if getattr(panel, "context_width", None) == width:
            continue
        panel.context_width = width
        widgets = [panel]
        while widgets:
            widget = widgets.pop()
            if isinstance(widget, Gtk.Label) and widget.get_wrap():
                metrics = widget.get_pango_context().get_metrics(None, None)
                em = max(metrics.get_approximate_char_width(), metrics.get_approximate_digit_width())
                chars = max(1, min(14, (width - 100) * Pango.SCALE // em))
                widget.set_max_width_chars(chars)
            child = widget.get_first_child()
            while child is not None:
                widgets.append(child)
                child = child.get_next_sibling()
        if panel == self.acm_panel:
            for button, track in self.acm_connector_controls.values():
                button.get_child().set_orientation(V if width < 180 else H)
                track.set_halign(Gtk.Align.END)


def place_panels(self):
    columns = self.layout.columns if self.layout else 1
    if self.page == "mixer" and self.layout and not self.layout.mixer_wide:
        columns = 1
    recording = self.layout.record_columns if self.layout else 1
    path_page = self.page in ("playback", "recording")
    shared_height = path_page and columns == 2
    self.identity_column.set_valign(Gtk.Align.FILL if shared_height else Gtk.Align.START)
    self.identity.set_valign(Gtk.Align.FILL if path_page else Gtk.Align.START)
    self.identity.set_vexpand(path_page)
    self.grid.set_valign(Gtk.Align.FILL if shared_height else Gtk.Align.START)
    if not path_page or shared_height:
        if self.identity_column.get_size_request()[1] != -1:
            self.identity_column.set_size_request(-1, -1)
    if self.page == "mixer":
        right_panels = self.panels[:3]
        context = self.panels[3:]
    else:
        right_panels = self.panels
        context = ((self.acm_panel,) if self.page == "overview" and self.acm_panel is not None
                   and self.snapshot.card and self.snapshot.card.key in ("ae9", "zxr") else ())
    focus = self.get_focus()
    restore_focus = focus and focus.is_ancestor(self.workspace)
    # Keep the identity itself mounted. Only context panels of the
    # previous page, or sections actually renewed, are removed.
    for widget in self.context_panels:
        if widget not in context and widget.get_parent() == self.identity_column:
            self.identity_column.remove(widget)
    for widget in context:
        if widget.get_parent() != self.identity_column:
            if widget.get_parent() == self.grid:
                self.grid.remove(widget)
            self.identity_column.append(widget)
    # Retain layout order after replacing a section while its sibling stays.
    previous = self.identity
    for widget in context:
        if widget.get_prev_sibling() != previous:
            self.identity_column.reorder_child_after(widget, previous)
        previous = widget
    self.context_panels = context
    self.size_context_panels(context)
    child = self.grid.get_first_child()
    while child:
        following = child.get_next_sibling()
        if child not in right_panels:
            self.grid.remove(child)
        child = following
    if self.page == "recording" and recording > 1:
        if recording == 3:
            positions = ((0, 0, 3, 1), (3, 0, 3, 1), (0, 1, 6, 1), (6, 0, 7, 2))
        else:
            positions = ((0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 2, 1), (0, 2, 2, 1))
    elif self.page == "mixer" and columns == 2:
        if self.layout.sidebar == 250 and self.mixer_strips:
            inputs = len(self.mixer_strips) - 2
            positions = ((0, 0, 2 + inputs, 1), (0, 1, 2, 1), (2, 1, inputs, 1))
        else:
            positions = ((0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1))
    elif self.page == "sbx":
        wide = bool(self.layout and self.layout.sbx_wide)
        positions = (((0, 0, 5, 1), (5, 0, 12, 1), (0, 1, 17, 1)) if wide else
                     ((0, 0, 1, 1), (0, 1, 1, 1), (0, 2, 1, 1)))
    elif self.page == "diagnostic" and len(right_panels) == 3:
        positions = (((0, 1, 1, 1), (1, 1, 1, 1), (0, 0, 2, 1)) if columns == 2 else
                     ((0, 1, 1, 1), (0, 2, 1, 1), (0, 0, 1, 1)))
    elif self.page == "equalizer" and columns == 2:
        positions = ((0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1))
    elif self.page == "playback" and columns == 2:
        positions = ((0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 2, 1))
    else:
        positions = tuple((index % columns, index // columns, 1, 1)
                          for index in range(len(right_panels)))
    manager = self.grid.get_layout_manager()
    for index, (widget, position) in enumerate(zip(right_panels, positions)):
        if path_page:
            # The last recording row absorbs surplus height, leaving the
            # source and format at their natural, matched height.
            expand = shared_height and (self.page == "playback" or index == 2)
            if widget.get_vexpand() != expand:
                widget.set_vexpand(expand)
        if widget.get_parent() != self.grid:
            self.grid.attach(widget, *position)
            continue
        cell = manager.get_layout_child(widget)
        if (cell.get_column(), cell.get_row(), cell.get_column_span(), cell.get_row_span()) != position:
            column, row, width, height = position
            cell.set_column(column)
            cell.set_row(row)
            cell.set_column_span(width)
            cell.set_row_span(height)
    if restore_focus and self.get_focus() != focus and focus.is_ancestor(self.workspace):
        focus.grab_focus()


def place_footer(self):
    columns = self.layout.bar_columns if self.layout else 1
    focus = self.get_focus()
    restore_focus = focus and focus.is_ancestor(self.footer)
    while child := self.footer.get_first_child():
        self.footer.remove(child)
    classes = ["ob-card", "overview-footer", "footer-wide" if columns == 3 else "footer-compact"]
    if self.layout and self.layout.bar_height == 72:
        classes.append("footer-ultrawide")
    self.footer.set_css_classes(classes)
    for index, widget in enumerate(self.footer_zones):
        if index and index < columns:
            widget.add_css_class("footer-divided")
        else:
            widget.remove_css_class("footer-divided")
        span = 2 if columns == 2 and index == 2 else 1
        self.footer.attach(widget, index % columns, index // columns, span, 1)
    if restore_focus:
        focus.grab_focus()

