"""Статистика метрик і звіти по кількох пристроях: Excel (.xlsx з діаграмами) і PDF (векторні графіки).

Використання:
    jobs = [ReportItem(device, t0, t1), ...]
    data = collect(store, jobs, profiles_meta)
    export_xlsx(data, path, options) / export_pdf(data, path, options)
"""
from core.i18n import _T, _TF
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime

METRICS = [
    # ключ, назва, одиниця, колір, десяткові, агрегація для графіка, (жовтий поріг, червоний поріг)
    ("temp", _T("Температура CPU"), "°C", "#f97316", 1, "max", (70, 80)),
    ("mem", "RAM", "%", "#0ea5e9", 0, "mean", (80, 90)),
    ("load", _T("Навантаження (load 1 хв)"), "", "#8b5cf6", 2, "max", (None, None)),
    ("ping", _T("Пінг"), _T("мс"), "#16a34a", 0, "max", (150, 400)),
    ("disk", _T("Диск /"), "%", "#db2777", 0, "mean", (80, 90)),
]
# додаткові ряди 1.4 (є, лише якщо пристрій їх віддає): мережа й диск — КБ/с, помилки журналу — за інтервал
EXTRA_METRICS = [
    ("net_rx", _T("Мережа: прийом"), _T("КБ/с"), "#06b6d4", 1, "mean", (None, None)),
    ("net_tx", _T("Мережа: передача"), _T("КБ/с"), "#6366f1", 1, "mean", (None, None)),
    ("disk_w", _T("Запис на диск"), _T("КБ/с"), "#ca8a04", 1, "mean", (None, None)),
    ("disk_r", _T("Читання з диска"), _T("КБ/с"), "#65a30d", 1, "mean", (None, None)),
    ("jerr", _T("Помилки журналу"), "", "#e11d48", 0, "sum", (None, None)),
]
SCALE = {"net_rx": 1 / 1024, "net_tx": 1 / 1024, "disk_w": 1 / 1024, "disk_r": 1 / 1024}
ALL_METRICS = METRICS + EXTRA_METRICS
METRIC_BY_KEY = {m[0]: m for m in ALL_METRICS}
CUSTOM_COLORS = ["#0d9488", "#c026d3", "#ea580c", "#2563eb", "#4d7c0f", "#be123c"]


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
    prev: dict = None                 # статистика попереднього такого ж періоду (для ▲▼)
    analysis: dict = field(default_factory=dict)     # оцінка, календар, теплова карта, інциденти, прогноз, підсумок


# =============================== статистика ===============================
def _pct(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return s[f] if f == c else s[f] + (s[c] - s[f]) * (k - f)


_ALL_COLS = ("ts", "online", "ping", "temp", "load", "mem", "disk", "throttled", "failed", "clock", "volts",
             "uptime", "net_rx", "net_tx", "disk_r", "disk_w", "jerr", "custom")


def prep_cols(rows):
    """Колонки для аналізу: байт/с → КБ/с, власні метрики з JSON → колонки «c:назва». Результат кешується в dict."""
    c = to_cols(rows)
    if c.get("_prep"):
        return c
    out = dict(c)
    for k, f in SCALE.items():
        if out.get(k):
            out[k] = [None if v is None else v * f for v in out[k]]
    customs = out.get("custom") or []
    if any(customs):
        parsed = []
        names = []
        for v in customs:
            d = {}
            if v:
                try:
                    d = json.loads(v) if isinstance(v, str) else dict(v)
                except (ValueError, TypeError):
                    d = {}
            parsed.append(d)
            for n in d:
                if n not in names:
                    names.append(n)
        for n in names:
            out["c:" + n] = [d.get(n) for d in parsed]
        out["_custom_names"] = names
    else:
        out["_custom_names"] = []
    out["_prep"] = True
    return out


def to_cols(rows):
    """Рядки-словники → колонки списками (для сумісності зі старим форматом query())."""
    if isinstance(rows, dict):
        return rows
    return {k: [r.get(k) for r in rows] for k in _ALL_COLS}


def _nn(col):
    return [v for v in col if v is not None]


def thresholds(meta=None):
    """Пороги пристрою: стандартні з METRICS, перекриті порогами профілю (meta["thresholds"])."""
    th = {m[0]: m[6] for m in ALL_METRICS}
    for k, v in ((meta or {}).get("thresholds") or {}).items():
        if k in th and isinstance(v, (list, tuple)) and len(v) == 2:
            th[k] = tuple(None if x in (None, "") else float(x) for x in v)
    return th


def compute_stats(rows, t0, t1, th=None, custom_defs=None):
    """Статистика за період. rows — список словників (query()) або колонки (query_cols()); колонки — у рази швидше.
    th — пороги пристрою (thresholds()), custom_defs — власні метрики профілю (одиниці й пороги)."""
    c = prep_cols(rows)
    ts, online = c.get("ts") or [], c.get("online") or []
    n = len(ts)
    st = {"samples": n, "first": ts[0] if n else None, "last": ts[-1] if n else None}
    n_on = sum(1 for o in online if o)
    st["availability"] = (100.0 * n_on / n) if n else None
    # епізоди offline і час простою
    episodes, down, start = 0, 0.0, None
    if n_on != n:
        for t, o in zip(ts, online):
            if not o and start is None:
                start = t
                episodes += 1
            elif o and start is not None:
                down += t - start
                start = None
    if start is not None:
        down += min(t1, time.time()) - start
    st["offline_episodes"] = episodes
    st["downtime"] = down
    st["offline_now"] = bool(n) and not online[-1]
    # покриття: частка періоду, де вимірювання йшли регулярно
    if n > 1:
        gaps = list(map(float.__sub__, map(float, ts[1:]), map(float, ts[:-1])))
        med = sorted(gaps)[len(gaps) // 2]
        cap = max(med * 6, 180)
        covered = sum(g for g in gaps if g <= cap)
        st["coverage"] = min(100.0, 100.0 * covered / max(1.0, t1 - t0))
        st["interval"] = med
    else:
        st["coverage"] = 0.0 if not n else None
        st["interval"] = None
    for key, *_ in ALL_METRICS:
        vals = _nn(c.get(key) or [])
        if vals:
            st[key] = {"min": min(vals), "avg": sum(vals) / len(vals), "max": max(vals), "last": vals[-1],
                       "p95": _pct(vals, 0.95), "n": len(vals), "sum": sum(vals)}
        else:
            st[key] = None
    st["th"] = th or thresholds()
    defs = {d["name"]: d for d in (custom_defs or []) if isinstance(d, dict) and d.get("name")}
    st["custom"] = {}
    for n in c.get("_custom_names") or []:
        vals = _nn(c.get("c:" + n) or [])
        if vals:
            d = defs.get(n, {})
            st["custom"][n] = {"min": min(vals), "avg": sum(vals) / len(vals), "max": max(vals), "last": vals[-1],
                               "p95": _pct(vals, 0.95), "n": len(vals), "unit": d.get("unit", ""),
                               "warn": d.get("warn"), "crit": d.get("crit")}
    thr = [int(v) for v in _nn(c.get("throttled") or [])]
    if thr:
        st["undervolt_pct"] = 100.0 * sum(1 for v in thr if v & 0x1) / len(thr)
        st["throttle_pct"] = 100.0 * sum(1 for v in thr if v & 0b1110) / len(thr)
        st["power_hist"] = any(v & 0xF0000 for v in thr)
        st["power_last"] = thr[-1]
    else:
        st["undervolt_pct"] = st["throttle_pct"] = None
        st["power_hist"] = False
        st["power_last"] = None
    failed = [int(v) for v in _nn(c.get("failed") or [])]
    st["failed_max"] = max(failed) if failed else None
    st["failed_last"] = failed[-1] if failed else None
    volts = _nn(c.get("volts") or [])
    st["volts_min"] = min(volts) if volts else None
    clock = _nn(c.get("clock") or [])
    st["clock_avg"] = sum(clock) / len(clock) if clock else None
    st["verdict"], st["reasons"] = verdict(st)
    return st


def verdict(st):
    """→ ('ok'|'warn'|'bad'|'nodata', [пояснення])."""
    if not st["samples"]:
        return "nodata", [_T("За обраний період немає жодного вимірювання (моніторинг був вимкнений?).")]
    bad, warn = [], []
    av = st["availability"]
    if av is not None:
        if av < 95:
            bad.append(_TF('Низька доступність: {0:.1f}% (offline-епізодів: {1}, простій {2}).', av, st['offline_episodes'], fmt_duration(st['downtime'])))
        elif av < 99.5:
            warn.append(_TF("Доступність {0:.1f}% — були короткі зникнення зі зв'язку ({1}).", av, st['offline_episodes']))
    th = st.get("th") or thresholds()
    for key, name, unit, _c, d, _a, _def in METRICS:
        y, r = th.get(key, _def)
        s = st.get(key)
        if not s or y is None:
            continue
        v = s["p95"] if key == "ping" else s["max"]
        label = _T("95-й перцентиль") if key == "ping" else _T("максимум")
        if r is not None and v >= r:
            bad.append(_TF("{0}: {1} {2}{3} (поріг {4}{3}).", name, label, f"{v:.{d}f}", unit, r))
        elif v >= y:
            warn.append(_TF("{0}: {1} {2}{3} (вище {4}{3}).", name, label, f"{v:.{d}f}", unit, y))
    for n, s in (st.get("custom") or {}).items():
        unit = f" {s['unit']}" if s.get("unit") else ""
        if s.get("crit") is not None and s["max"] >= s["crit"]:
            bad.append(_TF("{0}: максимум {1}{2} (поріг {3:g}{2}).", n, fmt_v(s["max"], 1), unit, s["crit"]))
        elif s.get("warn") is not None and s["max"] >= s["warn"]:
            warn.append(_TF("{0}: максимум {1}{2} (вище {3:g}{2}).", n, fmt_v(s["max"], 1), unit, s["warn"]))
    if (st.get("jerr") or {}).get("sum"):
        warn.append(_TF("Помилки в системному журналі: {0} записів рівня err і вище.", int(st["jerr"]["sum"])))
    if st.get("undervolt_pct"):
        bad.append(_TF('Недостатня напруга живлення у {0:.1f}% вимірювань — перевірте БЖ і кабель.', st['undervolt_pct']))
    elif st.get("power_hist"):
        warn.append(_T("З моменту завантаження фіксувались проблеми живлення/перегріву (історичні прапори vcgencmd)."))
    if st.get("throttle_pct"):
        warn.append(_TF('Тротлінг / обмеження частоти у {0:.1f}% вимірювань.', st['throttle_pct']))
    if st.get("failed_max"):
        warn.append(_TF('Збійні systemd-сервіси: до {0} одночасно.', st['failed_max']))
    if st.get("coverage") is not None and st["coverage"] < 50:
        warn.append(_TF('Дані покривають лише {0:.0f}% періоду — статистика може бути неповною.', st['coverage']))
    if st.get("offline_now"):
        bad.append(_T("Пристрій offline на момент останнього вимірювання."))
    if bad:
        return "bad", bad + warn
    if warn:
        return "warn", warn
    return "ok", [_T("Усі показники в нормі.")]


VERDICT_TEXT = {"ok": _T("Норма"), "warn": _T("Увага"), "bad": _T("Проблема"), "nodata": _T("Немає даних")}
VERDICT_COLOR = {"ok": "#16a34a", "warn": "#d97706", "bad": "#dc2626", "nodata": "#6b7280"}


def level(key, value, th=None):
    """'ok' | 'warn' | 'bad' для забарвлення значення. th — пороги пристрою (інакше стандартні)."""
    if value is None:
        return None
    if key == "availability":
        return "bad" if value < 95 else "warn" if value < 99.5 else "ok"
    if key in ("undervolt_pct",):
        return "bad" if value > 0 else "ok"
    if key in ("throttle_pct",):
        return "warn" if value > 0 else "ok"
    m = METRIC_BY_KEY.get(key)
    if not m:
        return None
    y, r = (th or {}).get(key, m[6])
    if y is None and r is None:
        return None
    if r is not None and value >= r:
        return "bad"
    if y is not None and value >= y:
        return "warn"
    return "ok"


def choose_bucket(span, target=240):
    for sec in (60, 120, 300, 600, 900, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400):
        if span / sec <= target:
            return sec
    return 86400


def bucketize(rows, t0, t1, sec):
    """Агрегація по інтервалах: середнє (ping/temp/load — максимум, помилки журналу — сума), частка online.
    Власні метрики — ключі «c:назва» (середнє)."""
    c = prep_cols(rows)
    n = max(1, int(math.ceil((t1 - t0) / sec)))
    keys = [k for k, *_ in ALL_METRICS] + ["c:" + x for x in c.get("_custom_names") or []]
    acc = [dict(ts=t0 + i * sec, n=0, on=0, **{k: [] for k in keys}) for i in range(n)]
    ts = c.get("ts") or []
    online = c.get("online") or []
    cols = {k: c.get(k) or [] for k in keys}
    for j, t in enumerate(ts):
        i = int((t - t0) // sec)
        if 0 <= i < n:
            b = acc[i]
            b["n"] += 1
            b["on"] += 1 if online[j] else 0
            for k in keys:
                col = cols[k]
                if j < len(col) and col[j] is not None:
                    b[k].append(col[j])
    out = []
    for b in acc:
        row = {"ts": b["ts"], "samples": b["n"], "online_pct": (100.0 * b["on"] / b["n"]) if b["n"] else None}
        for k in keys:
            vals = b[k]
            agg = METRIC_BY_KEY[k][5] if k in METRIC_BY_KEY else "mean"
            if not vals:
                row[k] = None
            elif agg == "max":
                row[k] = max(vals)
            elif agg == "sum":
                row[k] = sum(vals)
            else:
                row[k] = sum(vals) / len(vals)
        out.append(row)
    return out


def offline_bands(rows, t1):
    c = to_cols(rows)
    bands, start = [], None
    for t, o in zip(c.get("ts") or [], c.get("online") or []):
        if not o and start is None:
            start = t
        elif o and start is not None:
            bands.append((start, t))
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
                              "tags": p.get("tags", []), "notes": p.get("notes", ""),
                              "thresholds": p.get("thresholds") or {}, "custom_metrics": p.get("custom_metrics") or []}
    return meta


def collect(store, items, meta=None, progress=None, compare=True):
    """Дані звіту: статистика, агрегати, події, попередній період (compare) і аналітика (report_analysis)."""
    from . import report_analysis as ra
    meta = meta or {}
    out = []
    for i, it in enumerate(items):
        m = meta.get(it.device, {})
        th = thresholds(m)
        defs = m.get("custom_metrics") or []
        rows = store.query(it.device, it.t0, it.t1)
        evs = [e for e in store.events(it.device, it.t0, 5000) if e[0] <= it.t1]
        evs.sort(key=lambda e: e[0])
        st = compute_stats(rows, it.t0, it.t1, th, defs)
        sec = choose_bucket(it.t1 - it.t0)
        rep = DeviceReport(it.device, it.t0, it.t1, rows, evs, st, m, bucketize(rows, it.t0, it.t1, sec), sec)
        if compare:
            span = it.t1 - it.t0
            prev_rows = store.query_cols(it.device, it.t0 - span, it.t0 - 1e-6,
                                         cols=("ping", "temp", "load", "mem", "disk", "throttled", "failed", "jerr"))
            if prev_rows.get("ts"):
                rep.prev = compute_stats(prev_rows, it.t0 - span, it.t0, th, defs)
                prev_ev = [e for e in store.events(it.device, it.t0 - span, 5000) if e[0] < it.t0]
                rep.prev["reboots"] = sum(1 for e in prev_ev if e[2] == "reboot")
        rep.analysis = ra.analyze(rep)
        out.append(rep)
        if progress:
            progress(int((i + 1) * 30 / max(1, len(items))), _TF('Дані: {0}', it.device))
    return out


# =============================== форматування ===============================
def fmt_duration(sec):
    sec = int(sec or 0)
    if sec < 60:
        return _TF('{0} с', sec)
    m, s = divmod(sec, 60)
    if m < 60:
        return _TF('{0} хв', m) + (_TF(' {0} с', s) if s and m < 10 else "")
    h, m = divmod(m, 60)
    if h < 24:
        return _TF('{0} год {1} хв', h, m)
    d, h = divmod(h, 24)
    return _TF('{0} д {1} год', d, h)


def fmt_dt(ts, with_sec=False):
    if ts is None:
        return "—"
    return time.strftime("%d.%m.%Y %H:%M" + (":%S" if with_sec else ""), time.localtime(ts))


def fmt_period(t0, t1):
    return f"{fmt_dt(t0)} — {fmt_dt(t1)}  ({fmt_duration(t1 - t0)})"


def fmt_v(v, d=1, unit=""):
    if v is None:
        return "—"
    from core import i18n
    num = f"{v:.{d}f}"
    if i18n.LANG != "en":
        num = num.replace(".", ",")
    return f"{num}{(' ' + unit) if unit and unit != '%' else unit}"


def bucket_label(sec):
    if sec < 3600:
        return _TF('{0} хв', sec // 60)
    if sec < 86400:
        return _TF('{0} год', sec // 3600)
    return _T("1 доба")


# =============================== Excel ===============================
def _safe_sheet(name, used):
    bad = '[]:*?/\\'
    s = "".join("_" if c in bad else c for c in name)[:28] or _T("Пристрій")
    base, k = s, 2
    while s.lower() in used:
        s = f"{base[:25]}_{k}"
        k += 1
    used.add(s.lower())
    return s


def series_specs(rep):
    """Ряди, які є у пристрою: (ключ, назва, одиниця, колір, знаків) — базові завжди, додаткові й власні — якщо є дані."""
    st = rep.stats
    out = [(k, n, u, c, d) for k, n, u, c, d, _a, _t in METRICS]
    for k, n, u, c, d, _a, _t in EXTRA_METRICS:
        if st.get(k) and (k != "jerr" or st[k].get("sum")):
            out.append((k, n, u, c, d))
    for i, (n, cs) in enumerate((st.get("custom") or {}).items()):
        out.append(("c:" + n, n, cs.get("unit") or "", CUSTOM_COLORS[i % len(CUSTOM_COLORS)], 1))
    return out


def export_xlsx(reports, path, opts=None, progress=None):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from . import report_analysis as ra
    for rp in reports:
        if not rp.analysis:
            rp.analysis = ra.analyze(rp)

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

    # ---------------------------- Дашборд ----------------------------
    fl = ra.fleet(reports)
    ws = wb.active
    ws.title = _safe_sheet(_T("Дашборд"), used)
    ws.sheet_view.showGridLines = False
    ws["A1"] = _T("Звіт стану пристроїв")
    ws["A1"].font = Font(bold=True, size=20, color="1E3A8A")
    t0s = [rp.t0 for rp in reports] or [time.time()]
    t1s = [rp.t1 for rp in reports] or [time.time()]
    ws["A2"] = _TF("{0} · сформовано {1}", fmt_period(min(t0s), max(t1s)), fmt_dt(time.time()))
    ws["A2"].font = sub_font
    pv = fl.get("prev") or {}
    kpi = [(_T("Здоров'я парку"), fl["score"], "0", f"{fl['grade']}", fl["grade_color"]),
           (_T("Середня доступність, %"), fl["availability"], "0.00",
            _TF("попер.: {0}", fmt_v(pv.get("availability"), 2, "%")) if pv else "", "16A34A"),
           (_T("Сумарний простій"), fmt_duration(fl["downtime"]) if fl["downtime"] else "0", "@",
            _TF("попер.: {0}", fmt_duration(pv["downtime"])) if pv else "", "DC2626"),
           (_T("Відключень"), fl["offline"], "0", _TF("попер.: {0}", pv.get("offline")) if pv else "", "D97706"),
           (_T("Перезавантажень"), fl["reboots"], "0", _TF("попер.: {0}", pv.get("reboots")) if pv else "", "2563EB")]
    for i, (title, val, fmtx, sub, col) in enumerate(kpi):
        c0 = 1 + i * 2
        ws.merge_cells(start_row=4, start_column=c0, end_row=4, end_column=c0 + 1)
        ws.merge_cells(start_row=5, start_column=c0, end_row=5, end_column=c0 + 1)
        ws.merge_cells(start_row=6, start_column=c0, end_row=6, end_column=c0 + 1)
        a = ws.cell(row=4, column=c0, value=title)
        a.font = Font(size=9, color="64748B")
        b = ws.cell(row=5, column=c0, value=None if val is None else (round(val, 2) if isinstance(val, float) else val))
        b.font = Font(bold=True, size=20, color=col.lstrip("#"))
        b.number_format = fmtx
        b.alignment = Alignment(horizontal="left")
        c = ws.cell(row=6, column=c0, value=sub)
        c.font = Font(size=9, color="64748B")
        for rr in (4, 5, 6):
            for cc in (c0, c0 + 1):
                ws.cell(row=rr, column=cc).fill = PatternFill("solid", fgColor="F8FAFC")
    ws.row_dimensions[5].height = 30
    ws.merge_cells("A8:K8")
    ws["A8"] = fl["summary"]
    ws["A8"].alignment = Alignment(wrap_text=True, vertical="top")
    ws["A8"].fill = PatternFill("solid", fgColor="EEF2FF")
    ws.row_dimensions[8].height = max(45, 15 * (len(fl["summary"]) // 120 + 1))
    heads = [_T("Пристрій"), _T("Оцінка"), _T("Стан"), _T("Доступність, %"), _T("Δ п.п."), _T("Простій"), _T("Темп. макс, °C"),
             _T("Δ °C"), _T("Перезав."), _T("Інцидентів"), _T("Диск заповниться, діб"), _T("Підсумок")]
    header(ws, 10, heads, [20, 9, 12, 13, 9, 12, 12, 9, 9, 10, 12, 100])
    order = sorted(reports, key=lambda x: (x.analysis.get("score") is None, x.analysis.get("score") or 0))
    for i, rp in enumerate(order):
        r = 11 + i
        st, an, prv = rp.stats, rp.analysis, rp.prev or {}
        ws.cell(row=r, column=1, value=rp.device).font = Font(bold=True)
        num(ws, r, 2, an.get("score"), "0")
        vc = ws.cell(row=r, column=3, value=VERDICT_TEXT[st["verdict"]])
        vc.font, vc.fill, vc.alignment, vc.border = vfont[st["verdict"]], fills[st["verdict"]], center, border
        num(ws, r, 4, st["availability"], "0.00", level("availability", st["availability"]))
        dav = None if st["availability"] is None or prv.get("availability") is None else st["availability"] - prv["availability"]
        num(ws, r, 5, dav, "+0.00;-0.00;0", ("ok" if dav >= 0 else "bad") if dav is not None and abs(dav) >= 0.01 else None)
        ws.cell(row=r, column=6, value=fmt_duration(st["downtime"]) if st["downtime"] else "—").border = border
        tm = (st.get("temp") or {}).get("max")
        num(ws, r, 7, tm, "0.0", level("temp", tm, st.get("th")))
        ptm = (prv.get("temp") or {}).get("max")
        dt = None if tm is None or ptm is None else tm - ptm
        num(ws, r, 8, dt, "+0.0;-0.0;0", ("bad" if dt > 0 else "ok") if dt is not None and abs(dt) >= 0.5 else None)
        num(ws, r, 9, an.get("reboots"), "0", "warn" if an.get("reboots") else None)
        num(ws, r, 10, len(an.get("incidents") or []), "0")
        fd = (an.get("forecast") or {}).get("disk")
        days_left = None if not fd else (fd["days_crit"] if fd.get("days_crit") is not None else fd["days_full"])
        num(ws, r, 11, days_left, "0", None if days_left is None else "bad" if days_left < 14 else "warn" if days_left < 60 else None)
        sc = ws.cell(row=r, column=12, value=an.get("summary"))
        sc.alignment, sc.border = Alignment(wrap_text=True, vertical="top"), border
        ws.row_dimensions[r].height = max(30, 15 * (len(an.get("summary") or "") // 110 + 1))
    if order:
        last_r = 10 + len(order)
        ws.conditional_formatting.add(f"B11:B{last_r}", DataBarRule(start_type="num", start_value=0, end_type="num",
                                                                    end_value=100, color="4F46E5"))
        ws.freeze_panes = "B11"

    # ---------------------------- Календар доступності ----------------------------
    days = sorted({d["day"] for rp in reports for d in rp.analysis.get("daily") or []})
    if len(days) >= 2:
        ws = wb.create_sheet(_safe_sheet(_T("Календар"), used))
        ws["A1"] = _T("Доступність по днях, %")
        ws["A1"].font = title_font
        header(ws, 3, [_T("Пристрій")] + [time.strftime("%d.%m", time.localtime(d)) for d in days], [20] + [7] * len(days))
        for i, rp in enumerate(reports):
            r = 4 + i
            ws.cell(row=r, column=1, value=rp.device).font = Font(bold=True)
            by = {d["day"]: d for d in rp.analysis.get("daily") or []}
            for j, d in enumerate(days):
                av = (by.get(d) or {}).get("availability")
                cell = ws.cell(row=r, column=2 + j, value=None if av is None else round(av, 1))
                cell.number_format = "0.0"
                cell.alignment = Alignment(horizontal="center")
                cell.border = border
        rng = f"B4:{get_column_letter(1 + len(days))}{3 + len(reports)}"
        ws.conditional_formatting.add(rng, ColorScaleRule(start_type="num", start_value=80, start_color="DC2626",
                                                          mid_type="num", mid_value=97, mid_color="FACC15",
                                                          end_type="num", end_value=100, end_color="16A34A"))
        ws.freeze_panes = "B4"

    # ---------------------------- Зведення ----------------------------
    ws = wb.create_sheet(_safe_sheet(_T("Зведення"), used))
    ws["A1"] = _T("Звіт метрик пристроїв")
    ws["A1"].font = title_font
    ws["A2"] = _TF('Сформовано {0} · пристроїв: {1}', fmt_dt(time.time()), len(reports))
    ws["A2"].font = sub_font
    cols = [_T("Пристрій"), _T("Хост"), _T("Група"), _T("Період з"), _T("Період по"), _T("Вимірювань"), _T("Покриття, %"), _T("Доступність, %"),
            _T("Offline-епізодів"), _T("Простій"), _T("Темп. сер, °C"), _T("Темп. макс, °C"), _T("RAM сер, %"), _T("RAM макс, %"),
            _T("Load сер"), _T("Load макс"), _T("Пінг сер, мс"), _T("Пінг p95, мс"), _T("Диск, %"), _T("Недост. напруга, %"), _T("Тротлінг, %"),
            _T("Збійних сервісів (макс)"), _T("Подій"), _T("Оцінка"), _T("Пояснення")]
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
        bc.title = _T("Доступність, %")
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
            tc.title = _T("Температура CPU: середня і максимальна, °C")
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
        ws["A2"] = (" · ".join(bits) + " · " if bits else "") + _T("Період: ") + fmt_period(rep.t0, rep.t1)
        ws["A2"].font = sub_font
        an = rep.analysis
        ws["A3"] = _TF('Оцінка: {0} · {1}/100 ({2})', VERDICT_TEXT[st['verdict']], an.get("score", "—"), an.get("grade", ""))
        ws["A3"].font = Font(bold=True, size=12, color=VERDICT_COLOR[st["verdict"]].lstrip("#"))
        ws["A3"].fill = fills[st["verdict"]]
        ws.merge_cells("A4:H4")
        ws["A4"] = an.get("summary", "")
        ws["A4"].alignment = Alignment(wrap_text=True, vertical="top")
        ws["A4"].fill = PatternFill("solid", fgColor="F8FAFC")
        ws.row_dimensions[4].height = max(30, 15 * (len(an.get("summary") or "") // 90 + 1))
        row = 5
        for reason in st["reasons"]:
            ws.cell(row=row, column=1, value="• " + reason).alignment = Alignment(wrap_text=False)
            row += 1
        row += 1
        header(ws, row, [_T("Показник"), _T("Мін"), _T("Середнє"), _T("Макс"), "95%", _T("Останнє")], [26, 11, 11, 11, 11, 11])
        row += 1
        specs = series_specs(rep)
        for key, name, unit, _c, d in specs:
            s = st.get(key) if not key.startswith("c:") else st["custom"].get(key[2:])
            ws.cell(row=row, column=1, value=f"{name}" + (f", {unit}" if unit else "")).border = border
            fmt = "0" if d == 0 else "0." + "0" * d
            for c, f in enumerate(("min", "avg", "max", "p95", "last"), 2):
                v = s[f] if s else None
                lv = level(key, v, st.get("th")) if f in ("max", "p95", "last") and key in METRIC_BY_KEY else None
                if key.startswith("c:") and s and v is not None and f in ("max", "p95", "last"):
                    lv = "bad" if s.get("crit") is not None and v >= s["crit"] else \
                        "warn" if s.get("warn") is not None and v >= s["warn"] else None
                num(ws, row, c, v, fmt, lv)
            row += 1
        for label, v, fmtx, lv in ((_T("Доступність, %"), st["availability"], "0.00", level("availability", st["availability"])),
                                   (_T("Вимірювань"), st["samples"], "0", None),
                                   (_T("Покриття періоду, %"), st["coverage"], "0", None),
                                   (_T("Offline-епізодів"), st["offline_episodes"], "0", None),
                                   (_T("Недостатня напруга, % вимір."), st["undervolt_pct"], "0.0", level("undervolt_pct", st["undervolt_pct"])),
                                   (_T("Тротлінг, % вимір."), st["throttle_pct"], "0.0", level("throttle_pct", st["throttle_pct"])),
                                   (_T("Мін. напруга ядра, В"), st["volts_min"], "0.000", None),
                                   (_T("Сер. частота ARM, МГц"), st["clock_avg"], "0", None)):
            ws.cell(row=row, column=1, value=label).border = border
            num(ws, row, 2, v, fmtx, lv)
            row += 1
        ws.cell(row=row, column=1, value=_T("Простій")).border = border
        ws.cell(row=row, column=2, value=fmt_duration(st["downtime"])).border = border
        row += 1
        ws.cell(row=row, column=1, value=_T("Перезавантажень")).border = border
        num(ws, row, 2, an.get("reboots") or 0, "0", "warn" if an.get("reboots") else None)
        row += 2
        # прогноз
        fc = an.get("forecast") or {}
        if fc:
            ws.cell(row=row, column=1, value=_T("Прогноз (лінійний тренд)")).font = Font(bold=True, size=12)
            row += 1
            header(ws, row, [_T("Показник"), _T("Зміна за добу"), _T("Зараз"), _T("До порогу, діб"), _T("До 100 %, діб"), "R²"])
            for key in ("disk", "mem"):
                f = fc.get(key)
                if not f:
                    continue
                row += 1
                ws.cell(row=row, column=1, value=METRIC_BY_KEY[key][1]).border = border
                num(ws, row, 2, f["slope"], "+0.00")
                num(ws, row, 3, f["end"], "0.0")
                dc = f.get("days_crit")
                num(ws, row, 4, dc, "0", None if dc is None else "bad" if dc < 14 else "warn" if dc < 60 else None)
                num(ws, row, 5, f["days_full"], "0")
                num(ws, row, 6, f["r2"], "0.00")
            row += 2
        # інциденти
        inc = an.get("incidents") or []
        if inc:
            ws.cell(row=row, column=1, value=_T("Головні інциденти")).font = Font(bold=True, size=12)
            row += 1
            header(ws, row, [_T("Початок"), _T("Тип"), _T("Тривалість"), _T("Опис")])
            for it in inc:
                row += 1
                c = ws.cell(row=row, column=1, value=datetime.fromtimestamp(it["ts"]))
                c.number_format = "dd.mm.yyyy hh:mm"
                c.border = border
                k = ws.cell(row=row, column=2, value=it["kind"])
                k.fill, k.border = fills["bad" if it["sev"] == "bad" else "warn"], border
                ws.cell(row=row, column=3, value=fmt_duration(it["dur"]) if it.get("dur") else "").border = border
                ws.cell(row=row, column=4, value=it["text"]).border = border
            row += 2
        # теплова карта година × день
        hm = an.get("heat_temp") or {}
        if len(hm.get("days") or []) >= 2 and any(v is not None for r_ in hm["rows"] for v in r_):
            ws.cell(row=row, column=1, value=_T("Температура: година × день, °C (середнє)")).font = Font(bold=True, size=12)
            row += 1
            header(ws, row, [_T("День")] + [f"{h:02d}" for h in range(24)])
            r_first = row + 1
            for d, vals in zip(hm["days"], hm["rows"]):
                row += 1
                ws.cell(row=row, column=1, value=ra.day_label(d)).border = border
                for h, v in enumerate(vals):
                    cell = ws.cell(row=row, column=2 + h, value=None if v is None else round(v, 1))
                    cell.number_format = "0"
                    cell.alignment = Alignment(horizontal="center")
            ws.conditional_formatting.add(f"B{r_first}:Y{row}", ColorScaleRule(
                start_type="min", start_color="DBEAFE", mid_type="percentile", mid_value=60, mid_color="FDE047",
                end_type="max", end_color="DC2626"))
            row += 2

        # агреговані дані + діаграми
        tbl_row = row
        ws.cell(row=row, column=1, value=_TF('Дані з інтервалом {0} (для температури/пінгу/load — максимум, для RAM/диска — середнє)', bucket_label(rep.bucket_sec))).font = sub_font
        row += 1
        heads = [_T("Час"), "Online, %"] + [f"{m[1]}" + (f", {m[2]}" if m[2] else "") for m in specs]
        header(ws, row, heads)
        ws.column_dimensions["A"].width = 26
        first_data = row + 1
        for b in rep.buckets:
            row += 1
            c = ws.cell(row=row, column=1, value=datetime.fromtimestamp(b["ts"]))
            c.number_format = "dd.mm hh:mm"
            ws.cell(row=row, column=2, value=None if b["online_pct"] is None else round(b["online_pct"], 1))
            for k, (key, _n, _u, _c, dd) in enumerate(specs):
                v = b.get(key)
                cell = ws.cell(row=row, column=3 + k, value=None if v is None else round(v, dd + 1))
                cell.number_format = "0" if dd == 0 else "0." + "0" * dd
        last_data = row
        if opts.get("charts", True) and last_data > first_data:
            anchor_col = "J"
            pos = 5
            for k, (key, name, unit, color, d) in enumerate(specs):
                if not (st["custom"].get(key[2:]) if key.startswith("c:") else st.get(key)):
                    continue
                ch = LineChart()
                ch.title = name + (f", {unit}" if unit else "")
                ch.height, ch.width = 7, 18
                ch.legend = None
                ch.y_axis.title = unit or None
                ch.x_axis.number_format = "dd.mm hh:mm"
                ch.x_axis.delete = False      # openpyxl 3.1 інакше ховає осі в Excel
                ch.y_axis.delete = False
                vals = [b.get(key) for b in rep.buckets if b.get(key) is not None]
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
            ws.cell(row=row, column=1, value=_T("Події")).font = Font(bold=True, size=12)
            row += 1
            header(ws, row, [_T("Час"), _T("Тип"), _T("Подія")])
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
        ws = wb.create_sheet(_safe_sheet(_T("Усі події"), used))
        header(ws, 1, [_T("Час"), _T("Пристрій"), _T("Тип"), _T("Подія")], [20, 20, 12, 90])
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
        ws = wb.create_sheet(_safe_sheet(_T("Сирі дані"), used))
        cols = [_T("Пристрій"), _T("Час"), "Online", _T("Пінг, мс"), _T("Темп., °C"), "Load", "RAM, %", _T("Диск, %"), "throttled",
                _T("Збійних сервісів"), _T("Частота, МГц"), _T("Напруга, В"), _T("Аптайм, с"), _T("Прийом, Б/с"),
                _T("Передача, Б/с"), _T("Читання, Б/с"), _T("Запис, Б/с"), _T("Помилки журналу"), _T("Власні метрики")]
        header(ws, 1, cols, [18, 20, 8, 10, 10, 8, 8, 8, 11, 10, 11, 10, 11, 11, 11, 11, 11, 10, 30])
        r = 1
        for rep in reports:
            for x in rep.rows:
                r += 1
                ws.cell(row=r, column=1, value=rep.device)
                c = ws.cell(row=r, column=2, value=datetime.fromtimestamp(x["ts"]))
                c.number_format = "dd.mm.yyyy hh:mm:ss"
                ws.cell(row=r, column=3, value=int(x["online"]))
                for k, key in enumerate(("ping", "temp", "load", "mem", "disk", "throttled", "failed", "clock", "volts",
                                         "uptime", "net_rx", "net_tx", "disk_r", "disk_w", "jerr", "custom")):
                    v = x.get(key)
                    ws.cell(row=r, column=4 + k, value=(hex(int(v)) if key == "throttled" and v is not None else v))
        ws.freeze_panes = "A2"
        if r > 1:
            ws.auto_filter.ref = f"A1:S{r}"
    wb.save(path)
    if progress:
        progress(100, _T("Excel збережено"))
    return path


# =============================== PDF ===============================
def export_pdf(reports, path, opts=None, progress=None):
    """PDF-дашборд — див. report_pdf.py."""
    from .report_pdf import export_pdf as _pdf
    return _pdf(reports, path, opts, progress)


def export_html(reports, path, opts=None, progress=None):
    """Інтерактивний HTML-звіт — див. report_html.py."""
    from .report_html import export_html as _html
    return _html(reports, path, opts, progress)
