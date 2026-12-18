"""The ESP32CubeMX application icon, including a font-independent fallback."""

from importlib.resources import as_file, files

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QIconEngine, QPainter, QPolygonF

_PACKAGE = "esp32cubemx"
_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
# Paths mirror the two silhouettes in assets/esp32cubemx.svg, in its 512-unit viewBox.
_LETTERS = (
    ((75, 343), (75, 137), (133, 137), (165.5, 277), (198, 137), (256, 137),
     (256, 343), (219, 343), (219, 198), (181, 343), (150, 343), (112, 198), (112, 343)),
    ((291, 137), (335, 137), (362.5, 199), (390, 137), (434, 137), (387, 238),
     (437, 343), (393, 343), (362.5, 277), (332, 343), (288, 343), (338, 238)),
)


class _PaintedMX(QIconEngine):
    """Paint on demand; needs neither icon plugins, asset files nor system fonts."""

    def clone(self):
        return _PaintedMX()

    def availableSizes(self, mode, state):
        return [QSize(size, size) for size in _SIZES]

    def paint(self, painter, rect, mode, state):
        edge = min(rect.width(), rect.height())
        if edge <= 0:
            return
        painter.save()
        try:
            painter.translate(rect.x() + (rect.width() - edge) / 2,
                              rect.y() + (rect.height() - edge) / 2)
            painter.scale(edge / 512.0, edge / 512.0)
            painter.fillRect(QRectF(0, 0, 512, 512), QColor("#E7352C"))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFFFFF"))
            for letter in _LETTERS:
                painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in letter]))
        finally:
            painter.restore()


def load_app_icon() -> QIcon:
    """Load concrete icon frames; work for installed packages as well as the source tree."""
    # QPixmap creation before a GUI application exists would abort the process.
    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        return QIcon(_PaintedMX())

    icon = QIcon()
    loaded = set()
    try:
        assets = files(_PACKAGE).joinpath("assets")
    except (ImportError, OSError):
        return QIcon(_PaintedMX())
    for suffix in ("ico", "png", "svg"):
        # The ICO tops out at 256. Take the actual 512 master from the PNG.
        sizes = _SIZES[:-1] if suffix == "ico" else _SIZES
        missing = [size for size in sizes if size not in loaded]
        if not missing:
            continue
        try:
            resource = assets.joinpath(f"esp32cubemx.{suffix}")
            if not resource.is_file():
                continue
            with as_file(resource) as path:
                source = QIcon(str(path))
                for size in missing:
                    pixmap = source.pixmap(QSize(size, size), 1.0)
                    if not pixmap.isNull() and pixmap.size() == QSize(size, size):
                        # Own the pixels before any temporary package resource is released.
                        icon.addPixmap(pixmap)
                        loaded.add(size)
        except (OSError, RuntimeError):
            # Missing/unreadable files or unavailable image plugins needn't prevent startup.
            continue
    return icon if loaded else QIcon(_PaintedMX())
