"""Агент послідовного порту, що запускається на віддаленій Linux-машині (Raspberry Pi, Orange Pi, Jetson, роутер з
python3) через SSH: `python3 -c <код> list` або `python3 -c <код> open <порт> <baud> <біти> <парність> <стоп> <потік>
<dtr> <rts>`.

Лише стандартна бібліотека (termios), нічого не треба встановлювати на плату. Довільні швидкості (74880, 250000 …)
— через termios2/BOTHER, як у pyserial.

Протокол поверх stdin/stdout SSH-каналу: кадри [тип 1 байт][довжина 2 байти BE][дані].
    клієнт → агент:  D — байти для порту;  C — JSON-команда (dtr/rts/break/reset);  Q — закрити.
    агент → клієнт:  O — порт відкрито (JSON);  D — прочитані байти;  L — стан ліній CTS/DSR/RI/CD (JSON);
                     E — помилка (JSON {code, msg, users}) і вихід.
Коли SSH-з'єднання рветься, stdin закривається — агент закриває порт і завершується.

Цей файл — джерело для AGENT_SRC (ssh_serial.py); у збірці його вміст передається на плату як рядок."""
import errno
import fcntl
import glob
import json
import os
import select
import struct
import sys
import termios
import time

TIOCMGET = getattr(termios, "TIOCMGET", 0x5415)
TIOCMBIS = getattr(termios, "TIOCMBIS", 0x5416)
TIOCMBIC = getattr(termios, "TIOCMBIC", 0x5417)
TIOCSBRK = getattr(termios, "TIOCSBRK", 0x5427)
TIOCCBRK = getattr(termios, "TIOCCBRK", 0x5428)
TM_DTR, TM_RTS, TM_CTS, TM_CAR, TM_RNG, TM_DSR = 0x002, 0x004, 0x020, 0x040, 0x080, 0x100
CMSPAR = 0o10000000000
TCGETS2, TCSETS2, BOTHER, CBAUD = 0x802C542A, 0x402C542B, 0o010000, 0o010017
PATTERNS = ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*", "/dev/ttyS*", "/dev/ttyTHS*", "/dev/ttyXRUSB*",
            "/dev/ttyCH343USB*", "/dev/ttyGS*", "/dev/rfcomm*", "/dev/ttymxc*", "/dev/ttySAC*")


def out(kind, payload=b""):
    if isinstance(payload, str):
        payload = payload.encode()
    parts = [payload[i:i + 65535] for i in range(0, len(payload), 65535)] or [b""]
    for part in parts:
        data = kind + struct.pack(">H", len(part)) + part
        while data:
            data = data[os.write(1, data):]


def fail(code, msg, users=None):
    out(b"E", json.dumps({"code": code, "msg": str(msg), "users": users or []}))
    sys.exit(1)


def read_file(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return ""


def users_of(dev):
    """Процеси, що тримають порт (видно лише свої процеси, якщо агент не від root)."""
    real = os.path.realpath(dev)
    found = []
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.path.realpath(fd) == real:
                pid = fd.split("/")[2]
                if int(pid) == os.getpid():
                    continue
                name = read_file("/proc/%s/comm" % pid) or "?"
                item = "%s (pid %s)" % (name, pid)
                if item not in found:
                    found.append(item)
        except Exception:
            pass
    return found


def port_info(dev):
    name = os.path.basename(os.path.realpath(dev))
    sysdev = "/sys/class/tty/%s/device" % name
    info = {"device": dev, "name": name, "vid": None, "pid": None, "manufacturer": "", "product": "",
            "serial": "", "driver": "", "by_id": [], "access": os.access(dev, os.R_OK | os.W_OK), "users": []}
    if os.path.exists(sysdev + "/driver"):
        info["driver"] = os.path.basename(os.path.realpath(sysdev + "/driver"))
    p = os.path.realpath(sysdev) if os.path.exists(sysdev) else ""
    while p and p != "/" and p.startswith("/sys"):
        if os.path.exists(p + "/idVendor"):
            try:
                info["vid"] = int(read_file(p + "/idVendor"), 16)
                info["pid"] = int(read_file(p + "/idProduct"), 16)
            except ValueError:
                pass
            info["manufacturer"] = read_file(p + "/manufacturer")
            info["product"] = read_file(p + "/product")
            info["serial"] = read_file(p + "/serial")
            break
        p = os.path.dirname(p)
    for link in glob.glob("/dev/serial/by-id/*"):
        if os.path.realpath(link) == os.path.realpath(dev):
            info["by_id"].append(link)
    info["users"] = users_of(dev)
    return info


def is_real(dev):
    """Відсіяти заглушки /dev/ttyS* без заліза: у них type == 0 (PORT_UNKNOWN). Mini-UART Raspberry Pi,
    dw-apb-uart (Rockchip) тощо мають ненульовий тип або не мають цього атрибута."""
    name = os.path.basename(dev)
    if not name.startswith("ttyS"):
        return True
    return read_file("/sys/class/tty/%s/type" % name) not in ("0",)


def do_list():
    devs = []
    for pat in PATTERNS:
        for d in sorted(glob.glob(pat)):
            if is_real(d) and d not in devs:
                devs.append(d)
    ports = [port_info(d) for d in devs]
    aliases = {}
    for a in ("/dev/serial0", "/dev/serial1"):
        if os.path.exists(a):
            aliases[a] = os.path.realpath(a)
    print(json.dumps({"ports": ports, "aliases": aliases, "user": os.environ.get("USER", ""),
                      "groups": [g for g in os.popen("id -Gn 2>/dev/null").read().split()],
                      "host": os.uname()[1]}))


def set_baud(fd, attrs, baud):
    const = getattr(termios, "B%d" % baud, None)
    if const is not None:
        attrs[4] = attrs[5] = const
        attrs[2] &= ~CBAUD
        attrs[2] |= const
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        return
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    buf = bytearray(struct.pack("IIIIB19sII", *([0] * 4 + [0, b"\0" * 19, 0, 0])))
    fcntl.ioctl(fd, TCGETS2, buf)
    v = list(struct.unpack("IIIIB19sII", bytes(buf)))
    v[2] = (v[2] & ~CBAUD) | BOTHER
    v[6] = v[7] = baud
    fcntl.ioctl(fd, TCSETS2, struct.pack("IIIIB19sII", *v))


def configure(fd, baud, bits, parity, stop, flow):
    a = termios.tcgetattr(fd)
    a[0] &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP | termios.INLCR | termios.IGNCR
              | termios.ICRNL | termios.IXON | termios.IXOFF | termios.IXANY | termios.INPCK)
    a[1] &= ~termios.OPOST
    a[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
    a[2] &= ~(termios.CSIZE | termios.PARENB | termios.PARODD | termios.CSTOPB | getattr(termios, "CRTSCTS", 0)
              | CMSPAR)
    a[2] |= termios.CLOCAL | termios.CREAD | {5: termios.CS5, 6: termios.CS6, 7: termios.CS7, 8: termios.CS8}[bits]
    if parity == "E":
        a[2] |= termios.PARENB
    elif parity == "O":
        a[2] |= termios.PARENB | termios.PARODD
    elif parity == "M":
        a[2] |= termios.PARENB | termios.PARODD | CMSPAR
    elif parity == "S":
        a[2] |= termios.PARENB | CMSPAR
    if stop >= 1.5:
        a[2] |= termios.CSTOPB
    if flow == "rtscts":
        a[2] |= getattr(termios, "CRTSCTS", 0)
    elif flow == "xonxoff":
        a[0] |= termios.IXON | termios.IXOFF
    a[6][termios.VMIN] = 0
    a[6][termios.VTIME] = 0
    set_baud(fd, a, baud)


def set_line(fd, bit, on):
    try:
        fcntl.ioctl(fd, TIOCMBIS if on else TIOCMBIC, struct.pack("I", bit))
    except OSError:
        pass        # pty / адаптер без ліній керування


def lines(fd):
    try:
        v = struct.unpack("I", fcntl.ioctl(fd, TIOCMGET, struct.pack("I", 0)))[0]
    except OSError:
        return None
    return {"CTS": bool(v & TM_CTS), "DSR": bool(v & TM_DSR), "RI": bool(v & TM_RNG), "CD": bool(v & TM_CAR)}


def control(fd, cmd):
    if "dtr" in cmd:
        set_line(fd, TM_DTR, cmd["dtr"])
    if "rts" in cmd:
        set_line(fd, TM_RTS, cmd["rts"])
    if "break" in cmd:
        try:
            fcntl.ioctl(fd, TIOCSBRK)
            time.sleep(float(cmd["break"]))
            fcntl.ioctl(fd, TIOCCBRK)
        except OSError:
            termios.tcsendbreak(fd, 0)
    if cmd.get("reset") == "arduino":
        for v in (False, True, False):
            set_line(fd, TM_DTR, v)
            time.sleep(0.05)
    elif cmd.get("reset") == "esp":
        set_line(fd, TM_DTR, False)
        set_line(fd, TM_RTS, True)
        time.sleep(0.12)
        set_line(fd, TM_RTS, False)


def write_all(fd, data):
    end = time.time() + 5
    while data:
        try:
            n = os.write(fd, data)
            data = data[n:]
        except OSError as e:
            if e.errno != errno.EAGAIN or time.time() > end:
                raise
            select.select([], [fd], [], 0.2)


def do_open(dev, baud, bits, parity, stop, flow, dtr, rts):
    try:
        fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as e:
        code = {errno.EACCES: "perm", errno.EPERM: "perm", errno.ENOENT: "nofile", errno.ENODEV: "nofile",
                errno.ENXIO: "nofile", errno.EBUSY: "busy"}.get(e.errno, "other")
        fail(code, e, users_of(dev) if code in ("busy", "perm") else [])
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fail("busy", "port is locked by another program", users_of(dev))
    try:
        configure(fd, baud, bits, parity, stop, flow)
    except Exception as e:
        fail("config", e)
    set_line(fd, TM_DTR, dtr)
    set_line(fd, TM_RTS, rts)
    termios.tcflush(fd, termios.TCIFLUSH)
    out(b"O", json.dumps({"device": dev, "real": os.path.realpath(dev), "host": os.uname()[1]}))
    inbuf = b""
    last = None
    last_poll = 0
    while True:
        r, _, _ = select.select([fd, 0], [], [], 0.1)
        if fd in r:
            try:
                chunk = os.read(fd, 65536)
            except OSError as e:
                if e.errno == errno.EAGAIN:
                    chunk = None
                else:
                    fail("lost", e)
            if chunk == b"":
                fail("lost", "device disconnected")
            if chunk:
                out(b"D", chunk)
        if 0 in r:
            got = os.read(0, 65536)
            if not got:
                break          # SSH закрито
            inbuf += got
            while len(inbuf) >= 3:
                n = struct.unpack(">H", inbuf[1:3])[0]
                if len(inbuf) < 3 + n:
                    break
                kind, body, inbuf = inbuf[:1], inbuf[3:3 + n], inbuf[3 + n:]
                if kind == b"Q":
                    os.close(fd)
                    return
                try:
                    if kind == b"D":
                        write_all(fd, body)
                    elif kind == b"C":
                        control(fd, json.loads(body.decode()))
                except OSError as e:
                    fail("lost", e)
        now = time.time()
        if now - last_poll > 0.25:
            last_poll = now
            st = lines(fd)
            if st is not None and st != last:
                last = st
                out(b"L", json.dumps(st))
            if not os.path.exists(dev):
                fail("lost", "device disconnected")
    os.close(fd)


def main(argv):
    if argv and argv[0] == "list":
        return do_list()
    if len(argv) >= 9 and argv[0] == "open":
        stop = float(argv[5])
        return do_open(argv[1], int(argv[2]), int(argv[3]), argv[4], stop, argv[6], argv[7] == "1", argv[8] == "1")
    sys.stderr.write("usage: list | open <dev> <baud> <bits> <parity> <stop> <flow> <dtr> <rts>\n")
    sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
