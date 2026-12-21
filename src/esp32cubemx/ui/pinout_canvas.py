"""Scalable vector views of ESP32 packages and their pin assignments."""
from collections.abc import Callable
from html import escape
from math import ceil, sqrt

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QGraphicsScene, QGraphicsView, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QStyle, QToolButton, QWidget,
)

from esp32cubemx.core.contracts import (
    DiagnosticSeverity, PeripheralSignalDef, PinSide, PinType,
    ResolvedPinView, RoutingType, TargetType, ThemeMode,
)
from .pin_context_menu import build_pin_context_menu
from .theme import get_palette


_PIN_LEGEND = (
    ("■", "电源/地", "pin_power"), ("◆", "IO_MUX", "pin_iomux"),
    ("~", "Matrix", "pin_matrix"), ("■", "模拟", "pin_analog"),
    ("■", "GPIO", "pin_gpio"), ("▲", "警告", "pin_warning"),
    ("✕", "错误", "pin_error"), ("■", "保留", "pin_reserved"),
)
_MIN_ZOOM, _MAX_ZOOM = 0.08, 8.0


class PinoutCanvas(QGraphicsView):
    pin_clicked = Signal(int)
    pin_assign_requested = Signal(int, str)
    pin_clear_requested = Signal(int)
    pin_label_requested = Signal(int, str)
    pin_lock_toggled = Signal(int, bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.setDragMode(self.DragMode.ScrollHandDrag)
        self.mode = ThemeMode.DARK
        self._args = None
        self._topology = None
        self._gpio_items = {}
        self._highlight = None
        self._ai_preview_gpios = frozenset()
        self._pan = None
        self._menu = None
        self._fit_size = None
        self._make_overlays()
        self.set_theme(self.mode)

    def _make_overlays(self):
        # Viewport children, not scene items: readable at any scene scale.
        self._legend = QFrame(self.viewport())
        self._legend.setObjectName("pinoutLegend")
        self._legend.setAccessibleName("引脚图例")
        self._legend.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._legend_grid = QGridLayout(self._legend)
        self._legend_grid.setContentsMargins(7, 4, 7, 4)
        self._legend_grid.setHorizontalSpacing(9)
        self._legend_grid.setVerticalSpacing(1)
        self._legend_labels = []
        self._legend_columns = 0
        for _, title, _ in _PIN_LEGEND:
            label = QLabel(self._legend)
            label.setFont(self._font(12))
            label.setAccessibleName(title)
            label.setTextFormat(Qt.TextFormat.RichText)
            self._legend_labels.append(label)

        self._zoom_controls = QFrame(self.viewport())
        self._zoom_controls.setObjectName("zoomControls")
        self._zoom_controls.setAccessibleName("缩放控制")
        row = QHBoxLayout(self._zoom_controls)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(3)
        for text, name, action in (
            ("-", "缩小", self.zoom_out), ("适应", "适应画布", self.reset_view),
            ("+", "放大", self.zoom_in),
        ):
            button = QToolButton(self._zoom_controls)
            button.setText(text)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setFixedWidth(max(24, button.fontMetrics().horizontalAdvance(text) + 14))
            button.setToolTip(name)
            button.setAccessibleName(name)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.clicked.connect(action)
            row.addWidget(button)

    def _style_overlays(self):
        p = self.palette_colors
        panel = QColor(p.bg_panel)
        backdrop = f"rgba({panel.red()}, {panel.green()}, {panel.blue()}, 230)"
        card = f"background: {backdrop}; border: 1px solid {p.border}; border-radius: 6px;"
        self._legend.setStyleSheet(
            f"QFrame#pinoutLegend {{ {card} }} "
            f"QLabel {{ background: transparent; color: {p.text_primary}; border: none; }}"
        )
        for label, (glyph, caption, role) in zip(self._legend_labels, _PIN_LEGEND):
            label.setText(f'<b style="color:{getattr(p, role)}">{glyph}</b> {caption}')
        self._zoom_controls.setStyleSheet(
            f"QFrame#zoomControls {{ {card} }} "
            f"QToolButton {{ background: {p.bg_panel}; color: {p.text_primary}; "
            f"border: 1px solid {p.border}; border-radius: 4px; min-width: 16px; padding: 2px 4px; }} "
            f"QToolButton:hover, QToolButton:focus {{ border-color: {p.accent}; }} "
            f"QToolButton:pressed {{ background: {p.bg_canvas}; }}"
        )
        widths = [label.sizeHint().width() for label in self._legend_labels]
        # Two columns and four rows must remain legible at the smallest splitter
        # size, even when the scene is zoomed and both scrollbars are present.
        bar = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        chrome = bar + self.frameWidth() * 2
        two_columns = sum(max(widths[col::2]) for col in (0, 1))
        row_height = max(label.sizeHint().height() for label in self._legend_labels)
        self.setMinimumSize(max(two_columns + 35, self._zoom_controls.sizeHint().width() + 12) + chrome,
                            2 * (4 * row_height + 23) + 48 + chrome)
        self._place_overlays()

    def _size_legend(self, width):
        margin = 6
        grid = self._legend_grid
        widths = [label.sizeHint().width() for label in self._legend_labels]
        # Try a single line, then compact rows when the splitter narrows the canvas.
        for columns in (8, 4, 2, 1):
            needed = sum(max(widths[col::columns]) for col in range(columns))
            needed += (columns - 1) * grid.horizontalSpacing() + 2 * grid.contentsMargins().left()
            if needed <= width - 2 * margin or columns == 1:
                break
        if columns != self._legend_columns:
            self._legend_columns = columns
            for i, label in enumerate(self._legend_labels):
                grid.removeWidget(label)
                grid.addWidget(label, i // columns, i % columns)
        self._legend.adjustSize()

    def _place_overlays(self):
        self._size_legend(self.viewport().width())
        self._zoom_controls.adjustSize()
        self._anchor_overlays()

    def _anchor_overlays(self):
        margin = 6
        viewport = self.viewport().rect()
        self._legend.move(margin, margin)
        self._zoom_controls.move(max(0, viewport.width() - self._zoom_controls.width() - margin),
                                 max(0, viewport.height() - self._zoom_controls.height() - margin))

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        # QGraphicsView scrolls its viewport's child widgets as an optimization.
        if hasattr(self, "_zoom_controls"):
            self._anchor_overlays()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_zoom_controls"):
            self._place_overlays()
            if self._fit_size is not None and self._fit_size != self.size():
                self.reset_view()

    def set_theme(self, mode: ThemeMode) -> None:
        self.mode = mode
        self.palette_colors = get_palette(mode)
        self.setBackgroundBrush(QBrush(QColor(self.palette_colors.bg_canvas)))
        self._style_overlays()
        if self._args:
            saved_transform = self.transform()
            center = self.mapToScene(self.viewport().rect().center())
            self._draw()
            self.setTransform(saved_transform)
            self.centerOn(center)

    def render_hardware(
        self, target_type: TargetType, title: str, subtitle: str,
        pin_views: list[ResolvedPinView],
        available_signals_provider: Callable[[int], dict[str, list[PeripheralSignalDef]]] | None = None,
        preliminary: bool = False,
    ) -> None:
        pins = tuple(pin_views)
        topology = target_type, title, subtitle, tuple((p.pin_number, p.side, p.order_on_side) for p in pins)
        initial = self._topology != topology
        self._topology = topology
        self._args = target_type, title, subtitle, pins, preliminary, available_signals_provider
        center = self.mapToScene(self.viewport().rect().center())
        self._draw()
        if initial:
            self.reset_view()
        else:
            self.centerOn(center)

    @staticmethod
    def _font(size, bold=False):
        font = QFont("Segoe UI")
        font.setPixelSize(size)
        font.setBold(bold)
        return font

    def _text(self, value, x, y, color, size=9, bold=False):
        item = self.scene().addSimpleText(value, self._font(size, bold))
        item.setBrush(QBrush(QColor(color)))
        item.setPos(x, y)
        return item

    def _box(self, x, y, w, h, fill, stroke, width=1):
        return self.scene().addRect(x, y, w, h, QPen(QColor(stroke), width), QBrush(QColor(fill)))

    @staticmethod
    def _inner_cells(pins, module, title, cell_w, cell_h, pitch):
        """Schematic positions of inner pads in the same top view as the outer edges."""
        numbers = {p.pin_number for p in pins}
        model = title.upper().replace("-", "")
        gap = 5
        if module and "S31WROOM" in model and numbers == set(range(41, 62)):
            # S31-WROOM-1 datasheet Fig. 3-1: ground/EPAD 41, and a U of 20 LGA pads.
            # Rotate the eight top-pad labels so the module keeps its portrait proportions.
            # Reserve enough width for left pad, ground pad and right pad even for broad fonts.
            step_x, step_y = max(pitch+gap, 2*(cell_w+gap)/7), cell_h+gap
            span = 7*step_x
            first_y = cell_w+gap
            return {41: (QRectF(span/2, first_y+2.5*step_y, cell_w, cell_h), False),
                    **{n: (QRectF((cell_w-pitch)/2+(49-n)*step_x, 0, pitch, cell_w), True)
                       for n in range(42, 50)},
                    **{n: (QRectF(0, first_y+(n-50)*step_y, cell_w, cell_h), False)
                       for n in range(50, 56)},
                    **{n: (QRectF(span, first_y+(61-n)*step_y, cell_w, cell_h), False)
                       for n in range(56, 62)}}
        if module and "C3MINI" in model and numbers == set(range(49, 54)):
            slots = {49: (1, 1), 50: (2, 0), 51: (2, 2), 52: (0, 2), 53: (0, 0)}
        else:
            cols = max(1, ceil(sqrt(len(pins))))
            slots = {pin.pin_number: (i % cols, i // cols) for i, pin in enumerate(pins)}
        return {n: (QRectF(col*(cell_w+gap), row*(cell_h+gap), cell_w, cell_h), False)
                for n, (col, row) in slots.items()}

    def _draw(self):
        target, title, subtitle, pins, preliminary, _provider = self._args
        scene = self.scene()
        scene.clear()
        self._gpio_items.clear()
        p = self.palette_colors
        module = target == TargetType.MODULE
        groups = {s: sorted((pin for pin in pins if pin.side == s), key=lambda pin: pin.order_on_side)
                  for s in PinSide}
        inner = groups[PinSide.CENTER]
        metrics = QFontMetricsF(self._font(11))
        # Rotated top/bottom labels have the same cross-axis extent as the side labels.
        pitch = max(21, ceil(metrics.height()) + 7)
        margin = 23
        antenna = 78 if module else 0
        cell_w = max((metrics.horizontalAdvance(f"{pin.pin_number} · {pin.pad_name}") + 14
                      for pin in inner), default=0)
        cell_w = min(120, max(68, ceil(cell_w)))
        cell_h = max(27, ceil(metrics.height()) + 8)
        cells = self._inner_cells(inner, module, title, cell_w, cell_h, pitch)
        inner_w = max((r.right() for r, _ in cells.values()), default=0)
        inner_h = max((r.bottom() for r, _ in cells.values()), default=0)
        across = max(len(groups[PinSide.TOP]), len(groups[PinSide.BOTTOM]))
        down = max(len(groups[PinSide.LEFT]), len(groups[PinSide.RIGHT]))
        width = max(238, (across - 1) * pitch + 2 * margin, inner_w + 2 * margin + 18)
        height = max(238, (down - 1) * pitch + 2 * margin, inner_h + 135) + antenna
        if not module:
            width = height = max(width, height)
        left, top = -width / 2, -height / 2
        right, bottom = -left, -top
        self._box(left, top, width, height, p.antenna_pcb if module else p.chip_body, p.border, 2)
        if module:
            self._box(left+12, top+antenna, width-24, height-antenna-12, p.chip_shield, p.border)
            trace = QPainterPath(QPointF(left+26, top+58))
            for x, y in [(left+49, top+58), (left+49, top+30), (left+76, top+30),
                         (left+76, top+58), (left+103, top+58), (left+103, top+30),
                         (left+130, top+30), (left+130, top+58), (right-26, top+58)]:
                trace.lineTo(x, y)
            scene.addPath(trace, QPen(QColor(p.antenna_trace), 4))
        else:
            scene.addEllipse(left+17, top+17, 11, 11, QPen(Qt.PenStyle.NoPen),
                             QBrush(QColor(p.accent)))
        if preliminary:
            text = self._text("PREVIEW", 0, 0, p.preview_ink, 12, True)
            bounds = text.boundingRect()
            badge = QRectF(right-bounds.width()-29, top+9, bounds.width()+18, bounds.height()+6)
            path = QPainterPath()
            path.addRoundedRect(badge, 7, 7)
            scene.addPath(path, QPen(Qt.PenStyle.NoPen), QBrush(QColor(p.preview_fill)))
            text.setZValue(1)
            text.setPos(badge.left()+9, badge.top()+3)
        ink = "#101a28" if module else "#eef6ff"
        titles = [self._text(value, 0, 0, ink, size, size == 23)
                  for value, size in ((title, 23), (subtitle, 13)) if value]
        for item in titles:
            item.setScale(min(1.0, (width-2*margin-18) / max(1, item.boundingRect().width())))
        head_h = sum(t.sceneBoundingRect().height()+3 for t in titles)
        top_content = top + (antenna + 8 if module else 35)
        y_cursor = (top_content + bottom - 16 - head_h - (14 + inner_h if inner else 0)) / 2
        for item in titles:
            rect = item.sceneBoundingRect()
            item.setPos(-rect.width()/2, y_cursor)
            y_cursor += rect.height() + 3
        inner_top = y_cursor + 14
        for side, group in groups.items():
            for i, pin in enumerate(group):
                if side == PinSide.CENTER:
                    rect, rotated = cells[pin.pin_number]
                    area = rect.translated(-inner_w/2, inner_top)
                    fill = self._pin_color(pin)
                    box = self._box(area.x(), area.y(), area.width(), area.height(), fill, p.border)
                    length = area.height() if rotated else area.width()
                    name = metrics.elidedText(f"{pin.pin_number} · {pin.pad_name}",
                                              Qt.TextElideMode.ElideRight, length-8)
                    label = self._text(name, 0, 0, "#0a101a" if QColor(fill).lightnessF() > 0.44
                                      else "#ffffff", 11)
                    if rotated:
                        label.setRotation(-90)
                    label.setPos(area.center()-label.sceneBoundingRect().center())
                else:
                    horizontal = side in (PinSide.TOP, PinSide.BOTTOM)
                    # order_on_side already runs left to right or top to bottom.
                    along = (i-(len(group)-1)/2)*pitch
                    x = along if horizontal else (left if side == PinSide.LEFT else right)
                    y = (top if side == PinSide.TOP else bottom) if horizontal else antenna/2 + along
                    lo, hi = self._pin_label(pin)
                    clr = self._pin_color(pin)
                    if horizontal:
                        sign = -1 if side == PinSide.TOP else 1
                        box = self._box(x-7, y-15 if sign<0 else y, 14, 15, clr, p.border)
                        label = self._text(lo+hi, 0, 0, p.text_primary, 11)
                        label.setRotation(90)
                        label.setPos(x+label.boundingRect().height()/2,
                                     y+20 if sign>0 else y-20-label.boundingRect().width())
                    else:
                        sign = -1 if side == PinSide.LEFT else 1
                        box = self._box(x-16 if sign<0 else x, y-6, 16, 12, clr, p.border)
                        label = self._text(lo+hi, x+21, 0, p.text_primary, 11)
                        label.setY(y-label.boundingRect().height()/2)
                        if sign<0:
                            label.setX(x-21-label.boundingRect().width())
                tooltip = self._tooltip(pin)
                for item in (box, label):
                    item.setToolTip(tooltip)
                    if pin.gpio is not None:
                        item.setData(0, pin.gpio)
                        item.setCursor(Qt.CursorShape.PointingHandCursor)
                if pin.gpio is not None:
                    self._gpio_items[pin.gpio] = (box, pin)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-36,-32,36,32))
        self.highlight_gpio(self._highlight, center_on=False)

    @staticmethod
    def _pin_label(pin):
        mark = "◆ " if pin.routing == RoutingType.IO_MUX else "↝ " if pin.routing == RoutingType.GPIO_MATRIX else ""
        if pin.severity == DiagnosticSeverity.ERROR:
            mark = "✕ " + mark
        elif pin.severity == DiagnosticSeverity.WARNING:
            mark = "▲ " + mark
        label = f"{mark}{pin.pin_number} · {pin.pad_name}"
        assignment = " / ".join(t for t in (pin.assigned_signal, pin.user_label) if t)
        if len(assignment) > 38:
            assignment = assignment[:37] + "…"
        return label, f" → {assignment}" if assignment else ""

    def _pin_color(self, pin):
        p = self.palette_colors
        if pin.severity == DiagnosticSeverity.ERROR:
            return p.pin_error
        if pin.severity == DiagnosticSeverity.WARNING:
            return p.pin_warning
        if pin.is_reserved:
            return p.pin_reserved
        if pin.pin_type in (PinType.POWER, PinType.GND, PinType.EPAD):
            return p.pin_power
        return {RoutingType.GPIO_DIRECT: p.pin_gpio, RoutingType.IO_MUX: p.pin_iomux,
                RoutingType.GPIO_MATRIX: p.pin_matrix, RoutingType.ANALOG_FIXED: p.pin_analog,
                RoutingType.RESERVED: p.pin_reserved}.get(pin.routing, p.pin_unassigned)

    @staticmethod
    def _tooltip(pin):
        lines = [f"Pin {pin.pin_number} · {pin.pad_name}"]
        if pin.gpio is not None:
            lines.append(f"GPIO{pin.gpio} · {pin.routing.value}")
        lines.extend(s for s in (pin.assigned_signal, pin.user_label, pin.reserved_reason) if s)
        if c := pin.capabilities:
            if c.notes:
                lines.append(c.notes)
            if c.strapping:
                lines.append(f"启动绑带：{c.strapping.function} ({c.strapping.default_pull}) · {c.strapping.warning}")
            if c.adc_unit is not None:
                lines.append(f"ADC{c.adc_unit}_CH{c.adc_channel}")
            if c.touch_channel is not None:
                lines.append(f"TOUCH{c.touch_channel}")
            if c.rtc_gpio is not None:
                lines.append(f"RTC_GPIO{c.rtc_gpio}")
            if c.io_mux_signals:
                lines.append("IO_MUX: " + ", ".join(c.io_mux_signals))
        lines.extend(d.message for d in pin.diagnostics)
        return "<qt>" + "<br>".join(escape(s) for s in lines) + "</qt>"

    def set_preview_gpios(self, gpios) -> None:
        """Outline draft changes without drawing or mutating the proposed assignments."""
        self._ai_preview_gpios = frozenset(gpios)
        self.highlight_gpio(self._highlight, center_on=False)

    def highlight_gpio(self, gpio: int | None, center_on: bool = True) -> None:
        self._highlight = gpio
        p = self.palette_colors
        for n, (box, _pin) in self._gpio_items.items():
            if n == gpio:
                pen = QPen(QColor(p.pin_highlight), 3)
            elif n in self._ai_preview_gpios:
                pen = QPen(QColor(p.accent), 3, Qt.PenStyle.DashLine)
            else:
                pen = QPen(QColor(p.border), 1)
            box.setPen(pen)
        if center_on and gpio in self._gpio_items:
            self._fit_size = None
            self.centerOn(self._gpio_items[gpio][0])

    def search_pins(self, query: str) -> list[int]:
        key = query.strip().casefold()
        if not key:
            return []
        return sorted(n for n, (_, pin) in self._gpio_items.items()
                      if any(key in s.casefold() for s in (f"GPIO{n}", pin.pad_name,
                      pin.assigned_signal or "", pin.user_label, *(
                          pin.capabilities.io_mux_signals if pin.capabilities else []))))

    def reset_view(self) -> None:
        self._fit_size = self.size()
        self.resetTransform()
        if self._args and self.viewport().width() > 10 and self.viewport().height() > 10:
            # Reset must give the same fit whether scrollbars are currently
            # present or not. Fit the entire diagram and avoid the two cards.
            area = self.maximumViewportSize()
            w, h = area.width(), area.height()
            scene = self.sceneRect()
            factor = min((w - 4) / scene.width(), (h - 4) / scene.height())
            self._size_legend(w)
            for card, top_left in ((self._legend, True), (self._zoom_controls, False)):
                width, height = card.width(), card.height()
                corner = QRect(6 if top_left else w - width - 6,
                               6 if top_left else h - height - 6, width, height)
                # A centered diagram clears a corner *either* horizontally
                # or vertically; wide canvases need not reserve a whole band.
                x_gap = max(0, w / 2 - corner.right() - 4, corner.left() - w / 2 - 4)
                y_gap = max(0, h / 2 - corner.bottom() - 4, corner.top() - h / 2 - 4)
                factor = min(factor, max(2 * x_gap / scene.width(), 2 * y_gap / scene.height()))
            if factor > 0:
                self.scale(factor, factor)
            self.centerOn(scene.center())
            self._place_overlays()

    def _zoom_by(self, factor: float) -> None:
        current = self.transform().m11()
        if (current <= 0 or (factor < 1 and current <= _MIN_ZOOM)
                or (factor > 1 and current >= _MAX_ZOOM)):
            return
        self._fit_size = None
        step = min(_MAX_ZOOM, max(_MIN_ZOOM, current * factor)) / current
        self.scale(step, step)

    def _zoom_at_center(self, factor: float) -> None:
        # A button is under the pointer; anchoring on it would pan the chip away.
        anchor = self.transformationAnchor()
        self.setTransformationAnchor(self.ViewportAnchor.AnchorViewCenter)
        try:
            self._zoom_by(factor)
        finally:
            self.setTransformationAnchor(anchor)

    def zoom_in(self) -> None:
        self._zoom_at_center(1.18)

    def zoom_out(self) -> None:
        self._zoom_at_center(0.85)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_shown", False):
            self._shown = True
            self.reset_view()

    def wheelEvent(self, event):
        amount = event.angleDelta().y()
        if not amount:
            return super().wheelEvent(event)
        self._zoom_by(1.17 if amount > 0 else 1/1.17)
        event.accept()

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._fit_size = None
            self._pan = pos
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        item = self.itemAt(pos)
        gpio = item.data(0) if item is not None else None
        if gpio is not None and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            if event.button() == Qt.MouseButton.LeftButton:
                self.pin_clicked.emit(gpio)
            self._open_menu(gpio, event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan is not None:
            pos = event.position().toPoint()
            delta = pos-self._pan
            for bar, amount in ((self.horizontalScrollBar(), delta.x()), (self.verticalScrollBar(), delta.y())):
                bar.setValue(bar.value()-amount)
            self._pan = pos
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton and self._pan is not None:
            self._pan = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _open_menu(self, gpio, global_pos):
        provider = self._args[-1] if self._args else None
        if provider is None or gpio not in self._gpio_items:
            return
        pin = self._gpio_items[gpio][1]
        menu = build_pin_context_menu(
            self, pin, {} if pin.is_reserved else provider(gpio),
            self.pin_assign_requested.emit, self.pin_clear_requested.emit,
            lambda n: self._edit_label(n, pin.user_label),
            lambda n: self.pin_lock_toggled.emit(n, not pin.locked),
        )
        self._menu = menu
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(global_pos)

    def _edit_label(self, gpio, current):
        text, accepted = QInputDialog.getText(self, "编辑用户标签", f"GPIO{gpio} 标签：", text=current)
        if accepted:
            self.pin_label_requested.emit(gpio, text)
