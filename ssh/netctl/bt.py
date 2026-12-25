"""Bluetooth через bluetoothctl у неінтерактивному режимі (BlueZ).

Команди керування зазвичай не потребують sudo (користувач у групі bluetooth), але на платах під root — потрібен
доступ до D-Bus; rfkill unblock — лише з sudo. Складені команди запускайте через models.sh_c()."""
from __future__ import annotations

import re

from core.i18n import _T, _TF

from .models import (
    BtAdapter,
    BtDevice,
    NetctlError,
    Result,
    Runner,
    check_mac,
    last_line,
    q,
    sh_c,
    strip_ansi,
    to_int,
)

_BT = "LC_ALL=C bluetoothctl"

# ---------------------------------------------------------------- адаптер


def build_show() -> str:
    return f"{_BT} show"


def _yes(v: str) -> bool:
    return v.strip().lower() == "yes"


def parse_show(out: str) -> BtAdapter | None:
    """None — адаптера немає ('No default controller available')."""
    a = BtAdapter()
    found = False
    for line in strip_ansi(out).splitlines():
        s = line.strip()
        if s.startswith("Controller "):
            a.address = s.split()[1] if len(s.split()) > 1 else ""
            found = True
            continue
        k, sep, v = s.partition(":")
        if not sep:
            continue
        v = v.strip()
        if k == "Name":
            a.name = v
        elif k == "Address":
            a.address = v
        elif k == "Powered":
            a.powered = _yes(v)
        elif k == "Discoverable":
            a.discoverable = _yes(v)
        elif k == "Pairable":
            a.pairable = _yes(v)
        elif k == "PowerState":
            a.power_state = v
    return a if found else None


def build_power(on: bool) -> str:
    """Увімкнення спершу знімає rfkill-блок (потрібен sudo → sh_c + sudo)."""
    if on:
        return sh_c(f"rfkill unblock bluetooth; {_BT} power on")
    return f"{_BT} power off"


def build_discoverable(on: bool) -> str:
    return f"{_BT} discoverable {'on' if on else 'off'}"


def build_pairable(on: bool) -> str:
    return f"{_BT} pairable {'on' if on else 'off'}"


# ---------------------------------------------------------------- пристрої

def build_scan(seconds: int = 10) -> str:
    """Сканування N секунд і список знайдених пристроїв (кеш bluetoothd)."""
    n = max(1, min(120, int(seconds)))
    return sh_c(f"{_BT} --timeout {n} scan on >/dev/null 2>&1; {_BT} devices")


def build_devices(kind: str = "all") -> str:
    """kind: all | connected (`devices Connected`, BlueZ 5.65+). Для paired див. list_paired / build_devices_detailed:
    `devices Paired` на старому BlueZ мовчки віддає ВСІ пристрої, тому прапорці беремо з `info`."""
    if kind == "connected":
        return f"{_BT} devices Connected"
    if kind != "all":
        raise NetctlError("kind")
    return f"{_BT} devices"


def parse_devices(out: str) -> list[BtDevice]:
    """Рядки `Device AA:BB:CC:DD:EE:FF Name` (прапорці не заповнюються — див. build_devices_detailed)."""
    devs: list[BtDevice] = []
    for line in strip_ansi(out).splitlines():
        m = re.match(r"^(?:\[\w+\]\s*)?Device\s+([0-9A-Fa-f:]{17})\s*(.*)$", line.strip())
        if m:
            devs.append(BtDevice(mac=m.group(1).upper(), name=m.group(2).strip()))
    return devs


def build_devices_detailed() -> str:
    """Усі пристрої з прапорцями (Paired/Trusted/Connected …) — працює на всіх версіях BlueZ.
    Без sudo; вивід розбирає parse_info_blocks."""
    return sh_c(f"for m in $({_BT} devices | awk '/^Device/{{print $2}}'); do echo \"#$m\"; {_BT} info \"$m\"; done")


def build_info(mac: str) -> str:
    return f"{_BT} info {q(check_mac(mac))}"


def _battery(v: str) -> int | None:
    m = re.search(r"\((\d+)\)", v)
    if m:
        return int(m.group(1))
    return to_int(v)


def parse_info(out: str) -> BtDevice | None:
    """Розбір одного `info` (BlueZ 5.x). None — пристрій невідомий."""
    d: BtDevice | None = None
    for line in strip_ansi(out).splitlines():
        s = line.strip()
        m = re.match(r"^Device\s+([0-9A-Fa-f:]{17})", s)
        if m:
            d = BtDevice(mac=m.group(1).upper())
            continue
        if d is None:
            continue
        k, sep, v = s.partition(":")
        v = v.strip()
        if not sep:
            continue
        if k == "Name":
            d.name = v
        elif k == "Alias":
            d.alias = v
        elif k == "Icon" or k == "Class" and not d.icon:
            d.icon = v
        elif k == "Paired":
            d.paired = _yes(v)
        elif k == "Bonded":
            d.bonded = _yes(v)
        elif k == "Trusted":
            d.trusted = _yes(v)
        elif k == "Connected":
            d.connected = _yes(v)
        elif k == "RSSI":
            d.rssi = to_int(v)
        elif k == "Battery Percentage":
            d.battery = _battery(v)
    return d


def parse_info_blocks(out: str) -> list[BtDevice]:
    """Вивід build_devices_detailed: блоки, що починаються з `#MAC`."""
    devs: list[BtDevice] = []
    for chunk in re.split(r"(?m)^#(?=[0-9A-Fa-f:]{17}\s*$)", strip_ansi(out)):
        if chunk.strip():
            d = parse_info(chunk.split("\n", 1)[1] if "\n" in chunk else "")
            if d:
                devs.append(d)
    return devs


# ---------------------------------------------------------------- дії над пристроєм

def build_scan_stop() -> str:
    return f"{_BT} scan off"


def build_pair(mac: str, timeout: int = 30) -> str:
    n = max(5, min(120, int(timeout)))
    return f"{_BT} --agent NoInputNoOutput --timeout {n} pair {q(check_mac(mac))}"


def build_trust(mac: str, on: bool = True) -> str:
    return f"{_BT} {'trust' if on else 'untrust'} {q(check_mac(mac))}"


def build_connect(mac: str, timeout: int = 20) -> str:
    return f"{_BT} --timeout {max(5, min(120, int(timeout)))} connect {q(check_mac(mac))}"


def build_disconnect(mac: str) -> str:
    return f"{_BT} disconnect {q(check_mac(mac))}"


def build_remove(mac: str) -> str:
    return f"{_BT} remove {q(check_mac(mac))}"


_OK_RE = re.compile(r"Pairing successful|Connection successful|Successful disconnected|succeeded|"
                    r"has been removed|Device has been removed", re.IGNORECASE)
_FAIL_RE = re.compile(r"Failed to (\w+)(?:[: ]+\s*(\S.*))?", re.IGNORECASE)
_ERRORS = {
    "org.bluez.error.authenticationfailed": _T("Помилка автентифікації. Режим NoInputNoOutput не підтримує пристрої, що вимагають PIN/passkey (клавіатури тощо) — спарте їх інтерактивно"),
    "org.bluez.error.authenticationcanceled": _T("Автентифікацію скасовано"),
    "org.bluez.error.authenticationrejected": _T("Пристрій відхилив пару"),
    "org.bluez.error.authenticationtimeout": _T("Вичерпано час очікування автентифікації"),
    "org.bluez.error.alreadyexists": _T("Пристрій уже спарений"),
    "org.bluez.error.alreadyconnected": _T("Пристрій уже підключений"),
    "org.bluez.error.connectionattemptfailed": _T("Не вдалося встановити з'єднання (пристрій поза зоною або вимкнений)"),
    "org.bluez.error.notready": _T("Адаптер не готовий (увімкніть Bluetooth)"),
    "org.bluez.error.notavailable": _T("Недоступно"),
    "org.bluez.error.inprogress": _T("Операція вже виконується"),
    "org.bluez.error.failed": _T("Операція не вдалася"),
}


def parse_result(code: int, out: str) -> Result:
    """Розбирає «Pairing successful» / «Failed to pair: org.bluez.Error.…» у Result(ok, message)."""
    text = strip_ansi(out).strip()
    m = _FAIL_RE.search(text)
    if m:
        err = (m.group(2) or "").strip()
        friendly = _ERRORS.get(err.lower().split()[0] if err else "")
        detail = friendly or err
        return Result(False, _TF("Помилка Bluetooth: {0}", detail) if detail else _T("Помилка Bluetooth"), text)
    if "not available" in text.lower() or "No default controller" in text:
        return Result(False, _T("Bluetooth-адаптер недоступний"), text)
    if _OK_RE.search(text) or (code == 0 and not text):
        return Result(True, last_line(text) or _T("Готово"), text)
    if code != 0:
        return Result(False, _TF("Помилка Bluetooth: {0}", last_line(text) or code), text)
    return Result(False, _T("Не вдалося підтвердити результат операції"), text)


def list_paired(run: Runner) -> list[BtDevice]:
    """Спарені пристрої на будь-якій версії BlueZ (через info кожного пристрою)."""
    return [d for d in parse_info_blocks(run(build_devices_detailed(), False)[1]) if d.paired]
