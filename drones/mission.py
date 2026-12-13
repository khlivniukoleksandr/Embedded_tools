"""План польоту: місія, геозона, точки збору — у форматі, яким оперує MavSession (command, frame, lat, lon, alt, p),
плюс читання й запис файлів QGC WPL 110 (*.waypoints, Mission Planner / QGC)."""
from core.i18n import _T, _TF

from serial_tools.protocols.mavlink import defs, enum_name

MISSION, FENCE, RALLY = 0, 1, 2
WAYPOINT, TAKEOFF, LAND, RTL, LOITER_TIME = 16, 22, 21, 20, 19
FENCE_INCL, FENCE_EXCL, RALLY_PT = 5001, 5002, 5100
FRAME_GLOBAL, FRAME_REL = 0, 3

# команди, які пропонує редактор (решта зберігаються як є)
EDIT_CMDS = [WAYPOINT, TAKEOFF, LOITER_TIME, LAND, RTL, 17, 177, 178, 183, 206]


def cmd_name(c):
    return enum_name("MAV_CMD", c) or str(c)


def cmd_id(name):
    """«NAV_WAYPOINT» або «16» → 16."""
    name = str(name).strip()
    if name.isdigit():
        return int(name)
    for c, n in (defs()["enums"].get("MAV_CMD") or {}).items():
        if n == name:
            return int(c)
    raise ValueError(_TF("невідома команда MAVLink: {0}", name))


def has_position(cmd):
    return cmd not in (RTL, 177, 178, 183, 206)


def item(cmd, lat=0.0, lon=0.0, alt=0.0, p=None, frame=FRAME_REL):
    return {"command": int(cmd), "cmd": cmd_name(cmd), "frame": frame, "lat": float(lat), "lon": float(lon),
            "alt": float(alt), "p": list((p or []) + [0, 0, 0, 0])[:4]}


def fence_items(poly):
    """Полігон (lat, lon) → елементи геозони: у кожної вершини param1 = кількість вершин."""
    return [item(FENCE_INCL, a, b, 0, [len(poly)], FRAME_GLOBAL) for a, b in poly]


def rally_items(pts, alt=30.0):
    return [item(RALLY_PT, a, b, alt) for a, b in pts]


def parse_wpl(text):
    """QGC WPL 110 → (home або None, елементи місії). Рядок 0 у файлі — дім (як у Mission Planner)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("QGC WPL"):
        raise ValueError(_T("це не файл QGC WPL (перший рядок має бути «QGC WPL 110»)"))
    home, items = None, []
    for n, ln in enumerate(lines[1:], 2):
        parts = ln.replace(",", "\t").split()
        if len(parts) < 12:
            raise ValueError(_TF("рядок {0}: очікується 12 полів, а не {1}", n, len(parts)))
        seq, _cur, frame, cmd = (int(float(x)) for x in parts[:4])
        p = [float(x) for x in parts[4:8]]
        lat, lon, alt = (float(x) for x in parts[8:11])
        it = item(cmd, lat, lon, alt, p, frame)
        if seq == 0 and not items and home is None:
            home = it
            home["home"] = True
        else:
            items.append(it)
    return home, items


def format_wpl(items, home=None):
    rows = []
    allit = ([home] if home else [item(WAYPOINT, 0, 0, 0, frame=FRAME_GLOBAL)]) + [x for x in items if not x.get("home")]
    for k, it in enumerate(allit):
        p = (list(it.get("p", [])) + [0, 0, 0, 0])[:4]
        rows.append(f"{k}\t{1 if k == 0 else 0}\t{it.get('frame', FRAME_REL)}\t{it['command']}\t"
                    + "\t".join(f"{float(x):.8g}" for x in p)
                    + f"\t{it.get('lat', 0):.7f}\t{it.get('lon', 0):.7f}\t{it.get('alt', 0):.2f}\t1")
    return "QGC WPL 110\n" + "\n".join(rows) + "\n"


def check(items, kind):
    """Прості перевірки перед записом → список попереджень."""
    warn = []
    if kind == MISSION:
        nav = [x for x in items if not x.get("home")]
        if nav and nav[0]["command"] != TAKEOFF:
            warn.append(_T("місія не починається зі зльоту (NAV_TAKEOFF) — для коптера в AUTO це обов'язково"))
        for k, x in enumerate(nav, 1):
            if has_position(x["command"]) and x["command"] != TAKEOFF and not (x["lat"] or x["lon"]):
                warn.append(_TF("елемент {0} ({1}) без координат", k, cmd_name(x["command"])))
            if x["command"] in (WAYPOINT, TAKEOFF) and x["alt"] <= 0:
                warn.append(_TF("елемент {0}: висота {1} м", k, x["alt"]))
    elif kind == FENCE and 0 < len(items) < 3:
        warn.append(_T("полігон геозони має мати щонайменше 3 вершини"))
    return warn
