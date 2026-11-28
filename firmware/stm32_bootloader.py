"""Протокол вбудованого UART-загрузчика STM32 (ST AN3155) — без зовнішніх утиліт.

Підключення: USB-UART адаптер → USART1 (зазвичай PA9=TX, PA10=RX), 8E1. BOOT0=1 + RESET → загрузчик.
Керування BOOT0/NRST через RTS/DTR адаптера — необов'язково (див. BOOT_MODES)."""
from core.i18n import _T, _TF
import time

ACK, NACK = 0x79, 0x1F

CMD_GET, CMD_GET_VERSION, CMD_GET_ID = 0x00, 0x01, 0x02
CMD_READ, CMD_GO, CMD_WRITE = 0x11, 0x21, 0x31
CMD_ERASE, CMD_EXT_ERASE = 0x43, 0x44
CMD_WRITE_PROTECT, CMD_WRITE_UNPROTECT = 0x63, 0x73
CMD_READOUT_PROTECT, CMD_READOUT_UNPROTECT = 0x82, 0x92

CMD_NAMES = {0x00: "Get", 0x01: "Get Version", 0x02: "Get ID", 0x11: "Read Memory", 0x21: "Go", 0x31: "Write Memory",
             0x43: "Erase", 0x44: "Extended Erase", 0x50: "Special", 0x51: "Extended Special", 0x63: "Write Protect",
             0x73: "Write Unprotect", 0x82: "Readout Protect", 0x92: "Readout Unprotect", 0xA1: "Get Checksum"}

FLASH_BASE = 0x08000000

_F1 = (0x1FFFF7E0, 0x1FFFF7E8)
_F0F3 = (0x1FFFF7CC, 0x1FFFF7AC)
_F4 = (0x1FFF7A22, 0x1FFF7A10)
_L4G = (0x1FFF75E0, 0x1FFF7590)
_L1A = (0x1FF8004C, 0x1FF80050)
_L1B = (0x1FF800CC, 0x1FF800D0)
_L0 = (0x1FF8007C, 0x1FF80050)
_H7 = (0x1FF1E880, 0x1FF1E800)
_F7 = (0x1FF0F442, 0x1FF0F420)
_F72 = (0x1FF07A22, 0x1FF07A10)
_H5 = (0x08FFF80C, 0x08FFF800)
_L5 = (0x0BFA05E0, 0x0BFA0590)
_U5 = (0x0BFA07A0, 0x0BFA0700)
_C0 = (0x1FFF75A0, 0x1FFF7550)

# PID → (назва, (адреса регістра обсягу flash у КБ, адреса UID 96 біт), родина для openocd)
DEVICES = {
    0x412: ("STM32F10x Low-density", _F1, "stm32f1x"), 0x410: ("STM32F10x Medium-density (F103C8/CB…)", _F1, "stm32f1x"),
    0x414: ("STM32F10x High-density", _F1, "stm32f1x"), 0x430: ("STM32F10x XL-density", _F1, "stm32f1x"),
    0x418: ("STM32F105/107 Connectivity", _F1, "stm32f1x"), 0x420: ("STM32F100 Value Line", _F1, "stm32f1x"),
    0x428: ("STM32F100 Value Line High-density", _F1, "stm32f1x"),
    0x444: ("STM32F03x", _F0F3, "stm32f0x"), 0x445: ("STM32F04x / F070x6", _F0F3, "stm32f0x"),
    0x440: ("STM32F030x8 / F05x", _F0F3, "stm32f0x"), 0x448: ("STM32F07x", _F0F3, "stm32f0x"),
    0x442: ("STM32F09x / F030xC", _F0F3, "stm32f0x"),
    0x411: ("STM32F2xx", _F4, "stm32f2x"),
    0x422: ("STM32F302xB/C / F303xB/C / F358", _F0F3, "stm32f3x"), 0x432: ("STM32F37x", _F0F3, "stm32f3x"),
    0x438: ("STM32F303x6/8 / F334 / F328", _F0F3, "stm32f3x"), 0x439: ("STM32F301 / F302x6/8 / F318", _F0F3, "stm32f3x"),
    0x446: ("STM32F302xD/E / F303xD/E / F398", _F0F3, "stm32f3x"),
    0x413: ("STM32F405/407/415/417", _F4, "stm32f4x"), 0x419: ("STM32F42x/43x", _F4, "stm32f4x"),
    0x421: ("STM32F446", _F4, "stm32f4x"), 0x423: ("STM32F401xB/C", _F4, "stm32f4x"),
    0x433: ("STM32F401xD/E", _F4, "stm32f4x"), 0x431: ("STM32F411xC/E", _F4, "stm32f4x"),
    0x441: ("STM32F412", _F4, "stm32f4x"), 0x458: ("STM32F410", _F4, "stm32f4x"),
    0x463: ("STM32F413/423", _F4, "stm32f4x"), 0x434: ("STM32F469/479", _F4, "stm32f4x"),
    0x449: ("STM32F74x/75x", _F7, "stm32f7x"), 0x451: ("STM32F76x/77x", _F7, "stm32f7x"),
    0x452: ("STM32F72x/73x", _F72, "stm32f7x"),
    0x466: ("STM32G03x/G04x", _L4G, "stm32g0x"), 0x460: ("STM32G07x/G08x", _L4G, "stm32g0x"),
    0x456: ("STM32G05x/G06x", _L4G, "stm32g0x"), 0x467: ("STM32G0Bx/G0Cx", _L4G, "stm32g0x"),
    0x468: ("STM32G431/G441", _L4G, "stm32g4x"), 0x469: ("STM32G47x/G48x", _L4G, "stm32g4x"),
    0x479: ("STM32G491/G4A1", _L4G, "stm32g4x"),
    0x443: ("STM32C011/C031", _C0, "stm32c0x"), 0x453: ("STM32C051/C091/C092", _C0, "stm32c0x"),
    0x493: ("STM32C071", _C0, "stm32c0x"),
    0x450: ("STM32H74x/75x", _H7, "stm32h7x"), 0x480: ("STM32H7A3/H7B3/H7B0", _H5, "stm32h7x"),
    0x483: ("STM32H72x/73x", _H7, "stm32h7x"),
    0x474: ("STM32H503", _H5, "stm32h5x"), 0x484: ("STM32H56x/H57x", _H5, "stm32h5x"),
    0x416: ("STM32L1xx Cat.1", _L1A, "stm32l1"), 0x429: ("STM32L1xx Cat.2", _L1A, "stm32l1"),
    0x427: ("STM32L1xx Cat.3", _L1B, "stm32l1"), 0x436: ("STM32L1xx Cat.4/Cat.5", _L1B, "stm32l1"),
    0x437: ("STM32L1xx Cat.5/Cat.6", _L1B, "stm32l1"),
    0x457: ("STM32L01x/L02x", _L0, "stm32l0"), 0x425: ("STM32L03x/L04x", _L0, "stm32l0"),
    0x417: ("STM32L05x/L06x", _L0, "stm32l0"), 0x447: ("STM32L07x/L08x", _L0, "stm32l0"),
    0x464: ("STM32L41x/L42x", _L4G, "stm32l4x"), 0x435: ("STM32L43x/L44x", _L4G, "stm32l4x"),
    0x462: ("STM32L45x/L46x", _L4G, "stm32l4x"), 0x415: ("STM32L47x/L48x", _L4G, "stm32l4x"),
    0x461: ("STM32L49x/L4Ax", _L4G, "stm32l4x"), 0x470: ("STM32L4Rx/L4Sx", _L4G, "stm32l4x"),
    0x471: ("STM32L4P5/L4Q5", _L4G, "stm32l4x"),
    0x472: ("STM32L552/L562", _L5, "stm32l5x"),
    0x482: ("STM32U575/U585", _U5, "stm32u5x"), 0x481: ("STM32U59x/U5Ax", _U5, "stm32u5x"),
    0x495: ("STM32WB55/WB35", _L4G, "stm32wbx"), 0x494: ("STM32WB10/WB15", _L4G, "stm32wbx"),
    0x497: ("STM32WLE5/WL55", _L4G, "stm32wlx"),
}

# Як увімкнути загрузчик через лінії адаптера. Значення pyserial: True = лінія активна = на виводі НИЗЬКИЙ рівень.
BOOT_MODES = {
    "none": _T("Вручну (BOOT0=1, натиснути RESET)"),
    "dtr_reset_rts_boot0": "DTR → NRST, RTS → BOOT0",
    "rts_reset_dtr_boot0": "RTS → NRST, DTR → BOOT0",
}


class BootloaderError(Exception):
    pass


def device_info(pid):
    return DEVICES.get(pid, (_TF('Невідомий STM32 (PID 0x{0:03X})', pid), None, None))


class Stm32Bootloader:
    def __init__(self, ser, log=None):
        self.ser = ser
        self.timeout = 1.0
        if not ser.timeout or ser.timeout > 0.2:
            ser.timeout = 0.1   # короткий таймаут порту; довгі очікування — через власний дедлайн
        self.log = log or (lambda *a, **k: None)
        self.version = None
        self.commands = []
        self.pid = None

    # ------------------------- низький рівень -------------------------
    def _read(self, n, timeout=None):
        """Читати n байт до дедлайну. ser.timeout не змінюємо (це переналаштовує порт і повільно)."""
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        data = b""
        while len(data) < n:
            chunk = self.ser.read(n - len(data))
            if chunk:
                data += chunk
            elif time.time() > deadline:
                break
        return data

    def _ack(self, what, timeout=None):
        b = self._read(1, timeout)
        if not b:
            raise BootloaderError(_TF('{0}: немає відповіді (таймаут)', what))
        if b[0] == ACK:
            return
        if b[0] == NACK:
            raise BootloaderError(_TF('{0}: NACK (команду відхилено — захист читання/запису або неправильна адреса?)', what))
        raise BootloaderError(_TF('{0}: несподіваний байт 0x{1:02X}', what, b[0]))

    def _write(self, data):
        self.ser.write(bytes(data))
        self.ser.flush()

    def _cmd(self, c, timeout=None):
        self.ser.reset_input_buffer()
        self._write([c, c ^ 0xFF])
        self._ack(CMD_NAMES.get(c, hex(c)), timeout)

    @staticmethod
    def _addr(a):
        b = a.to_bytes(4, "big")
        return b + bytes([b[0] ^ b[1] ^ b[2] ^ b[3]])

    # ------------------------- вхід у загрузчик -------------------------
    def enter_bootloader(self, mode="none", invert_boot0=False):
        if mode == "none":
            return
        reset_line, boot_line = ("dtr", "rts") if mode == "dtr_reset_rts_boot0" else ("rts", "dtr")

        def set_line(name, active):
            setattr(self.ser, name, active)

        # BOOT0 = 1: на виводі високий рівень → лінію відпускаємо (False), якщо не інвертовано
        set_line(boot_line, invert_boot0)
        set_line(reset_line, True)       # NRST низький
        time.sleep(0.1)
        set_line(reset_line, False)      # відпустити reset
        time.sleep(0.15)
        self.ser.reset_input_buffer()

    def leave_bootloader(self, mode="none", invert_boot0=False):
        """BOOT0=0 і reset — запуск програми з flash."""
        if mode == "none":
            return False
        reset_line, boot_line = ("dtr", "rts") if mode == "dtr_reset_rts_boot0" else ("rts", "dtr")
        setattr(self.ser, boot_line, not invert_boot0)
        setattr(self.ser, reset_line, True)
        time.sleep(0.1)
        setattr(self.ser, reset_line, False)
        time.sleep(0.05)
        # відпускаємо BOOT0, щоб лінія не тримала вивід (після старту він уже не важливий)
        setattr(self.ser, boot_line, invert_boot0)
        return True

    def sync(self, attempts=5):
        for i in range(attempts):
            self.ser.reset_input_buffer()
            self._write([0x7F])
            b = self._read(1, 0.5)
            if b and b[0] == ACK:
                return True
            if b and b[0] == NACK:
                # вже синхронізований раніше — це теж нормально
                return True
            time.sleep(0.1)
        raise BootloaderError(_T("Немає відповіді від загрузчика STM32.\n"
                              "Перевірте: BOOT0=1 і RESET, TX↔RX перехрещені, GND спільний, USART1 (PA9/PA10), "
                              "парність Even (8E1), швидкість ≤ 115200."))

    # ------------------------- команди -------------------------
    def get(self):
        self._cmd(CMD_GET)
        n = self._read(1)
        if not n:
            raise BootloaderError(_T("Get: немає даних"))
        data = self._read(n[0] + 1)
        self._ack(_T("Get (кінець)"))
        self.version = data[0]
        self.commands = list(data[1:])
        return self.version, self.commands

    def get_version(self):
        self._cmd(CMD_GET_VERSION)
        d = self._read(3)
        self._ack(_T("Get Version (кінець)"))
        return d

    def get_id(self):
        self._cmd(CMD_GET_ID)
        n = self._read(1)
        if not n:
            raise BootloaderError(_T("Get ID: немає даних"))
        pid = self._read(n[0] + 1)
        self._ack(_T("Get ID (кінець)"))
        self.pid = int.from_bytes(pid, "big")
        return self.pid

    def read_memory(self, addr, n):
        if not 1 <= n <= 256:
            raise ValueError(_T("n має бути 1..256"))
        self._cmd(CMD_READ)
        self._write(self._addr(addr))
        self._ack(_TF('Read 0x{0:08X} (адреса)', addr))
        self._write([n - 1, (n - 1) ^ 0xFF])
        self._ack(_T("Read (довжина)"))
        data = self._read(n)
        if len(data) != n:
            raise BootloaderError(_TF('Read: отримано {0} з {1} байт', len(data), n))
        return data

    def write_memory(self, addr, data):
        if not data:
            return
        if len(data) > 256:
            raise ValueError(_T("макс. 256 байт"))
        if len(data) % 4:
            data = bytes(data) + b"\xFF" * (4 - len(data) % 4)
        self._cmd(CMD_WRITE)
        self._write(self._addr(addr))
        self._ack(_TF('Write 0x{0:08X} (адреса)', addr))
        n = len(data) - 1
        chk = n
        for b in data:
            chk ^= b
        self._write(bytes([n]) + bytes(data) + bytes([chk]))
        self._ack(_TF('Write 0x{0:08X} (дані)', addr), timeout=2)

    def go(self, addr=FLASH_BASE):
        self._cmd(CMD_GO)
        self._write(self._addr(addr))
        self._ack(_T("Go (адреса)"))

    def mass_erase(self):
        if CMD_EXT_ERASE in self.commands:
            self._cmd(CMD_EXT_ERASE)
            self._write([0xFF, 0xFF, 0x00])
            self._ack(_T("Extended Erase (масове)"), timeout=120)
        else:
            self._cmd(CMD_ERASE)
            self._write([0xFF, 0x00])
            self._ack(_T("Erase (масове)"), timeout=60)

    def erase_pages(self, pages):
        pages = list(pages)
        if not pages:
            return
        if CMD_EXT_ERASE in self.commands:
            for i in range(0, len(pages), 64):
                chunk = pages[i:i + 64]
                self._cmd(CMD_EXT_ERASE)
                n = len(chunk) - 1
                payload = n.to_bytes(2, "big") + b"".join(p.to_bytes(2, "big") for p in chunk)
                chk = 0
                for b in payload:
                    chk ^= b
                self._write(payload + bytes([chk]))
                self._ack(_T("Extended Erase (сторінки)"), timeout=60)
        else:
            for i in range(0, len(pages), 255):
                chunk = pages[i:i + 255]
                self._cmd(CMD_ERASE)
                n = len(chunk) - 1
                payload = bytes([n]) + bytes(chunk)
                chk = 0
                for b in payload:
                    chk ^= b
                self._write(payload + bytes([chk]))
                self._ack(_T("Erase (сторінки)"), timeout=30)

    def readout_unprotect(self):
        self._cmd(CMD_READOUT_UNPROTECT)
        self._ack("Readout Unprotect", timeout=120)

    def readout_protect(self):
        self._cmd(CMD_READOUT_PROTECT)
        self._ack("Readout Protect", timeout=10)

    def write_unprotect(self):
        self._cmd(CMD_WRITE_UNPROTECT)
        self._ack("Write Unprotect", timeout=10)

    # ------------------------- високий рівень -------------------------
    def identify(self):
        """→ dict: pid, name, bootloader, commands, flash_kb, uid."""
        ver, cmds = self.get()
        pid = self.get_id()
        name, regs, family = device_info(pid)
        info = {"pid": pid, "name": name, "family": family, "bootloader": f"{ver >> 4}.{ver & 0xF}",
                "commands": [CMD_NAMES.get(c, f"0x{c:02X}") for c in cmds], "flash_kb": None, "uid": None,
                "rdp": False}
        if regs and CMD_READ in cmds:
            try:
                fs = self.read_memory(regs[0], 2)
                kb = int.from_bytes(fs, "little")
                if 0 < kb <= 8192:
                    info["flash_kb"] = kb
            except BootloaderError as e:
                if "NACK" in str(e):
                    info["rdp"] = True
            if not info["rdp"]:
                try:
                    info["uid"] = self.read_memory(regs[1], 12).hex().upper()
                except BootloaderError:
                    pass
        return info

    def write_image(self, segments, progress=None, cancel=None, block=256):
        total = sum(len(d) for _, d in segments) or 1
        done = 0
        for addr, data in segments:
            for off in range(0, len(data), block):
                if cancel and cancel():
                    raise BootloaderError(_T("Скасовано"))
                chunk = data[off:off + block]
                if chunk.count(0xFF) == len(chunk) and len(segments) == 1 and off > 0:
                    done += len(chunk)   # стерта flash вже = 0xFF; пропускаємо порожні блоки
                    continue
                self.write_memory(addr + off, chunk)
                done += len(chunk)
                if progress:
                    progress(done * 100 // total, _TF('Запис 0x{0:08X}', addr + off))

    def verify_image(self, segments, progress=None, cancel=None, block=256):
        total = sum(len(d) for _, d in segments) or 1
        done = 0
        for addr, data in segments:
            for off in range(0, len(data), block):
                if cancel and cancel():
                    raise BootloaderError(_T("Скасовано"))
                want = data[off:off + block]
                got = self.read_memory(addr + off, len(want))
                if got != want:
                    bad = next(i for i in range(len(want)) if got[i] != want[i])
                    raise BootloaderError(_TF('Верифікація: розбіжність за адресою 0x{0:08X} (очікувалось 0x{1:02X}, прочитано 0x{2:02X})', addr + off + bad, want[bad], got[bad]))
                done += len(want)
                if progress:
                    progress(done * 100 // total, _TF('Перевірка 0x{0:08X}', addr + off))

    def read_range(self, addr, size, progress=None, cancel=None):
        out = bytearray()
        while len(out) < size:
            if cancel and cancel():
                raise BootloaderError(_T("Скасовано"))
            n = min(256, size - len(out))
            out += self.read_memory(addr + len(out), n)
            if progress:
                progress(len(out) * 100 // size, _TF('Читання 0x{0:08X}', addr + len(out)))
        return bytes(out)
