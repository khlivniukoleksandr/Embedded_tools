"""Іконка застосунку: мікросхема з блискавкою на градієнтному фоні. Малюється QPainter-ом у будь-якому розмірі —
той самий малюнок іде у вікно, трей, .desktop/.ico/.icns (див. packaging/make_icons.py)."""
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap, QPolygonF

ACCENT = "#0ea5e9"


def paint_app_icon(p, size, accent=ACCENT):
    s = size / 64.0
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(accent)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, c.lighter(125))
    g.setColorAt(1, c.darker(160))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 14 * s, 14 * s)
    # виводи мікросхеми
    white = QColor("#ffffff")
    p.setBrush(white)
    for i in range(3):
        o = (24 + i * 8) * s
        for r in (QRectF(o - 1.6 * s, 10 * s, 3.2 * s, 8 * s), QRectF(o - 1.6 * s, 46 * s, 3.2 * s, 8 * s),
                  QRectF(10 * s, o - 1.6 * s, 8 * s, 3.2 * s), QRectF(46 * s, o - 1.6 * s, 8 * s, 3.2 * s)):
            p.drawRoundedRect(r, 1.2 * s, 1.2 * s)
    # корпус
    p.drawRoundedRect(QRectF(16 * s, 16 * s, 32 * s, 32 * s), 5 * s, 5 * s)
    # мітка першого виводу
    p.setBrush(c.darker(130))
    p.drawEllipse(QPointF(21.5 * s, 21.5 * s), 2 * s, 2 * s)
    # блискавка
    bolt = QPolygonF([QPointF(x * s, y * s) for x, y in
                      ((34.5, 20), (25.5, 33.5), (31.5, 33.5), (28.5, 44), (38.5, 29.5), (32.5, 29.5), (35.5, 20))])
    path = QPainterPath()
    path.addPolygon(bolt)
    path.closeSubpath()
    p.setBrush(c.darker(115))
    p.drawPath(path)


def app_pixmap(size=256, accent=ACCENT):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    paint_app_icon(p, size, accent)
    p.end()
    return pm


def app_icon(accent=ACCENT):
    ic = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(app_pixmap(sz, accent))
    return ic
