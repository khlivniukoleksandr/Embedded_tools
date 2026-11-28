"""SEGGER RTT поверх будь-якого Target (читання/запис пам'яті): пошук керуючого блоку, читання up-каналів,
запис у down-канали. Працює, поки МК виконує програму (не потрібно зупиняти ядро).

Керуючий блок: acID[16]="SEGGER RTT", MaxNumUpBuffers, MaxNumDownBuffers, далі масиви буферів по 24 байти:
{sName, pBuffer, SizeOfBuffer, WrOff, RdOff, Flags}."""
from core.i18n import _TF
import struct

RTT_ID = b"SEGGER RTT\x00"
BUF_SIZE = 24


class RttError(Exception):
    pass


def find_cb(target, start, size, chunk=0x1000):
    """Шукати керуючий блок у діапазоні RAM. → адреса."""
    prev = b""
    for off in range(0, size, chunk):
        n = min(chunk, size - off)
        data = target.read(start + off, n)
        hay = prev + data
        i = hay.find(RTT_ID)
        if i >= 0:
            return start + off - len(prev) + i
        prev = data[-16:]
    raise RttError(_TF('Блок SEGGER RTT не знайдено в 0x{0:08X}…0x{1:08X}. Прошивка ініціалізує RTT (SEGGER_RTT_Init / перший printf)? Діапазон RAM правильний?', start, start + size))


class Channel:
    def __init__(self, index, up, addr, name, buf, size):
        self.index, self.up, self.addr, self.name, self.buf, self.size = index, up, addr, name, buf, size


class Rtt:
    def __init__(self, target, cb_addr):
        self.t = target
        self.cb = cb_addr
        hdr = target.read(cb_addr, 24)
        if hdr[:10] != RTT_ID[:10]:
            raise RttError(_TF('За адресою 0x{0:08X} немає блоку RTT', cb_addr))
        self.n_up, self.n_down = struct.unpack_from("<ii", hdr, 16)
        if not (0 < self.n_up <= 32 and 0 <= self.n_down <= 32):
            raise RttError(_TF('Пошкоджений блок RTT (up={0}, down={1})', self.n_up, self.n_down))
        self.up, self.down = [], []
        for i in range(self.n_up + self.n_down):
            is_up = i < self.n_up
            a = cb_addr + 24 + i * BUF_SIZE
            name_p, buf_p, sz = struct.unpack("<III", target.read(a, 12))
            name = ""
            if name_p:
                try:
                    name = target.read(name_p, 32).split(b"\x00")[0].decode("utf-8", "replace")
                except Exception:
                    name = ""
            ch = Channel(i if is_up else i - self.n_up, is_up, a, name, buf_p, sz)
            (self.up if is_up else self.down).append(ch)

    def read(self, ch):
        """Прочитати нові дані з up-каналу і зсунути RdOff."""
        if not ch.buf or not ch.size:
            return b""
        wr, rd = struct.unpack("<II", self.t.read(ch.addr + 12, 8))
        if wr == rd or wr >= ch.size or rd >= ch.size:
            return b""
        if wr > rd:
            data = self.t.read(ch.buf + rd, wr - rd)
        else:
            data = self.t.read(ch.buf + rd, ch.size - rd) + (self.t.read(ch.buf, wr) if wr else b"")
        self.t.write(ch.addr + 16, struct.pack("<I", wr))
        return data

    def write(self, ch, data):
        """Записати в down-канал скільки влізе. → кількість записаних байтів."""
        wr, rd = struct.unpack("<II", self.t.read(ch.addr + 12, 8))
        free = (rd - wr - 1) % ch.size
        data = data[:free]
        n = len(data)
        first = min(n, ch.size - wr)
        if first:
            self.t.write(ch.buf + wr, data[:first])
        if n > first:
            self.t.write(ch.buf, data[first:])
        self.t.write(ch.addr + 12, struct.pack("<I", (wr + n) % ch.size))
        return n


def build_cb(base, up=(("Terminal", 0x2000_1000, 256),), down=(("Terminal", 0x2000_1200, 16),)):
    """Скласти керуючий блок у байти (для тестів і симулятора)."""
    out = bytearray(RTT_ID.ljust(16, b"\x00")) + struct.pack("<ii", len(up), len(down))
    for _name, buf, size in list(up) + list(down):
        out += struct.pack("<IIIIII", 0, buf, size, 0, 0, 0)
    return bytes(out)
