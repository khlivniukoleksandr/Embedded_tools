"""Luckfox Pico (RV1103 / RV1106): моделі серії, опитування плати, перше налаштування, піни через luckfox-config.

Усе тут — чисті функції, що будують shell-команди й розбирають їхній вивід; виконує їх транспорт (ADB або SSH)."""
from core.i18n import _T, _TF
import hashlib
import os
import re
import shlex
import time

from .stublib import empty_shared_object

USB_IP = "172.32.0.93"           # Buildroot: S90usb0config
USB_IP_UBUNTU = "172.32.0.70"
HOST_IP = "172.32.0.100"
ROCKCHIP_VID = 0x2207
ADB_PID = 0x0019                 # робочий режим: RNDIS + ADB
DEFAULT_LOGIN = {"buildroot": ("root", "luckfox"), "ubuntu": ("pico", "luckfox")}

# модель із /proc/device-tree/model → характеристики. Дані з wiki.luckfox.com; для частини моделей — приблизні.
BOARDS = {
    "Luckfox Pico": dict(soc="RV1103", ram="64 MB DDR2", storage="microSD", eth=False, wifi=False),
    "Luckfox Pico Mini A": dict(soc="RV1103", ram="64 MB DDR2", storage="microSD", eth=False, wifi=False),
    "Luckfox Pico Mini B": dict(soc="RV1103", ram="64 MB DDR2", storage="SPI NAND 128 MB + microSD", eth=False,
                                wifi=False),
    "Luckfox Pico Plus": dict(soc="RV1103", ram="64 MB DDR2", storage="SPI NAND 128 MB + microSD", eth=True,
                              wifi=False),
    "Luckfox Pico Pro": dict(soc="RV1106G2", ram="128 MB DDR3", storage="SPI NAND 256 MB + microSD", eth=True,
                             wifi=False),
    "Luckfox Pico Max": dict(soc="RV1106G3", ram="256 MB DDR3", storage="SPI NAND 256 MB + microSD", eth=True,
                             wifi=False),
    "Luckfox Pico Ultra": dict(soc="RV1106G3", ram="256 MB DDR3", storage="eMMC 8 GB", eth=True, wifi=False),
    "Luckfox Pico Ultra W": dict(soc="RV1106G3", ram="256 MB DDR3", storage="eMMC 8 GB", eth=True, wifi=True),
    "Luckfox Pico Zero": dict(soc="RV1106G3", ram="256 MB DDR3", storage="eMMC 8 GB", eth=False, wifi=True),
}
DOCS = "https://wiki.luckfox.com/all-docs"
IMAGES_URL = "https://drive.google.com/drive/folders/1_tR-Rj0fY5y_aLzWKHja7OtaYhUSg_NF"
UBUNTU_URL = "https://drive.google.com/drive/folders/14kFWY93MZ4Zga4ke2PVQgUs1y9xcMG0S"


def board_info(model):
    for name in sorted(BOARDS, key=len, reverse=True):
        if model.strip().startswith(name):
            return name, BOARDS[name]
    return model.strip() or "Luckfox", {}


# ------------------------------------------------------------------ опитування
PROBE = r"""
echo "@model=$(tr -d '\0' </proc/device-tree/model 2>/dev/null)"
. /etc/os-release 2>/dev/null; echo "@os=$PRETTY_NAME"; echo "@os_id=$ID"
echo "@kernel=$(uname -r)"
echo "@hostname=$(hostname)"
echo "@epoch=$(date +%s)"
echo "@uptime=$(cut -d' ' -f1 /proc/uptime)"
echo "@mem=$(awk '/MemTotal/{t=$2}/MemAvailable/{a=$2}END{print t" "a}' /proc/meminfo)"
echo "@cma=$(tr ' ' '\n' </proc/cmdline | grep -o 'cma=[0-9]*M' | head -1)"
echo "@rootfs=$(df -k / | awk 'NR==2{print $2" "$4}')"
echo "@usb_mode=$(tr -d '\0' </proc/device-tree/usbdrd/usb@ffb00000/dr_mode 2>/dev/null)"
echo "@cmdline_media=$(tr ' ' '\n' </proc/cmdline | grep -o 'storagemedia=[a-z]*' | head -1 | cut -d= -f2)"
for s in sshd adbd telnetd rkipc smbd dropbear; do pidof $s >/dev/null 2>&1 && echo "@running=$s"; done
if [ -x /usr/sbin/sshd ]; then
  if ldd /usr/sbin/sshd 2>&1 | grep -q 'not found'; then
    echo "@sshd=broken:$(ldd /usr/sbin/sshd 2>&1 | grep 'not found' | awk '{print $1}' | tr '\n' ' ')"
  else echo "@sshd=ok"; fi
else echo "@sshd=missing"; fi
[ -n "$(ls /etc/ssh/ssh_host_*_key 2>/dev/null)" ] && echo "@hostkeys=1"
[ -s /root/.ssh/authorized_keys ] && echo "@authkeys=$(grep -c . /root/.ssh/authorized_keys)"
awk -F: '$1=="root"{print "@rootpw=" ($2==""?"empty":"set"); print "@roothash=" $2}' /etc/shadow 2>/dev/null
grep -q '^PermitRootLogin yes' /etc/ssh/sshd_config 2>/dev/null && echo "@root_login=1"
ip -4 -o addr 2>/dev/null | awk '{print "@ip=" $2 " " $4}'
for n in /sys/class/net/*; do b=${n##*/}; [ "$b" = lo ] && continue; echo "@iface=$b $(cat $n/operstate 2>/dev/null) $(cat $n/address 2>/dev/null)"; done
grep -q nameserver /etc/resolv.conf 2>/dev/null && echo "@dns=$(grep -m1 nameserver /etc/resolv.conf | awk '{print $2}')"
ip route 2>/dev/null | awk '/^default/{print "@gw=" $3 " " $5}'
for d in /dev/ttyS* /dev/i2c-* /dev/spidev* /dev/video0 /dev/fb0; do [ -e "$d" ] && echo "@dev=$d"; done
for p in /sys/class/pwm/pwmchip*; do [ -e "$p" ] && echo "@dev=${p##*/}"; done
[ -f /etc/luckfox.cfg ] && sed 's/^/@cfg=/' /etc/luckfox.cfg
ls /sys/kernel/config/device-tree/overlays 2>/dev/null | sed 's/^/@overlay=/'
[ -x /usr/bin/luckfox-config ] && echo "@luckfox_config=1"
[ -e /etc/TZ ] && echo "@tz=$(cat /etc/TZ)"
[ -x /oem/usr/bin/rkipc ] && echo "@rkipc=1"
grep -s -m1 -o 'TARGET_IP="[0-9.]*"' /etc/init.d/S90usb0config | sed 's/TARGET_IP=/@usb_ip=/; s/"//g'
true
"""


def parse_probe(text):
    info = {"running": [], "ip": [], "iface": [], "dev": [], "cfg": {}, "overlay": []}
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.startswith("@") or "=" not in line:
            continue
        key, val = line[1:].split("=", 1)
        val = val.strip()
        if key in ("running", "ip", "iface", "dev", "overlay"):
            if val:
                info[key].append(val)
        elif key == "cfg":
            if "=" in val:
                k, v = val.split("=", 1)
                info["cfg"][k.strip()] = v.strip()
        else:
            info[key] = val
    name, spec = board_info(info.get("model", ""))
    info["board"], info["spec"] = name, spec
    try:
        info["clock_skew"] = int(info.get("epoch", "0")) - int(time.time())
    except ValueError:
        info["clock_skew"] = 0
    return info


def summary_rows(info):
    """[(назва, значення)] для картки «Огляд»."""
    spec = info.get("spec") or {}
    rows = []
    if spec:
        rows.append((_T("Процесор / пам'ять"), f"{spec['soc']} · {spec['ram']}"))
        rows.append((_T("Накопичувач"), spec["storage"]))
    rows.append((_T("Система"), f"{info.get('os', '?')} · Linux {info.get('kernel', '?')}"))
    try:
        total, avail = (int(x) // 1024 for x in info.get("mem", "0 0").split())
        mem = _TF('{0} МБ, вільно {1} МБ', total, avail)
        if info.get("cma"):
            mem += _TF(' (ще {0} зарезервовано під камеру)', info["cma"].split("=")[1])
        rows.append((_T("Пам'ять ОС"), mem))
    except ValueError:
        pass
    try:
        size, free = (int(x) for x in info.get("rootfs", "0 0").split())
        rows.append((_T("Коренева ФС"), _TF('{0:.1f} МБ, вільно {1:.1f} МБ', size / 1024, free / 1024)))
    except ValueError:
        pass
    try:
        up = float(info.get("uptime", "0"))
        rows.append((_T("Працює"), _TF('{0} хв', int(up // 60)) if up < 7200 else _TF('{0:.1f} год', up / 3600)))
    except ValueError:
        pass
    ips = [x.split()[0] + " " + x.split()[1] for x in info.get("ip", []) if not x.startswith("lo ")]
    rows.append((_T("Адреси"), ", ".join(ips) or "—"))
    rows.append((_T("USB-порт"), {"peripheral": _T("пристрій (RNDIS + ADB до ПК)"), "host": _T("хост (USB-пристрої до плати)"),
                                 "otg": "OTG"}.get(info.get("usb_mode", ""), info.get("usb_mode") or "?")))
    rows.append((_T("Служби"), ", ".join(info.get("running") or []) or "—"))
    return rows


def problems(info):
    """[(рівень, текст, дія)] — що варто виправити; дія — ключ кроку майстра або ''."""
    out = []
    sshd = info.get("sshd", "")
    if sshd.startswith("broken"):
        libs = sshd.split(":", 1)[1].strip()
        out.append(("err", _TF('SSH не запускається: в образі бракує {0}. Програма може це виправити.', libs), "ssh"))
    elif sshd == "ok" and "sshd" not in info.get("running", []):
        out.append(("warn", _T("SSH-сервер встановлено, але він не запущений."), "ssh"))
    elif sshd == "missing" and "dropbear" not in info.get("running", []):
        out.append(("warn", _T("В образі немає SSH-сервера — працюємо через ADB."), ""))
    if abs(info.get("clock_skew", 0)) > 120:
        out.append(("warn", _TF('Годинник плати відстає/поспішає на {0} — TLS, git і журнали плутатимуться.',
                                human_delta(info["clock_skew"])), "time"))
    if "telnetd" in info.get("running", []):
        out.append(("warn", _T("Увімкнено telnet без пароля (порт 23) — будь-хто в мережі отримає root."), "telnet"))
    if is_default_password(info):
        out.append(("info", _T("Пароль root стандартний (luckfox) — змініть, якщо плата буде в мережі."), "password"))
    try:
        free = int(info.get("rootfs", "0 0").split()[1])
        if free < 4096:
            out.append(("warn", _TF('На кореневій ФС лишилось лише {0:.1f} МБ.', free / 1024), ""))
    except (ValueError, IndexError):
        pass
    return out


def is_default_password(info):
    h = info.get("roothash", "")
    m = re.fullmatch(r"\$1\$([^$]{1,8})\$[./0-9A-Za-z]{22}", h)
    if m:
        return md5_crypt(DEFAULT_LOGIN["buildroot"][1], m.group(1)) == h
    return False


def human_delta(sec):
    s = abs(int(sec))
    if s >= 86400 * 365:
        return _TF('{0:.0f} р.', s / 86400 / 365)
    if s >= 86400:
        return _TF('{0} дн.', s // 86400)
    if s >= 3600:
        return _TF('{0} год', s // 3600)
    return _TF('{0} хв', s // 60)


# ------------------------------------------------------------------ перше налаштування
def md5_crypt(password, salt=None):
    """$1$ (MD5-crypt) — формат, який розуміє uClibc у Buildroot-образах Luckfox."""
    salt = (salt or "".join(_ITOA[b % 64] for b in os.urandom(8)))[:8]
    pw, magic, sb = password.encode(), b"$1$", salt.encode()
    alt = hashlib.md5(pw + sb + pw).digest()
    ctx = pw + magic + sb
    n = len(pw)
    while n > 0:
        ctx += alt[:min(16, n)]
        n -= 16
    i = len(pw)
    while i:
        ctx += b"\0" if i & 1 else pw[:1]
        i >>= 1
    final = hashlib.md5(ctx).digest()
    for i in range(1000):
        c = (pw if i & 1 else final)
        if i % 3:
            c += sb
        if i % 7:
            c += pw
        c += (final if i & 1 else pw)
        final = hashlib.md5(c).digest()
    out = ""
    for a, b, c in ((0, 6, 12), (1, 7, 13), (2, 8, 14), (3, 9, 15), (4, 10, 5)):
        v = (final[a] << 16) | (final[b] << 8) | final[c]
        for _ in range(4):
            out += _ITOA[v & 63]
            v >>= 6
    v = final[11]
    for _ in range(2):
        out += _ITOA[v & 63]
        v >>= 6
    return f"$1${salt}${out}"


_ITOA = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def password_command(user, password):
    h = md5_crypt(password)
    # $ у хеші екрануємо для sed; резервна копія — /etc/shadow.edt-bak
    hs = h.replace("/", r"\/").replace("$", r"\$")
    return (f"cp -n /etc/shadow /etc/shadow.edt-bak 2>/dev/null; "
            f"sed -i \"s/^{user}:[^:]*:/{user}:{hs}:/\" /etc/shadow && grep -q '^{user}:\\$1\\$' /etc/shadow")


def time_command(epoch=None, tz=None):
    epoch = int(epoch or time.time())
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
    cmd = f"date -u -s '{stamp}' >/dev/null && (hwclock -w -u 2>/dev/null; true)"
    if tz:
        cmd += f" && echo {shlex.quote(tz)} > /etc/TZ"
    return cmd


def host_posix_tz():
    """POSIX-рядок TZ цього ПК (останній рядок TZif v2+ у /etc/localtime), інакше — фіксований зсув."""
    try:
        with open("/etc/localtime", "rb") as f:
            data = f.read()
        if data[:4] == b"TZif":
            tail = data.rstrip(b"\n").rsplit(b"\n", 1)[-1].decode()
            if tail and re.match(r"^[A-Za-z<]", tail):
                return tail
    except OSError:
        pass
    off = -(time.altzone if time.daylight and time.localtime().tm_isdst else time.timezone)
    h, m = divmod(abs(off) // 60, 60)
    sign = "-" if off >= 0 else "+"        # у POSIX знак обернений
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def hostname_command(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}", name or ""):
        raise ValueError(_T("Ім'я хоста: латинські літери, цифри й дефіс, до 63 символів"))
    return (f"echo {name} > /etc/hostname && hostname {name} && "
            f"(grep -q '127.0.1.1' /etc/hosts && sed -i 's/^127.0.1.1.*/127.0.1.1\\t{name}/' /etc/hosts "
            f"|| echo '127.0.1.1\t{name}' >> /etc/hosts)")


LIBMD_PATH = "/usr/lib/libmd.so.0"


def ssh_fix_files():
    """Файли, які треба записати на плату для запуску sshd (якщо бракує libmd)."""
    return {LIBMD_PATH: (empty_shared_object("libmd.so.0"), 0o755)}


# StrictModes OpenSSH: / і домашня тека мають належати root. В образах Luckfox вони належать uid 1005 (користувач,
# що збирав образ), тож вхід за ключем мовчки відхиляється. Міняємо власника лише цих тек, не рекурсивно.
FIX_OWNERS = "chown 0:0 / /root 2>/dev/null; chmod go-w / /root 2>/dev/null; "

SSH_START = (FIX_OWNERS + "ldd /usr/sbin/sshd 2>&1 | grep -q 'not found' && { ldd /usr/sbin/sshd 2>&1 | grep 'not found'; exit 3; }; "
             "/usr/bin/ssh-keygen -A >/dev/null && "
             "(grep -q '^PermitRootLogin' /etc/ssh/sshd_config || echo 'PermitRootLogin yes' >> /etc/ssh/sshd_config) && "
             "(pidof sshd >/dev/null && /etc/init.d/S50sshd restart || /etc/init.d/S50sshd start) >/dev/null 2>&1; "
             "sleep 1; pidof sshd >/dev/null")


def authorized_key_command(pubkey):
    key = pubkey.strip().splitlines()[0]
    if not re.match(r"^(ssh-(rsa|ed25519|dss)|ecdsa-sha2-\S+|sk-\S+) [A-Za-z0-9+/=]+", key):
        raise ValueError(_T("Це не схоже на публічний SSH-ключ (*.pub)"))
    q = shlex.quote(key)
    return (FIX_OWNERS + f"mkdir -p /root/.ssh && chmod 700 /root/.ssh && touch /root/.ssh/authorized_keys && "
            f"(grep -qxF {q} /root/.ssh/authorized_keys || echo {q} >> /root/.ssh/authorized_keys) && "
            f"chmod 600 /root/.ssh/authorized_keys")


def local_public_keys():
    """[(шлях, вміст)] публічних ключів ~/.ssh/*.pub цього ПК."""
    d = os.path.expanduser("~/.ssh")
    out = []
    try:
        for n in sorted(os.listdir(d)):
            if n.endswith(".pub"):
                p = os.path.join(d, n)
                try:
                    with open(p, encoding="utf-8") as f:
                        out.append((p, f.read().strip()))
                except OSError:
                    pass
    except OSError:
        pass
    return out


def telnet_command(enable):
    if enable:
        return "chmod +x /etc/init.d/S50telnet && /etc/init.d/S50telnet start >/dev/null; true"
    # вимикаємо назавжди: прибираємо біт виконання, rcS запускає лише виконувані S??*
    return "/etc/init.d/S50telnet stop >/dev/null 2>&1; chmod -x /etc/init.d/S50telnet; ! pidof telnetd >/dev/null"


def usb_ip_command(ip):
    if not re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", ip) or any(int(x) > 255 for x in ip.split(".")):
        raise ValueError(_T("Некоректна IPv4-адреса"))
    return (f"sed -i 's/^TARGET_IP=.*/TARGET_IP=\"{ip}\"/' /etc/init.d/S90usb0config && "
            f"grep -q 'TARGET_IP=\"{ip}\"' /etc/init.d/S90usb0config")


ETH_SCRIPT = "/etc/init.d/S99edt_eth0"


def eth_command(mode, ip="", prefix=24, gw="", dns=""):
    """mode: 'dhcp' | 'static'. Скрипт автозапуску, щоб налаштування пережило перезавантаження."""
    if mode == "dhcp":
        return (f"rm -f {ETH_SCRIPT}; (killall udhcpc 2>/dev/null; ifconfig eth0 up; "
                f"udhcpc -i eth0 -b -q >/dev/null 2>&1 &) ; true")
    for a in (ip, gw, dns):
        if a and not re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", a):
            raise ValueError(_TF('Некоректна адреса: {0}', a))
    mask = prefix_to_mask(int(prefix))
    body = ["#!/bin/sh", "# Dev Toolkit: статична адреса eth0", 'case "$1" in start|"")',
            "  killall udhcpc 2>/dev/null", f"  ifconfig eth0 {ip} netmask {mask} up"]
    if gw:
        body.append(f"  route del default 2>/dev/null; route add default gw {gw}")
    if dns:
        body.append(f"  echo 'nameserver {dns}' > /etc/resolv.conf")
    body += ["  ;;", "esac"]
    text = "\n".join(body) + "\n"
    return f"cat > {ETH_SCRIPT} <<'EOF'\n{text}EOF\nchmod +x {ETH_SCRIPT} && {ETH_SCRIPT} start"


def prefix_to_mask(prefix):
    v = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF if prefix else 0
    return ".".join(str((v >> s) & 255) for s in (24, 16, 8, 0))


def wifi_command(ssid, psk):
    """Ultra W / Zero: wpa_supplicant + udhcpc (не перевірено на цих платах)."""
    if not ssid:
        raise ValueError(_T("Вкажіть назву мережі"))
    if psk and not 8 <= len(psk) <= 63:
        raise ValueError(_T("Пароль Wi-Fi: 8–63 символи"))
    sq = ssid.replace("\\", "\\\\").replace('"', '\\"')
    pq = psk.replace("\\", "\\\\").replace('"', '\\"')
    net = f'network={{\n  ssid="{sq}"\n' + (f'  psk="{pq}"\n' if psk else "  key_mgmt=NONE\n") + "}\n"
    conf = "ctrl_interface=/var/run/wpa_supplicant\nupdate_config=1\n" + net
    return (f"cat > /etc/wpa_supplicant.conf <<'EOF'\n{conf}EOF\n"
            "killall wpa_supplicant 2>/dev/null; sleep 1; ifconfig wlan0 up && "
            "wpa_supplicant -B -i wlan0 -c /etc/wpa_supplicant.conf >/dev/null && "
            "(udhcpc -i wlan0 -b -q -t 10 >/dev/null 2>&1; ip -4 -o addr show wlan0)")


# ------------------------------------------------------------------ піни: luckfox-config без меню
_LIB = "sed '/^if \\[ \"$1\" == \"load\" \\]; then/,$d' /usr/bin/luckfox-config > /tmp/.edt_lfc.sh"


def lfc(call):
    """Виклик внутрішніх функцій luckfox-config (той самий код, що й у меню dialog) без інтерфейсу."""
    return (f"{_LIB} && bash -c '. /tmp/.edt_lfc.sh; LF_GUI_ENABLE=0; luckfox_config_init >/dev/null 2>&1; "
            f"{call}; echo __LFC_OK' 2>&1 | grep -v 'ignored null byte'")


def lfc_ok(out):
    err = re.search(r"\[luckfox-config\] error:(.*)", out)
    if err:
        return False, err.group(1).strip()
    return "__LFC_OK" in out, out.replace("__LFC_OK", "").strip()


PIN_LINE = re.compile(r"\|\s+\|")


def parse_pins(diagram):
    """Діаграма luckfox-config show → (заголовок, рядки [(ліві функції, лівий пін, правий пін, праві функції)],
    функції {UART3_M1: {"kind": "UART", "pins": [...]}})."""
    title, rows, funcs = "", [], {}
    for line in diagram.splitlines():
        if "ignored null byte" in line:
            continue
        if not PIN_LINE.search(line):
            if line.strip() and not line.strip().startswith("+") and not title:
                title = line.strip()
            continue
        left, _mid, right = (line.split("|") + ["", ""])[:3]
        lparts = [p.strip() for p in left.split("-")]
        rparts = [p.strip() for p in right.split("-")]
        lpin, rpin = (lparts[-1] if lparts else ""), (rparts[0] if rparts else "")
        lf = [p for p in lparts[:-1] if p]
        rf = [p for p in rparts[1:] if p]
        rows.append((list(reversed(lf)), lpin, rpin, rf))
        for pin, fl in ((lpin, lf), (rpin, rf)):
            for f in fl:
                name = f.lstrip("*")
                m = re.match(r"(UART|I2C|SPI|PWM)(\d+)_M(\d+)", name)
                if not m:
                    continue
                key = f"{m.group(1)}{m.group(2)}_M{m.group(3)}"
                d = funcs.setdefault(key, {"kind": m.group(1), "bus": int(m.group(2)), "mux": int(m.group(3)),
                                           "pins": [], "signals": []})
                d["pins"].append(pin)
                d["signals"].append(name)
    return title, rows, funcs


def func_enabled(key, info):
    """Стан з /etc/luckfox.cfg (його пише luckfox-config і читає при завантаженні). Каталог оверлею в configfs
    лишається й після вимкнення, тож він — лише запасна ознака, коли запису в cfg немає."""
    cfg = info.get("cfg") or {}
    st = cfg.get(f"{key}_STATUS")
    if st is not None:
        return st == "1"
    return key.lower().replace("_m", "m") in [o.lower() for o in info.get("overlay", [])]


def func_command(key, enable, speed=None):
    m = re.match(r"(UART|I2C|SPI|PWM)(\d+)_M(\d+)$", key)
    if not m:
        raise ValueError(key)
    kind, bus, mux = m.group(1), m.group(2), m.group(3)
    a = 1 if enable else 0
    if kind == "UART":
        return lfc(f"luckfox_uart_app {a} {bus} {mux}")
    if kind == "PWM":
        return lfc(f"luckfox_pwm_app {a} {bus} {mux}")
    if kind == "I2C":
        return lfc(f"luckfox_i2c_app {a} {bus} {mux} {int(speed or 100000)}")
    # SPI: CS0 і MISO увімкнені, швидкість за замовчуванням як у меню
    return lfc(f"luckfox_spi_app {a} {bus} {mux} 1 1 {int(speed or 10000000)}")


def func_device(key):
    m = re.match(r"(UART|I2C|SPI|PWM)(\d+)_M(\d+)$", key)
    kind, bus = m.group(1), m.group(2)
    return {"UART": f"/dev/ttyS{bus}", "I2C": f"/dev/i2c-{bus}", "SPI": f"/dev/spidev{bus}.0",
            "PWM": f"/sys/class/pwm/pwmchip{bus}"}[kind]


def usb_mode_command(mode):
    assert mode in ("peripheral", "host")
    return lfc(f"luckfox_usb_app {mode}")


def csi_command(enable):
    return lfc(f"luckfox_csi_app {1 if enable else 0}")


REBOOT_LOADER = "sync; (sleep 1; reboot loader) >/dev/null 2>&1 &"
