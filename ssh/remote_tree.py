"""Дерево віддалених файлів із перенесенням (drag & drop) файлів і папок.

Щоб випадково нічого не перемістити, перетягування вмикається лише після
УТРИМАННЯ натиснутої кнопки миші на елементі ~3 секунди (елемент підсвічується).
Після цього його можна перетягнути на папку (або на рядок «..» — на рівень вище).
"""
from core.i18n import _T, _TF
import json

from PyQt6.QtCore import Qt, QTimer, QMimeData, pyqtSignal, QPoint
from PyQt6.QtGui import QBrush, QColor, QDrag, QPixmap, QPainter, QFont
from qfluentwidgets import TreeWidget

from core.theme import color, mix, qcolor

MIME = "application/x-sshfm-remote-items"


def _tint(token):
    """Помітне, але спокійне підсвічування рядка: колір стану, змішаний із тлом картки поточної теми."""
    return QColor(mix(color(token), color("surface"), 0.7))


class RemoteTreeWidget(TreeWidget):
    move_requested = pyqtSignal(list, str)   # імена елементів, ім'я цільової папки ('..' = вище)
    hold_state = pyqtSignal(str)             # текст підказки для статус-рядка ('' = сховати)

    HOLD_MS = 3000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._arm)
        self._press_item = None
        self._press_pos = QPoint()
        self._armed = False
        self._drop_item = None
        self._saved_brushes = {}

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _name(item):
        return item.data(1, Qt.ItemDataRole.UserRole) if item else None

    def _paint(self, item, color):
        if item is None:
            return
        self._saved_brushes.setdefault(id(item), [item.background(c) for c in range(self.columnCount())])
        for c in range(self.columnCount()):
            item.setBackground(c, QBrush(color))

    def _unpaint(self, item):
        if item is None:
            return
        saved = self._saved_brushes.pop(id(item), None)
        for c in range(self.columnCount()):
            item.setBackground(c, saved[c] if saved else QBrush())

    def _reset(self):
        self._timer.stop()
        if self._press_item is not None:
            try:
                self._unpaint(self._press_item)
            except RuntimeError:
                pass
        self._clear_drop()
        self._press_item = None
        self._armed = False
        self.viewport().unsetCursor()
        self.hold_state.emit("")

    def _clear_drop(self):
        if self._drop_item is not None:
            try:
                self._unpaint(self._drop_item)
            except RuntimeError:
                pass
            self._drop_item = None

    # -------------------------------------------------------------- mouse
    def mousePressEvent(self, e):
        self._reset()
        if e.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(e.position().toPoint())
            if item is not None and self._name(item) not in (None, ".."):
                self._press_item = item
                self._press_pos = e.position().toPoint()
                self._timer.start(self.HOLD_MS)
        super().mousePressEvent(e)

    def _arm(self):
        if self._press_item is None:
            return
        # у переміщенні бере участь виділене; якщо натиснутий елемент не виділений — лише він
        if not self._press_item.isSelected():
            self.clearSelection()
            self._press_item.setSelected(True)
        self._armed = True
        self._paint(self._press_item, _tint("success"))
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        self.hold_state.emit(_T("✋ Готово! Тепер перетягніть на папку (або на «..» щоб підняти вище)."))

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self._press_item is not None and not self._armed:
            if (pos - self._press_pos).manhattanLength() > 8:
                self._reset()          # користувач вів мишею до таймера — звичайне виділення
        elif self._armed and (e.buttons() & Qt.MouseButton.LeftButton):
            if (pos - self._press_pos).manhattanLength() > 6:
                self._start_drag()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._reset()
        super().mouseReleaseEvent(e)

    def _selected_names(self):
        names = []
        for it in self.selectedItems():
            n = self._name(it)
            if n and n != "..":
                names.append(n)
        return names

    def _start_drag(self):
        names = self._selected_names()
        if not names:
            self._reset()
            return
        self.hold_state.emit("")
        mime = QMimeData()
        mime.setData(MIME, json.dumps(names).encode("utf-8"))
        label = names[0] if len(names) == 1 else _TF('{0} елементів', len(names))
        pm = QPixmap(260, 28)
        pm.fill(qcolor("accent"))
        p = QPainter(pm)
        p.setPen(qcolor("on_accent"))
        p.setFont(QFont("Segoe UI", 10))
        p.drawText(8, 19, label)
        p.end()
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(pm)
        drag.setHotSpot(QPoint(10, 14))
        item = self._press_item
        drag.exec(Qt.DropAction.MoveAction)
        self._press_item = item
        self._reset()

    # --------------------------------------------------------------- drop
    def _dragged_names(self, event):
        md = event.mimeData()
        if event.source() is not self or not md.hasFormat(MIME):
            return None
        try:
            return json.loads(bytes(md.data(MIME)).decode("utf-8"))
        except Exception:
            return None

    def dragEnterEvent(self, e):
        if self._dragged_names(e) is not None:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        names = self._dragged_names(e)
        if names is None:
            e.ignore()
            return
        pos = e.position().toPoint()
        # авто-прокрутка біля країв
        sb = self.verticalScrollBar()
        if pos.y() < 28:
            sb.setValue(sb.value() - 8)
        elif pos.y() > self.viewport().height() - 28:
            sb.setValue(sb.value() + 8)

        target = self.itemAt(pos)
        ok = (target is not None
              and target.data(0, Qt.ItemDataRole.UserRole) == "DIR"
              and self._name(target) not in names)
        if ok:
            if target is not self._drop_item:
                self._clear_drop()
                self._drop_item = target
                self._paint(target, _tint("accent"))
            e.acceptProposedAction()
        else:
            self._clear_drop()
            e.ignore()

    def dragLeaveEvent(self, e):
        self._clear_drop()
        e.accept()

    def dropEvent(self, e):
        names = self._dragged_names(e)
        target = self.itemAt(e.position().toPoint())
        self._clear_drop()
        if names is None or target is None or target.data(0, Qt.ItemDataRole.UserRole) != "DIR":
            e.ignore()
            return
        tname = self._name(target)
        if tname in names:
            e.ignore()
            return
        e.acceptProposedAction()
        self.move_requested.emit(names, tname)
