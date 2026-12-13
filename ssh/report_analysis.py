"""Аналітика для звітів: оцінка «здоров'я» 0–100, календар доступності, теплова карта «година × день», інциденти,
прогноз заповнення диска й росту пам'яті, текстовий підсумок людською мовою та зведення по всіх пристроях."""
from core.i18n import _T, _TF
import math
import time

MAX_DAYS = 62


# ------------------------------------------------------------------ оцінка
def health_score(st, reboots=0):
    """0–100: доступність важить найбільше, далі пороги метрик, живлення, сервіси, перезавантаження."""
    from .metrics_report import level
    if not st.get("samples"):
        return None
    th = st.get("th")
    s = 100.0
    av = st.get("availability")
    if av is not None:
        s -= min(45.0, (100.0 - av) * 3.0)
    for key, field in (("temp", "max"), ("mem", "max"), ("disk", "last"), ("ping", "p95"), ("load", "max")):
        v = (st.get(key) or {}).get(field)
        lv = level(key, v, th)
        s -= {"bad": 15.0, "warn": 6.0}.get(lv, 0.0)
    for c in (st.get("custom") or {}).values():
        if c.get("crit") is not None and c["max"] >= c["crit"]:
            s -= 10.0
        elif c.get("warn") is not None and c["max"] >= c["warn"]:
            s -= 4.0
    if st.get("undervolt_pct"):
        s -= 15.0
    elif st.get("power_hist"):
        s -= 3.0
    if st.get("throttle_pct"):
        s -= 5.0
    if st.get("failed_max"):
        s -= 5.0
    s -= min(12.0, 4.0 * (reboots or 0))
    jerr = (st.get("jerr") or {}).get("sum") or 0
    if jerr:
        s -= min(8.0, 4.0 * math.log10(jerr + 1))
    if st.get("coverage") is not None and st["coverage"] < 50:
        s -= 5.0
    if st.get("offline_now"):
        s -= 20.0
    # оцінка не суперечить вердикту: «Проблема» — не вище «задовільно», «Увага» — не вище «добре»
    s = min(s, {"bad": 69.0, "warn": 89.0}.get(st.get("verdict"), 100.0))
    return int(round(max(0.0, min(100.0, s))))


GRADES = [(90, _T("Відмінно"), "#16a34a"), (75, _T("Добре"), "#65a30d"), (50, _T("Задовільно"), "#d97706"),
          (0, _T("Погано"), "#dc2626")]


def grade(score):
    if score is None:
        return _T("Немає даних"), "#6b7280"
    for lim, name, col in GRADES:
        if score >= lim:
            return name, col
    return GRADES[-1][1], GRADES[-1][2]


# ------------------------------------------------------------------ дні й години
WD_SHORT = [_T("пн"), _T("вт"), _T("ср"), _T("чт"), _T("пт"), _T("сб"), _T("нд")]


def day_label(ts):
    """«пн 07.12» — день тижня мовою інтерфейсу, а не системної локалі."""
    lt = time.localtime(ts)
    return f"{WD_SHORT[lt.tm_wday]} {lt.tm_mday:02d}.{lt.tm_mon:02d}"

def _day_starts(t0, t1):
    lt = time.localtime(t0)
    d = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    out = []
    while d < t1:
        out.append(d)
        lt = time.localtime(d + 26 * 3600)           # наступна доба (стійко до переходу на літній час)
        d = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return out[-MAX_DAYS:]


def daily(c, t0, t1):
    """[{"day", "availability", "temp_max", "samples", "downtime"}] по календарних днях (місцевий час)."""
    days = _day_starts(t0, t1)
    if not days:
        return []
    ts, on, temp = c.get("ts") or [], c.get("online") or [], c.get("temp") or []
    acc = {d: [0, 0, None] for d in days}
    di = 0
    for j, t in enumerate(ts):
        while di + 1 < len(days) and t >= days[di + 1]:
            di += 1
        if t < days[0]:
            continue
        a = acc[days[di]]
        a[0] += 1
        a[1] += 1 if on[j] else 0
        v = temp[j] if j < len(temp) else None
        if v is not None:
            a[2] = v if a[2] is None else max(a[2], v)
    return [{"day": d, "samples": acc[d][0], "availability": (100.0 * acc[d][1] / acc[d][0]) if acc[d][0] else None,
             "temp_max": acc[d][2]} for d in days]


def heatmap(c, t0, t1, key="temp"):
    """{"days": [початок доби], "rows": [[середнє за годину або None] × 24]} — для key="online" частка online, %."""
    days = _day_starts(t0, t1)
    if not days:
        return {"days": [], "rows": []}
    ts = c.get("ts") or []
    vals = c.get(key) or []
    sums = [[0.0] * 24 for _ in days]
    cnt = [[0] * 24 for _ in days]
    di = 0
    for j, t in enumerate(ts):
        while di + 1 < len(days) and t >= days[di + 1]:
            di += 1
        if t < days[0] or j >= len(vals) or vals[j] is None:
            continue
        h = time.localtime(t).tm_hour
        v = (100.0 if vals[j] else 0.0) if key == "online" else float(vals[j])
        sums[di][h] += v
        cnt[di][h] += 1
    rows = [[(sums[i][h] / cnt[i][h]) if cnt[i][h] else None for h in range(24)] for i in range(len(days))]
    return {"days": days, "rows": rows}


def peak_hours(hm):
    """Години доби з найвищим середнім (для фрази «найгарячіше о 14–16»)."""
    if not hm["rows"]:
        return None
    col = []
    for h in range(24):
        vs = [r[h] for r in hm["rows"] if r[h] is not None]
        col.append(sum(vs) / len(vs) if vs else None)
    vals = [v for v in col if v is not None]
    if len(vals) < 6:
        return None
    top, low = max(vals), min(vals)
    if top - low < 2.0:
        return None
    h0 = col.index(top)
    lim = top - 0.2 * (top - low)
    a = b = h0
    while a - 1 >= 0 and col[a - 1] is not None and col[a - 1] >= lim and b - a < 5:
        a -= 1
    while b + 1 < 24 and col[b + 1] is not None and col[b + 1] >= lim and b - a < 5:
        b += 1
    return a, b + 1


# ------------------------------------------------------------------ інциденти
def _runs(ts, vals, lim):
    """Неперервні відрізки, де vals ≥ lim → [(початок, кінець, пік)]."""
    out, start, peak, last = [], None, None, None
    for t, v in zip(ts, vals):
        if v is None:
            continue
        if v >= lim:
            if start is None:
                start, peak = t, v
            peak = max(peak, v)
            last = t
        elif start is not None:
            out.append((start, t, peak))
            start = None
    if start is not None:
        out.append((start, last, peak))
    return out


def incidents(rep, c, limit=12):
    from .metrics_report import METRIC_BY_KEY, fmt_duration, offline_bands
    st = rep.stats
    th = st.get("th") or {}
    out = []
    for a, b in offline_bands(c, rep.t1):
        d = b - a
        out.append({"kind": "offline", "ts": a, "dur": d, "sev": "bad" if d >= 600 else "warn",
                    "weight": 50 + min(50, d / 360), "text": _TF("Недоступний {0}", fmt_duration(d))})
    for ts in reboots(rep, c):
        out.append({"kind": "reboot", "ts": ts, "dur": None, "sev": "warn", "weight": 45, "text": _T("Перезавантаження")})
    for ts, _dev, kind, text in rep.events:
        if kind == "alert":
            out.append({"kind": "alert", "ts": ts, "dur": None, "sev": "warn", "weight": 30, "text": text})
    ts = c.get("ts") or []
    for key in ("temp", "mem"):
        y, r = th.get(key, METRIC_BY_KEY[key][6])
        if y is None:
            continue
        name, unit = METRIC_BY_KEY[key][1], METRIC_BY_KEY[key][2]
        for a, b, peak in _runs(ts, c.get(key) or [], y):
            sev = "bad" if r is not None and peak >= r else "warn"
            out.append({"kind": key, "ts": a, "dur": max(0.0, b - a), "sev": sev, "weight": (40 if sev == "bad" else 25)
                        + min(20, (b - a) / 900),
                        "text": _TF("{0}: пік {1:.0f}{2} (поріг {3:g}{2})", name, peak, " " + unit if unit != "%" else unit,
                                    r if sev == "bad" else y)})
    out.sort(key=lambda x: -x["weight"])
    return out[:limit]


def reboots(rep, c):
    """Моменти перезавантажень: з подій монітора і з аптайму (старт системи = час − аптайм зсунувся)."""
    out = [e[0] for e in rep.events if e[2] == "reboot"]
    prev = None
    for t, up in zip(c.get("ts") or [], c.get("uptime") or []):
        if up is None:
            continue
        boot = t - up
        if prev is not None and boot - prev > 120 and rep.t0 <= boot <= rep.t1:
            if all(abs(boot - x) > 600 for x in out):
                out.append(boot)
        prev = boot
    return sorted(out)


def over_threshold(rep, c, key):
    """Усі відрізки вище порогу «увага» (без обмеження кількості)."""
    from .metrics_report import METRIC_BY_KEY
    y = ((rep.stats.get("th") or {}).get(key) or METRIC_BY_KEY[key][6])[0]
    return [] if y is None else _runs(c.get("ts") or [], c.get(key) or [], y)


# ------------------------------------------------------------------ прогноз
def _fit(pts):
    """Лінійна регресія → (нахил за добу, значення наприкінці, R²)."""
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    if sxx <= 0:
        return None
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((p[1] - my) ** 2 for p in pts)
    ss_res = sum((p[1] - (a + b * p[0])) ** 2 for p in pts)
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return b * 86400, a + b * pts[-1][0], r2


def forecast(rep):
    """{"disk": {...}, "mem": {...}} — лише якщо тренд помітний і стабільний."""
    out = {}
    span = rep.t1 - rep.t0
    if span < 12 * 3600:
        return out
    th = rep.stats.get("th") or {}
    for key in ("disk", "mem"):
        pts = [(b["ts"], b[key]) for b in rep.buckets if b.get(key) is not None]
        if len(pts) < 8:
            continue
        f = _fit(pts)
        if not f:
            continue
        slope, end, r2 = f
        if slope <= 0.05 or r2 < 0.3:
            continue
        crit = (th.get(key) or (None, None))[1]
        fc = {"slope": slope, "end": end, "r2": r2,
              "days_full": max(0.0, (100.0 - end) / slope),
              "days_crit": max(0.0, (crit - end) / slope) if crit is not None and end < crit else None, "crit": crit}
        out[key] = fc
    return out


# ------------------------------------------------------------------ підсумок
def _num(v, d=1):
    """Число з десятковою комою для української, з крапкою — для англійської."""
    from core import i18n
    s = f"{v:.{d}f}"
    return s if i18n.LANG == "en" else s.replace(".", ",")


def narrative(rep, an):
    from .metrics_report import fmt_duration
    st = rep.stats
    if not st.get("samples"):
        return _T("За період немає вимірювань: моніторинг був вимкнений або пристрій не опитувався.")
    parts = []
    av = st.get("availability")
    if st.get("offline_episodes"):
        parts.append(_TF("Пристрій був доступний {0} % часу: {1} відключ., загалом {2}.", _num(av, 2),
                         st["offline_episodes"], fmt_duration(st["downtime"])))
    else:
        parts.append(_T("Пристрій був доступний увесь період без відключень."))
    rb = an.get("reboots") or 0
    if rb:
        parts.append(_TF("Перезавантажувався {0} раз(и).", rb))
    t = st.get("temp")
    if t:
        th = (st.get("th") or {}).get("temp") or (70, 80)
        hot = an.get("hot_runs") or []
        if hot:
            total = sum(b - a for a, b, _p in hot)
            ph = an.get("peak_hours")
            when = _TF(", найчастіше о {0:02d}:00–{1:02d}:00", ph[0], ph[1] % 24) if ph else ""
            parts.append(_TF("Температура CPU перевищувала {0:g} °C {1} разів (разом ≈ {2}){3}; максимум {4} °C.",
                             th[0], len(hot), fmt_duration(total), when, _num(t["max"])))
        else:
            parts.append(_TF("Температура CPU в нормі: у середньому {0} °C, максимум {1} °C.", _num(t["avg"]), _num(t["max"])))
    fc = an.get("forecast") or {}
    if "disk" in fc:
        f = fc["disk"]
        if f.get("days_crit") is not None:
            parts.append(_TF("Диск заповнюється на {0} %/добу — до {1:g} % лишилося ≈ {2} діб.", _num(f["slope"], 2),
                             f["crit"], int(f["days_crit"])))
        else:
            parts.append(_TF("Диск заповнюється на {0} %/добу — повністю заповниться приблизно за {1} діб.",
                             _num(f["slope"], 2), int(f["days_full"])))
    if "mem" in fc and fc["mem"]["slope"] >= 1.0 and fc["mem"]["r2"] >= 0.5:
        parts.append(_TF("Використання RAM стабільно росте (+{0} %/добу) — можливий витік пам'яті.", _num(fc["mem"]["slope"])))
    if st.get("undervolt_pct"):
        parts.append(_TF("Недостатня напруга живлення в {0} % вимірювань — перевірте блок живлення й кабель.",
                         _num(st["undervolt_pct"])))
    for n, c in (st.get("custom") or {}).items():
        unit = f" {c['unit']}" if c.get("unit") else ""
        parts.append(_TF("{0}: у середньому {1}{3}, від {2} до {4}{3}.", n, _num(c["avg"]), _num(c["min"]), unit,
                         _num(c["max"])))
    prev = rep.prev
    if prev and prev.get("availability") is not None and av is not None:
        cmp = []
        d = av - prev["availability"]
        if abs(d) >= 0.05:
            cmp.append(_TF("доступність {0} {1} п.п.", "▲" if d > 0 else "▼", _num(abs(d), 2)))
        if t and prev.get("temp"):
            dt = t["avg"] - prev["temp"]["avg"]
            if abs(dt) >= 0.5:
                cmp.append(_TF("середня температура {0} {1} °C", "▲" if dt > 0 else "▼", _num(abs(dt))))
        if cmp:
            parts.append(_T("Порівняно з попереднім періодом: ") + "; ".join(cmp).rstrip(".") + ".")
    return " ".join(parts)


def analyze(rep):
    from .metrics_report import prep_cols
    c = prep_cols(rep.rows)
    boots = reboots(rep, c)
    an = {"reboots": len(boots), "reboot_times": boots, "score": health_score(rep.stats, len(boots)),
          "hot_runs": over_threshold(rep, c, "temp")}
    an["grade"], an["grade_color"] = grade(an["score"])
    if rep.prev is not None:
        rep.prev["score"] = health_score(rep.prev, rep.prev.get("reboots", 0))
    an["daily"] = daily(c, rep.t0, rep.t1)
    an["heat_temp"] = heatmap(c, rep.t0, rep.t1, "temp")
    an["heat_online"] = heatmap(c, rep.t0, rep.t1, "online")
    an["peak_hours"] = peak_hours(an["heat_temp"])
    an["incidents"] = incidents(rep, c)
    an["forecast"] = forecast(rep)
    an["hist_temp"] = histogram(c.get("temp") or [])
    an["summary"] = narrative(rep, an)
    return an


def histogram(vals, bins=12):
    vs = [v for v in vals if v is not None]
    if len(vs) < 5:
        return None
    lo, hi = min(vs), max(vs)
    if hi - lo < 1e-9:
        hi = lo + 1
    w = (hi - lo) / bins
    cnt = [0] * bins
    for v in vs:
        cnt[min(bins - 1, int((v - lo) / w))] += 1
    return {"lo": lo, "hi": hi, "counts": cnt}


# ------------------------------------------------------------------ по всіх пристроях
def delta(cur, prev):
    if cur is None or prev is None:
        return None
    return cur - prev


def fleet(reports):
    with_data = [r for r in reports if r.stats.get("samples")]
    scores = [r.analysis.get("score") for r in with_data if r.analysis.get("score") is not None]
    avs = [r.stats["availability"] for r in with_data if r.stats.get("availability") is not None]
    f = {"devices": len(reports), "with_data": len(with_data),
         "score": int(round(sum(scores) / len(scores))) if scores else None,
         "availability": sum(avs) / len(avs) if avs else None,
         "downtime": sum(r.stats.get("downtime") or 0 for r in with_data),
         "offline": sum(r.stats.get("offline_episodes") or 0 for r in with_data),
         "reboots": sum(r.analysis.get("reboots") or 0 for r in with_data),
         "incidents": sum(len(r.analysis.get("incidents") or []) for r in with_data)}
    f["grade"], f["grade_color"] = grade(f["score"])
    hot = [r for r in with_data if r.stats.get("temp")]
    f["hottest"] = max(hot, key=lambda r: r.stats["temp"]["max"]) if hot else None
    ranked = sorted(with_data, key=lambda r: (r.analysis.get("score") is None, r.analysis.get("score") or 0))
    f["worst"] = ranked[0] if ranked else None
    # попередній період — лише по пристроях, для яких він є
    prevs = [r for r in with_data if r.prev and r.prev.get("samples")]
    if prevs:
        ps = [r.prev.get("score") for r in prevs if r.prev.get("score") is not None]
        pav = [r.prev["availability"] for r in prevs if r.prev.get("availability") is not None]
        f["prev"] = {"score": sum(ps) / len(ps) if ps else None, "availability": sum(pav) / len(pav) if pav else None,
                     "downtime": sum(r.prev.get("downtime") or 0 for r in prevs),
                     "offline": sum(r.prev.get("offline_episodes") or 0 for r in prevs),
                     "reboots": sum(r.prev.get("reboots") or 0 for r in prevs),
                     "temp_max": max((r.prev["temp"]["max"] for r in prevs if r.prev.get("temp")), default=None)}
    else:
        f["prev"] = None
    f["summary"] = fleet_narrative(reports, f)
    return f


def fleet_narrative(reports, f):
    from .metrics_report import fmt_duration
    if not f["with_data"]:
        return _T("За обраний період немає вимірювань жодного пристрою.")
    parts = [_TF("Пристроїв у звіті: {0}, середня оцінка {1}/100 ({2}).", f["devices"], f["score"], f["grade"].lower())]
    bad = [r for r in reports if r.stats.get("verdict") == "bad"]
    warn = [r for r in reports if r.stats.get("verdict") == "warn"]
    if bad:
        parts.append(_TF("Потребують втручання: {0}.", ", ".join(
            f"{r.device} ({r.analysis.get('score')}/100)" for r in bad[:6])))
    if warn:
        parts.append(_TF("Варто переглянути: {0}.", ", ".join(r.device for r in warn[:6])))
    if not bad and not warn:
        parts.append(_T("Усі пристрої працювали в нормі."))
    if f["offline"]:
        parts.append(_TF("Сумарний простій {0} ({1} відключ.).", fmt_duration(f["downtime"]), f["offline"]))
    if f["reboots"]:
        parts.append(_TF("Перезавантажень: {0}.", f["reboots"]))
    if f["hottest"] is not None:
        h = f["hottest"]
        parts.append(_TF("Найгарячіший — {0}: до {1} °C.", h.device, _num(h.stats["temp"]["max"])))
    return " ".join(parts)
