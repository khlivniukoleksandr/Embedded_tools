import hashlib
import os
import socket
import struct
import threading
import time

import pytest

from flashers import avr, espota, smp, uf2


# ------------------------------ UF2 ------------------------------
def test_uf2_roundtrip():
    data = os.urandom(1000)
    fam = uf2.FAMILIES["rp2040"][0]
    blob = uf2.bin_to_uf2(data, 0x10000000, fam)
    info = uf2.parse_uf2(blob)
    assert info["blocks"] == 4 and info["family"] == fam
    assert info["start"] == 0x10000000 and info["size"] == 1024
    payload = b"".join(blob[i + 32:i + 32 + 256] for i in range(0, len(blob), 512))
    assert payload[:1000] == data


def test_uf2_rejects_garbage():
    with pytest.raises(ValueError):
        uf2.parse_uf2(b"\x00" * 511)
    with pytest.raises(ValueError):
        uf2.parse_uf2(b"\x00" * 512)


def test_uf2_find_drives(tmp_path):
    d = tmp_path / "RPI-RP2"
    d.mkdir()
    (d / "INFO_UF2.TXT").write_text("UF2 Bootloader v3.0\nModel: Raspberry Pi RP2\nBoard-ID: RPI-RP2\n")
    (tmp_path / "USBSTICK").mkdir()
    drives = uf2.find_drives([str(tmp_path)])
    assert [os.path.basename(p) for p, _ in drives] == ["RPI-RP2"]


# ------------------------------ MCUmgr / SMP ------------------------------
def test_smp_frame_roundtrip_multiline_with_logs():
    pkt = smp.header(2, 1, 1, 600, 7) + os.urandom(600)
    frame = smp.encode_frame(pkt)
    assert frame.count(b"\n") > 1                        # довгий пакет розбивається на кілька рядків
    assert all(len(line) <= smp.MAX_LINE for line in frame.split(b"\n"))
    dec = smp.FrameDecoder()
    stream = b"[00:00:01] <inf> boot\n" + frame + b"log after\n"
    out = []
    for i in range(0, len(stream), 13):                  # подаємо дрібними шматками
        out += dec.feed(stream[i:i + 13])
    assert out == [pkt]
    assert dec.other == ["[00:00:01] <inf> boot", "log after"]


def test_smp_bad_crc_dropped():
    frame = bytearray(smp.encode_frame(smp.header(0, 0, 0, 4, 1) + b"abcd"))
    frame[5] = ord("A") if frame[5] != ord("A") else ord("B")
    assert smp.FrameDecoder().feed(bytes(frame)) == []


def test_smp_crc16_xmodem():
    assert smp.crc16(b"123456789") == 0x31C3


def test_mcuboot_header():
    img = struct.pack("<IIHHII", 0x96F3B83D, 0, 32, 0, 1234, 0) + struct.pack("<BBHI", 2, 1, 3, 4) + b"\0" * 8
    assert smp.image_header_info(img) == {"version": "2.1.3+4", "header": 32, "image_size": 1234, "flags": 0}
    assert smp.image_header_info(b"\0" * 64) is None


# ------------------------------ ESP OTA (протокол ArduinoOTA) ------------------------------
def test_espota_against_fake_device():
    got = {}

    def fake_esp(udp):
        msg, addr = udp.recvfrom(256)
        _cmd, port, size, md5 = msg.decode().split()
        udp.sendto(b"OK", addr)
        c = socket.create_connection((addr[0], int(port)))
        buf = b""
        while len(buf) < int(size):
            d = c.recv(4096)
            buf += d
            c.sendall(str(len(d)).encode())
        got["ok"] = hashlib.md5(buf).hexdigest() == md5
        c.sendall(b"OK")
        time.sleep(0.2)
        c.close()

    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    th = threading.Thread(target=fake_esp, args=(udp,), daemon=True)
    th.start()
    data = b"\xe9" + os.urandom(50000)
    prog = []
    espota.upload("127.0.0.1", data, port=udp.getsockname()[1], progress=lambda *a: prog.append(a), timeout=10)
    th.join(5)
    udp.close()
    assert got.get("ok") is True
    assert prog


# ------------------------------ AVR ------------------------------
def test_avr_parsers():
    assert avr.parse_fuses("0xff\n0xde\n0xfd\n") == {"lfuse": "0xff", "hfuse": "0xde", "efuse": "0xfd"}
    assert avr.parse_progress("Writing | ################ | 100% 0.50s") == ("Writing", 100)
    assert avr.explain("avrdude: stk500_recv(): programmer is not responding")
    args = avr.flash_args("uno", "/dev/ttyACM0", "fw.hex")
    assert "-U" in args and any(a.startswith("flash:w:") for a in args)
