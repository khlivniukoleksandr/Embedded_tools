"""Статистика метрик і звіти по кількох пристроях: Excel (.xlsx з діаграмами) і PDF (векторні графіки).

Використання:
    jobs = [ReportItem(device, t0, t1), ...]
    data = collect(store, jobs, profiles_meta)
    export_xlsx(data, path, options) / export_pdf(data, path, options)
"""
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime

METRICS = [
    # ключ, назва, одиниця, колір, десяткові, агрегація для графіка, (жовтий поріг, червоний поріг)
    ("temp", "Температура CPU", "°C", "#f97316", 1, "max", (70, 80)),
    ("mem", "RAM", "%", "#0ea5e9", 0, "mean", (80, 90)),
    ("load", "Навантаження (load 1 хв)", "", "#8b5cf6", 2, "max", (None, None)),
    ("ping", "Пінг", "мс", "#16a34a", 0, "max", (150, 400)),
    ("disk", "Диск /", "%", "#db2777", 0, "mean", (80, 90)),
]
METRIC_BY_KEY = {m[0]: m for m in METRICS}


@dataclass
class ReportItem:
    device: str
    t0: float
    t1: float


@dataclass
class DeviceReport:
    device: str
    t0: float
    t1: float
    rows: list
    events: list
    stats: dict
    meta: dict = field(default_factory=dict)
    buckets: list = field(default_factory=list)
    bucket_sec: int = 300


# =============================== статистика ===============================
def _pct(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return s[f] if f == c else s[f] + (s[c] - s[f]) * (k - f)


def compute_stats(rows, t0, t1):
    st = {"samples": len(rows), "first": rows[0]["ts"] if rows else None, "last": rows[-1]["ts"] if rows else None}
    online = [r for r in rows if r["online"]]
    st["availability"] = (100.0 * len(online) / len(rows)) if rows else None
    # епізоди offline і час простою
    episodes, down, start = 0, 0.0, None
    for r in rows:
        if not r["online"] and start is None:
            start = r["ts"]
            episodes += 1
        elif r["online"] and start is not None:
            down += r["ts"] - start
            start = None
    if start is not None:
        down += min(t1, time.time()) - start
    st["offline_episodes"] = episodes
    st["downtime"] = down
    st["offline_now"] = bool(rows) and not rows[-1]["online"]
    # покриття: частка періоду, де вимірювання йшли регулярно
    gaps = [rows[i + 1]["ts"] - rows[i]["ts"] for i in range(len(rows) - 1)]
    if gaps:
        med = sorted(gaps)[len(gaps) // 2]
        cap = max(med * 6, 180)
        covered = sum(g for g in gaps if g <= cap)
        st["coverage"] = min(100.0, 100.0 * covered / max(1.0, t1 - t0))
        st["interval"] = med
    else:
        st["coverage"] = 0.0 if not rows else None
        st["interval"] = None
    for key, *_ in METRICS:
        vals = [r[key] for r in rows if r.get(key) is not None]
        if vals:
            st[key] = {"min": min(vals), "avg": sum(vals) / len(vals), "max": max(vals), "last": vals[-1],
                       "p95": _pct(vals, 0.95), "n": len(vals)}
        else:
            st[key] = None
    thr = [int(r["throttled"]) for r in rows if r.get("throttled") is not None]
    if thr:
        st["undervolt_pct"] = 100.0 * sum(1 for v in thr if v & 0x1) / len(thr)
        st["throttle_pct"] = 100.0 * sum(1 for v in thr if v & 0b1110) / len(thr)
        st["power_hist"] = any(v & 0xF0000 for v in thr)
        st["power_last"] = thr[-1]
    else:
        st["undervolt_pct"] = st["throttle_pct"] = None
        st["power_hist"] = False
        st["power_last"] = None
    failed = [int(r["failed"]) for r in rows if r.get("failed") is not None]
    st["failed_max"] = max(failed) if failed else None
    st["failed_last"] = failed[-1] if failed else None
    volts = [r["volts"] for r in rows if r.get("volts") is not None]
    st["volts_min"] = min(volts) if volts else None
    clock = [r["clock"] for r in rows if r.get("clock") is not None]
    st["clock_avg"] = sum(clock) / len(clock) if clock else None
    st["verdict"], st["reasons"] = verdict(st)
    return st


def verdict(st):
    """→ ('ok'|'warn'|'bad'|'nodata', [пояснення])."""
    if not st["samples"]:
        return "nodata", ["За обраний період немає жодного вимірювання (моніторинг був вимкнений?)."]
    bad, warn = [], []
    av = st["availability"]
    if av is not None:
        if av < 95:
            bad.append(f"Низька доступність: {av:.1f}% (offline-епізодів: {st['offline_episodes']}, "
                       f"простій {fmt_duration(st['downtime'])}).")
        elif av < 99.5:
            warn.append(f"Доступність {av:.1f}% — були короткі зникнення зі зв'язку ({st['offline_episodes']}).")
    for key, name, unit, _c, d, _a, (y, r) in METRICS:
        s = st.get(key)
        if not s or y is None:
            continue
        v = s["p95"] if key == "ping" else s["max"]
        label = "95-й перцентиль" if key == "ping" else "максимум"
        if r is not None and v >= r:
            bad.append(f"{name}: {label} {v:.{d}f}{unit} (поріг {r}{unit}).")
        elif v >= y:
            warn.append(f"{name}: {label} {v:.{d}f}{unit} (вище {y}{unit}).")
    if st.get("undervolt_pct"):
        bad.append(f"Недостатня напруга живлення у {st['undervolt_pct']:.1f}% вимірювань — перевірте БЖ і кабель.")
    elif st.get("power_hist"):
        warn.append("З моменту завантаження фіксувались проблеми живлення/перегріву (історичні прапори vcgencmd).")
    if st.get("throttle_pct"):
        warn.append(f"Тротлінг / обмеження частоти у {st['throttle_pct']:.1f}% вимірювань.")
    if st.get("failed_max"):
        warn.append(f"Збійні systemd-сервіси: до {st['failed_max']} одночасно.")
    if st.get("coverage") is not None and st["coverage"] < 50:
        warn.append(f"Дані покривають лише {st['coverage']:.0f}% періоду — статистика може бути неповною.")
    if st.get("offline_now"):
        bad.append("Пристрій offline на момент останнього вимірювання.")
    if bad:
        return "bad", bad + warn
    if warn:
        return "warn", warn
    return "ok", ["Усі показники в нормі."]


VERDICT_TEXT = {"ok": "Норма", "warn": "Увага", "bad": "Проблема", "nodata": "Немає даних"}
VERDICT_COLOR = {"ok": "#16a34a", "warn": "#d97706", "bad": "#dc2626", "nodata": "#6b7280"}


def level(key, value):
    """'ok' | 'warn' | 'bad' для забарвлення значення."""
    if value is None:
        return None
    if key == "availability":
        return "bad" if value < 95 else "warn" if value < 99.5 else "ok"
    if key in ("undervolt_pct",):
        return "bad" if value > 0 else "ok"
    if key in ("throttle_pct",):
        return "warn" if value > 0 else "ok"
    m = METRIC_BY_KEY.get(key)
    if not m or m[6][0] is None:
        return None
    y, r = m[6]
    return "bad" if value >= r else "warn" if value >= y else "ok"


def choose_bucket(span, target=240):
    for sec in (60, 120, 300, 600, 900, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400):
        if span / sec <= target:
            return sec
    return 86400


def bucketize(rows, t0, t1, sec):
    """Агрегація по інтервалах: середнє (для ping/temp/load — також максимум), частка online."""
    n = max(1, int(math.ceil((t1 - t0) / sec)))
    acc = [dict(ts=t0 + i * sec, n=0, on=0, **{k: [] for k, *_ in METRICS}) for i in range(n)]
    for r in rows:
        i = int((r["ts"] - t0) // sec)
        if 0 <= i < n:
            b = acc[i]
            b["n"] += 1
            b["on"] += 1 if r["online"] else 0
            for k, *_ in METRICS:
                if r.get(k) is not None:
                    b[k].append(r[k])
    out = []
    for b in acc:
        row = {"ts": b["ts"], "samples": b["n"], "online_pct": (100.0 * b["on"] / b["n"]) if b["n"] else None}
        for k, *_rest in METRICS:
            vals = b[k]
            agg = METRIC_BY_KEY[k][5]
            row[k] = (max(vals) if agg == "max" else sum(vals) / len(vals)) if vals else None
        out.append(row)
    return out


def offline_bands(rows, t1):
    bands, start = [], None
    for r in rows:
        if not r["online"] and start is None:
            start = r["ts"]
        elif r["online"] and start is not None:
            bands.append((start, r["ts"]))
            start = None
    if start is not None:
        bands.append((start, min(t1, time.time())))
    return bands


def read_profiles_meta(sessions_file):
    """Лише безпечні поля (хост, група, теги) — без паролів."""
    try:
        with open(sessions_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    meta = {}
    if isinstance(raw, dict):
        for name, p in raw.items():
            if isinstance(p, dict):
                meta[name] = {"host": p.get("host", ""), "group": p.get("group", ""), "user": p.get("username", ""),
                              "tags": p.get("tags", []), "notes": p.get("notes", "")}
    return meta


def collect(store, items, meta=None, progress=None):
    meta = meta or {}
    out = []
    for i, it in enumerate(items):
        rows = store.query(it.device, it.t0, it.t1)
        evs = [e for e in store.events(it.device, it.t0, 2000) if e[0] <= it.t1]
        evs.sort(key=lambda e: e[0])
        st = compute_stats(rows, it.t0, it.t1)
        sec = choose_bucket(it.t1 - it.t0)
        out.append(DeviceReport(it.device, it.t0, it.t1, rows, evs, st, meta.get(it.device, {}),
                                bucketize(rows, it.t0, it.t1, sec), sec))
        if progress:
            progress(int((i + 1) * 30 / max(1, len(items))), f"Дані: {it.device}")
    return out


# =============================== форматування ===============================
def fmt_duration(sec):
    sec = int(sec or 0)
    if sec < 60:
        return f"{sec} с"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} хв" + (f" {s} с" if s and m < 10 else "")
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} год {m} хв"
    d, h = divmod(h, 24)
    return f"{d} д {h} год"


def fmt_dt(ts, with_sec=False):
    if ts is None:
        return "—"
    return time.strftime("%d.%m.%Y %H:%M" + (":%S" if with_sec else ""), time.localtime(ts))


def fmt_period(t0, t1):
    return f"{fmt_dt(t0)} — {fmt_dt(t1)}  ({fmt_duration(t1 - t0)})"


def fmt_v(v, d=1, unit=""):
    if v is None:
        return "—"
    return f"{v:.{d}f}{(' ' + unit) if unit and unit != '%' else unit}"


def bucket_label(sec):
    if sec < 3600:
        return f"{sec // 60} хв"
    if sec < 86400:
        return f"{sec // 3600} год"
    return "1 доба"


# =============================== Excel ===============================
def _safe_sheet(name, used):
    bad = '[]:*?/\\'
    s = "".join("_" if c in bad else c for c in name)[:28] or "Пристрій"
    base, k = s, 2
    while s.lower() in used:
        s = f"{base[:25]}_{k}"
        k += 1
    used.add(s.lower())
    return s


def export_xlsx(reports, path, opts=None, progress=None):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    opts = opts or {}
    wb = Workbook()
    thin = Side(style="thin", color="D0D5DD")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(bold=True, color="FFFFFF")
    title_font = Font(bold=True, size=16, color="1F3A5F")
    sub_font = Font(size=10, color="667085")
    fills = {"ok": PatternFill("solid", fgColor="DCFCE7"), "warn": PatternFill("solid", fgColor="FEF3C7"),
             "bad": PatternFill("solid", fgColor="FEE2E2"), "nodata": PatternFill("solid", fgColor="F2F4F7")}
    vfont = {k: Font(bold=True, color=v.lstrip("#")) for k, v in VERDICT_COLOR.items()}
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrap = Alignment(vertical="top", wrap_text=True)
    used = set()

    def header(ws, row, titles, widths=None):
        for c, t in enumerate(titles, 1):
            cell = ws.cell(row=row, column=c, value=t)
            cell.fill, cell.font, cell.alignment, cell.border = head_fill, head_font, center, border
        if widths:
            for c, w in enumerate(widths, 1):
                ws.column_dimensions[get_column_letter(c)].width = w
        ws.row_dimensions[row].height = 32

    def num(ws, row, col, value, fmt="0.0", lvl=None):
        cell = ws.cell(row=row, column=col, value=None if value is None else round(value, 4))
        cell.number_format = fmt
        cell.border = border
        cell.alignment = Alignment(horizontal="right")
        if lvl and lvl in fills:
            cell.fill = fills[lvl]
        if value is None:
            cell.value = "—"
            cell.alignment = Alignment(horizontal="center")
        return cell

    # ---------------------------- Зведення ----------------------------
    ws = wb.active
    ws.title = _safe_sheet("Зведення", used)
    ws["A1"] = "Звіт метрик пристроїв"
    ws["A1"].font = title_font
    ws["A2"] = f"Сформовано {fmt_dt(time.time())} · пристроїв: {len(reports)}"
    ws["A2"].font = sub_font
    cols = ["Пристрій", "Хост", "Група", "Період з", "Період по", "Вимірювань", "Покриття, %", "Доступність, %",
            "Offline-епізодів", "Простій", "Темп. сер, °C", "Темп. макс, °C", "RAM сер, %", "RAM макс, %",
            "Load сер", "Load макс", "Пінг сер, мс", "Пінг p95, мс", "Диск, %", "Недост. напруга, %", "Тротлінг, %",
            "Збійних сервісів (макс)", "Подій", "Оцінка", "Пояснення"]
    widths = [20, 16, 12, 16, 16, 11, 11, 13, 10, 12, 10, 10, 10, 10, 9, 9, 10, 10, 9, 12, 10, 11, 8, 12, 60]
    header(ws, 4, cols, widths)
    for i, rep in enumerate(reports):
        r = 5 + i
        st = rep.stats
        vals = [rep.device, rep.meta.get("host", ""), rep.meta.get("group", "")]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = border
        ws.cell(row=r, column=1).font = Font(bold=True)
        for c, ts in ((4, rep.t0), (5, rep.t1)):
            cell = ws.cell(row=r, column=c, value=datetime.fromtimestamp(ts))
            cell.number_format = "dd.mm.yyyy hh:mm"
            cell.border = border
        num(ws, r, 6, st["samples"], "0")
        num(ws, r, 7, st["coverage"], "0", "warn" if (st["coverage"] or 0) < 50 else None)
        num(ws, r, 8, st["availability"], "0.00", level("availability", st["availability"]))
        num(ws, r, 9, st["offline_episodes"], "0", "warn" if st["offline_episodes"] else None)
        c = ws.cell(row=r, column=10, value=fmt_duration(st["downtime"]) if st["downtime"] else "—")
        c.border = border
        g = lambda k, f: (st.get(k) or {}).get(f)
        num(ws, r, 11, g("temp", "avg"), "0.0")
        num(ws, r, 12, g("temp", "max"), "0.0", level("temp", g("temp", "max")))
        num(ws, r, 13, g("mem", "avg"), "0")
        num(ws, r, 14, g("mem", "max"), "0", level("mem", g("mem", "max")))
        num(ws, r, 15, g("load", "avg"), "0.00")
        num(ws, r, 16, g("load", "max"), "0.00")
        num(ws, r, 17, g("ping", "avg"), "0")
        num(ws, r, 18, g("ping", "p95"), "0", level("ping", g("ping", "p95")))
        num(ws, r, 19, g("disk", "last"), "0", level("disk", g("disk", "last")))
        num(ws, r, 20, st["undervolt_pct"], "0.0", level("undervolt_pct", st["undervolt_pct"]))
        num(ws, r, 21, st["throttle_pct"], "0.0", level("throttle_pct", st["throttle_pct"]))
        num(ws, r, 22, st["failed_max"], "0", "warn" if st["failed_max"] else None)
        num(ws, r, 23, len(rep.events), "0")
        vc = ws.cell(row=r, column=24, value=VERDICT_TEXT[st["verdict"]])
        vc.font, vc.fill, vc.alignment, vc.border = vfont[st["verdict"]], fills[st["verdict"]], center, border
        rc = ws.cell(row=r, column=25, value="\n".join(st["reasons"]))
        rc.alignment, rc.border = wrap, border
        ws.row_dimensions[r].height = max(18, 15 * len(st["reasons"]))
        for c in range(1, 25):
            cell = ws.cell(row=r, column=c)
            cell.alignment = Alignment(horizontal=cell.alignment.horizontal, vertical="center", wrap_text=c == 25)
    last = 4 + len(reports)
    ws.freeze_panes = "B5"
    ws.auto_filter.ref = f"A4:{get_column_letter(len(cols))}{last}"
    if reports and opts.get("charts", True):
        bc = BarChart()
        bc.type = "bar"
        bc.title = "Доступність, %"
        bc.style = 10
        bc.y_axis.scaling.min = 0
        bc.y_axis.scaling.max = 100
        bc.add_data(Reference(ws, min_col=8, min_row=4, max_row=last), titles_from_data=True)
        bc.set_categories(Reference(ws, min_col=1, min_row=5, max_row=last))
        bc.legend = None
        bc.x_axis.delete = False
        bc.y_axis.delete = False
        bc.height, bc.width = max(6, 0.8 * len(reports) + 3), 16
        ws.add_chart(bc, f"A{last + 3}")
        if any((rp.stats.get("temp") or {}).get("max") is not None for rp in reports):
            tc = BarChart()
            tc.type = "bar"
            tc.title = "Температура CPU: середня і максимальна, °C"
            tc.style = 12
            tc.add_data(Reference(ws, min_col=11, max_col=12, min_row=4, max_row=last), titles_from_data=True)
            tc.set_categories(Reference(ws, min_col=1, min_row=5, max_row=last))
            tc.x_axis.delete = False
            tc.y_axis.delete = False
            tc.height, tc.width = max(6, 0.8 * len(reports) + 3), 16
            ws.add_chart(tc, f"J{last + 3}")

    # ---------------------------- аркуш на пристрій ----------------------------
    for i, rep in enumerate(reports):
        st = rep.stats
        ws = wb.create_sheet(_safe_sheet(rep.device, used))
        ws["A1"] = rep.device
        ws["A1"].font = title_font
        bits = [x for x in (rep.meta.get("host"), rep.meta.get("group")) if x]
        ws["A2"] = (" · ".join(bits) + " · " if bits else "") + "Період: " + fmt_period(rep.t0, rep.t1)
        ws["A2"].font = sub_font
        ws["A3"] = f"Оцінка: {VERDICT_TEXT[st['verdict']]}"
        ws["A3"].font = Font(bold=True, size=12, color=VERDICT_COLOR[st["verdict"]].lstrip("#"))
        ws["A3"].fill = fills[st["verdict"]]
        row = 4
        for reason in st["reasons"]:
            ws.cell(row=row, column=1, value="• " + reason).alignment = Alignment(wrap_text=False)
            row += 1
        row += 1
        header(ws, row, ["Показник", "Мін", "Середнє", "Макс", "95%", "Останнє"], [26, 11, 11, 11, 11, 11])
        row += 1
        for key, name, unit, _c, d, _a, _t in METRICS:
            s = st.get(key)
            ws.cell(row=row, column=1, value=f"{name}" + (f", {unit}" if unit else "")).border = border
            fmt = "0" if d == 0 else "0." + "0" * d
            for c, f in enumerate(("min", "avg", "max", "p95", "last"), 2):
                v = s[f] if s else None
                num(ws, row, c, v, fmt, level(key, v) if f in ("max", "p95", "last") else None)
            row += 1
        for label, v, fmtx, lv in (("Доступність, %", st["availability"], "0.00", level("availability", st["availability"])),
                                   ("Вимірювань", st["samples"], "0", None),
                                   ("Покриття періоду, %", st["coverage"], "0", None),
                                   ("Offline-епізодів", st["offline_episodes"], "0", None),
                                   ("Недостатня напруга, % вимір.", st["undervolt_pct"], "0.0", level("undervolt_pct", st["undervolt_pct"])),
                                   ("Тротлінг, % вимір.", st["throttle_pct"], "0.0", level("throttle_pct", st["throttle_pct"])),
                                   ("Мін. напруга ядра, В", st["volts_min"], "0.000", None),
                                   ("Сер. частота ARM, МГц", st["clock_avg"], "0", None)):
            ws.cell(row=row, column=1, value=label).border = border
            num(ws, row, 2, v, fmtx, lv)
            row += 1
        ws.cell(row=row, column=1, value="Простій").border = border
        ws.cell(row=row, column=2, value=fmt_duration(st["downtime"])).border = border
        row += 2

        # агреговані дані + діаграми
        tbl_row = row
        ws.cell(row=row, column=1, value=f"Дані з інтервалом {bucket_label(rep.bucket_sec)} "
                                         f"(для температури/пінгу/load — максимум, для RAM/диска — середнє)").font = sub_font
        row += 1
        heads = ["Час", "Online, %"] + [f"{m[1]}" + (f", {m[2]}" if m[2] else "") for m in METRICS]
        header(ws, row, heads)
        ws.column_dimensions["A"].width = 26
        first_data = row + 1
        for b in rep.buckets:
            row += 1
            c = ws.cell(row=row, column=1, value=datetime.fromtimestamp(b["ts"]))
            c.number_format = "dd.mm hh:mm"
            ws.cell(row=row, column=2, value=None if b["online_pct"] is None else round(b["online_pct"], 1))
            for k, (key, _n, _u, _c, dd, *_r) in enumerate(METRICS):
                v = b[key]
                cell = ws.cell(row=row, column=3 + k, value=None if v is None else round(v, dd + 1))
                cell.number_format = "0" if dd == 0 else "0." + "0" * dd
        last_data = row
        if opts.get("charts", True) and last_data > first_data:
            anchor_col = "J"
            pos = 5
            for k, (key, name, unit, color, d, _a, _t) in enumerate(METRICS):
                if not st.get(key):
                    continue
                ch = LineChart()
                ch.title = name + (f", {unit}" if unit else "")
                ch.height, ch.width = 7, 18
                ch.legend = None
                ch.y_axis.title = unit or None
                ch.x_axis.number_format = "dd.mm hh:mm"
                ch.x_axis.delete = False      # openpyxl 3.1 інакше ховає осі в Excel
                ch.y_axis.delete = False
                vals = [b[key] for b in rep.buckets if b[key] is not None]
                if key in ("mem", "disk"):
                    ch.y_axis.scaling.min, ch.y_axis.scaling.max = 0, 100
                elif vals:
                    lo, hi = min(vals), max(vals)
                    pad = (hi - lo) * 0.15 or 1
                    ch.y_axis.scaling.min = max(0, math.floor(lo - pad)) if key != "load" else max(0, round(lo - pad, 1))
                ch.add_data(Reference(ws, min_col=3 + k, min_row=first_data - 1, max_row=last_data), titles_from_data=True)
                ch.set_categories(Reference(ws, min_col=1, min_row=first_data, max_row=last_data))
                s = ch.series[0]
                s.graphicalProperties.line.solidFill = color.lstrip("#")
                s.graphicalProperties.line.width = 20000
                s.smooth = False
                ws.add_chart(ch, f"{anchor_col}{pos}")
                pos += 15
        if opts.get("events", True) and rep.events:
            row = max(row, 1) + 2
            ws.cell(row=row, column=1, value="Події").font = Font(bold=True, size=12)
            row += 1
            header(ws, row, ["Час", "Тип", "Подія"])
            ws.column_dimensions["C"].width = max(ws.column_dimensions["C"].width or 0, 11)
            for ts, dev, kind, text in rep.events:
                row += 1
                c = ws.cell(row=row, column=1, value=datetime.fromtimestamp(ts))
                c.number_format = "dd.mm.yyyy hh:mm:ss"
                ws.cell(row=row, column=2, value=kind or "")
                ws.cell(row=row, column=3, value=text)
        ws.freeze_panes = "A4"
        if progress:
            progress(30 + int((i + 1) * 60 / max(1, len(reports))), f"Excel: {rep.device}")

    # ---------------------------- події / сирі дані ----------------------------
    if opts.get("events", True):
        ws = wb.create_sheet(_safe_sheet("Усі події", used))
        header(ws, 1, ["Час", "Пристрій", "Тип", "Подія"], [20, 20, 12, 90])
        r = 1
        allev = sorted((e for rep in reports for e in rep.events), key=lambda e: e[0])
        for ts, dev, kind, text in allev:
            r += 1
            c = ws.cell(row=r, column=1, value=datetime.fromtimestamp(ts))
            c.number_format = "dd.mm.yyyy hh:mm:ss"
            ws.cell(row=r, column=2, value=dev)
            ws.cell(row=r, column=3, value=kind or "")
            ws.cell(row=r, column=4, value=text)
        ws.freeze_panes = "A2"
        if r > 1:
            ws.auto_filter.ref = f"A1:D{r}"
    if opts.get("raw", False):
        ws = wb.create_sheet(_safe_sheet("Сирі дані", used))
        cols = ["Пристрій", "Час", "Online", "Пінг, мс", "Темп., °C", "Load", "RAM, %", "Диск, %", "throttled",
                "Збійних сервісів", "Частота, МГц", "Напруга, В"]
        header(ws, 1, cols, [18, 20, 8, 10, 10, 8, 8, 8, 11, 10, 11, 10])
        r = 1
        for rep in reports:
            for x in rep.rows:
                r += 1
                ws.cell(row=r, column=1, value=rep.device)
                c = ws.cell(row=r, column=2, value=datetime.fromtimestamp(x["ts"]))
                c.number_format = "dd.mm.yyyy hh:mm:ss"
                ws.cell(row=r, column=3, value=int(x["online"]))
                for k, key in enumerate(("ping", "temp", "load", "mem", "disk", "throttled", "failed", "clock", "volts")):
                    v = x.get(key)
                    ws.cell(row=r, column=4 + k, value=(hex(int(v)) if key == "throttled" and v is not None else v))
        ws.freeze_panes = "A2"
        if r > 1:
            ws.auto_filter.ref = f"A1:L{r}"
    wb.save(path)
    if progress:
        progress(100, "Excel збережено")
    return path


# =============================== PDF ===============================
def export_pdf(reports, path, opts=None, progress=None):
    from PyQt6.QtCore import QMarginsF, QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QFont, QPageLayout, QPageSize, QPainter, QPainterPath, QPdfWriter, QPen

    opts = opts or {}
    pdf = QPdfWriter(path)
    pdf.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    pdf.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
    pdf.setResolution(96)
    pdf.setTitle("Звіт метрик пристроїв")
    pdf.setCreator("Embedded Dev Toolkit")
    W, H = pdf.width(), pdf.height()
    M = 42
    p = QPainter(pdf)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    INK, MUTED, LINE, SOFT = QColor("#101828"), QColor("#667085"), QColor("#D0D5DD"), QColor("#F2F4F7")
    ACC = QColor("#1F3A5F")
    state = {"page": 1, "y": M}

    def font(size, bold=False):
        f = QFont("DejaVu Sans")
        f.setPointSizeF(size)
        f.setBold(bold)
        return f

    def footer():
        p.setFont(font(7.5))
        p.setPen(MUTED)
        p.drawText(QRectF(M, H - 28, W - 2 * M, 14), Qt.AlignmentFlag.AlignLeft,
                   f"Звіт метрик · сформовано {fmt_dt(time.time())}")
        p.drawText(QRectF(M, H - 28, W - 2 * M, 14), Qt.AlignmentFlag.AlignRight, f"стор. {state['page']}")

    def new_page():
        footer()
        pdf.newPage()
        state["page"] += 1
        state["y"] = M

    def ensure(h):
        if state["y"] + h > H - 44:
            new_page()

    def text(x, y, w, h, s, size=9.5, bold=False, color=INK, align=Qt.AlignmentFlag.AlignLeft, wrap=False):
        p.setFont(font(size, bold))
        p.setPen(color)
        flags = int(align.value)
        if wrap:
            flags |= int(Qt.AlignmentFlag.AlignTop.value) | int(Qt.TextFlag.TextWordWrap.value)
        else:
            flags |= int(Qt.AlignmentFlag.AlignVCenter.value)
        p.drawText(QRectF(x, y, w, h), flags, s)

    def text_height(s, w, size=9.5, bold=False):
        p.setFont(font(size, bold))
        r = p.fontMetrics().boundingRect(QRectF(0, 0, w, 10000).toRect(), int(Qt.TextFlag.TextWordWrap.value), s)
        return r.height()

    def pill(x, y, label, color):
        p.setFont(font(9, True))
        w = p.fontMetrics().horizontalAdvance(label) + 22
        c = QColor(color)
        bg = QColor(c)
        bg.setAlpha(36)
        p.setPen(QPen(c, 1))
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(x, y, w, 22), 11, 11)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(c)
        p.drawText(QRectF(x, y, w, 22), Qt.AlignmentFlag.AlignCenter, label)
        return w

    def lvl_color(lv):
        return QColor({"ok": "#16a34a", "warn": "#d97706", "bad": "#dc2626"}.get(lv, "#101828"))

    def chart(rect, rep, key):
        _k, name, unit, color, d, agg, (yth, rth) = METRIC_BY_KEY[key]
        s = rep.stats.get(key)
        x0, y0, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        p.setPen(QPen(LINE, 1))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(rect, 6, 6)
        text(x0 + 10, y0 + 4, w * 0.5, 18, name + (f", {unit}" if unit else ""), 9.5, True, QColor(color))
        if s:
            info = (f"мін {s['min']:.{d}f}   сер {s['avg']:.{d}f}   макс {s['max']:.{d}f}" +
                    (f"   p95 {s['p95']:.{d}f}" if key == "ping" else ""))
            text(x0 + w * 0.4, y0 + 4, w * 0.6 - 10, 18, info, 8, False, MUTED, Qt.AlignmentFlag.AlignRight)
        pr = QRectF(x0 + 46, y0 + 28, w - 58, h - 50)
        pts = [(b["ts"], b[key]) for b in rep.buckets]
        vals = [v for _, v in pts if v is not None]
        if not vals:
            text(pr.x(), pr.y(), pr.width(), pr.height(), "немає даних за період", 9, False, MUTED,
                 Qt.AlignmentFlag.AlignCenter)
            return
        lo, hi = min(vals), max(vals)
        if key in ("mem", "disk"):
            lo, hi = 0, 100
        else:
            if rth and hi >= yth * 0.85:
                hi = max(hi, rth * 1.02)
            pad = (hi - lo) * 0.12 or 1
            lo = max(0, lo - pad) if lo >= 0 else lo - pad
            hi = hi + pad
        t0, t1 = rep.t0, rep.t1

        def X(t):
            return pr.left() + (t - t0) / max(1, t1 - t0) * pr.width()

        def Y(v):
            return pr.bottom() - (v - lo) / max(1e-9, hi - lo) * pr.height()
        # сітка
        p.setFont(font(7))
        for i in range(5):
            v = lo + (hi - lo) * i / 4
            y = Y(v)
            p.setPen(QPen(QColor("#EAECF0"), 1))
            p.drawLine(QPointF(pr.left(), y), QPointF(pr.right(), y))
            p.setPen(MUTED)
            p.drawText(QRectF(x0 + 2, y - 7, 40, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{v:.{0 if hi - lo > 20 else 1}f}")
        span = t1 - t0
        for i in range(6):
            t = t0 + span * i / 5
            x = X(t)
            p.setPen(QPen(QColor("#EAECF0"), 1))
            p.drawLine(QPointF(x, pr.top()), QPointF(x, pr.bottom()))
            p.setPen(MUTED)
            lab = time.strftime("%H:%M" if span <= 36 * 3600 else "%d.%m %H:%M", time.localtime(t))
            lx = min(max(x - 40, pr.left() - 30), pr.right() - 70)
            p.drawText(QRectF(lx, pr.bottom() + 3, 80, 14), Qt.AlignmentFlag.AlignCenter, lab)
        # offline
        for a, b in offline_bands(rep.rows, t1):
            xa, xb = max(pr.left(), X(a)), min(pr.right(), X(b))
            if xb > xa:
                p.fillRect(QRectF(xa, pr.top(), max(1.0, xb - xa), pr.height()), QColor(220, 38, 38, 40))
        # пороги
        for th, col in ((yth, "#d97706"), (rth, "#dc2626")):
            if th is not None and lo <= th <= hi:
                p.setPen(QPen(QColor(col), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(pr.left(), Y(th)), QPointF(pr.right(), Y(th)))
        # лінія з розривами
        col = QColor(color)
        fill = QColor(col)
        fill.setAlpha(38)
        seg = []
        segs = []
        for t, v in pts:
            if v is None:
                if seg:
                    segs.append(seg)
                seg = []
            else:
                seg.append((t + rep.bucket_sec / 2, v))
        if seg:
            segs.append(seg)
        p.setClipRect(pr)
        for sg in segs:
            if len(sg) == 1:
                p.setBrush(col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(X(sg[0][0]), Y(sg[0][1])), 2, 2)
                p.setBrush(Qt.BrushStyle.NoBrush)
                continue
            path = QPainterPath(QPointF(X(sg[0][0]), Y(sg[0][1])))
            for t, v in sg[1:]:
                path.lineTo(QPointF(X(t), Y(v)))
            area = QPainterPath(path)
            area.lineTo(QPointF(X(sg[-1][0]), pr.bottom()))
            area.lineTo(QPointF(X(sg[0][0]), pr.bottom()))
            area.closeSubpath()
            p.fillPath(area, fill)
            p.setPen(QPen(col, 1.6))
            p.drawPath(path)
        p.setClipping(False)

    def avail_strip(rect, rep):
        p.setPen(QPen(LINE, 1))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(rect, 6, 6)
        text(rect.x() + 10, rect.y() + 4, 300, 16, "Доступність у часі", 9.5, True, ACC)
        bar = QRectF(rect.x() + 46, rect.y() + 26, rect.width() - 58, 14)
        p.fillRect(bar, QColor("#EAECF0"))
        n = len(rep.buckets)
        for i, b in enumerate(rep.buckets):
            if b["online_pct"] is None:
                continue
            x = bar.left() + i / n * bar.width()
            w = bar.width() / n + 0.5
            c = QColor("#16a34a") if b["online_pct"] >= 99.9 else QColor("#d97706") if b["online_pct"] > 0 else QColor("#dc2626")
            p.fillRect(QRectF(x, bar.top(), w, bar.height()), c)
        text(rect.x() + 46, rect.y() + 42, rect.width() - 58, 14,
             "зелений — онлайн · жовтий — частково · червоний — offline · сірий — немає даних", 7, False, MUTED)

    # ---------------------------- титульна сторінка ----------------------------
    p.fillRect(QRectF(0, 0, W, 120), ACC)
    text(M, 30, W - 2 * M, 34, "Звіт метрик пристроїв", 22, True, QColor("#FFFFFF"))
    text(M, 70, W - 2 * M, 20, f"Сформовано {fmt_dt(time.time())}  ·  пристроїв: {len(reports)}", 10, False,
         QColor("#D6E4FF"))
    state["y"] = 140
    counts = {k: sum(1 for r in reports if r.stats["verdict"] == k) for k in VERDICT_TEXT}
    x = M
    for k in ("ok", "warn", "bad", "nodata"):
        if counts[k]:
            x += pill(x, state["y"], f"{VERDICT_TEXT[k]}: {counts[k]}", VERDICT_COLOR[k]) + 8
    state["y"] += 36
    text(M, state["y"], W - 2 * M, 20, "Зведення", 13, True, ACC)
    state["y"] += 26
    cols = [("Пристрій", 112), ("Період", 100), ("Доступ-\nність", 58), ("Простій", 74), ("Темп.\nмакс", 56),
            ("RAM\nсер.", 46), ("Пінг\np95", 52), ("Недост.\nнапруга", 54), ("Оцінка", 0)]
    cols[-1] = ("Оцінка", W - 2 * M - sum(w for _, w in cols[:-1]))

    def table_head():
        p.fillRect(QRectF(M, state["y"], W - 2 * M, 30), ACC)
        x = M
        for t, w in cols:
            text(x + 5, state["y"], w - 8, 30, t, 7.5, True, QColor("#FFFFFF"))
            x += w
        state["y"] += 30
    table_head()
    for i, rep in enumerate(reports):
        if state["y"] + 30 > H - 44:
            new_page()
            table_head()
        st = rep.stats
        rh = 30
        if i % 2:
            p.fillRect(QRectF(M, state["y"], W - 2 * M, rh), SOFT)
        g = lambda k, f: (st.get(k) or {}).get(f)
        cells = [
            (rep.device, INK, True),
            (f"{fmt_dt(rep.t0)}\n{fmt_dt(rep.t1)}", MUTED, False),
            (fmt_v(st["availability"], 2, "%"), lvl_color(level("availability", st["availability"])), True),
            (fmt_duration(st["downtime"]) if st["downtime"] else "—", INK, False),
            (fmt_v(g("temp", "max"), 1, "°C"), lvl_color(level("temp", g("temp", "max"))), False),
            (fmt_v(g("mem", "avg"), 0, "%"), lvl_color(level("mem", g("mem", "avg"))), False),
            (fmt_v(g("ping", "p95"), 0, "мс"), lvl_color(level("ping", g("ping", "p95"))), False),
            ("—" if st["undervolt_pct"] is None else ("так" if st["undervolt_pct"] else "ні"),
             lvl_color(level("undervolt_pct", st["undervolt_pct"])), False),
        ]
        x = M
        for (t, w), (val, colr, bold) in zip(cols, cells):
            text(x + 5, state["y"] + 1, w - 8, rh - 2, val, 7.5 if "\n" in val else 8.5, bold, colr)
            x += w
        pill(x + 5, state["y"] + 4, VERDICT_TEXT[st["verdict"]], VERDICT_COLOR[st["verdict"]])
        p.setPen(QPen(LINE, 0.6))
        p.drawLine(QPointF(M, state["y"] + rh), QPointF(W - M, state["y"] + rh))
        state["y"] += rh

    # горизонтальна діаграма доступності
    if reports and opts.get("charts", True):
        bar_h = 16
        need = 40 + len(reports) * (bar_h + 6)
        state["y"] += 20
        ensure(min(need, H - 2 * M))
        text(M, state["y"], W - 2 * M, 20, "Доступність за період, %", 11, True, ACC)
        state["y"] += 26
        lw = 140
        bw = W - 2 * M - lw - 60
        for rep in reports:
            ensure(bar_h + 6)
            av = rep.stats["availability"]
            text(M, state["y"], lw - 8, bar_h, rep.device, 8.5, False, INK, Qt.AlignmentFlag.AlignRight)
            p.fillRect(QRectF(M + lw, state["y"] + 2, bw, bar_h - 4), QColor("#EAECF0"))
            if av is not None:
                p.fillRect(QRectF(M + lw, state["y"] + 2, bw * av / 100, bar_h - 4), lvl_color(level("availability", av)))
            text(M + lw + bw + 6, state["y"], 54, bar_h, fmt_v(av, 1, "%"), 8.5, True,
                 lvl_color(level("availability", av)))
            state["y"] += bar_h + 6
    if progress:
        progress(40, "PDF: зведення")

    # ---------------------------- сторінки пристроїв ----------------------------
    for idx, rep in enumerate(reports):
        new_page()
        st = rep.stats
        y = state["y"]
        p.fillRect(QRectF(0, 0, W, 8), QColor(VERDICT_COLOR[st["verdict"]]))
        text(M, y, W - 2 * M - 120, 30, rep.device, 18, True, INK)
        pill(W - M - 110, y + 4, VERDICT_TEXT[st["verdict"]], VERDICT_COLOR[st["verdict"]])
        y += 32
        bits = [x for x in (rep.meta.get("host"), rep.meta.get("group") and f"група {rep.meta['group']}") if x]
        text(M, y, W - 2 * M, 16, " · ".join(bits + [fmt_period(rep.t0, rep.t1)]), 9, False, MUTED)
        y += 20
        if rep.meta.get("notes"):
            text(M, y, W - 2 * M, 16, rep.meta["notes"][:160], 8.5, False, MUTED)
            y += 18
        # KPI-плитки
        g = lambda k, f: (st.get(k) or {}).get(f)
        tiles = [("Доступність", fmt_v(st["availability"], 2, "%"), level("availability", st["availability"]),
                  f"{st['offline_episodes']} відключ. · простій {fmt_duration(st['downtime'])}" if st["offline_episodes"] else "без відключень"),
                 ("Температура макс", fmt_v(g("temp", "max"), 1, "°C"), level("temp", g("temp", "max")),
                  f"сер {fmt_v(g('temp', 'avg'), 1, '°C')}"),
                 ("RAM середня", fmt_v(g("mem", "avg"), 0, "%"), level("mem", g("mem", "avg")),
                  f"макс {fmt_v(g('mem', 'max'), 0, '%')}"),
                 ("Пінг p95", fmt_v(g("ping", "p95"), 0, "мс"), level("ping", g("ping", "p95")),
                  f"сер {fmt_v(g('ping', 'avg'), 0, 'мс')}"),
                 ("Load макс", fmt_v(g("load", "max"), 2), None, f"сер {fmt_v(g('load', 'avg'), 2)}"),
                 ("Вимірювань", str(st["samples"]), None,
                  f"покриття {fmt_v(st['coverage'], 0, '%')}")]
        tw = (W - 2 * M - 5 * 8) / 6
        for i, (title, val, lv, sub) in enumerate(tiles):
            r = QRectF(M + i * (tw + 8), y, tw, 64)
            p.setPen(QPen(LINE, 1))
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(r, 6, 6)
            text(r.x() + 8, r.y() + 4, r.width() - 12, 14, title, 7.5, False, MUTED)
            text(r.x() + 8, r.y() + 18, r.width() - 12, 24, val, 13, True, lvl_color(lv))
            text(r.x() + 8, r.y() + 44, r.width() - 12, 16, sub, 6.8, False, MUTED)
        y += 74
        # висновки
        text(M, y, W - 2 * M, 18, "Висновки", 11, True, ACC)
        y += 20
        for reason in st["reasons"]:
            h = text_height("• " + reason, W - 2 * M - 10, 9)
            text(M + 6, y, W - 2 * M - 10, h + 2, "• " + reason, 9, False, INK, wrap=True)
            y += h + 3
        y += 6
        state["y"] = y
        if opts.get("charts", True) and st["samples"]:
            ensure(64)
            avail_strip(QRectF(M, state["y"], W - 2 * M, 60), rep)
            state["y"] += 68
            for key, *_ in METRICS:
                if not st.get(key):
                    continue
                ensure(150)
                chart(QRectF(M, state["y"], W - 2 * M, 142), rep, key)
                state["y"] += 150
            if st.get("power_last") is not None:
                ensure(40)
                text(M, state["y"], W - 2 * M, 34,
                     f"Живлення (vcgencmd get_throttled): останнє 0x{st['power_last']:X}; недостатня напруга у "
                     f"{fmt_v(st['undervolt_pct'], 1, '%')} вимірювань, тротлінг у {fmt_v(st['throttle_pct'], 1, '%')}"
                     + (f"; мін. напруга ядра {st['volts_min']:.3f} В" if st.get("volts_min") else ""),
                     8.5, False, MUTED, wrap=True)
                state["y"] += 38
        if opts.get("events", True) and rep.events:
            ensure(60)
            text(M, state["y"], W - 2 * M, 20, f"Події ({len(rep.events)})", 11, True, ACC)
            state["y"] += 24
            limit = int(opts.get("max_events", 60))
            shown = rep.events[-limit:]
            if len(rep.events) > limit:
                text(M, state["y"], W - 2 * M, 14, f"показано останні {limit} з {len(rep.events)} (усі — в Excel)",
                     7.5, False, MUTED)
                state["y"] += 16
            for j, (ts, dev, kind, txt) in enumerate(shown):
                h = max(16, text_height(txt, W - 2 * M - 140, 8.5) + 4)
                ensure(h)
                if j % 2:
                    p.fillRect(QRectF(M, state["y"], W - 2 * M, h), SOFT)
                col = {"offline": "#dc2626", "online": "#16a34a", "alert": "#d97706"}.get(kind or "", "#101828")
                text(M + 4, state["y"] + 2, 120, h - 2, fmt_dt(ts, True), 8, False, MUTED)
                text(M + 130, state["y"] + 2, W - 2 * M - 136, h - 2, txt, 8.5, False, QColor(col), wrap=True)
                state["y"] += h
        if progress:
            progress(40 + int((idx + 1) * 60 / max(1, len(reports))), f"PDF: {rep.device}")
    footer()
    p.end()
    if progress:
        progress(100, "PDF збережено")
    return path
