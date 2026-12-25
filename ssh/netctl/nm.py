"""NetworkManager (nmcli): будівники команд і розбірники виводу.

Схема: cmd = build_*(…) → run_cmd(run, cmd, needs_sudo) → parse_*(out). Читання — без sudo, зміни — з sudo.
Складені команди (кілька `;`) вже загорнуті в sh_c(). Команди з паролями повертають models.Cmd (секрет іде через
stdin, а не в текст команди); в аргументи nmcli пароль потрапляє лише на мить виконання (обмеження nmcli)."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from core.i18n import _T, _TF

from .models import (
    UUID_RE,
    Cmd,
    Ipv4Config,
    NetctlError,
    NmDevice,
    Result,
    Runner,
    SavedConn,
    WifiAP,
    check_ifname,
    check_ipv4_config,
    check_ssid,
    check_uuid,
    check_wifi_password,
    last_line,
    q,
    run_cmd,
    scrub,
    sh_c,
    split_terse,
    stdin_abort,
    strip_ansi,
    to_int,
)

_NM = "LC_ALL=C nmcli --colors no -t -e yes"
HOTSPOT_CON_NAME = "EDT-Hotspot"


def _opt_if(ifname: str | None) -> str:
    return f" ifname {q(check_ifname(ifname))}" if ifname else ""


# ---------------------------------------------------------------- пристрої / радіо

def build_devices() -> str:
    return (f"{_NM} -f GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CONNECTION,GENERAL.HWADDR,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,CAP.SPEED dev show")


def parse_devices(out: str) -> list[NmDevice]:
    """Розбір `dev show` (terse): новий пристрій починається з GENERAL.DEVICE."""
    devs: list[NmDevice] = []
    cur: NmDevice | None = None
    for line in strip_ansi(out).splitlines():
        if ":" not in line:
            continue
        parts = split_terse(line)
        key, val = parts[0], parts[1] if len(parts) > 1 else ""
        base = key.split("[")[0]
        if base == "GENERAL.DEVICE":
            cur = NmDevice(device=val, type="", state="")
            devs.append(cur)
        elif cur is None:
            continue
        elif base == "GENERAL.TYPE":
            cur.type = val
        elif base == "GENERAL.STATE":
            cur.state = val.split("(", 1)[1].rstrip(")") if "(" in val else val
        elif base == "GENERAL.CONNECTION":
            cur.connection = "" if val == "--" else val
        elif base == "GENERAL.HWADDR":
            cur.mac = val
        elif base == "IP4.ADDRESS" and val:
            cur.ip4.append(val)
        elif base == "IP4.GATEWAY":
            cur.gateway = "" if val == "--" else val
        elif base == "IP4.DNS" and val:
            cur.dns.append(val)
        elif base == "CAP.SPEED":
            cur.speed_mbps = to_int(val)
    return devs


def build_radio_get() -> str:
    return "LC_ALL=C nmcli radio wifi"


def parse_radio(out: str) -> bool:
    return last_line(out).lower() == "enabled"


def build_radio_set(on: bool) -> str:
    """Вимкнення — проста команда; увімкнення спершу знімає rfkill-блок (складена команда, потрібен sudo)."""
    if on:
        return sh_c("rfkill unblock wifi; nmcli radio wifi on")
    return "nmcli radio wifi off"


# ---------------------------------------------------------------- Wi-Fi

def build_wifi_scan(ifname: str | None = None) -> str:
    return (f"{_NM} -f IN-USE,SSID,BSSID,SIGNAL,SECURITY,CHAN,FREQ dev wifi list"
            f"{_opt_if(ifname)} --rescan yes")


def parse_wifi_scan(out: str) -> list[WifiAP]:
    """Дедуплікує за SSID (лишається найсильніший; in_use зберігається), приховані (порожній SSID) — окремо за BSSID.
    Результат відсортований за потужністю сигналу (спадання)."""
    best: dict[str, WifiAP] = {}
    hidden: list[WifiAP] = []
    for line in strip_ansi(out).splitlines():
        f = split_terse(line)
        if len(f) < 7:
            continue
        ap = WifiAP(ssid=f[1], bssid=f[2], signal=to_int(f[3], 0) or 0, security="" if f[4] == "--" else f[4],
                    channel=to_int(f[5]), freq_mhz=to_int(f[6]), in_use=f[0].strip() == "*")
        if not ap.ssid:
            ap.hidden = True
            hidden.append(ap)
            continue
        prev = best.get(ap.ssid)
        if prev is None:
            best[ap.ssid] = ap
        else:
            used = prev.in_use or ap.in_use
            if ap.signal > prev.signal:
                best[ap.ssid] = ap
            best[ap.ssid].in_use = used
    return sorted([*best.values(), *hidden], key=lambda a: (-a.signal, a.ssid))


def build_wifi_connect(ssid: str, password: str | None = None, ifname: str | None = None,
                       hidden: bool = False) -> Cmd:
    """Відкрита мережа — без секретів; з паролем — Cmd із секретом у stdin ("$S1")."""
    cmd = f"nmcli dev wifi connect {q(check_ssid(ssid))}"
    pw = check_wifi_password(password)
    if pw:
        cmd += ' password "$S1"'
    cmd += _opt_if(ifname)
    if hidden:
        cmd += " hidden yes"
    return Cmd(cmd, (pw,) if pw else ())


def build_disconnect(ifname: str) -> str:
    return f"nmcli dev disconnect {q(check_ifname(ifname))}"


def build_connection_down(uuid: str) -> str:
    return f"nmcli con down uuid {q(check_uuid(uuid))}"


def build_hotspot_start(ssid: str, password: str, ifname: str | None = None) -> Cmd:
    pw = check_wifi_password(password)
    if not pw:
        raise NetctlError(_T("Для точки доступу потрібен пароль (8–63 символи)"))
    return Cmd(f"nmcli dev wifi hotspot{_opt_if(ifname)} con-name {HOTSPOT_CON_NAME} "
               f'ssid {q(check_ssid(ssid))} password "$S1"', (pw,))


def build_hotspot_stop(uuid: str | None = None) -> str:
    """Зупиняє точку доступу (за UUID або за назвою EDT-Hotspot). Повернути попереднє Wi-Fi — через build_connection_up."""
    return f"nmcli con down uuid {q(check_uuid(uuid))}" if uuid else f"nmcli con down id {HOTSPOT_CON_NAME}"


def build_hotspot_password(uuid: str) -> str:
    """Пароль точки доступу (для QR) — потрібен sudo; результат — parse_secret_line."""
    return f"nmcli --colors no -s -g 802-11-wireless-security.psk con show uuid {q(check_uuid(uuid))}"


def parse_secret_line(out: str) -> str:
    return last_line(out)


def parse_nm_result(code: int, out: str, secrets: Sequence[str] = ()) -> Result:
    """Підсумок nmcli-команди; секрети (паролі) вирізаються з повідомлення."""
    clean = scrub(strip_ansi(out).strip(), secrets)
    if stdin_abort(clean):
        return Result(False, _T("Не вдалося передати секрет скрипту (stdin)"), clean)
    if code == 0:
        return Result(True, last_line(clean) or _T("Готово"), clean)
    msg = last_line(clean).removeprefix("Error: ")
    return Result(False, _TF("Помилка: {0}", msg) if msg else _TF("Помилка (код {0})", code), clean)


# ---------------------------------------------------------------- збережені підключення

def build_saved_list() -> str:
    """Складена команда (без sudo): список підключень, `---`, далі пари «uuid / ipv4.route-metric» одним викликом nmcli."""
    return sh_c(
        "export LC_ALL=C\n"
        "nmcli --colors no -t -e yes -f NAME,UUID,TYPE,DEVICE,AUTOCONNECT,AUTOCONNECT-PRIORITY con show\n"
        "echo ---\n"
        "set --\n"
        "for u in $(nmcli --colors no -g UUID con show); do set -- \"$@\" uuid \"$u\"; done\n"
        "[ $# -gt 0 ] && nmcli --colors no -g connection.uuid,ipv4.route-metric con show \"$@\"\n")


def parse_saved_list(out: str) -> list[SavedConn]:
    head, _, tail = strip_ansi(out).partition("\n---\n")
    metrics: dict[str, int | None] = {}
    cur = ""
    for line in tail.splitlines():
        s = line.strip()
        if UUID_RE.match(s):
            cur = s
        elif cur:
            v = to_int(s)
            metrics[cur] = v if v is not None and v >= 0 else None
            cur = ""
    conns: list[SavedConn] = []
    for line in head.splitlines():
        f = split_terse(line)
        if len(f) < 6 or not f[1]:
            continue
        conns.append(SavedConn(name=f[0], uuid=f[1], type=f[2], device=f[3], autoconnect=f[4] == "yes",
                               priority=to_int(f[5], 0) or 0, route_metric=metrics.get(f[1])))
    return conns


def build_forget(uuid: str) -> str:
    return f"nmcli con delete uuid {q(check_uuid(uuid))}"


def build_connection_up(uuid: str) -> str:
    return f"nmcli con up uuid {q(check_uuid(uuid))}"


def build_autoconnect(uuid: str, on: bool) -> str:
    return f"nmcli con modify uuid {q(check_uuid(uuid))} connection.autoconnect {'yes' if on else 'no'}"


# ---------------------------------------------------------------- IPv4 / пріоритет

def build_conn_ipv4(uuid: str) -> str:
    return (f"{_NM} -f ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns,ipv4.route-metric "
            f"con show uuid {q(check_uuid(uuid))}")


def parse_conn_ipv4(out: str) -> Ipv4Config:
    """Рядки `ipv4.x:значення`; списки розділені «,» / «|» / пробілом; «--» = порожньо."""
    cfg = Ipv4Config()

    def items(v: str) -> list[str]:
        return [x for x in re.split(r"[,|\s]+", v) if x and x != "--"]

    for line in strip_ansi(out).splitlines():
        parts = split_terse(line)
        if len(parts) < 2:
            continue
        key, val = parts[0], ":".join(parts[1:])
        if key == "ipv4.method":
            cfg.method = val
        elif key == "ipv4.addresses":
            cfg.addresses = items(val)
        elif key == "ipv4.gateway":
            cfg.gateway = "" if val == "--" else val
        elif key == "ipv4.dns":
            cfg.dns = items(val)
        elif key == "ipv4.route-metric":
            v = to_int(val)
            cfg.route_metric = v if v is not None and v >= 0 else None
    return cfg


def build_ipv4_dhcp(uuid: str) -> str:
    return (f"nmcli con modify uuid {q(check_uuid(uuid))} ipv4.method auto "
            "ipv4.addresses '' ipv4.gateway '' ipv4.dns ''")


def build_ipv4_manual(uuid: str, address: str, prefix: int, gateway: str = "",
                      dns: Sequence[str] = ()) -> str:
    addr, gw, servers = check_ipv4_config(address, prefix, gateway, dns)
    return (f"nmcli con modify uuid {q(check_uuid(uuid))} ipv4.method manual ipv4.addresses {q(addr)} "
            f"ipv4.gateway {q(gw)} ipv4.dns {q(','.join(servers))}")


def build_reapply(device: str, uuid: str | None = None) -> str:
    """Застосувати зміни до активного підключення без розриву; якщо reapply не вдався — `con up`."""
    cmd = f"nmcli dev reapply {q(check_ifname(device))}"
    if uuid:
        cmd += f" || nmcli con up uuid {q(check_uuid(uuid))}"
    return cmd


def build_priority(order: Sequence[str], active: Mapping[str, str] | None = None, step: int = 100) -> list[str]:
    """order — UUID від найпріоритетнішого. Ставить ipv4/ipv6.route-metric = step·(позиція+1) та
    connection.autoconnect-priority (чим вище в списку — тим більше число, ≤ 999), потім reapply активних.
    active: {uuid: пристрій} (для reapply). → список команд (кожна окремо; передавати в safe.build_guarded)."""
    uuids = [check_uuid(u) for u in order]
    if len(set(uuids)) != len(uuids):
        raise NetctlError(_T("Дублікати у списку пріоритетів"))
    n = len(uuids)
    cmds = [f"nmcli con modify uuid {q(u)} ipv4.route-metric {step * (i + 1)} ipv6.route-metric {step * (i + 1)} "
            f"connection.autoconnect-priority {max(1, min(999, (n - i) * 10))}" for i, u in enumerate(uuids)]
    for u in uuids:
        dev = (active or {}).get(u)
        if dev:
            cmds.append(build_reapply(dev, u))
    return cmds


_KIND_RANK = {"ethernet": 0, "wifi": 1}
_PRIORITY_TYPES = {"ethernet", "wifi", "gsm", "cdma", "bluetooth", "wimax"}


def ethernet_first(conns: Sequence[SavedConn]) -> list[str]:
    """Пресет «Ethernet першим»: Ethernet → Wi-Fi → мобільні/інші; стабільний порядок. → UUID."""
    use = [c for c in conns if c.kind in _PRIORITY_TYPES]
    use.sort(key=lambda c: _KIND_RANK.get(c.kind, 2))
    return [c.uuid for c in use]


# ---------------------------------------------------------------- тонкі обгортки з runner

def list_devices(run: Runner) -> list[NmDevice]:
    return parse_devices(run(build_devices(), False)[1])


def scan_wifi(run: Runner, ifname: str | None = None) -> list[WifiAP]:
    return parse_wifi_scan(run(build_wifi_scan(ifname), True)[1])


def list_saved(run: Runner) -> list[SavedConn]:
    return parse_saved_list(run(build_saved_list(), False)[1])


def connect_wifi(run: Runner, ssid: str, password: str | None = None, ifname: str | None = None,
                 hidden: bool = False) -> Result:
    c = build_wifi_connect(ssid, password, ifname, hidden)
    code, out = run_cmd(run, c, True)
    return parse_nm_result(code, out, c.secrets)
