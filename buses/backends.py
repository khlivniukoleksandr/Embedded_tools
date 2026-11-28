"""I2C і SPI через USB-адаптери та Linux: спільний інтерфейс + драйвери.

I2C: Linux i2c-dev (smbus2), FT232H (pyftdi), Bus Pirate (бінарний режим), CH341A (pyusb).
SPI: Linux spidev (ioctl), FT232H (pyftdi), Bus Pirate, CH341A."""
from core.i18n import _T, _TF
import ctypes
import glob
import os
import struct
import time


class BusError(Exception):
    pass


# ============================== інтерфейси ==============================
class I2CBus:
    name = ""

    def open(self, speed_hz=100_000):
        pass

    def close(self):
        pass

    def probe(self, addr):
        """True, якщо пристрій відповів ACK."""
        raise NotImplementedError

    def write(self, addr, data):
        raise NotImplementedError

    def read(self, addr, n):
        raise NotImplementedError

    def write_read(self, addr, data, n):
        self.write(addr, data)
        return self.read(addr, n)

    def scan(self, lo=0x08, hi=0x77):
        return [a for a in range(lo, hi + 1) if self.probe(a)]

    def read_reg(self, addr, reg, n=1, reg16=False):
        return self.write_read(addr, struct.pack(">H", reg) if reg16 else bytes([reg]), n)

    def write_reg(self, addr, reg, data, reg16=False):
        self.write(addr, (struct.pack(">H", reg) if reg16 else bytes([reg])) + bytes(data))


class SPIBus:
    name = ""

    def open(self, speed_hz=1_000_000, mode=0):
        pass

    def close(self):
        pass

    def transfer(self, data, read_len=0):
        """CS↓, записати data, прочитати read_len байтів (під час них шлеться 0xFF), CS↑. → прочитані байти."""
        raise NotImplementedError


# ============================== Linux i2c-dev ==============================
def linux_i2c_buses():
    out = []
    for dev in sorted(glob.glob("/dev/i2c-*"), key=lambda p: int(p.rsplit("-", 1)[1])):
        n = dev.rsplit("-", 1)[1]
        name = ""
        try:
            with open(f"/sys/class/i2c-dev/i2c-{n}/name") as f:
                name = f.read().strip()
        except OSError:
            pass
        out.append((dev, name))
    return out


class LinuxI2C(I2CBus):
    def __init__(self, dev):
        self.dev = dev
        self.name = dev
        self.bus = None

    def open(self, speed_hz=100_000):
        from smbus2 import SMBus
        try:
            self.bus = SMBus(int(self.dev.rsplit("-", 1)[1]))
        except PermissionError:
            raise BusError(_TF('Немає прав на {0}. Додайте udev-правило: KERNEL=="i2c-[0-9]*", GROUP="i2c", MODE="0660" і себе в групу i2c (sudo groupadd -f i2c; sudo usermod -aG i2c $USER)', self.dev)) \
                from None

    def close(self):
        if self.bus:
            self.bus.close()
        self.bus = None

    def probe(self, addr):
        # як i2cdetect: для EEPROM-діапазонів читання байта, для решти — quick write
        try:
            if 0x30 <= addr <= 0x37 or 0x50 <= addr <= 0x5F:
                self.bus.read_byte(addr)
            else:
                self.bus.write_quick(addr)
            return True
        except OSError:
            return False

    def write(self, addr, data):
        from smbus2 import i2c_msg
        self.bus.i2c_rdwr(i2c_msg.write(addr, list(data)))

    def read(self, addr, n):
        from smbus2 import i2c_msg
        m = i2c_msg.read(addr, n)
        self.bus.i2c_rdwr(m)
        return bytes(m)

    def write_read(self, addr, data, n):
        from smbus2 import i2c_msg
        w, r = i2c_msg.write(addr, list(data)), i2c_msg.read(addr, n)
        self.bus.i2c_rdwr(w, r)                # repeated start
        return bytes(r)


# ============================== Linux spidev ==============================
class _SpiXfer(ctypes.Structure):
    _fields_ = [("tx_buf", ctypes.c_uint64), ("rx_buf", ctypes.c_uint64), ("len", ctypes.c_uint32),
                ("speed_hz", ctypes.c_uint32), ("delay_usecs", ctypes.c_uint16), ("bits_per_word", ctypes.c_uint8),
                ("cs_change", ctypes.c_uint8), ("tx_nbits", ctypes.c_uint8), ("rx_nbits", ctypes.c_uint8),
                ("word_delay_usecs", ctypes.c_uint8), ("pad", ctypes.c_uint8)]


SPI_IOC_MESSAGE_1 = 0x40206B00
SPI_IOC_WR_MODE = 0x40016B01
SPI_IOC_WR_MAX_SPEED_HZ = 0x40046B04


def linux_spi_devices():
    return sorted(glob.glob("/dev/spidev*"))


class LinuxSPI(SPIBus):
    def __init__(self, dev):
        self.dev, self.name, self.fd, self.speed = dev, dev, None, 1_000_000

    def open(self, speed_hz=1_000_000, mode=0):
        try:
            self.fd = os.open(self.dev, os.O_RDWR)
        except PermissionError:
            raise BusError(_TF('Немає прав на {0} (група spi або udev-правило)', self.dev)) from None
        import fcntl                       # spidev є лише в Linux
        fcntl.ioctl(self.fd, SPI_IOC_WR_MODE, struct.pack("B", mode))
        fcntl.ioctl(self.fd, SPI_IOC_WR_MAX_SPEED_HZ, struct.pack("I", speed_hz))
        self.speed = speed_hz

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
        self.fd = None

    def transfer(self, data, read_len=0):
        tx = bytes(data) + b"\xFF" * read_len
        txb = ctypes.create_string_buffer(tx, len(tx))
        rxb = ctypes.create_string_buffer(len(tx))
        x = _SpiXfer(tx_buf=ctypes.addressof(txb), rx_buf=ctypes.addressof(rxb), len=len(tx), speed_hz=self.speed,
                     bits_per_word=8)
        import fcntl
        fcntl.ioctl(self.fd, SPI_IOC_MESSAGE_1, x)
        return rxb.raw[len(data):]


# ============================== FT232H (pyftdi) ==============================
def ftdi_devices():
    try:
        from pyftdi.ftdi import Ftdi
        out = []
        for desc, _iface in Ftdi.list_devices():
            url = f"ftdi://ftdi:{desc.vid:04x}:{desc.pid:04x}{'/' + desc.sn if desc.sn else ''}/1"
            out.append((url, f"FTDI {desc.description or ''} {desc.sn or ''}".strip()))
        return out
    except Exception:
        return []


class FtdiI2C(I2CBus):
    def __init__(self, url):
        self.url, self.name, self.ctrl = url, f"FT232H {url}", None

    def open(self, speed_hz=100_000):
        from pyftdi.i2c import I2cController
        self.ctrl = I2cController()
        try:
            self.ctrl.configure(self.url, frequency=speed_hz)
        except Exception as e:
            raise BusError(f"FTDI: {e}") from None

    def close(self):
        if self.ctrl:
            self.ctrl.terminate()
        self.ctrl = None

    def probe(self, addr):
        from pyftdi.i2c import I2cNackError
        try:
            self.ctrl.get_port(addr).read(0)
            return True
        except I2cNackError:
            return False

    def write(self, addr, data):
        self.ctrl.get_port(addr).write(bytes(data))

    def read(self, addr, n):
        return bytes(self.ctrl.get_port(addr).read(n))

    def write_read(self, addr, data, n):
        return bytes(self.ctrl.get_port(addr).exchange(bytes(data), n))


class FtdiSPI(SPIBus):
    def __init__(self, url):
        self.url, self.name, self.ctrl, self.port = url, f"FT232H {url}", None, None

    def open(self, speed_hz=1_000_000, mode=0):
        from pyftdi.spi import SpiController
        self.ctrl = SpiController()
        try:
            self.ctrl.configure(self.url)
        except Exception as e:
            raise BusError(f"FTDI: {e}") from None
        self.port = self.ctrl.get_port(cs=0, freq=speed_hz, mode=mode)

    def close(self):
        if self.ctrl:
            self.ctrl.terminate()
        self.ctrl = self.port = None

    def transfer(self, data, read_len=0):
        return bytes(self.port.exchange(bytes(data), read_len))


# ============================== Bus Pirate (бінарний режим) ==============================
class BusPirate:
    """BBIO: 20× 0x00 → 'BBIO1'; 0x02 → 'I2C1'; 0x01 → 'SPI1'. Скидання в термінал: 0x00, 0x0F."""

    def __init__(self, port, baud=115200):
        self.port, self.baud, self.ser, self.mode = port, baud, None, None

    def _expect(self, token, timeout=1.0):
        end = time.time() + timeout
        buf = b""
        while time.time() < end:
            buf += self.ser.read(64)
            if token in buf:
                return True
        return False

    def enter(self, mode):
        import serial
        if not self.ser:
            self.ser = serial.Serial(self.port, self.baud, timeout=0.05)
        self.ser.reset_input_buffer()
        for _ in range(25):
            self.ser.write(b"\x00")
            if self._expect(b"BBIO1", 0.05):
                break
        else:
            raise BusError(_T("Bus Pirate не відповідає (BBIO1). Правильний порт і швидкість 115200?"))
        self.ser.write(b"\x02" if mode == "i2c" else b"\x01")
        if not self._expect(b"I2C1" if mode == "i2c" else b"SPI1"):
            raise BusError(_TF('Bus Pirate не перейшов у режим {0}', mode.upper()))
        self.mode = mode

    def cmd(self, byte, expect=b"\x01"):
        self.ser.write(bytes([byte]))
        r = self.ser.read(1)
        if expect is not None and r != expect:
            raise BusError(_TF('Bus Pirate: команда 0x{0:02X} → {1}', byte, r.hex() or _T('тиша')))
        return r

    def close(self):
        if self.ser:
            try:
                self.ser.write(b"\x00\x0F")          # назад у термінальний режим
            except Exception:
                pass
            self.ser.close()
        self.ser = None


class BusPirateI2C(I2CBus):
    SPEEDS = {5_000: 0, 50_000: 1, 100_000: 2, 400_000: 3}

    def __init__(self, port):
        self.bp = BusPirate(port)
        self.name = f"Bus Pirate {port}"

    def open(self, speed_hz=100_000):
        self.bp.enter("i2c")
        sp = min(self.SPEEDS, key=lambda s: abs(s - speed_hz))
        self.bp.cmd(0x60 | self.SPEEDS[sp])
        self.bp.cmd(0x4C)                        # живлення + підтяжки увімкнено

    def close(self):
        self.bp.close()

    def _start(self):
        self.bp.cmd(0x02)

    def _stop(self):
        self.bp.cmd(0x03)

    def _write_bytes(self, data):
        """→ список ACK (True) по кожному байту."""
        acks = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            self.bp.cmd(0x10 | (len(chunk) - 1))
            self.bp.ser.write(bytes(chunk))
            for _ in chunk:
                acks.append(self.bp.ser.read(1) == b"\x00")
        return acks

    def _read_bytes(self, n):
        out = bytearray()
        for i in range(n):
            self.bp.ser.write(b"\x04")
            out += self.bp.ser.read(1)
            self.bp.cmd(0x06 if i < n - 1 else 0x07)     # ACK / NACK на останньому
        return bytes(out)

    def probe(self, addr):
        self._start()
        ack = self._write_bytes([addr << 1])[0]
        self._stop()
        return ack

    def write(self, addr, data):
        self._start()
        acks = self._write_bytes([addr << 1] + list(data))
        self._stop()
        if not acks[0]:
            raise BusError(_TF('0x{0:02X}: немає ACK на адресу', addr))

    def read(self, addr, n):
        self._start()
        if not self._write_bytes([(addr << 1) | 1])[0]:
            self._stop()
            raise BusError(_TF('0x{0:02X}: немає ACK на адресу', addr))
        data = self._read_bytes(n)
        self._stop()
        return data

    def write_read(self, addr, data, n):
        self._start()
        if not self._write_bytes([addr << 1] + list(data))[0]:
            self._stop()
            raise BusError(_TF('0x{0:02X}: немає ACK на адресу', addr))
        self._start()                                    # repeated start
        self._write_bytes([(addr << 1) | 1])
        out = self._read_bytes(n)
        self._stop()
        return out


class BusPirateSPI(SPIBus):
    SPEEDS = {30_000: 0, 125_000: 1, 250_000: 2, 1_000_000: 3, 2_000_000: 4, 2_600_000: 5, 4_000_000: 6,
              8_000_000: 7}

    def __init__(self, port):
        self.bp = BusPirate(port)
        self.name = f"Bus Pirate {port}"

    def open(self, speed_hz=1_000_000, mode=0):
        self.bp.enter("spi")
        sp = min(self.SPEEDS, key=lambda s: abs(s - speed_hz))
        self.bp.cmd(0x60 | self.SPEEDS[sp])
        cpol, cpha = mode >> 1, mode & 1
        # 0x80 | вихід 3.3 В (b3) | CKP idle (b2) | CKE (b1: 1 = active→idle) | SMP (b0)
        self.bp.cmd(0x80 | 0x08 | (cpol << 2) | ((1 - cpha) << 1))
        self.bp.cmd(0x4C)

    def close(self):
        self.bp.close()

    def transfer(self, data, read_len=0):
        tx = bytes(data) + b"\xFF" * read_len
        self.bp.cmd(0x02)                                # CS low
        rx = bytearray()
        for i in range(0, len(tx), 16):
            chunk = tx[i:i + 16]
            self.bp.cmd(0x10 | (len(chunk) - 1))
            self.bp.ser.write(chunk)
            rx += self.bp.ser.read(len(chunk))
        self.bp.cmd(0x03)                                # CS high
        return bytes(rx[len(data):])


# ============================== CH341A (pyusb) ==============================
CH341_VID, CH341_PID = 0x1A86, 0x5512


def _rev(b):
    return int(f"{b:08b}"[::-1], 2)


class _Ch341:
    def __init__(self):
        self.dev = None

    def open(self):
        import usb.core
        try:
            import libusb_package
            backend = libusb_package.get_libusb1_backend()
        except Exception:
            backend = None
        self.dev = usb.core.find(idVendor=CH341_VID, idProduct=CH341_PID, backend=backend)
        if self.dev is None:
            raise BusError(_T("CH341A (1a86:5512) не знайдено — перемикач на програматорі в положенні I2C/SPI?"))
        try:
            if self.dev.is_kernel_driver_active(0):
                self.dev.detach_kernel_driver(0)
        except Exception:
            pass
        try:
            self.dev.set_configuration()
        except Exception as e:
            if "access" in str(e).lower():
                raise BusError(_T("Немає прав на CH341A — згенеруйте udev-правило на сторінці «USB і доступ»")) from None
            raise BusError(f"CH341A: {e}") from None

    def xfer(self, out, read_len=0):
        self.dev.write(0x02, bytes(out), 1000)
        if read_len:
            return bytes(self.dev.read(0x82, read_len, 1000))
        return b""

    def close(self):
        if self.dev:
            import usb.util
            usb.util.dispose_resources(self.dev)
        self.dev = None


class Ch341I2C(I2CBus):
    STREAM, STA, STO, OUT, IN, SET, END = 0xAA, 0x74, 0x75, 0x80, 0xC0, 0x60, 0x00

    def __init__(self):
        self.c = _Ch341()
        self.name = "CH341A"

    def open(self, speed_hz=100_000):
        self.c.open()
        sp = 0 if speed_hz < 60_000 else 1 if speed_hz < 250_000 else 2 if speed_hz < 600_000 else 3
        self.c.xfer([self.STREAM, self.SET | sp, self.END])

    def close(self):
        self.c.close()

    def probe(self, addr):
        r = self.c.xfer([self.STREAM, self.STA, self.OUT, addr << 1, self.STO, self.END], 1)
        return bool(r) and not (r[0] & 0x80)

    def write(self, addr, data):
        data = [addr << 1] + list(data)
        if len(data) > 25:
            raise BusError(_T("CH341A: не більше 24 байтів даних за один запис"))
        self.c.xfer([self.STREAM, self.STA, self.OUT | len(data), *data, self.STO, self.END])

    def read(self, addr, n):
        return self.write_read(addr, b"", n, start_write=False)

    def write_read(self, addr, data, n, start_write=True):
        if n > 31:
            raise BusError(_T("CH341A: не більше 31 байта за одне читання"))
        cmd = [self.STREAM, self.STA]
        if start_write and data:
            cmd += [self.OUT | (len(data) + 1), addr << 1, *data, self.STA]
        cmd += [self.OUT | 1, (addr << 1) | 1]
        if n > 1:
            cmd += [self.IN | (n - 1)]
        cmd += [self.IN, self.STO, self.END]
        return self.c.xfer(cmd, n)[:n]


class Ch341SPI(SPIBus):
    SPI, UIO, UIO_OUT, UIO_DIR, UIO_END = 0xA8, 0xAB, 0x80, 0x40, 0x20

    def __init__(self):
        self.c = _Ch341()
        self.name = "CH341A SPI"

    def open(self, speed_hz=1_000_000, mode=0):
        self.c.open()
        self.c.xfer([self.UIO, self.UIO_OUT | 0x37, self.UIO_DIR | 0x3F, self.UIO_END])

    def close(self):
        try:
            self.c.xfer([self.UIO, self.UIO_OUT | 0x37, self.UIO_DIR | 0x00, self.UIO_END])
        except Exception:
            pass
        self.c.close()

    def transfer(self, data, read_len=0):
        tx = bytes(data) + b"\xFF" * read_len
        self.c.xfer([self.UIO, self.UIO_OUT | 0x36, self.UIO_END])       # CS low
        rx = bytearray()
        for i in range(0, len(tx), 31):
            chunk = tx[i:i + 31]
            rx += bytes(_rev(b) for b in self.c.xfer([self.SPI] + [_rev(b) for b in chunk], len(chunk)))
        self.c.xfer([self.UIO, self.UIO_OUT | 0x37, self.UIO_END])       # CS high
        return bytes(rx[len(data):])
