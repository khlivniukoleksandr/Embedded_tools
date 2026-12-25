"""Визначення можливостей хоста одним пробним скриптом + стан rfkill.

Запускати БЕЗ sudo: sudo скидає SSH_CONNECTION, і інтерфейс сесії визначити не вдасться.
    code, out = run(PROBE_CMD, False);  caps = parse_probe(out)
Probe треба ПОВТОРЮВАТИ перед класифікацією кожної операції (safe.risk): active_conns і маршрути застарівають
одразу після змін."""
from __future__ import annotations

import re

from .models import Capabilities, RfkillState, Route, sh_c, split_terse, strip_ansi
from .wpa import WPA_CONF_FIND

_PROBE = r"""export LC_ALL=C
echo "uid=$(id -u 2>/dev/null)"
for t in nmcli wpa_cli iw iwctl rfkill bluetoothctl ip busctl gdbus systemd-run sudo; do
  if command -v "$t" >/dev/null 2>&1; then echo "has:$t=1"; else echo "has:$t=0"; fi
done
if command -v nmcli >/dev/null 2>&1; then
  if nmcli -t general status >/dev/null 2>&1; then echo "nm=1"; else echo "nm=0"; fi
  echo "nmver=$(nmcli -v 2>/dev/null | sed -n 's/.*version \([0-9][0-9.]*\).*/\1/p' | head -n 1)"
  nmcli --colors no -t -e yes -f DEVICE,UUID con show --active 2>/dev/null | sed 's/^/act:/'
fi
if command -v wpa_cli >/dev/null 2>&1; then
  wif=
  for f in /var/run/wpa_supplicant/* /run/wpa_supplicant/*; do
    [ -S "$f" ] || continue
    n=${f##*/}
    case $n in p2p-dev-*) continue ;; esac
    wif=$n; break
  done
  echo "wpaif=$wif"
  if [ -n "$wif" ] && wpa_cli -i "$wif" status 2>&1 | grep -q '^wpa_state='; then echo "wpa=1"; else echo "wpa=0"; fi
""" + WPA_CONF_FIND + r"""  echo "wpaconf=$wpaconf"
  if [ -n "$wpaconf" ] && grep -q '^update_config=1' "$wpaconf" 2>/dev/null; then echo "wpaupd=1"; fi
fi
if command -v bluetoothctl >/dev/null 2>&1; then
  if pidof bluetoothd >/dev/null 2>&1 || pgrep -x bluetoothd >/dev/null 2>&1; then echo "btd=1"; else echo "btd=0"; fi
  if bluetoothctl list 2>/dev/null | grep -q '^Controller'; then echo "btad=1"; else echo "btad=0"; fi
fi
for f in /sys/class/net/*; do
  if [ -d "$f/wireless" ] || [ -e "$f/phy80211" ]; then echo "wifi:${f##*/}"; fi
done
srv=; cli=
if [ -n "${SSH_CONNECTION:-}" ]; then
  echo "ssh=1"
  set -- $SSH_CONNECTION
  cli=$1; srv=$3
  case $cli in *[!0-9a-fA-F.:]*) cli= ;; esac
  case $srv in *[!0-9a-fA-F.:]*) srv= ;; esac
fi
echo "srv=$srv"
echo "cli=$cli"
if command -v ip >/dev/null 2>&1; then
  sif=
  rg=
  if [ -n "$cli" ]; then rg=$(ip route get "$cli" 2>/dev/null | head -n 1); fi
  if [ -n "$srv" ]; then
    sif=$(ip -o addr 2>/dev/null | awk -v s="$srv" '{split($4,a,"/"); if (a[1]==s) {print $2; exit}}')
  fi
  if [ -z "$sif" ] && [ -n "$rg" ]; then
    sif=$(echo "$rg" | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1)
  fi
  echo "sif=$sif"
  case $rg in *" via "*) echo "sifrouted=1" ;; esac
  if [ -n "$sif" ]; then
    if [ -d "/sys/class/net/$sif/wireless" ] || [ -e "/sys/class/net/$sif/phy80211" ]; then echo "sifwifi=1"; fi
    if [ ! -e "/sys/class/net/$sif/device" ]; then echo "sifvirt=1"; fi
  fi
  ip -4 route show default 2>/dev/null | sed 's/^/route:/'
fi
"""

#: Команда для runner (needs_sudo=False)
PROBE_CMD = sh_c(_PROBE)


def _parse_route(line: str) -> Route | None:
    t = line.split()
    if "dev" not in t:
        return None
    dev = t[t.index("dev") + 1] if t.index("dev") + 1 < len(t) else ""
    gw = t[t.index("via") + 1] if "via" in t and t.index("via") + 1 < len(t) else ""
    metric: int | None = None
    if "metric" in t and t.index("metric") + 1 < len(t):
        try:
            metric = int(t[t.index("metric") + 1])
        except ValueError:
            metric = None
    return Route(dev=dev, gateway=gw, metric=metric) if dev else None


_HAS_ATTR = {"nmcli": "has_nmcli", "wpa_cli": "has_wpa_cli", "iw": "has_iw", "iwctl": "has_iwctl",
             "rfkill": "has_rfkill", "bluetoothctl": "has_bluetoothctl", "ip": "has_ip", "busctl": "has_busctl",
             "gdbus": "has_gdbus", "systemd-run": "has_systemd_run", "sudo": "has_sudo"}
_FLAG_ATTR = {"nm": "nm_running", "wpa": "wpa_usable", "btd": "bluetoothd_running", "btad": "bt_adapter",
              "ssh": "via_ssh", "sifwifi": "session_is_wifi", "sifvirt": "session_virtual",
              "sifrouted": "session_routed", "wpaupd": "wpa_update_config"}
_STR_ATTR = {"srv": "session_server_ip", "cli": "session_client_ip", "sif": "session_iface",
             "wpaif": "wpa_iface", "wpaconf": "wpa_conf"}


def parse_probe(out: str) -> Capabilities:
    """Розбирає вивід PROBE_CMD у Capabilities (невідомі рядки ігноруються)."""
    c = Capabilities()
    for raw in strip_ansi(out).splitlines():
        line = raw.strip()
        if line.startswith("has:") and "=" in line:
            k, v = line[4:].split("=", 1)
            if k in _HAS_ATTR:
                setattr(c, _HAS_ATTR[k], v == "1")
        elif line.startswith("act:"):
            parts = split_terse(line[4:])
            if len(parts) >= 2 and parts[0] and parts[1] and parts[0] != "lo":
                c.active_conns[parts[0]] = parts[1]
        elif line.startswith("route:"):
            r = _parse_route(line[6:])
            if r:
                c.default_routes.append(r)
        elif line.startswith("wifi:"):
            c.wifi_devices.append(line[5:])
        elif "=" in line:
            k, v = line.split("=", 1)
            if k in _FLAG_ATTR:
                setattr(c, _FLAG_ATTR[k], v == "1")
            elif k in _STR_ATTR:
                setattr(c, _STR_ATTR[k], v)
            elif k == "uid" and v.isdigit():
                c.uid = int(v)
            elif k == "nmver" and re.fullmatch(r"\d+(\.\d+)*", v):
                c.nm_version = tuple(int(x) for x in v.split("."))
    return c


# ---------------------------------------------------------------- rfkill

def build_rfkill() -> str:
    return "LC_ALL=C rfkill list"


def parse_rfkill(out: str) -> dict[str, RfkillState]:
    """`rfkill list` → {'wlan': RfkillState, 'bluetooth': RfkillState} (якщо кілька пристроїв — блокування OR)."""
    res: dict[str, RfkillState] = {}
    kind = ""
    soft = hard = False
    for raw in strip_ansi(out).splitlines() + ["0: end: end"]:
        m = re.match(r"^\d+:\s*[^:]+:\s*(.+)$", raw.strip())
        if m:
            if kind:
                prev = res.get(kind, RfkillState())
                res[kind] = RfkillState(prev.soft or soft, prev.hard or hard)
            t = m.group(1).strip().lower()
            kind = "wlan" if "wireless lan" in t else "bluetooth" if "bluetooth" in t else ""
            soft = hard = False
        elif raw.strip().lower().startswith("soft blocked:"):
            soft = raw.split(":", 1)[1].strip() == "yes"
        elif raw.strip().lower().startswith("hard blocked:"):
            hard = raw.split(":", 1)[1].strip() == "yes"
    return res
