"""UF2: конвертація bin → uf2, розбір uf2, пошук дисків-завантажувачів (RPI-RP2, RP2350, nRF52 UF2, ESP32-S2/S3
TinyUF2…), «1200-бод дотик» для перезапуску в завантажувач."""
from core.i18n import _T, _TF
import glob
import os
import shutil
import struct
import time

MAGIC0, MAGIC1, MAGIC_END = 0x0A324655, 0x9E5D5157, 0x0AB16F30
FLAG_FAMILY = 0x00002000
FAMILIES = {
    "rp2040": (0xE48BFF56, "Raspberry Pi RP2040", 0x10000000),
    "rp2350-arm-s": (0xE48BFF59, "RP2350 (ARM, secure)", 0x10000000),
    "rp2350-riscv": (0xE48BFF5A, "RP2350 (RISC-V)", 0x10000000),
    "nrf52840": (0xADA52840, "Nordic nRF52840", 0x26000),
    "nrf52833": (0x621E937A, "Nordic nRF52833", 0x26000),
    "esp32s2": (0xBFDD4EEE, "ESP32-S2", 0x0),
    "esp32s3": (0xC47E5767, "ESP32-S3", 0x0),
    "samd21": (0x68ED2B88, "Microchip SAMD21", 0x2000),
    "samd51": (0x55114460, "Microchip SAMD51", 0x4000),
    "stm32f4": (0x57755A57, "STM32F4", 0x08010000),
}


def bin_to_uf2(data, base, family_id, payload=256):
    blocks = [data[i:i + payload] for i in range(0, len(data), payload)] or [b""]
    out = bytearray()
    for n, chunk in enumerate(blocks):
        hdr = struct.pack("<IIIIIIII", MAGIC0, MAGIC1, FLAG_FAMILY, base + n * payload, payload, n, len(blocks),
                          family_id)
        out += hdr + chunk.ljust(476, b"\x00") + struct.pack("<I", MAGIC_END)
    return bytes(out)


def parse_uf2(data):
    """→ dict(blocks, family, family_name, start, end, size) або ValueError."""
    if len(data) % 512 or not data:
        raise ValueError(_T("Розмір не кратний 512 — це не UF2"))
    fam = None
    lo, hi, n = None, 0, 0
    for i in range(0, len(data), 512):
        m0, m1, flags, addr, size, _no, _tot, f = struct.unpack_from("<IIIIIIII", data, i)
        if m0 != MAGIC0 or m1 != MAGIC1 or struct.unpack_from("<I", data, i + 508)[0] != MAGIC_END:
            raise ValueError(_TF('Пошкоджений блок #{0}', i // 512))
        if flags & FLAG_FAMILY:
            fam = f
        lo = addr if lo is None else min(lo, addr)
        hi = max(hi, addr + size)
        n += 1
    name = next((v[1] for v in FAMILIES.values() if v[0] == fam), f"0x{fam:08X}" if fam else _T("без family ID"))
    return {"blocks": n, "family": fam, "family_name": name, "start": lo or 0, "end": hi, "size": hi - (lo or 0)}


def find_drives(roots=None):
    """Змонтовані диски UF2-завантажувачів: [(шлях, опис)]. Ознака — файл INFO_UF2.TXT у корені."""
    user = os.environ.get("USER") or ""
    if roots is None and os.name == "nt":            # Windows: диски C:\ … Z:\
        import string
        cands = [f"{c}:\\" for c in string.ascii_uppercase[2:] if os.path.exists(f"{c}:\\")]
    else:
        roots = roots or [f"/media/{user}", f"/run/media/{user}", "/media", "/Volumes"]
        cands = [d for r in roots for d in glob.glob(os.path.join(r, "*"))]
    out = []
    for d in cands:
        info = os.path.join(d, "INFO_UF2.TXT")
        if os.path.isfile(info):
            try:
                with open(info, encoding="utf-8", errors="replace") as f:
                    lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
            except OSError:
                lines = []
            board = next((ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("board-id")), "")
            name = os.path.basename(d.rstrip("\\/")) or d
            out.append((d, name + (f" — {board}" if board and board != name else "")))
    return out


def copy_to_drive(uf2_path, drive, progress=None):
    """Копіювання з fsync: після цього плата сама перезавантажиться (диск зникне)."""
    dst = os.path.join(drive, os.path.basename(uf2_path))
    total = os.path.getsize(uf2_path)
    done = 0
    with open(uf2_path, "rb") as src, open(dst, "wb") as out:
        while True:
            chunk = src.read(64 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
        out.flush()
        try:
            os.fsync(out.fileno())
        except OSError:
            pass                 # диск може зникнути одразу після запису — це нормально
    return dst


def touch_1200(port):
    """Відкрити порт на 1200 бод і закрити: Arduino-Pico, Leonardo/Micro, SAMD, nRF52 (Adafruit) переходять
    у завантажувач."""
    import serial
    s = serial.Serial(port, 1200)
    s.dtr = False
    time.sleep(0.1)
    s.close()


def picotool():
    return shutil.which("picotool")
