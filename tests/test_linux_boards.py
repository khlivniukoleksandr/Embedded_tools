"""Linux-плати (Luckfox): ADB-клієнт проти фейкового adbd, ELF-заглушка, опитування, піни, прошивка, мережа ПК."""
import os
import struct
import subprocess
import sys
import threading
import socket
import zipfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from linux_boards import adb, flash as fl, hostnet, luckfox as L  # noqa: E402
from linux_boards.stublib import empty_shared_object  # noqa: E402


# ------------------------------------------------------------------ фейковий adbd
class FakeAdbd(threading.Thread):
    """Мінімальний adbd: CNXN, shell:<cmd> через локальний sh, sync: SEND/RECV у тимчасову теку."""

    def __init__(self, root, auth=False):
        super().__init__(daemon=True)
        self.root = root
        self.auth = auth
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]

    @staticmethod
    def _msg(cmd, a0, a1, data=b""):
        c = struct.unpack("<I", cmd)[0]
        return struct.pack("<6I", c, a0, a1, len(data), sum(data) & 0xFFFFFFFF, c ^ 0xFFFFFFFF) + data

    @staticmethod
    def _recv(s):
        h = b""
        while len(h) < 24:
            ch = s.recv(24 - len(h))
            if not ch:
                return None
            h += ch
        cmd, a0, a1, n, _, _ = struct.unpack("<6I", h)
        d = b""
        while len(d) < n:
            d += s.recv(n - len(d))
        return struct.pack("<I", cmd), a0, a1, d

    def path(self, p):
        return os.path.join(self.root, p.lstrip("/"))

    def run(self):
        s, _ = self.srv.accept()
        m = self._recv(s)
        if self.auth:
            s.sendall(self._msg(b"AUTH", 1, 0, b"x" * 20))
            s.close()
            return
        s.sendall(self._msg(b"CNXN", 0x01000000, 4096, b"device::ro.product.name=fake;\0"))
        my_id = 100
        while True:
            m = self._recv(s)
            if m is None:
                return
            cmd, a0, a1, data = m
            if cmd != b"OPEN":
                continue
            my_id += 1
            remote = a0
            service = data.rstrip(b"\0").decode()
            s.sendall(self._msg(b"OKAY", my_id, remote))
            if service.startswith("shell:"):
                out = subprocess.run(["sh", "-c", service[6:]], capture_output=True).stdout
                for i in range(0, len(out), 1000):          # кілька WRTE, кожен чекає OKAY
                    s.sendall(self._msg(b"WRTE", my_id, remote, out[i:i + 1000]))
                    self._recv(s)
                s.sendall(self._msg(b"CLSE", my_id, remote))
                self._recv(s)                                # CLSE від клієнта
            elif service == "sync:":
                buf = b""
                while True:
                    m = self._recv(s)
                    if m is None:
                        return
                    c2, _, _, d = m
                    if c2 == b"CLSE":
                        break
                    if c2 != b"WRTE":
                        continue
                    s.sendall(self._msg(b"OKAY", my_id, remote))
                    buf += d
                    while len(buf) >= 8:
                        tag, n = buf[:4], struct.unpack("<I", buf[4:8])[0]
                        if tag == b"SEND":
                            if len(buf) < 8 + n:
                                break
                            spec = buf[8:8 + n].decode()
                            buf = buf[8 + n:]
                            self._send_path = spec.rsplit(",", 1)[0]
                            self._send_data = b""
                        elif tag == b"DATA":
                            if len(buf) < 8 + n:
                                break
                            self._send_data += buf[8:8 + n]
                            buf = buf[8 + n:]
                        elif tag == b"DONE":
                            buf = buf[8:]
                            p = self.path(self._send_path)
                            os.makedirs(os.path.dirname(p), exist_ok=True)
                            with open(p, "wb") as f:
                                f.write(self._send_data)
                            s.sendall(self._msg(b"WRTE", my_id, remote, b"OKAY\0\0\0\0"))
                            self._recv(s)
                        elif tag == b"RECV":
                            if len(buf) < 8 + n:
                                break
                            p = self.path(buf[8:8 + n].decode())
                            buf = buf[8 + n:]
                            if os.path.exists(p):
                                data = open(p, "rb").read()
                                payload = b""
                                for i in range(0, len(data), 3000):
                                    part = data[i:i + 3000]
                                    payload += b"DATA" + struct.pack("<I", len(part)) + part
                                payload += b"DONE\0\0\0\0"
                            else:
                                msg = b"No such file"
                                payload = b"FAIL" + struct.pack("<I", len(msg)) + msg
                            for i in range(0, len(payload), 1500):
                                s.sendall(self._msg(b"WRTE", my_id, remote, payload[i:i + 1500]))
                                self._recv(s)
                        elif tag == b"QUIT":
                            buf = buf[8:]
                        else:
                            buf = b""


@pytest.mark.skipif(sys.platform == "win32", reason="потрібен sh")
def test_adb_shell_push_pull(tmp_path):
    srv = FakeAdbd(str(tmp_path))
    srv.start()
    with adb.AdbClient("127.0.0.1", srv.port) as c:
        assert "fake" in c.banner
        out, code = c.shell("echo hello; echo err >&2; exit 0")
        assert out.strip() == "hello" and code == 0
        out, code = c.shell("seq 1 3000")                # кілька WRTE
        assert out.split()[-1] == "3000" and code == 0
        assert c.shell("false")[1] == 1
        data = os.urandom(70000)
        c.push(data, "/root/blob.bin", 0o755)
        assert (tmp_path / "root" / "blob.bin").read_bytes() == data
        assert c.pull("/root/blob.bin") == data
        with pytest.raises(adb.AdbError):
            c.pull("/nope")
    srv.join(2)


def test_adb_auth_is_reported():
    srv = FakeAdbd("/tmp", auth=True)
    srv.start()
    with pytest.raises(adb.AdbError) as e:
        adb.AdbClient("127.0.0.1", srv.port).connect()
    assert "RSA" in str(e.value)


# ------------------------------------------------------------------ ELF-заглушка libmd
def test_stub_shared_object_structure():
    b = empty_shared_object("libmd.so.0")
    assert b[:4] == b"\x7fELF" and b[4] == 1 and b[5] == 1
    e_type, e_machine = struct.unpack_from("<HH", b, 16)
    assert e_type == 3 and e_machine == 40
    flags = struct.unpack_from("<I", b, 36)[0]
    assert flags == 0x05000400
    phoff, = struct.unpack_from("<I", b, 28)
    phnum, = struct.unpack_from("<H", b, 44)
    dyn = None
    for i in range(phnum):
        p_type, off, _va, _pa, filesz = struct.unpack_from("<5I", b, phoff + 32 * i)
        if p_type == 2:
            dyn = (off, filesz)
    tags = {}
    for i in range(0, dyn[1], 8):
        t, v = struct.unpack_from("<iI", b, dyn[0] + i)
        tags[t] = v
    strtab = tags[5]
    soname = b[strtab + tags[14]:].split(b"\0")[0]
    assert soname == b"libmd.so.0"
    assert 4 in tags and 6 in tags and tags[11] == 16


@pytest.mark.skipif(not __import__("shutil").which("readelf"), reason="немає readelf")
def test_stub_readelf(tmp_path):
    p = tmp_path / "libmd.so.0"
    p.write_bytes(empty_shared_object())
    out = subprocess.run(["readelf", "-d", "-h", str(p)], capture_output=True, text=True, env={"LANG": "C"}).stdout
    assert "libmd.so.0" in out and "ARM" in out and "DYN" in out


# ------------------------------------------------------------------ опитування й налаштування
PROBE_OUT = """@model=Luckfox Pico Mini B
@os=Buildroot 2023.02.6
@os_id=buildroot
@kernel=5.10.110
@hostname=luckfox
@epoch=1325
@uptime=1325.5
@mem=33560 15000
@cma=cma=24M
@rootfs=68696 3180
@usb_mode=peripheral
@running=adbd
@running=telnetd
@sshd=broken:libmd.so.0
@rootpw=set
@roothash=$1$dXmV8ZLO$eNAQzSYOgRkYMJRdsHwLS1
@ip=usb0 172.32.0.93/16
@iface=usb0 unknown 4a:23:8d:cf:3b:63
@dev=/dev/ttyS3
@cfg=SPI0_M0_CS_ENABLE=1
@cfg=UART3_M1_STATUS=0
@overlay=uart3m1
@luckfox_config=1
@usb_ip=172.32.0.93
"""


def test_parse_probe_and_problems():
    info = L.parse_probe(PROBE_OUT)
    assert info["board"] == "Luckfox Pico Mini B" and info["spec"]["soc"] == "RV1103"
    assert info["running"] == ["adbd", "telnetd"] and info["cfg"]["UART3_M1_STATUS"] == "0"
    assert info["clock_skew"] < -10 ** 8                    # 1970 рік
    assert L.is_default_password(info)
    rows = dict(L.summary_rows(info))
    assert "24M" in rows["Пам'ять ОС"] and "usb0 172.32.0.93/16" in rows["Адреси"]
    acts = [a for _lvl, _t, a in L.problems(info)]
    assert {"ssh", "time", "telnet", "password"} <= set(acts)
    # оверлей лишився, але в cfg вимкнено → вимкнено
    assert not L.func_enabled("UART3_M1", info)
    assert L.func_enabled("UART4_M1", {"cfg": {}, "overlay": ["uart4m1"]})


def test_md5_crypt_matches_openssl():
    # еталони: openssl passwd -1 -salt <salt> "pässword 1"
    assert L.md5_crypt("pässword 1", "abcdefgh") == "$1$abcdefgh$IMzVET/M1yYukWiD32Z.T0"
    assert L.md5_crypt("pässword 1", "Xy12") == "$1$Xy12$LECIoHPo1igMkBi9M2xd30"
    assert L.md5_crypt("luckfox", "dXmV8ZLO") == "$1$dXmV8ZLO$eNAQzSYOgRkYMJRdsHwLS1"
    h = L.md5_crypt("x")
    assert h.startswith("$1$") and len(h.split("$")[2]) == 8


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="GNU/BusyBox sed -i (BSD sed інший)")
def test_password_command_edits_shadow(tmp_path):
    shadow = tmp_path / "shadow"
    shadow.write_text("root:$1$old$xxxxxxxxxxxxxxxxxxxxxx:19664::::::\ndaemon:*:::::::\n")
    cmd = L.password_command("root", "n3w/pa$s").replace("/etc/shadow", str(shadow))
    r = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    line = shadow.read_text().splitlines()[0]
    h = line.split(":")[1]
    assert L.md5_crypt("n3w/pa$s", h.split("$")[2]) == h
    assert shadow.read_text().splitlines()[1] == "daemon:*:::::::"


def test_command_builders():
    assert "date -u -s '1970-01-01 00:00:10'" in L.time_command(10, "EET-2")
    assert "/etc/TZ" in L.time_command(10, "EET-2")
    with pytest.raises(ValueError):
        L.hostname_command("bad name")
    assert "hostname pico1" in L.hostname_command("pico1")
    with pytest.raises(ValueError):
        L.authorized_key_command("not a key")
    k = L.authorized_key_command("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFE me@pc")
    assert "authorized_keys" in k and "chown 0:0 / /root" in k
    assert "chown 0:0 / /root" in L.SSH_START
    with pytest.raises(ValueError):
        L.usb_ip_command("300.1.1.1")
    assert L.prefix_to_mask(24) == "255.255.255.0" and L.prefix_to_mask(22) == "255.255.252.0"
    eth = L.eth_command("static", "192.168.1.50", 24, "192.168.1.1", "1.1.1.1")
    assert "ifconfig eth0 192.168.1.50 netmask 255.255.255.0" in eth and "S99edt_eth0" in eth
    w = L.wifi_command('my "net"', "password1")
    assert 'ssid="my \\"net\\""' in w
    with pytest.raises(ValueError):
        L.wifi_command("x", "short")
    assert "luckfox_uart_app 1 3 1" in L.func_command("UART3_M1", True)
    assert "luckfox_i2c_app 0 4 2 400000" in L.func_command("I2C4_M2", False, 400000)
    assert "luckfox_usb_app host" in L.usb_mode_command("host")
    assert L.lfc_ok("x\n__LFC_OK") == (True, "x")
    assert L.lfc_ok("[luckfox-config] error:PWM2 and SPI cannot be enabled")[0] is False


MINI_DIAGRAM = """                                Luckfox_Pico_MiniA/B
                                     + -USB- +
          -               -     VBUS |       | 1V8      -             -
          -               -      GND |       | GND      -             -
 PWM2_M2  - SPI0_M0_CS0   - GPIO1_C0 |       | GPIO1_C7 -             - PWM11_M1
 PWM8_M1  - UART4_M1_RX   - GPIO1_C4 |       | GPIO1_D1 -*UART3_M1_RX - PWM10_M2
 PWM9_M1  - UART4_M1_TX   - GPIO1_C5 |       | GPIO1_D0 -*UART3_M1_TX - PWM3_M2
                                     + - + - +
"""


def test_parse_pins():
    title, rows, funcs = L.parse_pins(MINI_DIAGRAM)
    assert title == "Luckfox_Pico_MiniA/B" and len(rows) == 5
    assert rows[0][1:3] == ("VBUS", "1V8")
    assert rows[3] == (["UART4_M1_RX", "PWM8_M1"], "GPIO1_C4", "GPIO1_D1", ["*UART3_M1_RX", "PWM10_M2"])
    assert funcs["UART3_M1"]["pins"] == ["GPIO1_D1", "GPIO1_D0"] and funcs["UART3_M1"]["bus"] == 3
    assert funcs["SPI0_M0"]["kind"] == "SPI" and "PWM11_M1" in funcs
    assert L.func_device("UART3_M1") == "/dev/ttyS3" and L.func_device("I2C4_M2") == "/dev/i2c-4"


def test_host_posix_tz_format():
    tz = L.host_posix_tz()
    assert tz and " " not in tz


# ------------------------------------------------------------------ прошивка
def _rkfw(path, year=2025, mon=3, day=13):
    h = bytearray(64)
    h[:4] = b"RKFW"
    struct.pack_into("<HBBBB", h, 14, year, mon, day, 10, 20)
    h[21:25] = b"6011"
    with open(path, "wb") as f:
        f.write(bytes(h) + b"\0" * 4096)


def test_image_names_and_checks(tmp_path):
    assert fl.image_board("Luckfox_Pico_Mini_B_Flash_250313.zip")[:3] == ("mini_b", ["Luckfox Pico Mini B"], "flash")
    assert fl.image_board("Luckfox_Pico_Pro_Max_Flash_250607")[0] == "pro_max"
    assert fl.image_board("Luckfox_Pico_Mini_B_MicroSD_250313")[2] == "sd"
    assert fl.image_board("Luckfox_Pico_Ultra_eMMC_260604")[:3:2] == ("ultra", "emmc")
    assert fl.image_date("Luckfox_Pico_Mini_B_Flash_250313") == "2025-03-13"
    d = tmp_path / "Luckfox_Pico_Mini_B_Flash_250313"
    d.mkdir()
    _rkfw(d / "update.img")
    img, notes = fl.check_image(str(d), "Luckfox Pico Mini B")
    assert img.endswith("update.img") and not [t for lvl, t in notes if lvl == "err"]
    assert fl.read_rkfw(img)["date"].startswith("2025-03-13")
    _img, notes = fl.check_image(str(d), "Luckfox Pico Max")
    assert any(lvl == "err" for lvl, _ in notes)               # образ для іншої плати
    sd = tmp_path / "Luckfox_Pico_Mini_B_MicroSD_250313"
    sd.mkdir()
    (sd / "boot.img").write_bytes(b"x")
    _img, notes = fl.check_image(str(sd), "Luckfox Pico Mini B")
    assert any("microSD" in t for lvl, t in notes if lvl == "err")
    bad = tmp_path / "Luckfox_Pico_Mini_B_Flash_1" / "update.img"
    bad.parent.mkdir()
    bad.write_bytes(b"NOPE" * 20)
    _img, notes = fl.check_image(str(bad.parent), "")
    assert any("RKFW" in t for lvl, t in notes)


def test_extract_zip_safely(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "data_dir", lambda: str(tmp_path / "data"))
    z = tmp_path / "Luckfox_Pico_Mini_B_Flash_250313.zip"
    _rkfw(tmp_path / "u.img")
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(tmp_path / "u.img", "Luckfox_Pico_Mini_B_Flash_250313/update.img")
        zf.writestr("../evil.txt", "x")
    got = []
    out = fl.extract_zip(str(z), got.append)
    assert os.path.exists(os.path.join(out, "Luckfox_Pico_Mini_B_Flash_250313", "update.img"))
    assert not (tmp_path / "data" / "luckfox_images" / "evil.txt").exists()
    assert not (tmp_path / "data" / "evil.txt").exists() and got and got[-1] == 100
    assert fl.find_update_img(out).endswith("update.img")
    assert fl.extract_zip(str(z)) == out                    # другий раз — з кешу


def test_upgrade_tool_output_parsing():
    p = fl.ProgressParser()
    log = ("Using /opt/config.ini\nLoading firmware...\nSupport Type:RV1106\tFW Ver:1.0.00\tFW Time:2025-03-13\n"
           "Check Chip Success\nDownload Boot Start\nDownload Boot Success\nWait For Maskrom Start\n"
           "Wait For Maskrom Success\nDownload Firmware Start\nDownload Image... (5%)\r"
           "Download Image... (55%)\rDownload Image... (100%)\nCheck Image... (100%)\n"
           "Download Firmware Success\nUpgrade firmware ok.\n")
    p.feed(log)
    assert p.success and p.percent == 100 and not p.errors and p.stage
    p2 = fl.ProgressParser()
    p2.feed("No found rockusb,Rescan press <R>,Quit press <Q>:")
    assert p2.prompt and "BOOT" in fl.explain(p2.errors)
    p3 = fl.ProgressParser()
    p3.feed("ERROR:CheckChip-->Chip is not match,firmware(0x1),device(0x2)\n")
    assert "чипа" in fl.explain(p3.errors) or "RV1103" in fl.explain(p3.errors)
    devs = fl.parse_devices("List of rockusb connected(1)\nDevNo=1\tVid=0x2207,Pid=0x110c,LocationID=106\t"
                            "Mode=Maskrom\tSerialNo=\n")
    assert devs == [{"no": 1, "vid": 0x2207, "pid": 0x110c, "loc": "106", "mode": "Maskrom", "serial": ""}]


def test_find_upgrade_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "data_dir", lambda: str(tmp_path))
    assert fl.find_upgrade_tool(str(tmp_path / "missing")) in ("", __import__("shutil").which("upgrade_tool") or "")
    t = tmp_path / "upgrade_tool"
    t.write_text("#!/bin/sh\n")
    t.chmod(0o755)
    assert fl.find_upgrade_tool(str(t)) == str(t)


# ------------------------------------------------------------------ USB і мережа ПК
def _fake_usb(base, name, pid, ifaces):
    d = base / name
    d.mkdir(parents=True)
    for k, v in {"idVendor": "2207", "idProduct": f"{pid:04x}", "bcdDevice": "0310", "product": "rk3xxx",
                 "serial": "abc", "busnum": "6", "devnum": "4"}.items():
        (d / k).write_text(v + "\n")
    for i, (cls, net) in enumerate(ifaces):
        idir = d / f"{name}:1.{i}"
        idir.mkdir()
        (idir / "bInterfaceClass").write_text(f"{cls:02x}\n")
        (idir / "bInterfaceSubClass").write_text("01\n")
        (idir / "bInterfaceProtocol").write_text("03\n")
        if net:
            (idir / "net" / net).mkdir(parents=True)


@pytest.mark.skipif(sys.platform == "win32", reason="sysfs-імена з «:» недопустимі у Windows")
def test_scan_rockchip(tmp_path):
    _fake_usb(tmp_path, "6-1", 0x0019, [(0xE0, "enx4a238dcf3b63"), (0x0A, None), (0xFF, None)])
    _fake_usb(tmp_path, "3-2", 0x110C, [(0xFF, None)])
    (tmp_path / "1-1").mkdir()
    (tmp_path / "1-1" / "idVendor").write_text("1532\n")
    devs = {d.path: d for d in hostnet.scan_rockchip(str(tmp_path))}
    assert set(devs) == {"6-1", "3-2"}
    assert devs["6-1"].mode == "run" and devs["6-1"].net == ["enx4a238dcf3b63"]
    assert devs["3-2"].mode == "flash" and devs["3-2"].devnode == "/dev/bus/usb/006/004"
    assert "Maskrom" in devs["3-2"].title


def test_host_subnet_and_nm_commands(monkeypatch):
    assert hostnet.same_subnet(["172.32.0.100/24"]) and not hostnet.same_subnet(["192.168.0.5/24"])
    assert not hostnet.same_subnet(["bad"])
    monkeypatch.setattr(hostnet, "nm_profile_exists", lambda: False)
    add, up = hostnet.nm_commands("enx1")
    assert add[:4] == ["nmcli", "connection", "add", "type"] and "172.32.0.100/24" in add
    assert add[add.index("ipv4.never-default") + 1] == "yes" and add[add.index("connection.autoconnect") + 1] == "no"
    assert up[-2:] == ["ifname", "enx1"]
    monkeypatch.setattr(hostnet, "nm_profile_exists", lambda: True)
    mod = hostnet.nm_commands("enx1")[0]
    assert mod[2] == "modify" and mod[mod.index("match.driver") + 1] == ""


# ------------------------------------------------------------------ сторінка
def test_page_builds_without_board(monkeypatch, qapp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(hostnet, "scan_rockchip", lambda base=None: [])
    from linux_boards.page import LinuxBoardsPage
    p = LinuxBoardsPage()
    assert p.tabs.count() == 6 and not p.btn_refresh.isEnabled()
    p.info = L.parse_probe(PROBE_OUT)
    p.pins = L.parse_pins(MINI_DIAGRAM)
    p._fill_overview()
    p._fill_setup()
    p._fill_pins()
    p._fill_network()
    assert p.tbl_funcs.rowCount() >= 3 and "libmd.so.0" in p.lbl_ssh.text()
    app.processEvents()
    p.shutdown()


def test_flash_and_setup_flow(monkeypatch, tmp_path, qapp):
    """Плата працює → режим прошивки → прошивка → завантаження → налаштування (без справжнього upgrade_tool)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication, QMessageBox
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(hostnet, "scan_rockchip", lambda base=None: [])
    from linux_boards import page as pg
    monkeypatch.setattr(pg.QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    p = pg.LinuxBoardsPage()
    img = tmp_path / "update.img"
    img.write_bytes(b"RKFW" + b"\0" * 64)
    p._image = str(img)
    p._image_errors = []
    monkeypatch.setattr(p, "check_image", lambda: None)
    p._tool = "/bin/true"
    p.chk_flash_setup.setChecked(True)
    assert "налаштувати" in p.btn_flash.text() or "set up" in p.btn_flash.text()

    class Link:
        label = "adb"

        def __init__(self):
            self.cmds = []

        def run(self, cmd, timeout=30):
            self.cmds.append(cmd)
            return "", 0

        def close(self):
            pass
    link = Link()
    p.link, p.info = link, L.parse_probe(PROBE_OUT)
    p.start_flash()
    assert p._flow == "wait_loader" and p.link is None
    loop = QEventLoop()
    QTimer.singleShot(300, loop.quit)
    loop.exec()
    assert L.REBOOT_LOADER in link.cmds

    went = []
    monkeypatch.setattr(p, "_flash_go", lambda src: went.append(src))
    dev = hostnet.RkDevice("1-1", 0x110C, product="Loader", ifaces=[(0xFF, 6, 5, "")])
    assert dev.mode == "flash"
    p.devices = [dev]
    p._flash_devices_changed([dev])
    assert p._flow == "flashing"
    QTimer.singleShot(1700, loop.quit)
    loop.exec()
    assert went == [str(img)]

    p.parser = pg.fl.ProgressParser()
    p.parser.success = True
    p._tool_done(0, None)
    assert p._flow == "wait_boot" and p.btn_flash_stop.isEnabled()

    setups = []
    monkeypatch.setattr(p, "setup_all", lambda: setups.append(1))
    p.link = link
    p._on_info(L.parse_probe(PROBE_OUT))
    QTimer.singleShot(500, loop.quit)
    loop.exec()
    assert setups == [1] and p._flow is None and p.btn_flash.isEnabled()

    # скасування під час очікування
    p._flow_begin("wait_boot", str(img))
    p.stop_flash()
    assert p._flow is None
    p.shutdown()
