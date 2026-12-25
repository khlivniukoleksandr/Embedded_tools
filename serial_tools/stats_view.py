"""Вкладка «Статистика» Serial-монітора: плитки, графіки швидкості й рядків, паузи між даними, рівні логів,
найчастіші байти, пакети / CRC, протокол, з'єднання."""
import time

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget, QFrame
from qfluentwidgets import CaptionLabel, StrongBodyLabel, TransparentPushButton
from qfluentwidgets import FluentIcon as FIF

from core.charts import LineChart
from core.i18n import _T, _TF
from core.ui import copy_text, human_size, kind_color, set_secondary
from .protocols.widgets import Tile, _fg, _grid, _muted
from .stats import GAP_BUCKETS, fmt_dur, fmt_rate

LEVEL_NAMES = [("err", _T("помилки")), ("warn", _T("попередження")), ("ok", _T("інфо / успіх")), ("info", "info"),
               ("debug", _T("налагодження")), ("rx", _T("звичайні"))]


class Bars(QWidget):
    """Горизонтальні смуги: [(підпис, значення, колір)]."""

    def __init__(self, title, min_height=150):
        super().__init__()
        self.title = title
        self.items = []
        self.setMinimumHeight(min_height)

    def set_items(self, items):
        self.items = items
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(_fg())
        p.drawText(8, 16, self.title)
        f.setBold(False)
        f.setPointSize(max(7, f.pointSize() - 1))
        p.setFont(f)
        if not self.items:
            p.setPen(_muted())
            p.drawText(8, 40, _T("ще немає даних"))
            return
        top, lw = 26, 110
        h = max(14, min(22, (self.height() - top - 6) // max(1, len(self.items))))
        mx = max((v for _, v, _ in self.items), default=0) or 1
        total = sum(v for _, v, _ in self.items) or 1
        bw = max(20, self.width() - lw - 90)
        for i, (label, v, col) in enumerate(self.items):
            y = top + i * h
            p.setPen(_muted())
            p.drawText(QRectF(4, y, lw - 8, h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
            p.fillRect(QRectF(lw, y + 3, bw, h - 6), _grid())
            c = QColor(col)
            c.setAlpha(200)
            p.fillRect(QRectF(lw, y + 3, bw * v / mx, h - 6), c)
            p.setPen(_fg())
            p.drawText(QRectF(lw + bw + 6, y, 84, h), Qt.AlignmentFlag.AlignVCenter,
                       f"{v}  ({100 * v / total:.0f}%)" if v else "0")


class StatsView(QWidget):
    reset_requested = pyqtSignal()

    def __init__(self, stats, parent=None):
        super().__init__(parent)
        self.stats = stats
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.since = set_secondary(CaptionLabel(""))
        bar.addWidget(self.since, 1)
        b = TransparentPushButton(FIF.COPY, _T("Копіювати звіт"))
        b.clicked.connect(lambda: copy_text(self.report()))
        bar.addWidget(b)
        b = TransparentPushButton(FIF.CANCEL, _T("Скинути статистику"))
        b.clicked.connect(self.reset_requested.emit)
        bar.addWidget(b)
        outer.addLayout(bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(10)

        grid = QGridLayout()
        grid.setSpacing(8)
        spec = [("rx", _T("Отримано (RX)")), ("tx", _T("Надіслано (TX)")), ("rate", _T("Швидкість зараз")),
                ("peak", _T("Пік / середня")), ("lines", _T("Рядків")), ("errs", _T("Помилки / попередження")),
                ("frames", _T("Пакети · CRC")), ("proto", _T("Протокол")), ("conn", _T("З'єднання")),
                ("chunk", _T("Шматки даних")), ("gap", _T("Найдовша пауза")), ("text", _T("Текст / двійкові"))]
        self.tiles = {}
        for i, (k, t) in enumerate(spec):
            tile = Tile(t)
            self.tiles[k] = tile
            grid.addWidget(tile, i // 6, i % 6)
        lay.addLayout(grid)

        charts = QGridLayout()
        charts.setSpacing(10)
        self.ch_rate = LineChart(_T("Швидкість RX (останні 5 хв)"), " B/s", "#38bdf8", y_min=0, agg="max", decimals=0,
                                 min_height=170)
        self.ch_lines = LineChart(_T("Рядків за секунду"), "", "#a78bfa", y_min=0, agg="max", decimals=0, min_height=170)
        charts.addWidget(self.ch_rate, 0, 0)
        charts.addWidget(self.ch_lines, 0, 1)
        self.b_gaps = Bars(_T("Паузи між шматками даних"))
        self.b_levels = Bars(_T("Рядки за рівнем"))
        self.b_bytes = Bars(_T("Найчастіші байти"), min_height=130)
        charts.addWidget(self.b_gaps, 1, 0)
        charts.addWidget(self.b_levels, 1, 1)
        charts.addWidget(self.b_bytes, 2, 0)
        hint = StrongBodyLabel(_T("Що помічено"))
        self.hint = set_secondary(CaptionLabel(""))
        self.hint.setWordWrap(True)
        hv = QVBoxLayout()
        hv.addWidget(hint)
        hv.addWidget(self.hint)
        hv.addStretch(1)
        hw = QWidget()
        hw.setLayout(hv)
        charts.addWidget(hw, 2, 1)
        lay.addLayout(charts)
        lay.addStretch(1)

    def refresh(self):
        s = self.stats.snapshot()
        now = time.time()
        T = self.tiles
        T["rx"].set(human_size(s["rx"]), _TF("{0} шматків", s["chunks"]))
        T["tx"].set(human_size(s["tx"]))
        T["rate"].set(fmt_rate(s["rate"]))
        T["peak"].set(fmt_rate(s["peak"]), _TF("середня {0}", fmt_rate(s["rate_avg"])))
        T["lines"].set(str(s["lines"]), _TF("{0}/хв · сер. {1:.0f} симв. · макс {2}", s["lines_per_min"], s["line_avg"],
                                             s["line_max"]))
        lv = s["levels"]
        e, w = lv.get("err", 0), lv.get("warn", 0)
        T["errs"].set(f"{e} / {w}", "", "bad" if e else ("warn" if w else None))
        if s["frames"]:
            checked = s["crc_ok"] + s["crc_bad"]
            sub = _TF("CRC ✅ {0} ❌ {1}", s["crc_ok"], s["crc_bad"]) if checked else _T("без перевірки CRC")
            T["frames"].set(str(s["frames"]), sub, "bad" if s["crc_bad"] else ("ok" if checked else None))
        else:
            T["frames"].set("0", "")
        pt = s["proto_ok"] + s["proto_bad"]
        T["proto"].set(str(s["proto_ok"]) if pt else "—", _TF("пошкоджених {0}", s["proto_bad"]) if pt else _T("вимкнено"),
                       "bad" if s["proto_bad"] else None)
        cf = s["connected_for"]
        T["conn"].set(fmt_dur(cf) if cf is not None else _T("відключено"),
                      _TF("підключень {0} · перепідключень {1}", s["connections"], s["reconnects"]))
        T["chunk"].set(f"{s['avg_chunk']:.0f} B", _T("середній розмір"))
        T["gap"].set(f"{s['gap_max'] * 1000:.0f} ms" if s["gap_max"] < 10 else fmt_dur(s["gap_max"]))
        tp = s["text_pct"]
        T["text"].set("—" if tp is None else f"{tp:.0f}% / {100 - tp:.0f}%", _T("друковані символи / інші"))
        self.since.setText(_TF("Статистика з {0}", time.strftime("%H:%M:%S", time.localtime(s["since"]))))
        rate = [(t, v) for t, v in self.stats.series(1, now, 300)]
        lines = [(t, v) for t, v in self.stats.series(3, now, 300)]
        self.ch_rate.set_data(rate, now - 300, now)
        self.ch_lines.set_data(lines, now - 300, now)
        self.b_gaps.set_items([(lab, n, "#38bdf8") for (_lim, lab), n in zip(GAP_BUCKETS, s["gaps"])])
        self.b_levels.set_items([(name, lv.get(k, 0), kind_color(k) or "#9ca3af") for k, name in LEVEL_NAMES
                                 if lv.get(k, 0)])
        self.b_bytes.set_items([(self._byte_name(b), c, "#f472b6") for b, c in s["top_bytes"]])
        self.hint.setText(self._advice(s))

    @staticmethod
    def _byte_name(b):
        names = {0: "00 NUL", 10: "0A \\n", 13: "0D \\r", 32: _T("20 пробіл"), 255: "FF"}
        return names.get(b, f"{b:02X} '{chr(b)}'" if 33 <= b < 127 else f"{b:02X}")

    @staticmethod
    def _advice(s):
        tips = []
        if s["rx"] and s["text_pct"] is not None and s["text_pct"] < 60 and s["lines"] > 5:
            tips.append(_T("• Багато недрукованих байтів у тексті — можливо, неправильна швидкість порту або це двійковий "
                           "протокол (вкладки «Пакети» / «Протоколи», режим HEX)."))
        if s["crc_bad"] and s["crc_bad"] > 0.05 * max(1, s["crc_ok"] + s["crc_bad"]):
            tips.append(_T("• Понад 5% пакетів з помилкою CRC — перевірте алгоритм/зсуви CRC, швидкість, якість кабелю й землі."))
        if s["levels"].get("err"):
            tips.append(_T("• У лозі є помилки — кнопка «⛔» у рядку стану переходить до наступної."))
        if s["reconnects"]:
            tips.append(_T("• Були перепідключення — плата перезавантажувалась або USB від'єднувався (живлення, кабель)."))
        if s["gap_max"] > 2 and s["rx"]:
            tips.append(_T("• Були довгі паузи в потоці — пристрій «зависав» або перезавантажувався."))
        return "\n".join(tips) or _T("Аномалій не помічено.")

    def report(self):
        s = self.stats.snapshot()
        lv = s["levels"]
        out = [_T("Статистика Serial-монітора"),
               f"RX: {human_size(s['rx'])} ({s['chunks']}), TX: {human_size(s['tx'])}",
               _TF("Швидкість: зараз {0}, пік {1}, середня {2}", fmt_rate(s["rate"]), fmt_rate(s["peak"]),
                   fmt_rate(s["rate_avg"])),
               _TF("Рядків: {0} (помилок {1}, попереджень {2})", s["lines"], lv.get("err", 0), lv.get("warn", 0)),
               _TF("Пакетів: {0}, CRC OK {1}, помилок {2}", s["frames"], s["crc_ok"], s["crc_bad"]),
               _TF("Протокол: розібрано {0}, пошкоджено {1}", s["proto_ok"], s["proto_bad"]),
               _TF("Підключень: {0}, перепідключень {1}", s["connections"], s["reconnects"]),
               _TF("Найдовша пауза: {0:.3f} с", s["gap_max"])]
        out += [f"  {lab}: {n}" for (_l, lab), n in zip(GAP_BUCKETS, s["gaps"])]
        return "\n".join(out)
