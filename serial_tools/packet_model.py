"""Модель таблиці «Пакети» Serial-монітора: кільцевий буфер + ледаче форматування.

Раніше кожен пакет одразу вставлявся в QTableWidget (7 комірок, HEX/ASCII-рядки, прокрутка) — на швидкому потоці
це з'їдало більшу частину часу GUI-потоку. Тепер пакети додаються пачками (один beginInsertRows на оновлення
екрана), а текст HEX/ASCII формується лише для рядків, які реально видно."""
from collections import deque

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtGui import QColor

from core.i18n import _T, _TF
from core.ui import kind_color

HEADERS = ["#", _T("Час"), _T("Δ мс"), _T("Довж."), "HEX", "ASCII", "CRC"]


def ts_str(ts):
    from .timefmt import smart
    return smart(ts)


def hex_text(frame, limit=256):
    return frame[:limit].hex(" ").upper() + (" …" if len(frame) > limit else "")


_ASCII = bytes(b if 32 <= b < 127 else 0xB7 for b in range(256))     # · для недрукованих


def ascii_text(frame, limit=128):
    return frame[:limit].translate(_ASCII).decode("latin-1")


class Packet:
    __slots__ = ("n", "ts", "dt", "frame", "ok", "crc")

    def __init__(self, n, ts, dt, frame, ok=None, crc=""):
        self.n, self.ts, self.dt, self.frame, self.ok, self.crc = n, ts, dt, frame, ok, crc


class PacketModel(QAbstractTableModel):
    def __init__(self, cap=20000, parent=None):
        super().__init__(parent)
        self.cap = cap
        self.rows = deque()
        self._pending = []
        self.n = 0
        self.last_ts = None
        self.crc_ok = 0
        self.crc_bad = 0
        self.checker = None            # frame → (ok|None, текст)
        self._ok_col = QColor(kind_color("ok"))
        self._bad_col = QColor(kind_color("err"))

    # ------------------------------------------------------------ дані
    def add(self, ts, frame):
        """Додати пакет у чергу; на екран він потрапить при commit()."""
        self.n += 1
        dt = None if self.last_ts is None else (ts - self.last_ts) * 1000.0
        self.last_ts = ts
        ok, txt = self.checker(frame) if self.checker else (None, "")
        if ok is True:
            self.crc_ok += 1
        elif ok is False:
            self.crc_bad += 1
        self._pending.append(Packet(self.n, ts, dt, frame, ok, txt))

    def commit(self):
        """Показати накопичені пакети одним оновленням моделі. → скільки додано."""
        if not self._pending:
            return 0
        new, self._pending = self._pending, []
        if len(new) > self.cap:
            new = new[-self.cap:]
        overflow = len(self.rows) + len(new) - self.cap
        if overflow > 0:
            drop = min(overflow, len(self.rows))
            self.beginRemoveRows(QModelIndex(), 0, drop - 1)
            for _ in range(drop):
                self.rows.popleft()
            self.endRemoveRows()
        first = len(self.rows)
        self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
        self.rows.extend(new)
        self.endInsertRows()
        return len(new)

    def clear(self):
        self.beginResetModel()
        self.rows.clear()
        self._pending = []
        self.n = 0
        self.last_ts = None
        self.crc_ok = self.crc_bad = 0
        self.endResetModel()

    def recheck(self):
        """Перерахувати CRC для всіх пакетів (змінили алгоритм / зсуви)."""
        self.crc_ok = self.crc_bad = 0
        for p in list(self.rows) + self._pending:
            p.ok, p.crc = self.checker(p.frame) if self.checker else (None, "")
            if p.ok is True:
                self.crc_ok += 1
            elif p.ok is False:
                self.crc_bad += 1
        if self.rows:
            self.dataChanged.emit(self.index(0, 6), self.index(len(self.rows) - 1, 6))

    def frames(self):
        return [(p.ts, p.frame) for p in self.rows]

    def packet(self, row):
        return self.rows[row] if 0 <= row < len(self.rows) else None

    # ------------------------------------------------------------ Qt
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        p = self.rows[index.row()]
        c = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 0:
                return str(p.n)
            if c == 1:
                return ts_str(p.ts)
            if c == 2:
                return "" if p.dt is None else f"{p.dt:.0f}"
            if c == 3:
                return str(len(p.frame))
            if c == 4:
                return hex_text(p.frame)
            if c == 5:
                return ascii_text(p.frame)
            if c == 6:
                return p.crc
        elif role == Qt.ItemDataRole.ToolTipRole and c in (1, 2):
            from .timefmt import full
            return _TF("Прийнято {0}", full(p.ts)) + ("" if p.dt is None else "\n" + _TF("після попереднього: {0:.1f} мс", p.dt))
        elif role == Qt.ItemDataRole.ForegroundRole and c == 6 and p.ok is not None:
            return self._ok_col if p.ok else self._bad_col
        elif role == Qt.ItemDataRole.TextAlignmentRole and c in (0, 2, 3):
            return int((Qt.AlignmentFlag.AlignCenter if c == 3 else Qt.AlignmentFlag.AlignRight) | Qt.AlignmentFlag.AlignVCenter)
        return None
