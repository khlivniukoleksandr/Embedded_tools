"""Запис відео у MJPEG-AVI без зовнішніх бібліотек: кадри JPEG складаються в контейнер як є (без перекодування),
файл відкривається VLC, mpv, ffmpeg, Windows Media Player.

AVI 1.0 обмежений ~2 ГБ — AviWriter сам починає новий файл (_002, _003 …), коли наближається до межі."""
import os
import struct
import time

LIMIT = 1_900_000_000


def _chunk_header(fourcc, size):
    return fourcc + struct.pack("<I", size)


class _AviFile:
    def __init__(self, path, width, height, fps):
        self.path = path
        self.f = open(path, "wb")
        self.w, self.h, self.fps = int(width), int(height), max(1.0, float(fps))
        self.index = []
        self.frames = 0
        self.max_size = 0
        self._write_headers()

    def _write_headers(self):
        f = self.f
        f.write(b"RIFF" + struct.pack("<I", 0) + b"AVI ")
        hdrl_start = f.tell()
        f.write(b"LIST" + struct.pack("<I", 0) + b"hdrl")
        # avih
        f.write(_chunk_header(b"avih", 56))
        self._avih = f.tell()
        f.write(struct.pack("<IIIIIIIIII4I", int(1e6 / self.fps), 0, 0, 0x10, 0, 0, 1, 0, self.w, self.h, 0, 0, 0, 0))
        # strl
        strl_start = f.tell()
        f.write(b"LIST" + struct.pack("<I", 0) + b"strl")
        f.write(_chunk_header(b"strh", 56))
        self._strh = f.tell()
        f.write(b"vids" + b"MJPG" + struct.pack("<IHHIIIIIIIIhhhh", 0, 0, 0, 0, 1000, int(self.fps * 1000), 0, 0,
                                                     0, 0xFFFFFFFF, 0, 0, 0, self.w, self.h))
        f.write(_chunk_header(b"strf", 40))
        f.write(struct.pack("<IiiHH4sIiiII", 40, self.w, self.h, 1, 24, b"MJPG", self.w * self.h * 3, 0, 0, 0, 0))
        self._patch_size(strl_start)
        self._patch_size(hdrl_start)
        self._movi = f.tell()
        f.write(b"LIST" + struct.pack("<I", 0) + b"movi")

    def _patch_size(self, start):
        end = self.f.tell()
        self.f.seek(start + 4)
        self.f.write(struct.pack("<I", end - start - 8))
        self.f.seek(end)

    def add(self, jpeg):
        pad = len(jpeg) & 1
        off = self.f.tell() - (self._movi + 8)
        self.f.write(_chunk_header(b"00dc", len(jpeg)) + jpeg + (b"\0" if pad else b""))
        self.index.append((off, len(jpeg)))
        self.frames += 1
        self.max_size = max(self.max_size, len(jpeg))

    def size(self):
        return self.f.tell()

    def close(self, real_fps=None):
        f = self.f
        self._patch_size(self._movi)
        f.write(_chunk_header(b"idx1", 16 * len(self.index)))
        for off, n in self.index:
            f.write(b"00dc" + struct.pack("<III", 0x10, off, n))
        f.seek(0, os.SEEK_END)
        total = f.tell()
        f.seek(4)
        f.write(struct.pack("<I", total - 8))
        fps = max(0.5, float(real_fps or self.fps))
        f.seek(self._avih)
        f.write(struct.pack("<I", int(1e6 / fps)))
        f.seek(self._avih + 16)
        f.write(struct.pack("<I", self.frames))
        f.seek(self._avih + 28)
        f.write(struct.pack("<I", self.max_size + 8))
        f.seek(self._strh + 20)                       # dwScale, dwRate
        f.write(struct.pack("<II", 1000, int(fps * 1000)))
        f.seek(self._strh + 32)                       # dwLength, dwSuggestedBufferSize
        f.write(struct.pack("<II", self.frames, self.max_size + 8))
        f.close()


class AviWriter:
    """Записує JPEG-кадри; частота у файлі — фактична (рахується з міток часу кадрів)."""

    def __init__(self, path, width, height, fps=15.0):
        self.base, self.ext = os.path.splitext(path)
        self.ext = self.ext or ".avi"
        self.w, self.h, self.fps = width, height, fps
        self.part = 1
        self.files = []
        self.frames = 0
        self.bytes = 0
        self._t0 = None
        self._part_t0 = None
        self._part_frames = 0
        self._last_ts = None
        self._open()

    def _name(self):
        return f"{self.base}{self.ext}" if self.part == 1 else f"{self.base}_{self.part:03d}{self.ext}"

    def _open(self):
        self.cur = _AviFile(self._name(), self.w, self.h, self.fps)
        self.files.append(self.cur.path)
        self._part_t0 = None
        self._part_frames = 0

    def _real_fps(self):
        if not self._part_t0 or self._part_frames < 2:
            return self.fps
        dt = self._last_ts - self._part_t0
        return min(120.0, (self._part_frames - 1) / dt) if dt > 0.05 else self.fps

    def add(self, jpeg, ts=None):
        ts = ts or time.time()
        if self._t0 is None:
            self._t0 = ts
        if self._part_t0 is None:
            self._part_t0 = ts
        if self.cur.size() + len(jpeg) > LIMIT:
            self.cur.close(self._real_fps())
            self.part += 1
            self._open()
            self._part_t0 = ts
        self.cur.add(jpeg)
        self._last_ts = ts
        self._part_frames += 1
        self.frames += 1
        self.bytes += len(jpeg)

    @property
    def path(self):
        return self.files[0]

    def duration(self):
        return time.time() - self._t0 if self._t0 else 0.0

    def close(self):
        if self.cur:
            self.cur.close(self._real_fps())
            self.cur = None
        return self.files


def read_avi_frames(path):
    """Для тестів і перевірки: (кадри JPEG, ширина, висота, fps з avih)."""
    data = open(path, "rb").read()
    assert data[:4] == b"RIFF" and data[8:12] == b"AVI "
    i = data.index(b"avih") + 8
    us, = struct.unpack("<I", data[i:i + 4])
    w, h = struct.unpack("<II", data[i + 32:i + 40])
    frames = []
    pos = data.index(b"movi") + 4
    end = data.index(b"idx1")
    while pos < end:
        tag, n = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if tag == b"00dc":
            frames.append(data[pos + 8:pos + 8 + n])
        pos += 8 + n + (n & 1)
    return frames, w, h, 1e6 / us if us else 0
