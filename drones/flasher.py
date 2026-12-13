"""Прошивка польотних контролерів ArduPilot / PX4 через їхній USB-завантажувач (протокол px_uploader).

Файл прошивки (.apj для ArduPilot, .px4 для PX4) — JSON: board_id, image (zlib + base64), image_size …
Порядок: синхронізація → відомості про плату (версія завантажувача, board_id, обсяг flash) → перевірка, що прошивка
для цієї плати → стирання → запис блоками ≤ 252 байти → звірка CRC усієї flash → перезапуск.

Каталог прошивок ArduPilot (manifest.json.gz) дозволяє підібрати прошивку за board_id плати."""
from core.i18n import _T, _TF
import base64
import gzip
import json
import os
import time
import urllib.request
import zlib

from PyQt6.QtCore import QThread, pyqtSignal

INSYNC, OK, FAILED, INVALID, BAD_SILICON_REV = 0x12, 0x10, 0x11, 0x13, 0x14
EOC = 0x20
GET_SYNC, GET_DEVICE, CHIP_ERASE, PROG_MULTI, GET_CRC, REBOOT = 0x21, 0x22, 0x23, 0x27, 0x29, 0x30
INFO_BL_REV, INFO_BOARD_ID, INFO_BOARD_REV, INFO_FLASH_SIZE = 1, 2, 3, 4
PROG_MAX = 252
BL_REV_MIN, BL_REV_MAX = 3, 5
MANIFEST_URL = "https://firmware.ardupilot.org/manifest.json.gz"
# USB VID, під якими з'являються завантажувачі польотників: ArduPilot/pid.codes, 3DR/PX4, STM, CubePilot, Holybro,
# mRo, Hex/ProfiCNC, CUAV
BOOT_VIDS = {0x1209, 0x26AC, 0x0483, 0x2DAE, 0x3162, 0x35A7, 0x3171, 0x1FC9, 0x27AC}
# board_id відомих плат (для зручного підпису; повний перелік — у каталозі ArduPilot)
BOARD_NAMES = {9: "fmuv2/v3 (Pixhawk 1)", 11: "fmuv4 (Pixracer)", 13: "fmuv4pro", 50: "fmuv5 (Pixhawk 4)",
               51: "fmuv5x", 53: "fmuv6x (Pixhawk 6X)", 56: "fmuv6c (Pixhawk 6C)", 120: "CubeYellow", 136: "mRoX21",
               139: "Pixhawk 1 (1M)", 140: "CubeOrange", 1063: "CubeOrangePlus", 1013: "MatekH743", 1051: "SpeedyBeeF4",
               1003: "KakuteF7", 125: "omnibusf4pro", 1105: "SpeedyBeeF405v4", 1048: "KakuteH7"}


class FlashError(Exception):
    pass


# ------------------------------------------------------------------ файл прошивки
def load_firmware(path_or_bytes):
    """.apj / .px4 → {"board_id", "image" (bytes, кратно 4), "image_size", "description", "version", "summary", …}."""
    raw = path_or_bytes
    if isinstance(path_or_bytes, str):
        with open(path_or_bytes, "rb") as f:
            raw = f.read()
    try:
        d = json.loads(raw.decode("utf-8"))
        image = zlib.decompress(base64.b64decode(d["image"]))
        board = int(d["board_id"])
    except (ValueError, KeyError, TypeError, zlib.error, UnicodeDecodeError) as e:
        raise FlashError(_TF("це не прошивка .apj / .px4: {0}", e)) from None
    if d.get("image_size") and int(d["image_size"]) != len(image):
        raise FlashError(_TF("пошкоджений файл: розмір образу {0} ≠ заявленому {1}", len(image), d["image_size"]))
    image += b"\xff" * (-len(image) % 4)
    fw = {k: v for k, v in d.items() if k not in ("image", "extf_image")}
    fw.update(board_id=board, image=image, image_size=len(image),
              board_name=BOARD_NAMES.get(board, ""), has_extf=bool(d.get("extf_image")))
    return fw


def make_firmware(image, board_id, **extra):
    """Зворотне до load_firmware (тести, перепакування)."""
    d = dict(extra, board_id=board_id, image_size=len(image), magic="APJFWv1",
             image=base64.b64encode(zlib.compress(image, 9)).decode())
    return json.dumps(d).encode()


def crc_raw(data, state=0):
    """CRC32 як у завантажувачі: стандартна таблиця без початкової/кінцевої інверсії."""
    return zlib.crc32(data, state ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


def expected_crc(image, flash_size):
    pad = flash_size - len(image)
    if pad < 0:
        raise FlashError(_TF("образ ({0} байт) більший за flash плати ({1} байт)", len(image), flash_size))
    return crc_raw(image + b"\xff" * pad)


# ------------------------------------------------------------------ протокол
class Bootloader:
    """Розмова із завантажувачем через об'єкт порту з read(n) / write(b) / reset_input_buffer() (pyserial)."""

    def __init__(self, port):
        self.port = port
        self.info = {}

    def _recv(self, n, timeout=1.0):
        end = time.time() + timeout
        buf = b""
        while len(buf) < n:
            chunk = self.port.read(n - len(buf))
            if chunk:
                buf += chunk
            elif time.time() > end:
                raise FlashError(_TF("завантажувач не відповідає (отримано {0} з {1} байт)", len(buf), n))
        return buf

    def _sync_reply(self, timeout=1.0):
        b = self._recv(2, timeout)
        if b[0] != INSYNC:
            raise FlashError(_TF("неочікувана відповідь 0x{0:02x}", b[0]))
        if b[1] == INVALID:
            raise FlashError(_T("завантажувач не підтримує цю команду"))
        if b[1] == FAILED:
            raise FlashError(_T("завантажувач повідомив про збій операції"))
        if b[1] == BAD_SILICON_REV:
            raise FlashError(_T("ревізія мікроконтролера з відомою помилкою flash — прошивати небезпечно"))
        if b[1] != OK:
            raise FlashError(_TF("неочікувана відповідь 0x{0:02x}", b[1]))

    def sync(self, timeout=0.5):
        try:
            self.port.reset_input_buffer()
        except Exception:
            pass
        self.port.write(bytes([GET_SYNC, EOC]))
        self._sync_reply(timeout)

    def device(self, param):
        self.port.write(bytes([GET_DEVICE, param, EOC]))
        v = int.from_bytes(self._recv(4), "little")
        self._sync_reply()
        return v

    def identify(self):
        bl = self.device(INFO_BL_REV)
        if not BL_REV_MIN <= bl <= BL_REV_MAX:
            raise FlashError(_TF("версія завантажувача {0} не підтримується (потрібна {1}–{2})", bl, BL_REV_MIN, BL_REV_MAX))
        self.info = {"bl_rev": bl, "board_id": self.device(INFO_BOARD_ID), "board_rev": self.device(INFO_BOARD_REV),
                     "flash_size": self.device(INFO_FLASH_SIZE)}
        return self.info

    def erase(self, timeout=30.0):
        self.port.write(bytes([CHIP_ERASE, EOC]))
        self._sync_reply(timeout)

    def program(self, image, progress=None, cancelled=lambda: False):
        n = len(image)
        for ofs in range(0, n, PROG_MAX):
            if cancelled():
                raise FlashError(_T("скасовано"))
            chunk = image[ofs:ofs + PROG_MAX]
            self.port.write(bytes([PROG_MULTI, len(chunk)]) + chunk + bytes([EOC]))
            self._sync_reply(2.0)
            if progress:
                progress(min(n, ofs + len(chunk)), n)

    def crc(self):
        self.port.write(bytes([GET_CRC, EOC]))
        v = int.from_bytes(self._recv(4, 10.0), "little")
        self._sync_reply()
        return v

    def reboot(self):
        self.port.write(bytes([REBOOT, EOC]))
        try:
            self._sync_reply(0.5)
        except FlashError:
            pass               # частина завантажувачів перезапускається, не встигнувши відповісти


def flash(port, fw, log=lambda s: None, progress=lambda a, b: None, cancelled=lambda: False, force_board=False):
    """Повна прошивка через вже відкритий порт завантажувача → info."""
    bl = Bootloader(port)
    for _k in range(3):
        try:
            bl.sync()
            break
        except FlashError:
            time.sleep(0.1)
    else:
        bl.sync()
    info = bl.identify()
    log(_TF("Завантажувач v{0}, плата board_id {1} {2}, ревізія {3}, flash {4} КБ", info["bl_rev"], info["board_id"],
            BOARD_NAMES.get(info["board_id"], ""), info["board_rev"], info["flash_size"] // 1024))
    if info["board_id"] != fw["board_id"] and not force_board:
        raise FlashError(_TF("прошивка для board_id {0} ({1}), а плата — {2} ({3}). Оберіть прошивку для цієї плати.",
                             fw["board_id"], fw.get("board_name") or "?", info["board_id"],
                             BOARD_NAMES.get(info["board_id"], "?")))
    want = expected_crc(fw["image"], info["flash_size"])
    log(_T("Стираю flash…"))
    progress(0, 1)
    bl.erase()
    log(_TF("Записую {0} КБ…", len(fw["image"]) // 1024))
    bl.program(fw["image"], progress, cancelled)
    log(_T("Перевіряю CRC…"))
    got = bl.crc()
    if got != want:
        raise FlashError(_TF("CRC не збігається: плата 0x{0:08x}, очікувано 0x{1:08x}. Прошийте ще раз.", got, want))
    log(_T("CRC збігається. Перезапуск…"))
    bl.reboot()
    return info


# ------------------------------------------------------------------ пошук порту завантажувача
def candidate_ports(prefer=None):
    from serial_tools.ports import list_serial_ports
    ports = [p for p in list_serial_ports(include_virtual=False) if p.vid in BOOT_VIDS or "bl" in (p.description or "").lower()
             or "bootloader" in (p.product or "").lower()]
    names = [p.device for p in ports]
    if prefer and prefer not in names:
        names.insert(0, prefer)
    return names


def find_bootloader(open_port, ports_fn, timeout=30.0, cancelled=lambda: False, log=lambda s: None):
    """Перебирати порти, доки якийсь не відповість на GET_SYNC. open_port(name) → порт або виняток."""
    end = time.time() + timeout
    while time.time() < end:
        if cancelled():
            raise FlashError(_T("скасовано"))
        for name in ports_fn():
            try:
                port = open_port(name)
            except Exception:
                continue
            try:
                Bootloader(port).sync(0.3)
                log(_TF("Завантажувач знайдено: {0}", name))
                return name, port
            except Exception:
                try:
                    port.close()
                except Exception:
                    pass
        time.sleep(0.4)
    raise FlashError(_T("завантажувач не знайдено. Від'єднайте USB польотника й під'єднайте знову — завантажувач "
                        "активний кілька секунд після ввімкнення."))


def open_serial(name):
    import serial
    return serial.Serial(name, 115200, timeout=0.05, write_timeout=2)


# ------------------------------------------------------------------ каталог ArduPilot
def fetch_manifest(timeout=30):
    req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "dev-toolkit"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(gzip.decompress(r.read()))


def manifest_for_board(manifest, board_id, release="OFFICIAL"):
    """Прошивки .apj для board_id → [{"vehicle", "version", "platform", "url", "type"}], найновіші першими."""
    out = []
    for fw in manifest.get("firmware", []):
        if fw.get("format") != "apj" or int(fw.get("board_id", -1)) != board_id:
            continue
        if release and fw.get("mav-firmware-version-type") != release:
            continue
        out.append({"vehicle": fw.get("vehicletype", ""), "version": fw.get("mav-firmware-version", ""),
                    "platform": fw.get("platform", ""), "url": fw.get("url", ""),
                    "type": fw.get("mav-firmware-version-type", "")})

    def ver(v):
        try:
            return tuple(int(x) for x in v.split("."))
        except ValueError:
            return (0,)
    out.sort(key=lambda x: (x["vehicle"], ver(x["version"])), reverse=True)
    return out


def download(url, dest_dir, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "dev-toolkit"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, os.path.basename(url.split("?")[0]) or "firmware.apj")
    with open(path, "wb") as f:
        f.write(data)
    return path


class FlashWorker(QThread):
    """fw=None — лише визначити плату (board_id, flash) і повернути її до роботи."""
    log = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    done = pyqtSignal(bool, str)
    identified = pyqtSignal(dict)

    def __init__(self, fw, port=None, force_board=False, open_port=open_serial, ports_fn=None, timeout=30.0):
        super().__init__()
        self.fw = fw
        self.port_name = port
        self.force_board = force_board
        self.open_port = open_port
        self.ports_fn = ports_fn or (lambda: candidate_ports(self.port_name))
        self.timeout = timeout
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        port = None
        try:
            self.log.emit(_T("Шукаю завантажувач…"))
            name, port = find_bootloader(self.open_port, self.ports_fn, self.timeout, lambda: self._cancel, self.log.emit)
            if self.fw is None:
                bl = Bootloader(port)
                info = dict(bl.identify(), port=name, board_name=BOARD_NAMES.get(bl.info["board_id"], ""))
                bl.reboot()
                self.identified.emit(info)
                self.done.emit(True, _TF("Плата: board_id {0} {1}, flash {2} КБ, завантажувач v{3}", info["board_id"],
                                         info["board_name"], info["flash_size"] // 1024, info["bl_rev"]))
                return
            info = flash(port, self.fw, self.log.emit, self.progress.emit, lambda: self._cancel, self.force_board)
            self.done.emit(True, _TF("Прошито: {0}, board_id {1}", name, info["board_id"]))
        except FlashError as e:
            self.done.emit(False, str(e))
        except Exception as e:
            self.done.emit(False, f"{type(e).__name__}: {e}")
        finally:
            if port is not None:
                try:
                    port.close()
                except Exception:
                    pass
