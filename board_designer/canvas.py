"""Полотно конструктора: компоненти з пінами, дроти між пінами, нотатки. QGraphicsScene/QGraphicsView."""
from core.i18n import _T, _TF
import uuid

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker, QPen
from PyQt6.QtWidgets import (QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsTextItem, QGraphicsView,
                             QMenu)

from core.app_settings import settings
from core.theme import qcolor
from core.ui import is_dark, theme_changed
from . import library, model

GRID = 10
STEP = 20         # крок пінів
STUB = 16         # довжина виводу
EXT = 150         # місце для підписів зовні
KIND_COLOR = {"power": "#ef4444", "gnd": "#64748b", "io": "#e5e7eb", "in": "#93c5fd", "out": "#fca5a5",
              "analog": "#5eead4", "nc": "#4b5563", "ctrl": "#fbbf24", "passive": "#d4d4d8"}


def snap(v):
    return round(v / GRID) * GRID


def _font(size, bold=False, mono=False):
    f = QFont("DejaVu Sans Mono") if mono else QFont()
    f.setPointSizeF(size)
    f.setBold(bold)
    return f


# ================================ компонент ================================
class ComponentItem(QGraphicsItem):
    def __init__(self, scene_, inst):
        super().__init__()
        self.bs = scene_
        self.inst = inst
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.hover = None
        self.ext = {}          # idx → текст зовні (куди підключено)
        self.marks = {}        # idx → 'err'|'warn'|'info'
        self.highlight = set()
        self.setPos(inst.get("x", 0), inst.get("y", 0))
        self.layout()

    @property
    def part(self):
        return model.part_of(self.bs.project, self.inst)

    def pin_name(self, i):
        return self.inst.get("pin_names", {}).get(str(i)) or self.part["pins"][i]["name"]

    def layout(self):
        self.prepareGeometryChange()
        part = self.part
        mir = self.inst.get("mirror", False)
        fm = QFontMetricsF(_font(8))
        side = lambda p: {"L": "R", "R": "L"}.get(p.get("side", "L"), p.get("side", "L")) if mir else p.get("side", "L")
        self.sides = {"L": [], "R": [], "T": [], "B": []}
        for i, p in enumerate(part["pins"]):
            self.sides[side(p)].append(i)
        lw = max([fm.horizontalAdvance(self.pin_name(i)) for i in self.sides["L"]] + [0])
        rw = max([fm.horizontalAdvance(self.pin_name(i)) for i in self.sides["R"]] + [0])
        tf = QFontMetricsF(_font(9, True))
        title_w = tf.horizontalAdvance(f"{self.inst['id']} · {part['name']}") + 24
        try:
            from . import power
            self.badge = power.badge(part, self.inst)
        except Exception:
            self.badge = ""
        if self.badge:
            title_w = max(title_w, QFontMetricsF(_font(7.5, True)).horizontalAdvance(self.badge) + 24)
        feats = part.get("features", [])
        ff = QFontMetricsF(_font(7.5))
        feat_w = max([ff.horizontalAdvance(f"{a}: {b}") for a, b in feats] + [0]) + 24
        center = 30 if feats else 16
        tb = max(len(self.sides["T"]), len(self.sides["B"]))
        self.w = snap(max(120, lw + rw + center + 20, title_w, feat_w, tb * 44 + 20) + 9)
        self.top_pad = (44 + (14 if self.inst.get("label") else 0) + (14 if self.badge else 0)
                        + (18 if self.sides["T"] else 0))
        n = max(len(self.sides["L"]), len(self.sides["R"]), 1)
        self.feat_h = len(feats) * 13 + (6 if feats else 0)
        self.h = snap(self.top_pad + n * STEP + 6 + self.feat_h + (18 if self.sides["B"] else 0) + 9)
        self.anchor = {}
        for k, i in enumerate(self.sides["L"]):
            self.anchor[i] = (QPointF(-STUB, self.top_pad + k * STEP + STEP / 2), "L")
        for k, i in enumerate(self.sides["R"]):
            self.anchor[i] = (QPointF(self.w + STUB, self.top_pad + k * STEP + STEP / 2), "R")
        for key, y in (("T", -STUB), ("B", self.h + STUB)):
            pins = self.sides[key]
            if pins:
                gap = self.w / (len(pins) + 1)
                for k, i in enumerate(pins):
                    self.anchor[i] = (QPointF(snap(gap * (k + 1)), y), key)
        self.update()

    def anchor_scene(self, idx):
        a = self.anchor.get(idx)
        if not a:
            return self.scenePos(), "L"
        return self.mapToScene(a[0]), a[1]

    def boundingRect(self):
        return QRectF(-STUB - EXT, -STUB - 30, self.w + 2 * (STUB + EXT), self.h + 2 * STUB + 60)

    def shape(self):
        path = QPainterPath()
        path.addRect(QRectF(-STUB - 4, -STUB - 4, self.w + 2 * STUB + 8, self.h + 2 * STUB + 8))
        return path

    def pin_at(self, pos):
        for i, (pt, side) in self.anchor.items():
            if side in ("L", "R"):
                r = QRectF(min(pt.x(), pt.x() + (STUB + 8) * (1 if side == "L" else -1)) - 4, pt.y() - STEP / 2,
                           STUB + 12, STEP)
            else:
                r = QRectF(pt.x() - 12, min(pt.y(), pt.y() + (STUB + 14) * (1 if side == "T" else -1)) - 2, 24, STUB + 16)
            if r.contains(pos):
                return i
        return None

    def paint(self, p, opt, widget=None):
        part = self.part
        body = QColor(part.get("color") or "#374151")
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sel = self.isSelected()
        p.setPen(QPen(qcolor("accent") if sel else body.lighter(160), 2.2 if sel else 1.2))
        p.setBrush(body)
        p.drawRoundedRect(QRectF(0, 0, self.w, self.h), 8, 8)
        txt = QColor("#f8fafc") if body.lightness() < 150 else QColor("#111827")
        sub = QColor(txt)
        sub.setAlpha(170)
        p.setPen(txt)
        p.setFont(_font(9, True))
        y0 = 4 + (18 if self.sides["T"] else 0)
        p.drawText(QRectF(8, y0, self.w - 16, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.inst["id"])
        p.setFont(_font(8))
        p.setPen(sub)
        p.drawText(QRectF(8, y0 + 16, self.w - 16, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, part["name"])
        if self.inst.get("label"):
            p.setPen(QColor("#fde68a"))
            p.setFont(_font(8, True))
            p.drawText(QRectF(8, y0 + 31, self.w - 16, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.inst["label"])
        if getattr(self, "badge", ""):
            by = y0 + 31 + (14 if self.inst.get("label") else 0)
            p.setPen(QColor("#86efac") if body.lightness() < 150 else QColor("#166534"))
            p.setFont(_font(7.5, True))
            p.drawText(QRectF(8, by, self.w - 16, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.badge)
        # особливості плати (LED, кнопки…)
        feats = part.get("features", [])
        if feats:
            fy = self.h - self.feat_h - (18 if self.sides["B"] else 0) - 2
            p.setPen(QPen(QColor(txt.red(), txt.green(), txt.blue(), 40), 1))
            p.drawLine(QPointF(8, fy), QPointF(self.w - 8, fy))
            p.setFont(_font(7.5))
            for k, (a, b) in enumerate(feats):
                p.setPen(sub)
                p.drawText(QRectF(10, fy + 4 + k * 13, self.w - 20, 13),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{a}: {b}")
        # піни
        p.setFont(_font(8))
        # виводи й підписи лежать на полотні, тож їхні кольори — з теми; корпус і точки пінів — дані
        line_col = qcolor("text_secondary")
        accent = qcolor("accent")
        ext_col = qcolor("accent_text")
        rings = {"err": qcolor("danger"), "warn": qcolor("warning"), "info": qcolor("info")}
        pin_edge = canvas_color()
        for i, (pt, side) in self.anchor.items():
            pin = part["pins"][i]
            name = self.pin_name(i)
            flags = set(pin.get("flags", []))
            kind = pin.get("kind", "io")
            hl = i == self.hover or i in self.highlight
            if side in ("L", "R"):
                inner = QPointF(0 if side == "L" else self.w, pt.y())
            else:
                inner = QPointF(pt.x(), 0 if side == "T" else self.h)
            p.setPen(QPen(accent if hl else line_col, 2.4 if hl else 1.4))
            p.drawLine(inner, pt)
            col = QColor(KIND_COLOR.get(kind, "#e5e7eb"))
            if "flash" in flags:
                col = QColor("#52525b")
            p.setBrush(col)
            ring = self.marks.get(i)
            pen = QPen(rings.get(ring, pin_edge), 2.2 if ring else 1)
            if "strap" in flags and not ring:
                pen = QPen(rings["warn"], 1.4)
            p.setPen(pen)
            r = 4.2 if hl else 3.4
            if kind in ("power", "gnd"):
                p.drawRect(QRectF(pt.x() - r, pt.y() - r, 2 * r, 2 * r))
            else:
                p.drawEllipse(pt, r, r)
            # назва всередині
            p.setPen(QColor("#a1a1aa") if "flash" in flags or kind == "nc" else txt)
            if side == "L":
                p.drawText(QRectF(5, pt.y() - STEP / 2, self.w / 2, STEP), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
            elif side == "R":
                p.drawText(QRectF(self.w / 2 - 5, pt.y() - STEP / 2, self.w / 2, STEP),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, name)
            else:
                yy = 2 if side == "T" else self.h - 16
                p.drawText(QRectF(pt.x() - 24, yy, 48, 14), Qt.AlignmentFlag.AlignCenter, name)
            # зовнішній підпис: мітка користувача / куди підключено
            ext = self.ext.get(i)
            if ext:
                p.setFont(_font(7.5))
                p.setPen(accent if hl else ext_col)
                if side == "L":
                    p.drawText(QRectF(pt.x() - EXT - 6, pt.y() - STEP / 2, EXT, STEP),
                               Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, ext)
                elif side == "R":
                    p.drawText(QRectF(pt.x() + 8, pt.y() - STEP / 2, EXT, STEP),
                               Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, ext)
                else:
                    yy = pt.y() - 16 if side == "T" else pt.y() + 4
                    p.drawText(QRectF(pt.x() - 60, yy, 120, 12), Qt.AlignmentFlag.AlignCenter, ext)
                p.setFont(_font(8))
        self._paint_sim(p)

    def _paint_sim(self, p):
        """Стан симуляції: рівні на пінах і «світіння» виконавчих пристроїв."""
        sim = getattr(self.bs, "sim", None)
        if not sim:
            return
        iid = self.inst["id"]
        glow = sim.get("glow", {}).get(iid)
        if glow:
            col, label = glow
            c = QColor(col)
            for k, a in ((10, 40), (6, 80), (3, 140)):
                c.setAlpha(a)
                p.setPen(QPen(c, k))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(0, 0, self.w, self.h), 8, 8)
            if label:
                p.setFont(_font(8, True))
                p.setPen(QColor(col))
                p.drawText(QRectF(0, -18, self.w, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
        lv = sim.get("pins", {}).get(iid, {})
        for i, (pt, side) in self.anchor.items():
            v = lv.get(i)
            if v is None:
                continue
            p.setPen(QPen(QColor("#0f172a"), 1))
            p.setBrush(QColor("#22c55e") if v else QColor("#475569"))
            p.drawEllipse(pt, 5.2, 5.2)
            p.setFont(_font(6.5, True))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(pt.x() - 5, pt.y() - 5, 10, 10), Qt.AlignmentFlag.AlignCenter, "1" if v else "0")

    # ---------------- взаємодія ----------------
    def hoverMoveEvent(self, e):
        i = self.pin_at(e.pos())
        if i != self.hover:
            self.hover = i
            self.bs.pin_hovered(self, i)
            if i is None:
                self.setToolTip(f"{self.inst['id']} — {self.part['name']}\n{self.part.get('notes', '')}".strip())
            else:
                self.setToolTip(self.bs.pin_tooltip(self, i))
            self.setCursor(Qt.CursorShape.CrossCursor if i is not None else Qt.CursorShape.SizeAllCursor)
            self.update()
        super().hoverMoveEvent(e)

    def hoverLeaveEvent(self, e):
        if self.hover is not None:
            self.hover = None
            self.bs.pin_hovered(self, None)
            self.update()
        super().hoverLeaveEvent(e)

    def mousePressEvent(self, e):
        i = self.pin_at(e.pos())
        if i is not None and e.button() == Qt.MouseButton.LeftButton:
            self.bs.pin_clicked(self, i)
            e.accept()
            return
        if self.bs.wiring:
            self.bs.cancel_wire()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self.bs.items_moved()

    def mouseDoubleClickEvent(self, e):
        self.bs.edit_requested.emit(self.inst["id"])

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            return QPointF(snap(value.x()), snap(value.y()))
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.bs.update_wires(self.inst["id"])
        return super().itemChange(change, value)

    def contextMenuEvent(self, e):
        self.bs.component_menu(self, e.screenPos())


# ================================ дріт ================================
class WireItem(QGraphicsPathItem):
    def __init__(self, scene_, wire):
        super().__init__()
        self.bs = scene_
        self.wire = wire
        self.color = QColor("#38bdf8")
        self.net_name = ""
        self.hl = False
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setAcceptHoverEvents(True)
        self.setZValue(-1)
        self.label_pos = QPointF()

    def route(self):
        a, sa = self.bs.anchor(self.wire["a"])
        b, sb = self.bs.anchor(self.wire["b"])
        d = {"L": QPointF(-1, 0), "R": QPointF(1, 0), "T": QPointF(0, -1), "B": QPointF(0, 1)}
        off = 12 + (hash(self.wire["id"]) % 4) * 4
        p1 = a + d[sa] * off
        p2 = b + d[sb] * off
        path = QPainterPath(a)
        path.lineTo(p1)
        h1, h2 = sa in ("L", "R"), sb in ("L", "R")
        if h1 and h2:
            a_ok = (sa == "R" and p2.x() >= p1.x()) or (sa == "L" and p2.x() <= p1.x())
            b_ok = (sb == "L" and p1.x() <= p2.x()) or (sb == "R" and p1.x() >= p2.x())
            if sa == sb:
                mx = max(p1.x(), p2.x()) + off if sa == "R" else min(p1.x(), p2.x()) - off
                pts = [QPointF(mx, p1.y()), QPointF(mx, p2.y())]
            elif a_ok and b_ok:
                lane, n = self.bs.lane(self)
                mx = (p1.x() + p2.x()) / 2 + (lane - (n - 1) / 2) * 7
                pts = [QPointF(mx, p1.y()), QPointF(mx, p2.y())]
            else:
                # обхід корпусів зверху або знизу, щоб дріт не перетинав компонент
                ra, rb = self.bs.body_rect(self.wire["a"][0]), self.bs.body_rect(self.wire["b"][0])
                top = min(ra.top(), rb.top()) - 14 - off
                bottom = max(ra.bottom(), rb.bottom()) + 14 + off
                yb = top if (a.y() - top) + (b.y() - top) <= (bottom - a.y()) + (bottom - b.y()) else bottom
                pts = [QPointF(p1.x(), yb), QPointF(p2.x(), yb)]
        elif not h1 and not h2:
            my = (p1.y() + p2.y()) / 2
            pts = [QPointF(p1.x(), my), QPointF(p2.x(), my)]
        elif h1:
            pts = [QPointF(p2.x(), p1.y())]
        else:
            pts = [QPointF(p1.x(), p2.y())]
        for q in pts:
            path.lineTo(q)
        path.lineTo(p2)
        path.lineTo(b)
        self.setPath(path)
        mid = pts[len(pts) // 2 - 1] if len(pts) > 1 else pts[0]
        mid2 = pts[len(pts) // 2] if len(pts) > 1 else p2
        self.label_pos = (mid + mid2) / 2
        self.update()

    def shape(self):
        s = QPainterPathStroker()
        s.setWidth(10)
        return s.createStroke(self.path())

    def boundingRect(self):
        return super().boundingRect().adjusted(-80, -20, 80, 20)

    def paint(self, p, opt, widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        col = QColor(self.wire.get("color") or self.color)
        sel = self.isSelected()
        if sel or self.hl:
            glow = QColor(col)
            glow.setAlpha(90)
            p.setPen(QPen(glow, 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(self.path())
        p.setPen(QPen(col, 2.4 if not sel else 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path())
        lab = self.wire.get("label") or (self.net_name if self.bs.show_net_names else "")
        if lab:
            p.setFont(_font(7.5, True))
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(lab) + 10
            r = QRectF(self.label_pos.x() - w / 2, self.label_pos.y() - 8, w, 16)
            p.setPen(QPen(col, 1))
            p.setBrush(canvas_color())
            p.drawRoundedRect(r, 4, 4)
            p.setPen(col if is_dark() else col.darker(140))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, lab)

    def hoverEnterEvent(self, e):
        self.bs.highlight_net_of_wire(self, True)

    def hoverLeaveEvent(self, e):
        self.bs.highlight_net_of_wire(self, False)

    def mouseDoubleClickEvent(self, e):
        self.bs.wire_edit_requested.emit(self.wire["id"])

    def contextMenuEvent(self, e):
        self.bs.wire_menu(self, e.screenPos())


# ================================ нотатка ================================
class NoteItem(QGraphicsTextItem):
    def __init__(self, scene_, note):
        super().__init__(note.get("text", ""))
        self.bs = scene_
        self.note = note
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setTextWidth(note.get("w", 200))
        self.setPos(note.get("x", 0), note.get("y", 0))
        self.setDefaultTextColor(QColor("#1f2937"))
        self.setFont(_font(9))

    def paint(self, p, opt, widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#ca8a04"), 1.5 if self.isSelected() else 1))
        p.setBrush(QColor(self.note.get("color") or "#fef08a"))
        p.drawRoundedRect(self.boundingRect(), 6, 6)
        super().paint(p, opt, widget)

    def mouseDoubleClickEvent(self, e):
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self.setFocus()
        super().mouseDoubleClickEvent(e)

    def focusOutEvent(self, e):
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        if self.toPlainText() != self.note.get("text"):
            self.note["text"] = self.toPlainText()
            self.bs.changed.emit(_T("Нотатка"))
        super().focusOutEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if (self.note.get("x"), self.note.get("y")) != (self.pos().x(), self.pos().y()):
            self.note["x"], self.note["y"] = self.pos().x(), self.pos().y()
            self.bs.changed.emit(_T("Переміщення"))

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            return QPointF(snap(value.x()), snap(value.y()))
        return super().itemChange(change, value)


# ================================ сцена ================================
class BoardScene(QGraphicsScene):
    changed = pyqtSignal(str)            # опис зміни (для undo)
    edit_requested = pyqtSignal(str)     # id екземпляра
    wire_edit_requested = pyqtSignal(str)
    status = pyqtSignal(str)
    pin_info = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.project = model.new_project()
        self.comps = {}
        self.wires = {}
        self.notes = {}
        self.wiring = None          # (iid, idx) — початок дроту
        self.temp = None
        self.show_net_names = True
        self.sim = None               # стан симуляції {pins: {iid: {idx: 0/1}}, glow: {iid: (колір, підпис)}}
        self.setSceneRect(-2000, -2000, 6000, 5000)

    # ---------------- побудова ----------------
    def load_project(self, project):
        self.cancel_wire()
        self.clear()
        self.comps, self.wires, self.notes = {}, {}, {}
        self.project = project
        for inst in project["instances"]:
            it = ComponentItem(self, inst)
            self.addItem(it)
            self.comps[inst["id"]] = it
        for w in project["wires"]:
            self._add_wire_item(w)
        for n in project.get("notes_items", []):
            it = NoteItem(self, n)
            self.addItem(it)
            self.notes[n["id"]] = it
        self.annotate()

    def _add_wire_item(self, w):
        if w["a"][0] not in self.comps or w["b"][0] not in self.comps:
            return None
        it = WireItem(self, w)
        self.addItem(it)
        self.wires[w["id"]] = it
        it.route()
        return it

    def lane(self, wire_item):
        """Розводить паралельні вертикальні ділянки дротів між тією самою парою компонентів."""
        w = wire_item.wire
        key = frozenset((w["a"][0], w["b"][0]))
        group = [x for x in self.wires.values() if frozenset((x.wire["a"][0], x.wire["b"][0])) == key]
        if len(group) < 2:
            return 0, 1
        def y_of(x):
            return min(self.anchor(x.wire["a"])[0].y(), self.anchor(x.wire["b"])[0].y())
        group.sort(key=y_of)
        return group.index(wire_item), len(group)

    def body_rect(self, iid):
        c = self.comps.get(iid)
        if not c:
            return QRectF()
        return c.mapRectToScene(QRectF(0, 0, c.w, c.h))

    def free_spot(self, part):
        """Куди поставити новий компонент: модулі — стовпчиком праворуч від МК (піни дивляться на МК)."""
        if not self.comps:
            return QPointF(0, 0)
        mcus = [c for c in self.comps.values() if library.is_mcu(c.part)]
        if library.is_mcu(part) or not mcus:
            r = self.itemsBoundingRect()
            return QPointF(snap(r.right() + 40), snap(r.top() + 60))
        m = mcus[0]
        mr = self.body_rect(m.inst["id"])
        x = mr.right() + STUB + 260
        col = [self.body_rect(c.inst["id"]) for c in self.comps.values()
               if c is not m and self.body_rect(c.inst["id"]).left() >= mr.right() and not library.is_mcu(c.part)]
        y = max([r.bottom() + 50 for r in col] + [mr.top()])
        return QPointF(snap(x), snap(y))

    def anchor(self, ref):
        c = self.comps.get(ref[0])
        if not c:
            return QPointF(), "L"
        return c.anchor_scene(ref[1])

    def update_wires(self, iid):
        for w in self.wires.values():
            if w.wire["a"][0] == iid or w.wire["b"][0] == iid:
                w.route()

    # ---------------- анотації: кольори мереж, підписи, проблеми ----------------
    def annotate(self):
        nets = model.nets(self.project)
        self._nets = nets
        net_of_wire = {}
        for k, n in enumerate(nets):
            col = model.net_color(n, k)
            for j, wid in enumerate(n["wires"]):
                net_of_wire[wid] = (n, col, j == 0)
        for wid, it in self.wires.items():
            n, col, first = net_of_wire.get(wid, (None, "#38bdf8", False))
            it.color = QColor(col)
            it.net_name = n["name"] if n and first else ""     # назву мережі показуємо один раз
            it.route()
        issues = model.check(self.project)
        self._issues = issues
        marks = {}
        for lvl, _, refs in issues:
            for r in refs:
                r = tuple(r)
                if lvl == "err" or marks.get(r) != "err":
                    if not (lvl == "info" and r in marks):
                        marks[r] = lvl
        for iid, c in self.comps.items():
            c.ext = {}
            c.marks = {}
            for i in range(len(c.part["pins"])):
                ref = (iid, i)
                _, _, pi = model.pin_info(self.project, iid, i)
                label = pi.get("label") if pi else ""
                n, peers = model.connections_of(self.project, ref, nets)
                txt = ""
                if peers and library.is_mcu(c.part):
                    names = []
                    for pr in peers[:2]:
                        pinst, ppart, pp = model.pin_info(self.project, *pr)
                        if pp and not library.is_mcu(ppart) or len(peers) <= 2:
                            names.append(f"{pinst.get('label') or pinst['id']}.{pp['name']}" if pp else "?")
                    txt = "→ " + ", ".join(names) + (f" +{len(peers) - 2}" if len(peers) > 2 else "")
                elif peers:
                    pinst, ppart, pp = model.pin_info(self.project, *peers[0])
                    txt = f"→ {pinst['id']}.{pp['name']}" if pp else ""
                    if len(peers) > 1:
                        txt += f" +{len(peers) - 1}"
                if label:
                    txt = f"«{label}»  " + txt if txt else f"«{label}»"
                if txt:
                    c.ext[i] = txt
                if ref in marks and peers:
                    c.marks[i] = marks[ref]
                elif ref in marks and marks[ref] == "err":
                    c.marks[i] = "err"
            c.update()
        return issues

    # ---------------- підказки / підсвітка ----------------
    def pin_tooltip(self, comp, idx):
        inst, part, p = model.pin_info(self.project, comp.inst["id"], idx)
        lines = [f"<b>{inst['id']}.{p['name']}</b>  <i>({p['kind']})</i>"]
        if p.get("funcs"):
            lines.append(p["funcs"])
        if p.get("volt"):
            lines.append(_TF('Напруга: {0:g} В', p['volt']))
        if p.get("note"):
            lines.append(f"⚠️ {p['note']}")
        flags = p.get("flags", [])
        fl = {"flash": _T("❌ пін флешу"), "strap": "⚠️ strapping", "input_only": _T("лише вхід"), "led": _T("💡 LED на платі"),
              "usb": "USB", "swd": "SWD", "adc2": _T("ADC2 (не з Wi-Fi)"), "ft": "5V-tolerant", "psram": "PSRAM"}
        if flags:
            lines.append(" · ".join(fl.get(f, f) for f in flags))
        if p.get("label"):
            lines.append(_TF('Мітка: «{0}»', p['label']))
        n, peers = model.connections_of(self.project, (inst["id"], idx), getattr(self, "_nets", None))
        if peers:
            lines.append(_TF('Мережа <b>{0}</b>: ', n['name']) + ", ".join(model.pin_title(self.project, r) for r in peers))
        for lvl, text, refs in getattr(self, "_issues", []):
            if (inst["id"], idx) in [tuple(r) for r in refs] and lvl != "info":
                lines.append(("❌ " if lvl == "err" else "⚠️ ") + text)
        lines.append(_T("<span style='color:gray'>Клік — почати/завершити дріт</span>"))
        return "<br>".join(lines)

    def pin_hovered(self, comp, idx):
        for c in self.comps.values():
            if c.highlight:
                c.highlight = set()
                c.update()
        for w in self.wires.values():
            if w.hl:
                w.hl = False
                w.update()
        if idx is None:
            self.pin_info.emit("")
            return
        ref = (comp.inst["id"], idx)
        n, peers = model.connections_of(self.project, ref, getattr(self, "_nets", None))
        if n:
            for iid, i in n["pins"]:
                if iid in self.comps:
                    self.comps[iid].highlight.add(i)
                    self.comps[iid].update()
            for wid in n["wires"]:
                if wid in self.wires:
                    self.wires[wid].hl = True
                    self.wires[wid].update()
        _, _, p = model.pin_info(self.project, *ref)
        self.pin_info.emit(f"{ref[0]}.{p['name']}  {p.get('funcs', '')}" + (_TF('   мережа: {0}', n['name']) if n else ""))

    def highlight_net_of_wire(self, wire, on):
        n = next((n for n in getattr(self, "_nets", []) if wire.wire["id"] in n["wires"]), None)
        if not n:
            return
        for wid in n["wires"]:
            if wid in self.wires:
                self.wires[wid].hl = on
                self.wires[wid].update()
        for iid, i in n["pins"]:
            if iid in self.comps:
                c = self.comps[iid]
                (c.highlight.add if on else c.highlight.discard)(i)
                c.update()
        if on:
            self.pin_info.emit(_TF('Мережа {0}: ', n['name']) + ", ".join(model.pin_title(self.project, r) for r in n["pins"]))

    # ---------------- дроти ----------------
    def pin_clicked(self, comp, idx):
        ref = [comp.inst["id"], idx]
        if not self.wiring:
            self.wiring = ref
            a, _ = self.anchor(ref)
            self.temp = QGraphicsPathItem()
            self.temp.setPen(QPen(qcolor("accent"), 2, Qt.PenStyle.DashLine))
            self.temp.setZValue(10)
            self.addItem(self.temp)
            self.status.emit(_TF('Дріт від {0} — клікніть на пін призначення (Esc — скасувати)', model.pin_title(self.project, ref)))
            return
        if ref == self.wiring:
            self.cancel_wire()
            return
        a = self.wiring
        self.cancel_wire()
        if any({tuple(w["a"]), tuple(w["b"])} == {tuple(a), tuple(ref)} for w in self.project["wires"]):
            self.status.emit(_T("Такий дріт уже є"))
            return
        w = {"id": uuid.uuid4().hex[:8], "a": a, "b": ref, "color": "", "label": ""}
        self.project["wires"].append(w)
        self._add_wire_item(w)
        self.annotate()
        self.status.emit(_TF("З'єднано {0} ↔ {1}", model.pin_title(self.project, a), model.pin_title(self.project, ref)))
        self.changed.emit(_T("Дріт"))

    def cancel_wire(self):
        self.wiring = None
        if self.temp is not None:
            self.removeItem(self.temp)
            self.temp = None
            self.status.emit("")

    def mouseMoveEvent(self, e):
        if self.wiring and self.temp is not None:
            a, side = self.anchor(self.wiring)
            b = e.scenePos()
            path = QPainterPath(a)
            path.lineTo(QPointF(b.x(), a.y()) if side in ("L", "R") else QPointF(a.x(), b.y()))
            path.lineTo(b)
            self.temp.setPath(path)
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e):
        if self.wiring and e.button() == Qt.MouseButton.RightButton:
            self.cancel_wire()
            e.accept()
            return
        item = self.itemAt(e.scenePos(), self.views()[0].transform() if self.views() else None)
        if self.wiring and item is None:
            self.cancel_wire()
        super().mousePressEvent(e)

    # ---------------- зміни ----------------
    def items_moved(self):
        moved = False
        for iid, c in self.comps.items():
            x, y = c.pos().x(), c.pos().y()
            if (c.inst.get("x"), c.inst.get("y")) != (x, y):
                c.inst["x"], c.inst["y"] = x, y
                moved = True
        if moved:
            self.changed.emit(_T("Переміщення"))

    def add_instance(self, part, pos):
        part = dict(part)
        if not part.get("id"):
            return None
        self.project["parts"].setdefault(part["id"], part)
        inst = {"id": model.next_ref(self.project, part), "part": part["id"], "x": snap(pos.x()), "y": snap(pos.y()),
                "label": "", "pin_labels": {}, "pin_names": {}, "notes": "", "mirror": False}
        self.project["instances"].append(inst)
        it = ComponentItem(self, inst)
        self.addItem(it)
        self.comps[inst["id"]] = it
        self.clearSelection()
        it.setSelected(True)
        self.annotate()
        self.changed.emit(_TF('Додано {0}', inst['id']))
        return inst

    def add_note(self, pos, text=_T("Нотатка: двічі клікніть, щоб редагувати")):
        n = {"id": uuid.uuid4().hex[:8], "x": snap(pos.x()), "y": snap(pos.y()), "w": 200, "text": text, "color": "#fef08a"}
        self.project.setdefault("notes_items", []).append(n)
        it = NoteItem(self, n)
        self.addItem(it)
        self.notes[n["id"]] = it
        self.changed.emit(_T("Нотатка"))

    def delete_selected(self):
        sel = self.selectedItems()
        if not sel:
            return
        dead_inst = {it.inst["id"] for it in sel if isinstance(it, ComponentItem)}
        dead_w = {it.wire["id"] for it in sel if isinstance(it, WireItem)}
        dead_n = {it.note["id"] for it in sel if isinstance(it, NoteItem)}
        p = self.project
        p["instances"] = [i for i in p["instances"] if i["id"] not in dead_inst]
        p["wires"] = [w for w in p["wires"] if w["id"] not in dead_w and w["a"][0] not in dead_inst and w["b"][0] not in dead_inst]
        p["notes_items"] = [n for n in p.get("notes_items", []) if n["id"] not in dead_n]
        self.load_project(p)
        self.changed.emit(_T("Видалення"))

    def remove_wire(self, wid):
        self.project["wires"] = [w for w in self.project["wires"] if w["id"] != wid]
        it = self.wires.pop(wid, None)
        if it:
            self.removeItem(it)
        self.annotate()
        self.changed.emit(_T("Видалено дріт"))

    def relayout(self, iid):
        c = self.comps.get(iid)
        if c:
            c.layout()
            self.update_wires(iid)
        self.annotate()

    # ---------------- контекстні меню ----------------
    def component_menu(self, comp, pos):
        m = QMenu()
        m.addAction(_T("✏ Властивості та піни…"), lambda: self.edit_requested.emit(comp.inst["id"]))
        m.addAction(_T("⇋ Віддзеркалити (піни зліва ↔ справа)"), lambda: self._mirror(comp))
        m.addAction(_T("⧉ Дублювати"), lambda: self._duplicate(comp))
        m.addAction(_T("🔌 Від'єднати всі дроти"), lambda: self._disconnect(comp))
        m.addSeparator()
        m.addAction(_T("🗑 Видалити"), lambda: (self.clearSelection(), comp.setSelected(True), self.delete_selected()))
        m.exec(pos)

    def _mirror(self, comp):
        comp.inst["mirror"] = not comp.inst.get("mirror", False)
        self.relayout(comp.inst["id"])
        self.changed.emit(_T("Віддзеркалення"))

    def _duplicate(self, comp):
        part = model.part_of(self.project, comp.inst)
        inst = self.add_instance(part, comp.pos() + QPointF(comp.w + 2 * EXT, 0))
        if inst:
            inst["label"] = comp.inst.get("label", "")
            inst["pin_names"] = dict(comp.inst.get("pin_names", {}))
            inst["mirror"] = comp.inst.get("mirror", False)
            self.relayout(inst["id"])

    def _disconnect(self, comp):
        iid = comp.inst["id"]
        self.project["wires"] = [w for w in self.project["wires"] if w["a"][0] != iid and w["b"][0] != iid]
        self.load_project(self.project)
        self.changed.emit(_T("Від'єднано"))

    def wire_menu(self, wire, pos):
        m = QMenu()
        m.addAction(_T("✏ Підпис / колір…"), lambda: self.wire_edit_requested.emit(wire.wire["id"]))
        m.addAction(_T("🗑 Видалити дріт"), lambda: self.remove_wire(wire.wire["id"]))
        m.exec(pos)


def canvas_color():
    """Тло полотна (і експорту схеми) з токенів теми: аркуш-картка, на якому лежать компоненти."""
    return qcolor("surface")


# ================================ вид ================================
class BoardView(QGraphicsView):
    dropped_part = pyqtSignal(str, QPointF)

    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self._pan = None
        self.show_grid = True
        theme_changed(self)
        # метод, а не lambda: PyQt від'єднає його разом з видом
        settings.changed.connect(self._on_theme)

    def _on_theme(self):
        """Тло, сітка, виділення й підписи беруть кольори з теми під час малювання — достатньо перемалювати."""
        if not theme_changed(self):
            return
        self.resetCachedContent()
        self.scene().update()
        self.viewport().update()

    def drawBackground(self, p, rect):
        p.fillRect(rect, canvas_color())
        if not self.show_grid or self.transform().m11() < 0.35:
            return
        step = GRID * 2
        col = qcolor("border_strong")
        p.setPen(QPen(col, 1.6))
        x0 = int(rect.left()) - int(rect.left()) % step
        y0 = int(rect.top()) - int(rect.top()) % step
        pts = []
        y = y0
        while y < rect.bottom():
            x = x0
            while x < rect.right():
                pts.append(QPointF(x, y))
                x += step
            y += step
            if len(pts) > 40000:
                break
        p.drawPoints(pts)

    def wheelEvent(self, e):
        f = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        s = self.transform().m11() * f
        if 0.15 < s < 4:
            self.scale(f, f)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton or (e.button() == Qt.MouseButton.LeftButton and
                                                         e.modifiers() & Qt.KeyboardModifier.ShiftModifier and
                                                         self.itemAt(e.pos()) is None):
            self._pan = e.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - d.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - d.y()))
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._pan is not None:
            self._pan = None
            self.unsetCursor()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        sc = self.scene()
        if e.key() == Qt.Key.Key_Escape:
            sc.cancel_wire()
            sc.clearSelection()
            return
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if not any(isinstance(i, NoteItem) and i.hasFocus() for i in sc.selectedItems()):
                sc.delete_selected()
                return
        super().keyPressEvent(e)

    def fit(self):
        items = self.scene().itemsBoundingRect()
        if items.isEmpty():
            self.resetTransform()
            self.centerOn(0, 0)
            return
        self.fitInView(items.adjusted(-40, -40, 40, 40), Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1.3:
            self.resetTransform()
            self.scale(1.3, 1.3)
            self.centerOn(items.center())

    def dragEnterEvent(self, e):
        if e.mimeData().hasText() and e.mimeData().text().startswith("part:"):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasText() and e.mimeData().text().startswith("part:"):
            e.acceptProposedAction()

    def dropEvent(self, e):
        t = e.mimeData().text()
        if t.startswith("part:"):
            self.dropped_part.emit(t[5:], self.mapToScene(e.position().toPoint()))
            e.acceptProposedAction()
