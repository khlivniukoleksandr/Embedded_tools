"""HTML-звіт метрик: один самодостатній файл (без CDN, працює офлайн) — дашборд парку, рейтинг, календар
доступності та сторінки пристроїв з інтерактивними графіками (підказка під курсором, масштаб виділенням мишею,
подвійний клік — скинути), тепловою картою «година × день», інцидентами, прогнозом і подіями. Світла й темна тема."""
from core.i18n import _T, _TF
import html
import json
import time

from . import metrics_report as mr
from . import report_analysis as ra
from .report_pdf import avail_color, heat_rgb

KIND_COLOR = {"offline": "#dc2626", "online": "#16a34a", "alert": "#d97706", "reboot": "#2563eb", "temp": "#ea580c",
              "mem": "#0284c7"}


def _e(s):
    return html.escape(str(s if s is not None else ""))


def _delta(cur, prev, better="lower", unit="", d=1, eps=None):
    from .report_pdf import delta_info
    r = delta_info(cur, prev, better, unit, d, eps)
    if not r:
        return ""
    return f'<div class="delta" style="color:{r[1]}">{_e(r[0])}</div>'


def _spark(vals, color, w=150, h=30):
    pts = [(i, v) for i, v in enumerate(vals) if v is not None]
    if len(pts) < 2:
        return "—"
    vs = [v for _, v in pts]
    lo, hi = min(vs), max(vs)
    hi = hi if hi > lo else lo + 1
    n = max(1, len(vals) - 1)
    xy = " ".join(f"{i / n * w:.1f},{h - 2 - (v - lo) / (hi - lo) * (h - 4):.1f}" for i, v in pts)
    first, last = pts[0][0] / n * w, pts[-1][0] / n * w
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<polygon points="{first:.1f},{h} {xy} {last:.1f},{h}" fill="{color}" fill-opacity=".15"/>'
            f'<polyline points="{xy}" fill="none" stroke="{color}" stroke-width="1.4"/></svg>')


def _ring(score, color, size=150, stroke=14, sub=""):
    r = (size - stroke) / 2
    c = 2 * 3.14159265 * r
    frac = 0 if score is None else max(0.005, score / 100)
    return (f'<svg class="ring" viewBox="0 0 {size} {size}" width="{size}" height="{size}">'
            f'<circle cx="{size / 2}" cy="{size / 2}" r="{r}" fill="none" stroke="var(--track)" stroke-width="{stroke}"/>'
            f'<circle cx="{size / 2}" cy="{size / 2}" r="{r}" fill="none" stroke="{color}" stroke-width="{stroke}" '
            f'stroke-linecap="round" stroke-dasharray="{c * frac:.1f} {c:.1f}" transform="rotate(-90 {size / 2} {size / 2})"/>'
            f'<text x="50%" y="50%" text-anchor="middle" dy=".1em" class="ring-num" style="font-size:{size * 0.26:.0f}px">'
            f'{"—" if score is None else score}</text>'
            f'<text x="50%" y="50%" text-anchor="middle" dy="{size * 0.2:.0f}" class="ring-sub" '
            f'style="font-size:{size * 0.08:.0f}px">{_e(sub)}</text></svg>')


def _chart_data(rep):
    st = rep.stats
    th = st.get("th") or {}
    half = rep.bucket_sec / 2
    out = []
    for key, name, unit, color, d in mr.series_specs(rep):
        if key.startswith("c:"):
            s = st["custom"].get(key[2:])
            thr = (s.get("warn"), s.get("crit")) if s else (None, None)
        else:
            s = st.get(key)
            thr = th.get(key, mr.METRIC_BY_KEY[key][6])
        if not s:
            continue
        pts = [[int((b["ts"] + half) * 1000), None if b.get(key) is None else round(b[key], d + 1)] for b in rep.buckets]
        out.append({"key": key, "name": name, "unit": unit, "color": color, "d": d, "th": list(thr), "pts": pts,
                    "avg": s.get("avg"),
                    "fixed": [0, 100] if key in ("mem", "disk") else None})
    return out


def _device(rep, idx):
    st, an, pv = rep.stats, rep.analysis, rep.prev or {}
    g = lambda s, k, f: (s.get(k) or {}).get(f)
    th = st.get("th")
    lc = lambda lv: {"ok": "#16a34a", "warn": "#d97706", "bad": "#dc2626"}.get(lv, "var(--ink)")
    tiles = [
        (_T("Доступність"), mr.fmt_v(st["availability"], 2, "%"), lc(mr.level("availability", st["availability"])),
         _TF("{0} відключ. · {1}", st["offline_episodes"], mr.fmt_duration(st["downtime"])) if st["offline_episodes"]
         else _T("без відключень"), _delta(st["availability"], pv.get("availability"), "higher", _T(" п.п."), 2, 0.01)),
        (_T("Температура макс"), mr.fmt_v(g(st, "temp", "max"), 1, "°C"), lc(mr.level("temp", g(st, "temp", "max"), th)),
         _TF("сер {0}", mr.fmt_v(g(st, "temp", "avg"), 1, "°C")), _delta(g(st, "temp", "max"), g(pv, "temp", "max"), "lower", "°C")),
        (_T("RAM середня"), mr.fmt_v(g(st, "mem", "avg"), 0, "%"), lc(mr.level("mem", g(st, "mem", "avg"), th)),
         _TF("макс {0}", mr.fmt_v(g(st, "mem", "max"), 0, "%")), _delta(g(st, "mem", "avg"), g(pv, "mem", "avg"), "lower", _T(" п.п."), 0)),
        (_T("Пінг p95"), mr.fmt_v(g(st, "ping", "p95"), 0, _T("мс")), lc(mr.level("ping", g(st, "ping", "p95"), th)),
         _TF("сер {0}", mr.fmt_v(g(st, "ping", "avg"), 0, _T("мс"))), _delta(g(st, "ping", "p95"), g(pv, "ping", "p95"), "lower", _T("мс"), 0, 1)),
        (_T("Диск"), mr.fmt_v(g(st, "disk", "last"), 0, "%"), lc(mr.level("disk", g(st, "disk", "last"), th)),
         _TF("макс {0}", mr.fmt_v(g(st, "disk", "max"), 0, "%")), _delta(g(st, "disk", "last"), g(pv, "disk", "last"), "lower", _T(" п.п."), 0)),
        (_T("Перезавантаження"), str(an.get("reboots") or 0), "#d97706" if an.get("reboots") else "#16a34a",
         _TF("покриття {0}", mr.fmt_v(st["coverage"], 0, "%")),
         _delta(an.get("reboots") or 0, pv.get("reboots"), "lower", "", 0, 1) if rep.prev else ""),
    ]
    out = [f'<section class="device" id="dev{idx}">',
           f'<div class="dev-head" style="--gc:{an.get("grade_color", "#94a3b8")}"><div>'
           f'<h2>{_e(rep.device)}</h2><div class="muted">'
           + " · ".join(_e(x) for x in (rep.meta.get("host"), rep.meta.get("group")) if x)
           + f'</div><div class="muted">{_e(mr.fmt_period(rep.t0, rep.t1))}</div>'
           + "".join(f'<span class="tag">{_e(t)}</span>' for t in (rep.meta.get("tags") or [])[:8])
           + f'</div>{_ring(an.get("score"), an.get("grade_color", "#94a3b8"), 110, 10, an.get("grade", ""))}</div>',
           '<div class="kpis">']
    for title, val, col, sub, dl in tiles:
        out.append(f'<div class="kpi"><div class="kt">{_e(title)}</div><div class="kv" style="color:{col}">{_e(val)}</div>'
                   f'<div class="ks">{_e(sub)}</div>{dl}</div>')
    out.append("</div>")
    out.append(f'<div class="summary" style="--gc:{an.get("grade_color")}"><b>{_e(_T("Підсумок"))}</b><p>{_e(an.get("summary"))}</p>')
    if st["verdict"] != "ok" and st.get("reasons"):
        out.append("<ul>" + "".join(f"<li>{_e(r)}</li>" for r in st["reasons"][:8]) + "</ul>")
    out.append("</div>")
    if st.get("samples"):
        inc = an.get("incidents") or []
        rows = "".join(
            f'<tr><td><span class="bar" style="background:{"#dc2626" if i["sev"] == "bad" else KIND_COLOR.get(i["kind"], "#d97706")}"></span>'
            f'{_e(mr.fmt_dt(i["ts"]))}</td><td class="{"b" if i["sev"] == "bad" else ""}">{_e(i["text"])}</td>'
            f'<td class="r muted">{_e(mr.fmt_duration(i["dur"]) if i.get("dur") else "")}</td></tr>' for i in inc[:10])
        from .report_pdf import facts as _facts
        facts = _facts(rep)
        out.append('<div class="two"><div class="card"><h3>' + _e(_T("Головні інциденти")) + "</h3>"
                   + (f'<table class="inc">{rows}</table>' if rows else f'<p class="ok">{_e(_T("Інцидентів не було 🎉"))}</p>')
                   + '</div><div class="card"><h3>' + _e(_T("Прогноз і факти")) + "</h3><ul class='facts'>"
                   + "".join(f'<li><span>{_e(ic)}</span><span style="color:{c if c != "#64748b" else "inherit"}">{_e(s)}</span></li>'
                             for ic, s, c in facts) + "</ul></div></div>")
        # смуга доступності
        n = max(1, len(rep.buckets))
        segs = "".join(
            f'<i style="left:{100 * i / n:.3f}%;width:{100 / n + 0.05:.3f}%;background:'
            f'{"#16a34a" if b["online_pct"] >= 99.9 else "#d97706" if b["online_pct"] > 0 else "#dc2626"}" '
            f'title="{_e(mr.fmt_dt(b["ts"]))}: {b["online_pct"]:.0f}%"></i>'
            for i, b in enumerate(rep.buckets) if b["online_pct"] is not None)
        out.append(f'<div class="card"><h3>{_e(_T("Доступність у часі"))}</h3><div class="strip">{segs}</div></div>')
        out.append(_heat(rep))
        out.append(f'<div class="card"><h3>{_e(_T("Графіки"))} <span class="muted small">'
                   f'{_e(_T("виділіть ділянку мишею — збільшити, подвійний клік — скинути"))}</span></h3>'
                   f'<div class="charts" data-dev="{idx}"></div></div>')
    if rep.events:
        evs = "".join(f'<tr><td class="muted nowrap"><span class="dot" style="background:{KIND_COLOR.get(k or "", "#64748b")}"></span>'
                      f'{_e(mr.fmt_dt(ts, True))}</td><td>{_e(t)}</td></tr>' for ts, _d, k, t in reversed(rep.events[-500:]))
        out.append(f'<details class="card"><summary><h3>{_e(_TF("Події ({0})", len(rep.events)))}</h3></summary>'
                   f'<table class="ev">{evs}</table></details>')
    out.append("</section>")
    return "".join(out)


def _heat(rep):
    hm = rep.analysis.get("heat_temp") or {}
    days, rows = hm.get("days") or [], hm.get("rows") or []
    vals = [v for r in rows for v in r if v is not None]
    if len(days) < 2 or len(vals) < 12:
        return ""
    th = (rep.stats.get("th") or {}).get("temp") or (70, 80)
    lo, hi = min(vals), max(th[1] or max(vals), max(vals))
    head = "<tr><th></th>" + "".join(f"<th>{h:02d}</th>" for h in range(24)) + "</tr>"
    body = []
    for d, r in list(zip(days, rows))[-31:]:
        cells = []
        for h, v in enumerate(r):
            if v is None:
                cells.append('<td class="na"></td>')
            else:
                c = heat_rgb((v - lo) / max(1e-9, hi - lo))
                cells.append(f'<td style="background:rgb{c}" title="{time.strftime("%d.%m", time.localtime(d))} {h:02d}:00 — '
                             f'{mr.fmt_v(v, 1, "°C")}"></td>')
        body.append(f'<tr><th class="r">{_e(ra.day_label(d))}</th>{"".join(cells)}</tr>')
    grad = ", ".join(f"rgb{heat_rgb(k / 10)}" for k in range(11))
    return (f'<div class="card"><h3>{_e(_T("Температура: година × день"))} <span class="muted small">'
            f'{_e(_T("середнє за годину"))}</span></h3><table class="heat">{head}{"".join(body)}</table>'
            f'<div class="legend"><span>{_e(mr.fmt_v(lo, 0, "°C"))}</span><i style="background:linear-gradient(90deg,{grad})"></i>'
            f'<span>{_e(mr.fmt_v(hi, 0, "°C"))}</span></div></div>')


def _cover(reports, fl):
    pv = fl.get("prev") or {}
    health = _T("Здоров'я парку")
    t0 = min((r.t0 for r in reports), default=time.time())
    t1 = max((r.t1 for r in reports), default=time.time())
    hot = fl.get("hottest")
    from .report_pdf import duration_delta
    dd = duration_delta(fl["downtime"], pv.get("downtime")) if pv else None
    kpis = [
        (_T("Середня доступність"), mr.fmt_v(fl["availability"], 2, "%"),
         _delta(fl["availability"], pv.get("availability"), "higher", _T(" п.п."), 2, 0.01)),
        (_T("Сумарний простій"), mr.fmt_duration(fl["downtime"]) if fl["downtime"] else _T("0 хв"),
         f'<div class="delta" style="color:{dd[1]}">{_e(dd[0])}</div>' if dd else ""),
        (_T("Відключень / перезавантажень"), f"{fl['offline']} / {fl['reboots']}",
         _delta(fl["offline"], pv.get("offline"), "lower", "", 0, 1)),
        (_T("Найгарячіший пристрій"), mr.fmt_v(hot.stats["temp"]["max"], 1, "°C") if hot else "—",
         f'<div class="delta muted">{_e(hot.device)}</div>' if hot else ""),
    ]
    out = [f'<header><div class="eyebrow">{_e(_T("EMBEDDED DEV TOOLKIT · МОНІТОРИНГ"))}</div>'
           f'<h1>{_e(_T("Звіт стану пристроїв"))}</h1><div>{_e(mr.fmt_period(t0, t1))}</div>'
           f'<div class="small">{_e(_TF("Пристроїв: {0} · з даними: {1} · сформовано {2}", fl["devices"], fl["with_data"], mr.fmt_dt(time.time())))}</div>'
           f'<button id="theme" title="{_e(_T("Тема"))}">◐</button></header><main>',
           f'<div class="hero"><div class="card score"><div class="muted">{_e(health)}</div>'
           f'{_ring(fl["score"], fl["grade_color"], 160, 14, _T("із 100"))}'
           f'<div class="grade" style="color:{fl["grade_color"]}">{_e(fl["grade"])}</div></div><div class="kgrid">']
    for t, v, dl in kpis:
        out.append(f'<div class="card k"><div class="kt">{_e(t)}</div><div class="kbig">{_e(v)}</div>{dl}</div>')
    out.append(f'</div></div><div class="card tip">💡 {_e(fl["summary"])}</div>')
    # рейтинг
    order = sorted(enumerate(reports), key=lambda x: (x[1].analysis.get("score") is None, x[1].analysis.get("score") or 0))
    out.append(f'<div class="card"><h3>{_e(_T("Рейтинг пристроїв"))} <span class="muted small">'
               f'{_e(_T("від найпроблемніших · клікніть на пристрій"))}</span></h3><table class="rank"><tr><th>#</th>'
               f'<th>{_e(_T("Пристрій"))}</th><th>{_e(_T("Оцінка"))}</th><th>{_e(_T("Доступність"))}</th>'
               f'<th>{_e(_T("Темп. макс"))}</th><th>{_e(_T("Тренд температури"))}</th><th>{_e(_T("Стан"))}</th></tr>')
    for n, (idx, r) in enumerate(order, 1):
        st, an = r.stats, r.analysis
        sc = an.get("score")
        key = "temp" if st.get("temp") else "ping"
        vals = [b.get(key) for b in r.buckets]
        if len(vals) > 150:
            k = len(vals) / 150
            vals = [max([v for v in vals[int(j * k):int((j + 1) * k)] if v is not None], default=None) for j in range(150)]
        tmax = (st.get("temp") or {}).get("max")
        tl = mr.level("temp", tmax, st.get("th"))
        v = st["verdict"]
        out.append(f'<tr onclick="location.hash=\'dev{idx}\'"><td class="muted">{n}</td><td><b>{_e(r.device)}</b>'
                   f'<div class="muted small">{_e(" · ".join(x for x in (r.meta.get("host"), r.meta.get("group")) if x))}</div></td>'
                   f'<td><div class="sbar"><i style="width:{sc or 0}%;background:{an.get("grade_color")}"></i></div>'
                   f'<b style="color:{an.get("grade_color")}">{"—" if sc is None else sc}</b></td>'
                   f'<td>{_e(mr.fmt_v(st["availability"], 2, "%"))}</td>'
                   f'<td style="color:{ {"bad": "#dc2626", "warn": "#d97706"}.get(tl, "inherit")}">{_e(mr.fmt_v(tmax, 1, "°C"))}</td>'
                   f'<td>{_spark(vals, mr.METRIC_BY_KEY[key][3])}</td>'
                   f'<td><span class="pill" style="--c:{mr.VERDICT_COLOR[v]}">{_e(mr.VERDICT_TEXT[v])}</span></td></tr>')
    out.append("</table></div>")
    # календар
    days = sorted({d["day"] for r in reports for d in r.analysis.get("daily") or []})[-31:]
    if len(days) >= 2:
        head = "<tr><th></th>" + "".join(
            f'<th class="{"we" if time.localtime(d).tm_wday >= 5 else ""}">{time.localtime(d).tm_mday}</th>' for d in days) + "</tr>"
        body = []
        for r in reports:
            by = {d["day"]: d for d in r.analysis.get("daily") or []}
            cells = "".join(
                f'<td><i style="background:{avail_color((by.get(d) or {}).get("availability"))}" '
                f'title="{time.strftime("%d.%m", time.localtime(d))}: {mr.fmt_v((by.get(d) or {}).get("availability"), 2, "%")}"></i></td>'
                for d in days)
            body.append(f'<tr><th class="r">{_e(r.device)}</th>{cells}</tr>')
        out.append(f'<div class="card"><h3>{_e(_T("Календар доступності"))} <span class="muted small">'
                   f'{_e(_T("частка часу онлайн за добу"))}</span></h3><div class="scroll"><table class="cal">{head}{"".join(body)}</table></div></div>')
    return "".join(out)


CSS = """
:root{--bg:#f1f5f9;--card:#fff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--soft:#f8fafc;--track:#e2e8f0;--acc:#4f46e5}
.dark{--bg:#0b1220;--card:#111a2e;--ink:#e2e8f0;--muted:#94a3b8;--line:#1e293b;--soft:#0f1729;--track:#1e293b;--acc:#818cf8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"DejaVu Sans",sans-serif}
header{background:linear-gradient(110deg,#0f172a,#1e3a8a);color:#e0e7ff;padding:28px 40px 30px;position:relative}
header h1{margin:4px 0;color:#fff;font-size:30px}.eyebrow{font-size:11px;font-weight:700;letter-spacing:.08em;color:#a5b4fc}
#theme{position:absolute;right:24px;top:22px;background:#ffffff22;border:0;color:#fff;font-size:18px;border-radius:8px;width:36px;height:36px;cursor:pointer}
main{max-width:1180px;margin:0 auto;padding:22px}nav{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line);
padding:8px 22px;display:flex;gap:6px;flex-wrap:wrap}nav a{padding:4px 10px;border-radius:99px;text-decoration:none;color:var(--ink);
border:1px solid var(--line);font-size:13px}nav a:hover{border-color:var(--acc)}nav a i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:0 0 16px}
.card h3{margin:0 0 10px;font-size:15px}.muted{color:var(--muted)}.small{font-size:12px;font-weight:400}.r{text-align:right}.b{font-weight:700}
.hero{display:grid;grid-template-columns:230px 1fr;gap:16px}.score{text-align:center}.grade{font-weight:700;font-size:17px}
.kgrid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.kgrid .card{margin:0}.k{border-left:4px solid var(--acc)}
.kt{color:var(--muted);font-size:12px}.kbig{font-size:28px;font-weight:700}.delta{font-size:12px;font-weight:700}
.tip{background:linear-gradient(90deg,#eef2ff,#f5f3ff);border-color:#c7d2fe}.dark .tip{background:#1e1b4b;border-color:#312e81}
.ring-num{font-weight:700;fill:var(--ink)}.ring-sub{fill:var(--muted)}
table{border-collapse:collapse;width:100%}.rank td,.rank th{padding:8px;border-bottom:1px solid var(--line);text-align:left}
.rank th{font-size:12px;color:var(--muted);background:var(--soft)}.rank tr:not(:first-child){cursor:pointer}.rank tr:hover td{background:var(--soft)}
.sbar{display:inline-block;width:90px;height:7px;background:var(--track);border-radius:4px;margin-right:8px;vertical-align:middle}
.sbar i{display:block;height:100%;border-radius:4px}.pill{border:1px solid var(--c);color:var(--c);border-radius:99px;padding:2px 10px;
font-size:12px;font-weight:700;background:color-mix(in srgb,var(--c) 12%,transparent)}
.cal{width:auto}.cal th{font-size:11px;color:var(--muted);font-weight:400;padding:2px}.cal th.r{padding-right:10px;color:var(--ink);white-space:nowrap}
.cal th.we{color:#dc2626;font-weight:700}.cal td{padding:2px}.cal td i{display:block;width:22px;height:18px;border-radius:4px}.scroll{overflow-x:auto}
.device{margin-top:34px;scroll-margin-top:60px}.dev-head{display:flex;justify-content:space-between;align-items:center;border-top:6px solid var(--gc);
background:var(--card);border-radius:14px;padding:14px 18px;margin-bottom:16px;border-left:1px solid var(--line);border-right:1px solid var(--line)}
.dev-head h2{margin:0;font-size:26px}.tag{display:inline-block;margin:6px 6px 0 0;padding:1px 9px;border-radius:99px;border:1px solid var(--line);font-size:12px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin-bottom:16px}.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.kv{font-size:21px;font-weight:700}.ks{font-size:11px;color:var(--muted)}
.summary{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--gc);border-radius:12px;padding:12px 16px;margin-bottom:16px}
.summary p{margin:4px 0}.summary b{color:var(--acc)}.two{display:grid;grid-template-columns:3fr 2fr;gap:16px}
.inc td{padding:5px 6px;border-bottom:1px solid var(--line)}.bar{display:inline-block;width:4px;height:14px;border-radius:2px;margin-right:8px;vertical-align:middle}
.facts{list-style:none;padding:0;margin:0}.facts li{display:flex;gap:10px;padding:5px 0}.ok{color:#16a34a}
.strip{position:relative;height:16px;background:var(--track);border-radius:5px;overflow:hidden}.strip i{position:absolute;top:0;bottom:0}
.heat{width:auto}.heat td{width:26px;height:16px;border:1px solid var(--card)}.heat td.na{background:var(--soft)}
.heat th{font-size:11px;color:var(--muted);font-weight:400;padding:0 4px}.legend{display:flex;gap:8px;align-items:center;justify-content:flex-end;font-size:12px;color:var(--muted);margin-top:6px}
.legend i{display:inline-block;width:160px;height:8px;border-radius:4px}
.charts{display:grid;grid-template-columns:1fr 1fr;gap:14px}.ch{position:relative;border:1px solid var(--line);border-radius:10px;padding:8px 10px}
.ch .t{font-weight:700;font-size:13px}.ch .s{float:right;font-size:12px;color:var(--muted)}.ch canvas{width:100%;height:170px;display:block;cursor:crosshair}
.tt{position:fixed;pointer-events:none;background:#0f172aee;color:#fff;padding:5px 9px;border-radius:7px;font-size:12px;display:none;z-index:10;white-space:nowrap}
.ev td{padding:4px 8px;border-bottom:1px solid var(--line);vertical-align:top}.nowrap{white-space:nowrap}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px}summary{cursor:pointer;list-style:none}summary h3{display:inline}
details[open] summary{margin-bottom:8px}footer{text-align:center;color:var(--muted);font-size:12px;padding:30px}
@media(max-width:800px){.hero,.two,.charts{grid-template-columns:1fr}.kpis{grid-template-columns:repeat(2,1fr)}}
@media print{nav,#theme{display:none}.device{break-before:page}body{background:#fff}}
"""

JS = r"""
const D=JSON.parse(document.getElementById('data').textContent),tt=document.getElementById('tt');
const css=n=>getComputedStyle(document.body).getPropertyValue(n).trim();
const num=(v,d)=>v==null?'—':v.toFixed(d).replace('.',D.comma?',':'.');
const fmtT=(t,s)=>{const x=new Date(t),p=n=>String(n).padStart(2,'0');return (s>1.5*864e5?p(x.getDate())+'.'+p(x.getMonth()+1)+' ':'')+p(x.getHours())+':'+p(x.getMinutes())};
function chart(host,dev,c){
 const box=document.createElement('div');box.className='ch';
 const vals=c.pts.filter(p=>p[1]!=null).map(p=>p[1]);
 const avg=c.avg!=null?c.avg:vals.reduce((a,b)=>a+b,0)/Math.max(1,vals.length);
 box.innerHTML=`<span class="s">${D.L.avg} ${num(avg,c.d)}</span><div class="t" style="color:${c.color}">${c.name}${c.unit?', '+c.unit:''}</div><canvas></canvas>`;
 host.appendChild(box);const cv=box.querySelector('canvas');let v0=dev.t0,v1=dev.t1,drag=null,hover=null;
 function draw(){const r=cv.getBoundingClientRect(),dpr=window.devicePixelRatio||1;cv.width=r.width*dpr;cv.height=r.height*dpr;
  const g=cv.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);const W=r.width,H=r.height,L=42,R=8,T=8,B=20,pw=W-L-R,ph=H-T-B;
  const pts=c.pts.filter(p=>p[0]>=v0&&p[0]<=v1);const vs=pts.filter(p=>p[1]!=null).map(p=>p[1]);
  let lo=Math.min(...vs),hi=Math.max(...vs);if(c.fixed){[lo,hi]=c.fixed}else{if(!vs.length){lo=0;hi=1}
   if(c.th[0]!=null&&c.th[1]!=null&&hi>=c.th[0]*.85)hi=Math.max(hi,c.th[1]*1.02);const pad=(hi-lo)*.15||Math.max(1,Math.abs(hi)*.1);lo=lo>=0?Math.max(0,lo-pad):lo-pad;hi+=pad}
  const X=t=>L+(t-v0)/(v1-v0)*pw,Y=v=>T+ph-(v-lo)/(hi-lo||1)*ph;g.font='11px system-ui,sans-serif';
  g.strokeStyle=css('--line');g.fillStyle=css('--muted');g.lineWidth=1;
  for(let i=0;i<4;i++){const v=lo+(hi-lo)*i/3,y=Y(v);g.beginPath();g.moveTo(L,y);g.lineTo(W-R,y);g.stroke();g.textAlign='right';g.fillText(num(v,hi-lo>20?0:hi-lo>2?1:2),L-5,y+4)}
  for(let i=0;i<4;i++){const t=v0+(v1-v0)*i/3;g.textAlign=i==0?'left':i==3?'right':'center';g.fillText(fmtT(t,v1-v0),X(t),H-5)}
  g.fillStyle=css('--track');for(const [a,b] of dev.off){const xa=Math.max(L,X(a)),xb=Math.min(W-R,X(b));if(xb>xa)g.fillRect(xa,T,Math.max(1,xb-xa),ph)}
  [[c.th[0],'#d97706'],[c.th[1],'#dc2626']].forEach(([v,col])=>{if(v!=null&&v>=lo&&v<=hi){g.setLineDash([4,3]);g.strokeStyle=col;g.beginPath();g.moveTo(L,Y(v));g.lineTo(W-R,Y(v));g.stroke();g.setLineDash([])}});
  g.save();g.beginPath();g.rect(L,T-2,pw,ph+4);g.clip();let seg=[];const segs=[];for(const p of pts){if(p[1]==null){if(seg.length)segs.push(seg);seg=[]}else seg.push(p)}if(seg.length)segs.push(seg);
  for(const s of segs){g.beginPath();s.forEach((p,i)=>i?g.lineTo(X(p[0]),Y(p[1])):g.moveTo(X(p[0]),Y(p[1])));
   if(s.length==1){g.fillStyle=c.color;g.fillRect(X(s[0][0])-1.5,Y(s[0][1])-1.5,3,3);continue}
   g.strokeStyle=c.color;g.lineWidth=1.6;g.stroke();g.lineTo(X(s[s.length-1][0]),T+ph);g.lineTo(X(s[0][0]),T+ph);g.closePath();g.fillStyle=c.color+'26';g.fill()}
  g.restore();
  if(vs.length){const mx=pts.reduce((a,p)=>p[1]!=null&&(a==null||p[1]>a[1])?p:a,null);g.fillStyle=c.color;g.beginPath();g.arc(X(mx[0]),Y(mx[1]),3,0,7);g.fill();
   g.textAlign='center';g.font='bold 11px system-ui,sans-serif';g.fillText(D.L.max+' '+num(mx[1],c.d),Math.min(Math.max(X(mx[0]),L+40),W-R-40),Math.max(T+10,Y(mx[1])-7))}
  if(drag&&drag.x1!=null){g.fillStyle='rgba(79,70,229,.15)';g.fillRect(Math.min(drag.x0,drag.x1),T,Math.abs(drag.x1-drag.x0),ph)}
  if(hover){g.strokeStyle=css('--muted');g.lineWidth=.7;g.beginPath();g.moveTo(hover.x,T);g.lineTo(hover.x,T+ph);g.stroke();
   if(hover.p&&hover.p[1]!=null){g.fillStyle=c.color;g.beginPath();g.arc(X(hover.p[0]),Y(hover.p[1]),4,0,7);g.fill()}}
  cv._m={L,pw,X,pts};}
 const tAt=x=>v0+(x-cv._m.L)/cv._m.pw*(v1-v0);
 cv.addEventListener('mousemove',e=>{const r=cv.getBoundingClientRect(),x=e.clientX-r.left;if(drag){drag.x1=x}
  const t=tAt(x);let best=null;for(const p of cv._m.pts){if(best==null||Math.abs(p[0]-t)<Math.abs(best[0]-t))best=p}
  hover={x,p:best};draw();if(best){tt.style.display='block';tt.style.left=(e.clientX+14)+'px';tt.style.top=(e.clientY-10)+'px';
  tt.innerHTML=`<b>${fmtT(best[0],2e9)}</b><br>${c.name}: ${best[1]==null?D.L.off:num(best[1],c.d)+(c.unit?' '+c.unit:'')}`}});
 cv.addEventListener('mouseleave',()=>{hover=null;drag=null;tt.style.display='none';draw()});
 cv.addEventListener('mousedown',e=>{const r=cv.getBoundingClientRect();drag={x0:e.clientX-r.left,x1:null}});
 cv.addEventListener('mouseup',()=>{if(drag&&drag.x1!=null&&Math.abs(drag.x1-drag.x0)>6){const a=tAt(Math.min(drag.x0,drag.x1)),b=tAt(Math.max(drag.x0,drag.x1));v0=a;v1=b}drag=null;draw()});
 cv.addEventListener('dblclick',()=>{v0=dev.t0;v1=dev.t1;draw()});
 new ResizeObserver(draw).observe(cv);draw();box._draw=draw}
document.querySelectorAll('.charts').forEach(h=>{const dev=D.devices[+h.dataset.dev];dev.charts.forEach(c=>chart(h,dev,c))});
const th=document.getElementById('theme');if(localStorage.getItem('edt-dark')==='1')document.body.classList.add('dark');
th.onclick=()=>{document.body.classList.toggle('dark');localStorage.setItem('edt-dark',document.body.classList.contains('dark')?'1':'0');
 document.querySelectorAll('.ch').forEach(b=>b._draw&&b._draw())};
"""


def export_html(reports, path, opts=None, progress=None):
    from core import i18n
    opts = opts or {}
    for r in reports:
        if not r.analysis:
            r.analysis = ra.analyze(r)
    fl = ra.fleet(reports)
    data = {"comma": i18n.LANG != "en", "L": {"avg": _T("сер"), "max": _T("макс"), "off": _T("недоступний")}, "devices": []}
    nav = []
    for i, r in enumerate(reports):
        charts = _chart_data(r) if opts.get("charts", True) else []
        data["devices"].append({"t0": int(r.t0 * 1000), "t1": int(r.t1 * 1000), "charts": charts,
                                "off": [[int(a * 1000), int(b * 1000)] for a, b in mr.offline_bands(r.rows, r.t1)]})
        nav.append(f'<a href="#dev{i}"><i style="background:{r.analysis.get("grade_color")}"></i>{_e(r.device)}</a>')
    body = [_cover(reports, fl), "</main>", f'<nav><a href="#">▲ {_e(_T("Огляд"))}</a>{"".join(nav)}</nav><main>']
    for i, r in enumerate(reports):
        if not opts.get("events", True):
            r = mr.DeviceReport(r.device, r.t0, r.t1, r.rows, [], r.stats, r.meta, r.buckets, r.bucket_sec, r.prev, r.analysis)
        body.append(_device(r, i))
        if progress:
            progress(30 + int((i + 1) * 65 / max(1, len(reports))), f"HTML: {r.device}")
    lang = "en" if i18n.LANG == "en" else "uk"
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    doc = (f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>{_e(_T("Звіт стану пристроїв"))}</title><style>{CSS}</style></head><body>{"".join(body)}</main>'
           f'<footer>Embedded Dev Toolkit · {_e(mr.fmt_dt(time.time()))}</footer><div class="tt" id="tt"></div>'
           f'<script type="application/json" id="data">{payload}</script>'
           f'<script>{JS}</script></body></html>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    if progress:
        progress(100, _T("HTML збережено"))
    return path
