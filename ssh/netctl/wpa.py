"""wpa_cli — запасний варіант для плат без NetworkManager (Buildroot, Luckfox тощо).

Усі будівники вимагають `ifname` (інтерфейс із Capabilities.wpa_iface): без -i wpa_cli може вибрати p2p-dev-*.
Обмеження: немає пріоритетів інтерфейсів і Ethernet-налаштувань (це робить NM); IP/DHCP лишається на
системі (udhcpc/dhcpcd). Зміни зберігаються `save_config` (потрібен update_config=1 у wpa_supplicant.conf —
див. Capabilities.wpa_update_config). Пароль/PSK передаються через stdin (див. models.Cmd)."""
from __future__ import annotations

import hashlib
import re

from core.i18n import _T, _TF

from .models import (
    Cmd,
    Result,
    WifiAP,
    WpaNetwork,
    check_ifname,
    check_ssid,
    check_wifi_password,
    last_line,
    scrub,
    sh_c,
    stdin_abort,
    strip_ansi,
    to_int,
)

#: Фрагмент sh: визначає шлях до конфігу працюючого wpa_supplicant (-c у cmdline), інакше типові місця → $wpaconf
WPA_CONF_FIND = r"""wpaconf=
for p in $(pidof wpa_supplicant 2>/dev/null); do
  c=$(tr '\0' '\n' </proc/$p/cmdline 2>/dev/null | sed -n '/^-c$/{n;p;}; s/^-c\(..*\)/\1/p' | head -n 1)
  if [ -n "$c" ] && [ -f "$c" ]; then wpaconf=$c; break; fi
done
if [ -z "$wpaconf" ]; then
  for p in /etc/wpa_supplicant/wpa_supplicant.conf /etc/wpa_supplicant.conf; do
    if [ -f "$p" ]; then wpaconf=$p; break; fi
  done
fi
"""


def _w(ifname: str) -> str:
    return f"wpa_cli -i {check_ifname(ifname)}"


def build_conf_path() -> str:
    """Команда, що друкує шлях до конфігу wpa_supplicant (порожньо — не знайдено)."""
    return sh_c(WPA_CONF_FIND + 'echo "$wpaconf"')


def parse_conf_path(out: str) -> str:
    return last_line(out)


def build_status(ifname: str) -> str:
    return f"LC_ALL=C {_w(ifname)} status"


def parse_status(out: str) -> dict[str, str]:
    """key=value → dict (wpa_state, ssid, ip_address, bssid …)."""
    d: dict[str, str] = {}
    for line in strip_ansi(out).splitlines():
        k, sep, v = line.partition("=")
        if sep:
            d[k.strip()] = v.strip()
    return d


def build_signal_poll(ifname: str) -> str:
    return f"LC_ALL=C {_w(ifname)} signal_poll"


def parse_signal_poll(out: str) -> dict[str, int]:
    """RSSI, LINKSPEED, NOISE, FREQUENCY → int (відсутні/нечислові пропускаються)."""
    res: dict[str, int] = {}
    for k, v in parse_status(out).items():
        n = to_int(v)
        if n is not None:
            res[k] = n
    return res


def build_scan(ifname: str) -> str:
    """Запускає скан і через 4 с віддає результати."""
    w = _w(ifname)
    return sh_c(f"LC_ALL=C {w} scan >/dev/null 2>&1; sleep 4; LC_ALL=C {w} scan_results")


def decode_ssid(s: str) -> str:
    """wpa_cli друкує SSID з екрануванням \\xNN, \\\\ та \\" (байти UTF-8)."""
    out = bytearray()
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", s[i + 2:i + 4]):
                out.append(int(s[i + 2:i + 4], 16))
                i += 4
                continue
            out += {"n": b"\n", "t": b"\t"}.get(n, n.encode())
            i += 2
            continue
        out += s[i].encode()
        i += 1
    return out.decode("utf-8", "replace")


def security_from_flags(flags: str) -> str:
    """[WPA2-PSK-CCMP][ESS] → 'WPA2'; '' — відкрита."""
    if "SAE" in flags:
        return "WPA3"
    if "WPA2" in flags or "RSN" in flags:
        return "WPA2"
    if "WPA" in flags:
        return "WPA"
    if "WEP" in flags:
        return "WEP"
    return ""


def parse_scan_results(out: str) -> list[WifiAP]:
    """bssid / frequency / signal level / flags / ssid (табуляції). dBm → 0..100. Дедуплікація за SSID."""
    best: dict[str, WifiAP] = {}
    hidden: list[WifiAP] = []
    for line in strip_ansi(out).splitlines():
        f = line.split("\t")
        if len(f) < 4 or not re.fullmatch(r"[0-9a-fA-F:]{17}", f[0]):
            continue
        dbm = to_int(f[2], -100) or -100
        ap = WifiAP(ssid=decode_ssid(f[4]) if len(f) > 4 else "", bssid=f[0], signal=max(0, min(100, 2 * (dbm + 100))),
                    security=security_from_flags(f[3]), freq_mhz=to_int(f[1]))
        if not ap.ssid:
            ap.hidden = True
            hidden.append(ap)
        elif ap.ssid not in best or ap.signal > best[ap.ssid].signal:
            best[ap.ssid] = ap
    return sorted([*best.values(), *hidden], key=lambda a: (-a.signal, a.ssid))


def build_list_networks(ifname: str) -> str:
    return f"LC_ALL=C {_w(ifname)} list_networks"


def parse_list_networks(out: str) -> list[WpaNetwork]:
    nets: list[WpaNetwork] = []
    for line in strip_ansi(out).splitlines():
        f = line.split("\t")
        if len(f) >= 2 and f[0].strip().isdigit():
            flags = f[3] if len(f) > 3 else ""
            nets.append(WpaNetwork(id=int(f[0]), ssid=decode_ssid(f[1]), bssid=f[2] if len(f) > 2 else "",
                                   current="[CURRENT]" in flags, disabled="[DISABLED]" in flags))
    return nets


def psk_hex(ssid: str, password: str) -> str:
    """Сирий PSK (PBKDF2-SHA1, 4096) — у конфіг не потрапляє відкритий пароль і немає проблем із лапками."""
    return hashlib.pbkdf2_hmac("sha1", password.encode(), ssid.encode(), 4096, 32).hex()


def build_connect(ssid: str, ifname: str, password: str | None = None, hidden: bool = False) -> Cmd:
    """Скрипт (запускати з sudo): add_network → ssid (hex) → psk/key_mgmt NONE → enable/select → save_config.
    PSK (хеш) іде через stdin (Cmd). Друкує «OK» (+ «WARN nosave», якщо save_config не вдався) або
    «FAIL <крок>» (сирітська мережа при цьому видаляється)."""
    check_ssid(ssid)
    pw = check_wifi_password(password)
    w = _w(ifname)
    steps = [f"set_network $id ssid {ssid.encode().hex()}"]
    secrets: tuple[str, ...] = ()
    if pw:
        key = pw if len(pw) == 64 and re.fullmatch(r"[0-9A-Fa-f]{64}", pw) else psk_hex(ssid, pw)
        steps.append('set_network $id psk "$S1"')
        secrets = (key,)
    else:
        steps.append("set_network $id key_mgmt NONE")
    if hidden:
        steps.append("set_network $id scan_ssid 1")
    steps += ["enable_network $id", "select_network $id"]
    body = "\n".join(f"ok {s}" for s in steps)
    script = (f"id=$({w} add_network | tail -n 1)\n"
              "case $id in ''|*[!0-9]*) echo \"FAIL add_network\"; exit 1;; esac\n"
              f"fail() {{ echo \"FAIL $1\"; {w} remove_network $id >/dev/null 2>&1; exit 1; }}\n"
              f"ok() {{ [ \"$({w} \"$@\" | tail -n 1)\" = OK ] || fail \"$1\"; }}\n"
              f"{body}\n"
              f"if [ \"$({w} save_config | tail -n 1)\" = OK ]; then echo OK; else echo WARN nosave; echo OK; fi\n")
    return Cmd(script, secrets)


def build_select(network_id: int, ifname: str) -> str:
    return f"{_w(ifname)} select_network {int(network_id)}"


def build_enable(network_id: int, on: bool, ifname: str) -> str:
    return f"{_w(ifname)} {'enable_network' if on else 'disable_network'} {int(network_id)}"


def build_disconnect(ifname: str) -> str:
    return f"{_w(ifname)} disconnect"


def build_reconnect(ifname: str) -> str:
    return f"{_w(ifname)} reconnect"


def build_remove(network_id: int, ifname: str) -> str:
    return sh_c(f"{_w(ifname)} remove_network {int(network_id)} && {_w(ifname)} save_config")


def parse_result(code: int, out: str, secrets: tuple[str, ...] = ()) -> Result:
    clean = scrub(strip_ansi(out).strip(), secrets)
    last = last_line(clean)
    if stdin_abort(clean):
        return Result(False, _T("Не вдалося передати секрет скрипту (stdin)"), clean)
    if code == 0 and "FAIL" not in clean:
        if "WARN nosave" in clean:
            return Result(True, _T("Підключено, але не збережено (немає update_config=1)"), clean)
        return Result(True, _T("Готово"), clean)
    return Result(False, _TF("Помилка: {0}", last) if last else _TF("Помилка (код {0})", code), clean)
