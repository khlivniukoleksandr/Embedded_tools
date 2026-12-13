"""Розширений збір метрик (1.4): мережа й диск (швидкості з лічильників), перезавантаження (за аптаймом), помилки
журналу, власні метрики профілю, стан вибраних сервісів systemd і контейнерів Docker, пороги для кожного пристрою.

Усе додається до однієї SSH-команди опитування — жодних додаткових з'єднань."""
from core.i18n import _T, _TF
import json
import re
import shlex

# пороги за замовчуванням: (увага, проблема); None — без порогу
DEFAULT_THRESHOLDS = {"temp": (70.0, 80.0), "mem": (80.0, 90.0), "disk": (80.0, 90.0), "ping": (150.0, 400.0),
                      "load": (None, None)}
THRESHOLD_KEYS = ("temp", "mem", "disk", "ping", "load")

# віртуальні інтерфейси (Docker, мости, VPN-тунелі всередині) двічі рахували б той самий трафік
_NET = ("awk 'NR>2{n=$0; sub(/:.*/, \"\", n); gsub(/ /, \"\", n); "
        "if (n ~ /^(lo|veth|docker|br-|virbr|cni|flannel)/) next; d=$0; sub(/^[^:]*:/, \"\", d); split(d, a, \" \"); "
        "rx+=a[1]; tx+=a[9]} END{printf \"%.0f %.0f\", rx, tx}' /proc/net/dev")
# лише цілі диски (без розділів), сектори по 512 байт
_DISK = ("awk '$3 ~ /^(sd[a-z]+|mmcblk[0-9]+|nvme[0-9]+n[0-9]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+)$/ "
         "{r+=$6; w+=$10} END{printf \"%.0f %.0f\", r*512, w*512}' /proc/diskstats")
# число, що не є частиною ідентифікатора (co2=512 → 512, sda1 / eth0 пропускаються; temp=48.3'C → 48.3)
_NUM = re.compile(r"(?<![A-Za-z_\d.])[-+]?\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?")


def thresholds_for(profile):
    """Пороги профілю поверх стандартних → {"temp": (увага, проблема), …}."""
    out = dict(DEFAULT_THRESHOLDS)
    for k, v in ((profile or {}).get("thresholds") or {}).items():
        if k in out and isinstance(v, (list, tuple)) and len(v) == 2:
            out[k] = tuple(None if x in (None, "") else float(x) for x in v)
    return out


def custom_defs(profile):
    """[{"name", "cmd", "unit", "warn", "crit"}] — лише заповнені."""
    out = []
    for d in (profile or {}).get("custom_metrics") or []:
        if isinstance(d, dict) and str(d.get("name", "")).strip() and str(d.get("cmd", "")).strip():
            out.append({"name": str(d["name"]).strip(), "cmd": str(d["cmd"]).strip(), "unit": str(d.get("unit", "")).strip(),
                        "warn": _f(d.get("warn")), "crit": _f(d.get("crit"))})
    return out


def _f(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _names(profile, key):
    return [n.strip() for n in (profile or {}).get(key) or [] if isinstance(n, str) and n.strip()]


def build_cmd(base_cmd, profile, interval=60):
    """Команда опитування: базова + розширена частина для профілю."""
    parts = [base_cmd,
             f"echo NET=$({_NET} 2>/dev/null)",
             f"echo IO=$({_DISK} 2>/dev/null)",
             f"command -v journalctl >/dev/null 2>&1 && echo J=$(journalctl -p 3 -q --no-pager --since -{int(interval)}s "
             f"2>/dev/null | wc -l)"]
    for i, d in enumerate(custom_defs(profile)):
        parts.append(f"echo X{i}=$( ( {d['cmd']} ) 2>/dev/null | head -n 1)")
    for i, n in enumerate(_names(profile, "watch_services")):
        parts.append(f"echo S{i}=$(systemctl is-active {shlex.quote(n)} 2>/dev/null)")
    for i, n in enumerate(_names(profile, "watch_containers")):
        parts.append(f"echo K{i}=$(docker inspect -f '{{{{.State.Status}}}}' {shlex.quote(n)} 2>/dev/null)")
    return "; ".join(parts) + "; true"


def parse_extra(vals, profile):
    """Ключі відповіді → {"net": (rx, tx) | None, "io": (r, w) | None, "jerr", "custom": {…}, "services": {…},
    "containers": {…}}."""
    out = {"net": _pair(vals.get("NET")), "io": _pair(vals.get("IO")), "jerr": None, "custom": {}, "services": {},
           "containers": {}}
    j = vals.get("J")
    if j not in (None, ""):
        try:
            out["jerr"] = int(j)
        except ValueError:
            pass
    for i, d in enumerate(custom_defs(profile)):
        m = _NUM.search(vals.get(f"X{i}", "") or "")
        if m:
            out["custom"][d["name"]] = float(m.group(0).replace(",", "."))
    for i, n in enumerate(_names(profile, "watch_services")):
        out["services"][n] = (vals.get(f"S{i}") or "unknown").strip() or "unknown"
    for i, n in enumerate(_names(profile, "watch_containers")):
        out["containers"][n] = (vals.get(f"K{i}") or "").strip() or "missing"
    return out


def _pair(text):
    try:
        a, b = str(text).split()
        return float(a), float(b)
    except (ValueError, AttributeError):
        return None


class RateTracker:
    """Лічильники → швидкості (байт/с) і виявлення перезавантажень за моментом старту системи (ts − uptime)."""

    def __init__(self):
        self.prev = {}          # пристрій → {"ts", "net", "io", "boot"}

    def seed(self, device, ts, uptime):
        """Останній збережений вимір (з бази) — щоб помітити перезавантаження, яке сталося, поки програма була закрита."""
        if uptime is not None and device not in self.prev:
            self.prev[device] = {"ts": ts, "net": None, "io": None, "boot": ts - uptime}

    def update(self, device, ts, uptime, net, io):
        """→ (rates {"net_rx", "net_tx", "disk_r", "disk_w"}, reboot_at або None)."""
        p = self.prev.get(device)
        boot = ts - uptime if uptime is not None else None
        rates = {"net_rx": None, "net_tx": None, "disk_r": None, "disk_w": None}
        reboot = None
        if p:
            if boot is not None and p.get("boot") is not None and boot - p["boot"] > 120:
                reboot = boot
            dt = ts - p["ts"]
            if reboot is None and dt > 0:
                for (k1, k2), cur, old in ((("net_rx", "net_tx"), net, p.get("net")), (("disk_r", "disk_w"), io, p.get("io"))):
                    if cur and old and cur[0] >= old[0] and cur[1] >= old[1]:
                        rates[k1] = (cur[0] - old[0]) / dt
                        rates[k2] = (cur[1] - old[1]) / dt
        self.prev[device] = {"ts": ts, "net": net, "io": io, "boot": boot if boot is not None else (p or {}).get("boot")}
        return rates, reboot


def custom_json(custom):
    return json.dumps(custom, ensure_ascii=False, separators=(",", ":")) if custom else None


def custom_alerts(name, profile, custom):
    """{ключ: (активна, текст, заголовок)} для власних метрик із порогами."""
    out = {}
    for d in custom_defs(profile):
        v = custom.get(d["name"])
        lim = d["crit"] if d["crit"] is not None else d["warn"]
        if lim is None:
            continue
        unit = f" {d['unit']}" if d["unit"] else ""
        out["x:" + d["name"]] = (v is not None and v >= lim,
                                 _TF("📏 {0}: {1} = {2:g}{3} (поріг {4:g}{3})", name, d["name"], v or 0, unit, lim),
                                 _TF("Метрика «{0}»", d["name"]))
    return out


SERVICE_OK = {"active", "activating", "reloading"}
CONTAINER_OK = {"running"}


def watch_text(name, kind, unit, state):
    if kind == "service":
        return _TF("⚙ {0}: сервіс {1} — {2}", name, unit, state)
    return _TF("🐳 {0}: контейнер {1} — {2}", name, unit, state)
