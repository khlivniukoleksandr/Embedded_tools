"""PDF-звіт метрик у вигляді дашборду: титульна сторінка (оцінка парку, KPI з динамікою, рейтинг пристроїв зі
спарклайнами і номерами сторінок, календар доступності) і сторінка на кожен пристрій (оцінка, KPI з ▲▼, підсумок
людською мовою, інциденти, прогноз, теплова карта «година × день», компактні графіки з мін/макс, гістограма, події).
Малюється двічі: перший прохід лише рахує сторінки — для змісту і «стор. N з M»."""
from core.i18n import _T, _TF
import os
import tempfile
import time

from . import metrics_report as mr
from . import report_analysis as ra

INK, MUTED, LINE, SOFT, CARD = "#0f172a", "#64748b", "#e2e8f0", "#f8fafc", "#ffffff"
NAVY, NAVY2, ACCENT = "#0f172a", "#1e3a8a", "#4f46e5"
OK, WARN, BAD, NODATA = "#16a34a", "#d97706", "#dc2626", "#94a3b8"
KIND_COLOR = {"offline": BAD, "online": OK, "alert": WARN, "reboot": "#2563eb", "temp": "#ea580c", "mem": "#0284c7"}
KIND_ICON = {"offline": "⛔", "reboot": "🔄", "alert": "⚠", "temp": "🌡", "mem": "🧠"}


def avail_color(av):
    if av is None:
        return "#e2e8f0"
    if av >= 99.9:
        return "#16a34a"
    if av >= 99.0:
        return "#4ade80"
    if av >= 95.0:
        return "#facc15"
    if av >= 80.0:
        return "#f97316"
    return "#dc2626"


HEAT_STOPS = [(0.0, (239, 246, 255)), (0.35, (147, 197, 253)), (0.6, (134, 239, 172)), (0.78, (253, 224, 71)),
              (0.9, (251, 146, 60)), (1.0, (220, 38, 38))]


def heat_rgb(t):
    t = max(0.0, min(1.0, t))
    for (a, ca), (b, cb) in zip(HEAT_STOPS, HEAT_STOPS[1:]):
        if t <= b:
            k = (t - a) / (b - a) if b > a else 0
            return tuple(int(ca[i] + (cb[i] - ca[i]) * k) for i in range(3))
    return HEAT_STOPS[-1][1]


def delta_info(cur, prev, better="lower", unit="", d=1, eps=None):
    """(текст, колір) для зміни відносно попереднього періоду."""
    if cur is None or prev is None:
        return None
    diff = cur - prev
    eps = eps if eps is not None else 0.5 * 10 ** (-d)
    if abs(diff) < eps:
        return _T("= як раніше"), MUTED
    good = (diff < 0) if better == "lower" else (diff > 0)
    return f"{'▲' if diff > 0 else '▼'} {mr.fmt_v(abs(diff), d, unit)}", OK if good else BAD


def facts(rep):
    """Короткі факти для блоку «Прогноз і факти»: (значок, текст, колір)."""
    an, st = rep.analysis, rep.stats
    fc = an.get("forecast") or {}
    out = []
    if "disk" in fc:
        f = fc["disk"]
        days = f["days_crit"] if f.get("days_crit") is not None else f["days_full"]
        lim = f"{f['crit']:g} %" if f.get("days_crit") is not None else "100 %"
        out.append(("💾", _TF("Диск: +{0} %/добу, до {1} ≈ {2} діб", mr.fmt_v(f["slope"], 2), lim, int(days)),
                    BAD if days < 14 else WARN if days < 60 else INK))
    if "mem" in fc and fc["mem"]["slope"] >= 1.0:
        out.append(("🧠", _TF("RAM росте на {0} %/добу — перевірте на витік", mr.fmt_v(fc["mem"]["slope"], 1)), WARN))
    if not fc:
        out.append(("📈", _T("Стабільно: зростання диска чи пам'яті не помічено"), OK))
    ph = an.get("peak_hours")
    if ph:
        out.append(("🌡", _TF("Найгарячіше о {0:02d}:00–{1:02d}:00", ph[0], ph[1] % 24), INK))
    if st.get("jerr"):
        out.append(("📜", _TF("Помилок у журналі: {0}", int(st["jerr"]["sum"])), WARN if st["jerr"]["sum"] else INK))
    if st.get("net_rx") or st.get("net_tx"):
        out.append(("🌐", _TF("Мережа: ↓ {0} · ↑ {1} (сер.)", mr.fmt_v((st.get("net_rx") or {}).get("avg"), 1, _T("КБ/с")),
                              mr.fmt_v((st.get("net_tx") or {}).get("avg"), 1, _T("КБ/с"))), INK))
    for n, c in list((st.get("custom") or {}).items())[:3]:
        out.append(("◆", _TF("{0}: сер {1}, макс {2}", n, mr.fmt_v(c["avg"], 1, c.get("unit") or ""),
                             mr.fmt_v(c["max"], 1, c.get("unit") or "")), INK))
    return out


def duration_delta(cur, prev):
    if cur is None or prev is None:
        return None
    diff = cur - prev
    if abs(diff) < 60:
        return _T("= як раніше"), MUTED
    return f"{'▲' if diff > 0 else '▼'} {mr.fmt_duration(abs(diff))}", BAD if diff > 0 else OK


class _Doc:
    def __init__(self, path, reports, opts, toc=None, total=None):
        from PyQt6.QtCore import QMarginsF
        from PyQt6.QtGui import QPageLayout, QPageSize, QPainter, QPdfWriter
        self.reports, self.opts, self.toc, self.total = reports, opts, toc or {}, total
        self.pdf = QPdfWriter(path)
        self.pdf.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        self.pdf.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
        self.pdf.setResolution(96)
        self.pdf.setTitle(_T("Звіт метрик пристроїв"))
        self.pdf.setCreator("Embedded Dev Toolkit")
        self.W, self.H, self.M = self.pdf.width(), self.pdf.height(), 40
        self.p = QPainter(self.pdf)
        self.p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.page, self.y = 1, self.M
        self.starts = {}
        self.generated = time.time()

    # ------------------------------------------------------------ примітиви
    def C(self, c, alpha=None):
        from PyQt6.QtGui import QColor
        q = QColor(*c) if isinstance(c, tuple) else QColor(c)
        if alpha is not None:
            q.setAlpha(alpha)
        return q

    def font(self, size, bold=False):
        from PyQt6.QtGui import QFont
        f = QFont("DejaVu Sans")
        f.setPointSizeF(size)
        f.setBold(bold)
        return f

    def label_at(self, x, y, s, size, color, anchor, w=70):
        """Підпис осі біля x: anchor l — починається від x, r — закінчується на x, c — по центру."""
        rx = {"l": x, "r": x - w, "c": x - w / 2}[anchor]
        self.text(rx, y, w, 12, s, size, False, color, anchor)

    def text(self, x, y, w, h, s, size=9, bold=False, color=INK, align="l", wrap=False, valign="c"):
        from PyQt6.QtCore import QRectF, Qt
        A = Qt.AlignmentFlag
        flags = {"l": A.AlignLeft, "r": A.AlignRight, "c": A.AlignHCenter}[align].value
        flags |= {"c": A.AlignVCenter, "t": A.AlignTop, "b": A.AlignBottom}["t" if wrap else valign].value
        if wrap:
            flags |= Qt.TextFlag.TextWordWrap.value
        self.p.setFont(self.font(size, bold))
        self.p.setPen(self.C(color))
        self.p.drawText(QRectF(x, y, w, h), int(flags), s)

    def text_w(self, s, size=9, bold=False):
        self.p.setFont(self.font(size, bold))
        return self.p.fontMetrics().horizontalAdvance(s)

    def text_h(self, s, w, size=9, bold=False):
        """Висота тексту з переносами — тим самим розкладом, що й drawText (boundingRect самого painter)."""
        from PyQt6.QtCore import QRectF, Qt
        self.p.setFont(self.font(size, bold))
        flags = int(Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignTop.value | Qt.TextFlag.TextWordWrap.value)
        return self.p.boundingRect(QRectF(0, 0, w, 100000), flags, s).height() + 2

    def rect(self, x, y, w, h, fill=CARD, border=LINE, radius=8, width=1.0):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QPen
        self.p.setPen(QPen(self.C(border), width) if border else Qt.PenStyle.NoPen)
        self.p.setBrush(self.C(fill) if fill else Qt.BrushStyle.NoBrush)
        self.p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)
        self.p.setBrush(Qt.BrushStyle.NoBrush)

    def fill(self, x, y, w, h, color):
        from PyQt6.QtCore import QRectF
        self.p.fillRect(QRectF(x, y, w, h), self.C(color))

    def line(self, x1, y1, x2, y2, color=LINE, width=1.0, dash=False):
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QPen
        self.p.setPen(QPen(self.C(color), width, Qt.PenStyle.DashLine if dash else Qt.PenStyle.SolidLine))
        self.p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def dot(self, x, y, r, color):
        from PyQt6.QtCore import QPointF, Qt
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(self.C(color))
        self.p.drawEllipse(QPointF(x, y), r, r)
        self.p.setBrush(Qt.BrushStyle.NoBrush)

    def pill(self, x, y, label, color, size=8, h=20, right=False):
        w = self.text_w(label, size, True) + 20
        if right:
            x -= w
        self.rect(x, y, w, h, fill=self.C(color, 30), border=color, radius=h / 2)
        self.text(x, y, w, h, label, size, True, color, "c")
        return w

    def ring(self, cx, cy, r, score, color, width=12, label_size=26, sub=None):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QPen
        rr = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        pen = QPen(self.C("#e2e8f0"), width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        self.p.setPen(pen)
        self.p.drawArc(rr, 0, 360 * 16)
        if score is not None:
            pen.setColor(self.C(color))
            self.p.setPen(pen)
            self.p.drawArc(rr, 90 * 16, -int(max(0.5, score) / 100 * 360 * 16))
        self.text(cx - r, cy - r * 0.42, 2 * r, r * 0.62, "—" if score is None else str(score), label_size, True, INK, "c")
        if sub:
            self.text(cx - r, cy + r * 0.18, 2 * r, r * 0.34, sub, max(6.5, label_size * 0.3), False, MUTED, "c")

    def footer(self):
        y = self.H - 30
        self.line(self.M, y - 6, self.W - self.M, y - 6, LINE, 0.8)
        self.text(self.M, y, self.W - 2 * self.M, 14, _TF("Embedded Dev Toolkit · звіт метрик · {0}", mr.fmt_dt(self.generated)),
                  7, False, MUTED)
        pg = _TF("стор. {0} з {1}", self.page, self.total) if self.total else _TF("стор. {0}", self.page)
        self.text(self.M, y, self.W - 2 * self.M, 14, pg, 7, False, MUTED, "r")

    def new_page(self):
        self.footer()
        self.pdf.newPage()
        self.page += 1
        self.y = self.M

    def ensure(self, h):
        if self.y + h > self.H - 48:
            self.new_page()
            return True
        return False

    def section(self, title, sub=None):
        self.ensure(40)
        self.fill(self.M, self.y + 4, 4, 18, ACCENT)
        self.text(self.M + 12, self.y, self.W - 2 * self.M, 26, title, 12.5, True, INK)
        if sub:
            self.text(self.M, self.y, self.W - 2 * self.M, 26, sub, 7.5, False, MUTED, "r")
        self.y += 32

    def paragraph(self, s, x, w, size=9, color=INK, bold=False):
        h = self.text_h(s, w, size, bold)
        self.text(x, self.y, w, h + 4, s, size, bold, color, wrap=True)
        return h + 4

    def sparkline(self, x, y, w, h, vals, color, lo=None, hi=None):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QPainterPath, QPen
        pts = [(i, v) for i, v in enumerate(vals) if v is not None]
        if len(pts) < 2:
            self.text(x, y, w, h, "—", 8, False, MUTED, "c")
            return
        vs = [v for _, v in pts]
        lo = min(vs) if lo is None else lo
        hi = max(vs) if hi is None else hi
        if hi - lo < 1e-9:
            hi = lo + 1
        n = max(1, len(vals) - 1)
        X = lambda i: x + i / n * w
        Y = lambda v: y + h - (v - lo) / (hi - lo) * h
        path = QPainterPath(QPointF(X(pts[0][0]), Y(pts[0][1])))
        for i, v in pts[1:]:
            path.lineTo(QPointF(X(i), Y(v)))
        area = QPainterPath(path)
        area.lineTo(QPointF(X(pts[-1][0]), y + h))
        area.lineTo(QPointF(X(pts[0][0]), y + h))
        area.closeSubpath()
        self.p.fillPath(area, self.C(color, 40))
        self.p.setPen(QPen(self.C(color), 1.3))
        self.p.drawPath(path)
        mi = max(pts, key=lambda q: q[1])
        self.dot(X(mi[0]), Y(mi[1]), 2.2, color)

    # ------------------------------------------------------------ титульна сторінка
    def cover(self, fleet):
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QLinearGradient
        W, M = self.W, self.M
        g = QLinearGradient(QPointF(0, 0), QPointF(W, 150))
        g.setColorAt(0, self.C(NAVY))
        g.setColorAt(1, self.C(NAVY2))
        self.p.fillRect(QRectF(0, 0, W, 150), g)
        self.text(M, 26, W - 2 * M, 16, _T("EMBEDDED DEV TOOLKIT · МОНІТОРИНГ"), 8, True, "#a5b4fc")
        self.text(M, 46, W - 2 * M, 40, _T("Звіт стану пристроїв"), 25, True, "#ffffff")
        reps = self.reports
        t0 = min(r.t0 for r in reps) if reps else time.time()
        t1 = max(r.t1 for r in reps) if reps else time.time()
        self.text(M, 90, W - 2 * M, 18, mr.fmt_period(t0, t1), 10.5, False, "#e0e7ff")
        self.text(M, 112, W - 2 * M, 16, _TF("Пристроїв: {0} · з даними: {1} · сформовано {2}", fleet["devices"],
                                             fleet["with_data"], mr.fmt_dt(self.generated)), 8.5, False, "#c7d2fe")
        self.y = 172

        # оцінка парку + KPI
        top = self.y
        self.rect(M, top, 200, 190)
        self.text(M, top + 10, 200, 16, _T("Здоров'я парку"), 9, True, MUTED, "c")
        self.ring(M + 100, top + 98, 58, fleet["score"], fleet["grade_color"], 13, 30, _T("із 100"))
        self.text(M, top + 162, 200, 18, fleet["grade"], 11, True, fleet["grade_color"], "c")
        prev = fleet.get("prev") or {}
        kx, kw, kh = M + 212, (W - 2 * M - 212 - 12) / 2, 89
        hot = fleet.get("hottest")
        kpis = [
            (_T("Середня доступність"), mr.fmt_v(fleet["availability"], 2, "%"),
             avail_color(fleet["availability"]) if fleet["availability"] is not None and fleet["availability"] < 99 else OK,
             delta_info(fleet["availability"], prev.get("availability"), "higher", _T(" п.п."), 2, 0.01)),
            (_T("Сумарний простій"), mr.fmt_duration(fleet["downtime"]) if fleet["downtime"] else _T("0 хв"),
             BAD if fleet["downtime"] > 3600 else WARN if fleet["downtime"] else OK,
             duration_delta(fleet["downtime"], prev.get("downtime"))),
            (_T("Відключень / перезавантажень"), f"{fleet['offline']} / {fleet['reboots']}",
             BAD if fleet["offline"] > 10 else WARN if fleet["offline"] or fleet["reboots"] else OK,
             delta_info(fleet["offline"], prev.get("offline"), "lower", "", 0, 1)),
            (_T("Найгарячіший пристрій"), mr.fmt_v(hot.stats["temp"]["max"], 1, "°C") if hot else "—",
             mr.VERDICT_COLOR.get(mr.level("temp", hot.stats["temp"]["max"], hot.stats.get("th")) or "nodata") if hot else MUTED,
             (hot.device, MUTED) if hot else None),
        ]
        for i, (title, val, col, dl) in enumerate(kpis):
            x = kx + (i % 2) * (kw + 12)
            y = top + (i // 2) * (kh + 12)
            self.rect(x, y, kw, kh)
            self.fill(x, y + 14, 3, kh - 28, col)
            self.text(x + 16, y + 10, kw - 24, 16, title, 8, False, MUTED)
            self.text(x + 16, y + 28, kw - 24, 32, val, 19, True, INK)
            if dl:
                self.text(x + 16, y + 62, kw - 24, 16, dl[0] + (_T("  до попер. періоду") if i < 3 else ""), 7.5, True, dl[1])
            else:
                self.text(x + 16, y + 62, kw - 24, 16, _T("немає даних за попередній період"), 7, False, MUTED)
        self.y = top + 206

        # підсумок
        th = self.text_h(fleet["summary"], W - 2 * M - 52, 9.5)
        h = th + 24
        self.rect(M, self.y, W - 2 * M, h, fill="#eef2ff", border="#c7d2fe")
        self.text(M + 14, self.y + 10, 20, 18, "💡", 11, False, ACCENT)
        self.text(M + 36, self.y + 12, W - 2 * M - 52, th, fleet["summary"], 9.5, wrap=True)
        self.y += h + 20

        self.ranking()
        self.calendar()

    def ranking(self):
        W, M = self.W, self.M
        self.section(_T("Рейтинг пристроїв"), _T("від найпроблемніших · номер сторінки — деталі"))
        cols = [("#", 22), (_T("Пристрій"), 150), (_T("Оцінка"), 108), (_T("Доступність"), 84), (_T("Темп. макс"), 72),
                (_T("Тренд температури"), 0), (_T("Стан"), 80), (_T("Стор."), 44)]
        fixed = sum(w for _, w in cols)
        cols[5] = (cols[5][0], W - 2 * M - fixed)

        def head():
            self.fill(M, self.y, W - 2 * M, 24, "#f1f5f9")
            x = M
            for t, w in cols:
                self.text(x + 6, self.y, w - 8, 24, t, 7.5, True, MUTED)
                x += w
            self.y += 24
        head()
        order = sorted(self.reports, key=lambda r: (r.analysis.get("score") is None, r.analysis.get("score") or 0))
        for i, r in enumerate(order, 1):
            rh = 36
            if self.ensure(rh):
                head()
            st, an = r.stats, r.analysis
            y = self.y
            if i % 2 == 0:
                self.fill(M, y, W - 2 * M, rh, SOFT)
            x = M
            self.text(x + 6, y, 16, rh, str(i), 8.5, True, MUTED)
            x += cols[0][1]
            self.text(x + 6, y + 3, cols[1][1] - 10, 18, r.device, 9.5, True, INK)
            sub = " · ".join(v for v in (r.meta.get("host"), r.meta.get("group")) if v)
            self.text(x + 6, y + 19, cols[1][1] - 10, 14, sub or "—", 7, False, MUTED)
            x += cols[1][1]
            sc = an.get("score")
            bw = cols[2][1] - 44
            self.rect(x + 6, y + 15, bw, 7, fill="#e2e8f0", border=None, radius=3.5)
            if sc is not None:
                self.rect(x + 6, y + 15, max(4, bw * sc / 100), 7, fill=an["grade_color"], border=None, radius=3.5)
            self.text(x + bw + 10, y, 32, rh, "—" if sc is None else str(sc), 10, True, an.get("grade_color", MUTED))
            x += cols[2][1]
            av = st.get("availability")
            self.text(x + 6, y, cols[3][1] - 8, rh, mr.fmt_v(av, 2, "%"), 8.5, True,
                      OK if av is not None and av >= 99.9 else avail_color(av) if av is not None else MUTED)
            x += cols[3][1]
            tmax = (st.get("temp") or {}).get("max")
            lv = mr.level("temp", tmax, st.get("th"))
            self.text(x + 6, y, cols[4][1] - 8, rh, mr.fmt_v(tmax, 1, "°C"), 8.5, False,
                      {"bad": BAD, "warn": WARN}.get(lv, INK))
            x += cols[4][1]
            key = "temp" if st.get("temp") else "ping"
            vals = [b.get(key) for b in r.buckets]
            if len(vals) > 120:
                k = len(vals) / 120
                vals = [max([v for v in vals[int(j * k):int((j + 1) * k)] if v is not None], default=None) for j in range(120)]
            self.sparkline(x + 8, y + 7, cols[5][1] - 16, rh - 14, vals, mr.METRIC_BY_KEY[key][3])
            x += cols[5][1]
            v = st["verdict"]
            self.pill(x + 4, y + 8, mr.VERDICT_TEXT[v], mr.VERDICT_COLOR[v], 7.5, 20)
            x += cols[6][1]
            pg = self.toc.get(r.device)
            self.text(x, y, cols[7][1] - 8, rh, str(pg) if pg else "", 9, True, ACCENT, "r")
            self.line(M, y + rh, W - M, y + rh, LINE, 0.6)
            self.y += rh
        self.y += 18

    def calendar(self):
        W, M = self.W, self.M
        days = []
        for r in self.reports:
            for d in r.analysis.get("daily") or []:
                if d["day"] not in days:
                    days.append(d["day"])
        days = sorted(days)[-31:]
        if len(days) < 2 or not self.reports:
            return
        lw = 150
        cw = min(22.0, (W - 2 * M - lw) / len(days))
        ch = 16
        self.section(_T("Календар доступності"), _T("частка часу онлайн за добу"))
        if self.ensure(30 + ch * min(len(self.reports), 10)):
            self.section(_T("Календар доступності"))
        y = self.y
        for j, d in enumerate(days):
            lt = time.localtime(d)
            if j == 0 or lt.tm_mday == 1:
                self.text(M + lw + j * cw, y, 60, 14, time.strftime("%m.%Y", lt), 6.5, True, MUTED)
        y += 14
        for j, d in enumerate(days):
            lt = time.localtime(d)
            weekend = lt.tm_wday >= 5
            self.text(M + lw + j * cw, y, cw, 14, str(lt.tm_mday), 6.5, weekend, BAD if weekend else MUTED, "c")
        self.y += 30
        for r in self.reports:
            self.ensure(ch + 2)
            by = {d["day"]: d for d in r.analysis.get("daily") or []}
            self.text(M, self.y, lw - 10, ch, r.device, 8, False, INK, "r")
            for j, d in enumerate(days):
                dd = by.get(d)
                av = dd["availability"] if dd else None
                self.rect(M + lw + j * cw + 1, self.y + 1, cw - 2, ch - 2, fill=avail_color(av), border=None, radius=3)
            self.y += ch
        self.y += 8
        x = M + lw
        for lab, col in ((_T("≥ 99,9 %"), "#16a34a"), (_T("≥ 99 %"), "#4ade80"), (_T("≥ 95 %"), "#facc15"),
                         (_T("≥ 80 %"), "#f97316"), (_T("< 80 %"), "#dc2626"), (_T("немає даних"), "#e2e8f0")):
            self.rect(x, self.y + 3, 10, 10, fill=col, border=None, radius=2)
            self.text(x + 14, self.y, 80, 16, lab, 7, False, MUTED)
            x += 20 + self.text_w(lab, 7)
        self.y += 24

    # ------------------------------------------------------------ сторінка пристрою
    def device(self, rep):
        W, M = self.W, self.M
        self.new_page()
        self.starts[rep.device] = self.page
        st, an = rep.stats, rep.analysis
        col = an.get("grade_color", MUTED)
        self.fill(0, 0, W, 6, col)
        y = self.y
        self.text(M, y, W - 2 * M - 120, 32, rep.device, 20, True, INK)
        bits = [b for b in (rep.meta.get("host"), rep.meta.get("user") and f"{rep.meta['user']}@",
                            rep.meta.get("group") and _TF("група {0}", rep.meta["group"])) if b]
        self.text(M, y + 34, W - 2 * M - 120, 16, " · ".join(bits[:1] + bits[2:]) if bits else "", 8.5, False, MUTED)
        self.text(M, y + 50, W - 2 * M - 120, 16, mr.fmt_period(rep.t0, rep.t1), 8.5, False, MUTED)
        x = M
        tags = rep.meta.get("tags") or []
        for t in tags[:6]:
            x += self.pill(x, y + 70, t, "#64748b", 7, 17) + 6
        self.ring(W - M - 52, y + 44, 40, an.get("score"), col, 9, 20, an.get("grade"))
        self.y = y + (96 if tags else 76)
        if rep.meta.get("notes"):
            self.y += self.paragraph(rep.meta["notes"][:300], M, W - 2 * M, 8, MUTED) + 2

        self.kpis(rep)
        # підсумок
        s = an.get("summary") or ""
        reasons = [x for x in st.get("reasons") or [] if x]
        th = self.text_h(s, W - 2 * M - 32, 9.2)
        h = th + 34
        self.ensure(h)
        self.rect(M, self.y, W - 2 * M, h, fill="#f8fafc", border=LINE)
        self.fill(M, self.y + 10, 3, h - 20, col)
        self.text(M + 16, self.y + 6, 200, 16, _T("Підсумок"), 8.5, True, ACCENT)
        self.text(M + 16, self.y + 24, W - 2 * M - 32, th, s, 9.2, wrap=True)
        self.y += h + 8
        if reasons and st["verdict"] != "ok":
            for reason in reasons[:6]:
                hh = self.text_h(reason, W - 2 * M - 26, 8.5)
                self.ensure(hh + 4)
                self.dot(M + 8, self.y + 7, 3, mr.VERDICT_COLOR[st["verdict"]])
                self.text(M + 18, self.y, W - 2 * M - 26, hh + 2, reason, 8.5, False, INK, wrap=True)
                self.y += hh + 4
            self.y += 6

        if st.get("samples"):
            self.incidents_forecast(rep)
            if self.opts.get("charts", True):
                self.avail_strip(rep)
                self.heatmap(rep)
                self.charts(rep)
                self.power(rep)
        if self.opts.get("events", True) and rep.events:
            self.events(rep)

    def kpis(self, rep):
        W, M = self.W, self.M
        st, pv, an = rep.stats, rep.prev or {}, rep.analysis
        g = lambda s, k, f: (s.get(k) or {}).get(f)
        th = st.get("th")
        lc = lambda lv: {"ok": OK, "warn": WARN, "bad": BAD}.get(lv, INK)
        tiles = [
            (_T("Доступність"), mr.fmt_v(st["availability"], 2, "%"), lc(mr.level("availability", st["availability"])),
             delta_info(st["availability"], pv.get("availability"), "higher", _T(" п.п."), 2, 0.01),
             _TF("{0} відключ.", st["offline_episodes"]) if st["offline_episodes"] else _T("без відключень")),
            (_T("Температура макс"), mr.fmt_v(g(st, "temp", "max"), 1, "°C"), lc(mr.level("temp", g(st, "temp", "max"), th)),
             delta_info(g(st, "temp", "max"), g(pv, "temp", "max"), "lower", "°C"), _TF("сер {0}", mr.fmt_v(g(st, "temp", "avg"), 1, "°C"))),
            (_T("RAM середня"), mr.fmt_v(g(st, "mem", "avg"), 0, "%"), lc(mr.level("mem", g(st, "mem", "avg"), th)),
             delta_info(g(st, "mem", "avg"), g(pv, "mem", "avg"), "lower", _T(" п.п."), 0), _TF("макс {0}", mr.fmt_v(g(st, "mem", "max"), 0, "%"))),
            (_T("Пінг p95"), mr.fmt_v(g(st, "ping", "p95"), 0, _T("мс")), lc(mr.level("ping", g(st, "ping", "p95"), th)),
             delta_info(g(st, "ping", "p95"), g(pv, "ping", "p95"), "lower", _T("мс"), 0, 1), _TF("сер {0}", mr.fmt_v(g(st, "ping", "avg"), 0, _T("мс")))),
            (_T("Диск"), mr.fmt_v(g(st, "disk", "last"), 0, "%"), lc(mr.level("disk", g(st, "disk", "last"), th)),
             delta_info(g(st, "disk", "last"), g(pv, "disk", "last"), "lower", _T(" п.п."), 0), _TF("макс {0}", mr.fmt_v(g(st, "disk", "max"), 0, "%"))),
            (_T("Перезавантаження"), str(an.get("reboots") or 0), WARN if an.get("reboots") else OK,
             delta_info(an.get("reboots") or 0, pv.get("reboots"), "lower", "", 0, 1) if rep.prev else None,
             _TF("покриття {0}", mr.fmt_v(st["coverage"], 0, "%"))),
        ]
        n = len(tiles)
        tw = (W - 2 * M - (n - 1) * 8) / n
        self.ensure(80)
        for i, (title, val, color, dl, sub) in enumerate(tiles):
            x = M + i * (tw + 8)
            self.rect(x, self.y, tw, 74)
            self.text(x + 10, self.y + 6, tw - 14, 14, title, 7, False, MUTED)
            self.text(x + 10, self.y + 20, tw - 14, 24, val, 13.5, True, color)
            self.text(x + 10, self.y + 43, tw - 14, 13, sub, 6.5, False, MUTED)
            if dl:
                self.text(x + 10, self.y + 57, tw - 14, 13, dl[0], 6.8, True, dl[1])
        self.y += 86

    def incidents_forecast(self, rep):
        W, M = self.W, self.M
        an = rep.analysis
        inc = an.get("incidents") or []
        fc = an.get("forecast") or {}
        lw = (W - 2 * M) * 0.6
        rw = W - 2 * M - lw - 12
        rows = inc[:7]
        fl_ = facts(rep)
        lh = 30 + max(1, len(rows)) * 22
        rh = 30 + sum(self.text_h(f[1], rw - 40, 8) + 10 for f in fl_)
        h = max(lh, rh, 80)
        self.ensure(h + 10)
        y0 = self.y
        self.rect(M, y0, lw, h)
        self.text(M + 12, y0 + 6, lw - 20, 18, _T("Головні інциденти"), 9.5, True, INK)
        y = y0 + 30
        if not rows:
            self.text(M + 12, y, lw - 24, 20, _T("Інцидентів не було 🎉"), 8.5, False, OK)
        for it in rows:
            c = KIND_COLOR.get(it["kind"], WARN) if it["sev"] != "bad" else BAD
            self.rect(M + 10, y + 2, 4, 16, fill=c, border=None, radius=2)
            self.text(M + 20, y, 96, 20, mr.fmt_dt(it["ts"]), 7.5, False, MUTED)
            dur = mr.fmt_duration(it["dur"]) if it.get("dur") else ""
            self.text(M + 116, y, lw - 190, 20, it["text"], 8, it["sev"] == "bad", INK)
            self.text(M + lw - 76, y, 66, 20, dur, 7.5, False, MUTED, "r")
            y += 22
        x = M + lw + 12
        self.rect(x, y0, rw, h)
        self.text(x + 12, y0 + 6, rw - 20, 18, _T("Прогноз і факти"), 9.5, True, INK)
        y = y0 + 30
        for icon, s, c in fl_:
            hh = self.text_h(s, rw - 40, 8)
            self.text(x + 10, y, 18, 16, icon, 9, False, c)
            self.text(x + 30, y, rw - 40, hh + 2, s, 8, False, c if c != MUTED else INK, wrap=True)
            y += hh + 10
        self.y = y0 + h + 14

    def avail_strip(self, rep):
        W, M = self.W, self.M
        self.ensure(62)
        self.rect(M, self.y, W - 2 * M, 54)
        self.text(M + 12, self.y + 4, 300, 18, _T("Доступність у часі"), 9, True, INK)
        bx, bw = M + 12, W - 2 * M - 24
        n = max(1, len(rep.buckets))
        self.rect(bx, self.y + 24, bw, 12, fill="#e2e8f0", border=None, radius=3)
        for i, b in enumerate(rep.buckets):
            if b["online_pct"] is None:
                continue
            c = OK if b["online_pct"] >= 99.9 else WARN if b["online_pct"] > 0 else BAD
            self.fill(bx + i / n * bw, self.y + 24, bw / n + 0.4, 12, c)
        span = rep.t1 - rep.t0
        for i in range(5):
            t = rep.t0 + span * i / 4
            lab = time.strftime("%H:%M" if span <= 36 * 3600 else "%d.%m", time.localtime(t))
            self.label_at(bx + bw * i / 4, self.y + 38, lab, 6.5, MUTED, "l" if i == 0 else "r" if i == 4 else "c")
        self.y += 62

    def heatmap(self, rep):
        W, M = self.W, self.M
        hm = rep.analysis.get("heat_temp") or {}
        rows = hm.get("rows") or []
        days = hm.get("days") or []
        vals = [v for r in rows for v in r if v is not None]
        if len(days) < 2 or len(vals) < 12:
            return
        if len(days) > 31:
            days, rows = days[-31:], rows[-31:]
        th = (rep.stats.get("th") or {}).get("temp") or (70, 80)
        lo = min(vals)
        hi = max(th[1] or max(vals), max(vals))
        lw = 58
        cw = (W - 2 * M - 24 - lw) / 24
        ch = max(9.0, min(16.0, 260 / len(days)))
        h = 58 + ch * len(days)
        self.ensure(h + 8)
        y0 = self.y
        self.rect(M, y0, W - 2 * M, h)
        self.text(M + 12, y0 + 4, 400, 18, _T("Температура: година × день"), 9, True, INK)
        self.text(M + 12, y0 + 4, W - 2 * M - 24, 18, _TF("середнє за годину, °C · {0}–{1}", mr.fmt_v(lo, 0), mr.fmt_v(hi, 0)),
                  7, False, MUTED, "r")
        gx, gy = M + 12 + lw, y0 + 38
        for hr in range(0, 24, 3):
            self.text(gx + hr * cw, gy - 14, cw * 3, 12, f"{hr:02d}", 6.5, False, MUTED, "l")
        for i, (d, row) in enumerate(zip(days, rows)):
            yy = gy + i * ch
            self.text(M + 12, yy, lw - 6, ch, ra.day_label(d), 6.3 if ch < 12 else 7, False,
                      MUTED, "r")
            for hr, v in enumerate(row):
                if v is None:
                    self.fill(gx + hr * cw + 0.5, yy + 0.5, cw - 1, ch - 1, "#f1f5f9")
                else:
                    self.fill(gx + hr * cw + 0.5, yy + 0.5, cw - 1, ch - 1, heat_rgb((v - lo) / max(1e-9, hi - lo)))
        # шкала
        ly = gy + len(days) * ch + 6
        n = 40
        sw = 160
        sx = W - M - 56 - sw
        for k in range(n):
            self.fill(sx + k * sw / n, ly + 2, sw / n + 0.4, 6, heat_rgb(k / (n - 1)))
        self.text(sx - 60, ly - 2, 56, 14, mr.fmt_v(lo, 0, "°C"), 6.5, False, MUTED, "r")
        self.text(sx + sw + 4, ly - 2, 40, 14, mr.fmt_v(hi, 0, "°C"), 6.5, False, MUTED)
        self.y = y0 + h + 10

    def chart_specs(self, rep):
        st = rep.stats
        th = st.get("th") or {}
        out = []
        for key, name, unit, color, d, agg, dflt in mr.ALL_METRICS:
            s = st.get(key)
            if not s or (key == "jerr" and not s.get("sum")):
                continue
            if key in ("net_rx", "net_tx", "disk_r", "disk_w") and s["max"] <= 0:
                continue
            out.append({"key": key, "name": name, "unit": unit, "color": color, "d": d, "th": th.get(key, dflt),
                        "stats": s, "fixed": (0, 100) if key in ("mem", "disk") else None})
        for i, (n, s) in enumerate((st.get("custom") or {}).items()):
            out.append({"key": "c:" + n, "name": n, "unit": s.get("unit") or "", "color": mr.CUSTOM_COLORS[i % 6], "d": 1,
                        "th": (s.get("warn"), s.get("crit")), "stats": s, "fixed": None})
        return out

    def charts(self, rep):
        W, M = self.W, self.M
        specs = self.chart_specs(rep)
        hist = rep.analysis.get("hist_temp")
        cells = [("chart", s) for s in specs] + ([("hist", hist)] if hist else [])
        if not cells:
            return
        self.section(_T("Графіки"), _TF("інтервал {0} · сірим — пристрій недоступний", mr.bucket_label(rep.bucket_sec)))
        cw = (W - 2 * M - 12) / 2
        chh = 150
        for i in range(0, len(cells), 2):
            self.ensure(chh + 10)
            for j, (kind, s) in enumerate(cells[i:i + 2]):
                x = M + j * (cw + 12)
                if kind == "chart":
                    self.chart(x, self.y, cw, chh, rep, s)
                else:
                    self.histogram(x, self.y, cw, chh, rep, s)
            self.y += chh + 10

    def chart(self, x0, y0, w, h, rep, spec):
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QPainterPath, QPen
        self.rect(x0, y0, w, h)
        key, d, unit = spec["key"], spec["d"], spec["unit"]
        s = spec["stats"]
        self.text(x0 + 10, y0 + 4, w - 20, 18, spec["name"] + (f", {unit}" if unit else ""), 8.5, True, spec["color"])
        self.text(x0 + 10, y0 + 4, w - 20, 18, _TF("сер {0}", mr.fmt_v(s["avg"], d)) +
                  (f" · p95 {mr.fmt_v(s['p95'], d)}" if key == "ping" else ""), 7, False, MUTED, "r")
        pr = QRectF(x0 + 38, y0 + 26, w - 48, h - 46)
        pts = [(b["ts"] + rep.bucket_sec / 2, b.get(key)) for b in rep.buckets]
        vals = [v for _, v in pts if v is not None]
        if not vals:
            return
        lo, hi = min(vals), max(vals)
        yth, rth = spec["th"]
        if spec["fixed"]:
            lo, hi = spec["fixed"]
        else:
            if rth is not None and yth is not None and hi >= yth * 0.85:
                hi = max(hi, rth * 1.02)
            pad = (hi - lo) * 0.15 or max(1.0, abs(hi) * 0.1)
            lo = max(0, lo - pad) if lo >= 0 else lo - pad
            hi += pad
        t0, t1 = rep.t0, rep.t1
        X = lambda t: pr.left() + (t - t0) / max(1, t1 - t0) * pr.width()
        Y = lambda v: pr.bottom() - (v - lo) / max(1e-9, hi - lo) * pr.height()
        for i in range(4):
            v = lo + (hi - lo) * i / 3
            self.line(pr.left(), Y(v), pr.right(), Y(v), "#f1f5f9")
            dd = 0 if hi - lo > 20 else 1 if hi - lo > 2 else 2
            self.text(x0 + 2, Y(v) - 7, 32, 14, mr.fmt_v(v, dd), 6, False, MUTED, "r")
        span = t1 - t0
        for i in range(4):
            t = t0 + span * i / 3
            lab = time.strftime("%H:%M" if span <= 36 * 3600 else "%d.%m", time.localtime(t))
            self.label_at(X(t), pr.bottom() + 2, lab, 6, MUTED, "l" if i == 0 else "r" if i == 3 else "c")
        for a, b in mr.offline_bands(rep.rows, t1):
            xa, xb = max(pr.left(), X(a)), min(pr.right(), X(b))
            if xb > xa:
                self.fill(xa, pr.top(), max(1.0, xb - xa), pr.height(), "#e2e8f0")
        for thv, col in ((yth, WARN), (rth, BAD)):
            if thv is not None and lo <= thv <= hi:
                self.line(pr.left(), Y(thv), pr.right(), Y(thv), col, 0.8, True)
        segs, seg = [], []
        for t, v in pts:
            if v is None:
                if seg:
                    segs.append(seg)
                seg = []
            else:
                seg.append((t, v))
        if seg:
            segs.append(seg)
        col = self.C(spec["color"])
        self.p.setClipRect(pr.adjusted(-2, -2, 2, 2))
        for sg in segs:
            if len(sg) == 1:
                self.dot(X(sg[0][0]), Y(sg[0][1]), 1.8, spec["color"])
                continue
            path = QPainterPath(QPointF(X(sg[0][0]), Y(sg[0][1])))
            for t, v in sg[1:]:
                path.lineTo(QPointF(X(t), Y(v)))
            area = QPainterPath(path)
            area.lineTo(QPointF(X(sg[-1][0]), pr.bottom()))
            area.lineTo(QPointF(X(sg[0][0]), pr.bottom()))
            area.closeSubpath()
            self.p.fillPath(area, self.C(spec["color"], 34))
            self.p.setPen(QPen(col, 1.4))
            self.p.drawPath(path)
        self.p.setClipping(False)
        # мітки мін / макс
        valid = [(t, v) for t, v in pts if v is not None]
        tmax = max(valid, key=lambda q: q[1])
        tmin = min(valid, key=lambda q: q[1])
        marks = [(tmax, _TF("макс {0}", mr.fmt_v(tmax[1], d)), True)]
        if abs(tmax[1] - tmin[1]) > 1e-9:
            marks.append((tmin, _TF("мін {0}", mr.fmt_v(tmin[1], d)), False))
        for (t, v), lab, above in marks:
            px, py = X(t), Y(v)
            self.dot(px, py, 3, "#ffffff")
            self.dot(px, py, 2.2, spec["color"] if above else MUTED)
            tw = self.text_w(lab, 6.5, True) + 8
            lx = min(max(px - tw / 2, pr.left()), pr.right() - tw)
            ly = py - 17 if above else py + 4
            ly = min(max(ly, pr.top() - 2), pr.bottom() - 13)
            self.rect(lx, ly, tw, 13, fill="#ffffff", border=spec["color"] if above else LINE, radius=4, width=0.7)
            self.text(lx, ly, tw, 13, lab, 6.5, True, spec["color"] if above else MUTED, "c")

    def histogram(self, x0, y0, w, h, rep, hist):
        self.rect(x0, y0, w, h)
        self.text(x0 + 10, y0 + 4, w - 20, 18, _T("Розподіл температури, °C"), 8.5, True, "#ea580c")
        self.text(x0 + 10, y0 + 4, w - 20, 18, _T("частка вимірювань"), 7, False, MUTED, "r")
        cnt = hist["counts"]
        total = sum(cnt) or 1
        top = max(cnt) or 1
        px, py, pw, ph = x0 + 16, y0 + 30, w - 32, h - 54
        bw = pw / len(cnt)
        th = (rep.stats.get("th") or {}).get("temp") or (70, 80)
        for i, c in enumerate(cnt):
            v0 = hist["lo"] + (hist["hi"] - hist["lo"]) * (i + 0.5) / len(cnt)
            col = BAD if th[1] is not None and v0 >= th[1] else WARN if th[0] is not None and v0 >= th[0] else "#fb923c"
            bh = ph * c / top
            self.rect(px + i * bw + 1.5, py + ph - bh, bw - 3, max(0.5, bh), fill=col, border=None, radius=2)
            if c and bh > 12:
                self.text(px + i * bw, py + ph - bh - 12, bw, 11, f"{100 * c / total:.0f}%", 5.8, False, MUTED, "c")
        for i in range(0, len(cnt) + 1, 3):
            v = hist["lo"] + (hist["hi"] - hist["lo"]) * i / len(cnt)
            self.text(px + i * bw - 20, py + ph + 3, 40, 12, mr.fmt_v(v, 0), 6, False, MUTED, "c")

    def power(self, rep):
        st = rep.stats
        if st.get("power_last") is None:
            return
        W, M = self.W, self.M
        s = (_TF("Живлення (vcgencmd get_throttled): останнє 0x{0:X}; недостатня напруга у {1} вимірювань, тротлінг у {2}",
                 st["power_last"], mr.fmt_v(st["undervolt_pct"], 1, "%"), mr.fmt_v(st["throttle_pct"], 1, "%"))
             + (_TF("; мін. напруга ядра {0:.3f} В", st["volts_min"]) if st.get("volts_min") else ""))
        h = self.text_h(s, W - 2 * M - 40, 8) + 16
        self.ensure(h + 6)
        bad = st.get("undervolt_pct")
        self.rect(M, self.y, W - 2 * M, h, fill="#fef2f2" if bad else SOFT, border="#fecaca" if bad else LINE)
        self.text(M + 10, self.y + 6, 20, 16, "⚡", 10, False, BAD if bad else MUTED)
        self.y += 8
        self.paragraph(s, M + 32, W - 2 * M - 40, 8, INK)
        self.y += h - 2

    def events(self, rep):
        W, M = self.W, self.M
        limit = int(self.opts.get("max_events", 60))
        shown = rep.events[-limit:]
        self.section(_TF("Події ({0})", len(rep.events)),
                     _TF("показано останні {0} з {1} (усі — в Excel)", limit, len(rep.events)) if len(rep.events) > limit else None)
        for j, (ts, _dev, kind, txt) in enumerate(shown):
            hh = max(18, self.text_h(txt, W - 2 * M - 150, 8) + 6)
            self.ensure(hh)
            if j % 2:
                self.fill(M, self.y, W - 2 * M, hh, SOFT)
            c = KIND_COLOR.get(kind or "", "#475569")
            self.dot(M + 9, self.y + 9, 3.5, c)
            self.text(M + 20, self.y + 1, 110, 16, mr.fmt_dt(ts, True), 7.5, False, MUTED)
            self.text(M + 136, self.y + 2, W - 2 * M - 140, hh - 2, txt, 8, False, INK, wrap=True)
            self.y += hh

    # ------------------------------------------------------------ усе разом
    def render(self, progress=None):
        fleet = ra.fleet(self.reports)
        self.cover(fleet)
        if progress:
            progress(40, _T("PDF: зведення"))
        for i, rep in enumerate(self.reports):
            self.device(rep)
            if progress:
                progress(40 + int((i + 1) * 58 / max(1, len(self.reports))), f"PDF: {rep.device}")
        self.footer()
        self.p.end()
        return self.page


def export_pdf(reports, path, opts=None, progress=None):
    opts = opts or {}
    for r in reports:
        if not r.analysis:
            r.analysis = ra.analyze(r)
    fd, tmp = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    try:
        first = _Doc(tmp, reports, opts)
        total = first.render()
        toc = dict(first.starts)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _Doc(path, reports, opts, toc, total).render(progress)
    if progress:
        progress(100, _T("PDF збережено"))
    return path
