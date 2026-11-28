import os
import struct

import pytest

from debug import itm, rtt, svd
from debug.backends import SimTarget

DATA = os.path.join(os.path.dirname(__file__), "data")
RAM = 0x20000000


# ------------------------------ RTT ------------------------------
def _target_with_rtt(up_size=64, down_size=16, cb_off=0x2400):
    ram = bytearray(0x8000)
    cb = RAM + cb_off
    ram[cb_off:cb_off + 72] = rtt.build_cb(cb, up=(("Terminal", RAM + 0x1000, up_size),),
                                           down=(("Terminal", RAM + 0x1100, down_size),))
    return SimTarget({RAM: ram}), cb


def _fw_write(t, ch, data):
    """Імітація прошивки: записати в up-буфер і зсунути WrOff."""
    wr, _rd = struct.unpack("<II", t.read(ch.addr + 12, 8))
    for b in data:
        t.write(ch.buf + wr, bytes([b]))
        wr = (wr + 1) % ch.size
    t.write(ch.addr + 12, struct.pack("<I", wr))


def test_rtt_find_across_chunk_boundary():
    # блок починається за 4 байти до межі шматка пошуку — ID розрізаний між двома читаннями
    t, cb = _target_with_rtt(cb_off=0x1000 - 4)
    assert rtt.find_cb(t, RAM, 0x8000) == cb


def test_rtt_not_found():
    t = SimTarget({RAM: bytearray(0x2000)})
    with pytest.raises(rtt.RttError):
        rtt.find_cb(t, RAM, 0x2000)


def test_rtt_read_with_wraparound():
    t, cb = _target_with_rtt(up_size=32)
    r = rtt.Rtt(t, cb)
    up = r.up[0]
    _fw_write(t, up, b"A" * 20)
    assert r.read(up) == b"A" * 20
    _fw_write(t, up, b"0123456789abcdef")        # перетинає кінець кільцевого буфера
    assert r.read(up) == b"0123456789abcdef"
    assert r.read(up) == b""


def test_rtt_down_channel_respects_free_space():
    t, cb = _target_with_rtt(down_size=16)
    r = rtt.Rtt(t, cb)
    n = r.write(r.down[0], b"x" * 40)
    assert n == 15                               # одне місце завжди вільне
    assert t.read(RAM + 0x1100, 15) == b"x" * 15


def test_rtt_corrupt_block():
    t, cb = _target_with_rtt()
    t.write(cb + 16, struct.pack("<ii", 999, 0))
    with pytest.raises(rtt.RttError):
        rtt.Rtt(t, cb)


# ------------------------------ ITM / SWO ------------------------------
def test_itm_decoder_mixed_stream():
    stream = (b"\x00" * 5 + b"\x80"                       # sync
              + b"".join(itm.encode_sw(0, bytes([c])) for c in b"hi\n")
              + b"\x05\x11"                               # апаратний пакет (DWT)
              + b"\xC0\x81\x01"                           # таймстемп з продовженням
              + itm.encode_sw(1, b"\x01\x02\x03\x04")
              + b"\x70")                                  # overflow
    d = itm.ItmDecoder()
    out = d.feed(stream[:7]) + d.feed(stream[7:])         # пакет розрізано між викликами
    assert out == [(0, b"h"), (0, b"i"), (0, b"\n"), (1, b"\x01\x02\x03\x04")]
    assert d.stats["sync"] == 1 and d.stats["hw"] == 1 and d.stats["ts"] == 1 and d.stats["overflow"] == 1


# ------------------------------ SVD ------------------------------
SVD_XML = b"""<?xml version="1.0"?>
<device xmlns:xs="http://www.w3.org/2001/XMLSchema-instance"><name>TESTCHIP</name><size>32</size>
<cpu><name>CM4</name></cpu>
<peripherals>
 <peripheral><name>GPIOA</name><baseAddress>0x40020000</baseAddress><description>GPIO</description>
  <registers>
   <register><name>MODER</name><addressOffset>0x00</addressOffset><resetValue>0x0A000000</resetValue>
    <fields><field><name>MODER0</name><bitOffset>0</bitOffset><bitWidth>2</bitWidth></field>
            <field><name>MODER5</name><bitRange>[11:10]</bitRange></field></fields></register>
   <register><dim>4</dim><dimIncrement>4</dimIncrement><name>AFR%s</name><addressOffset>0x20</addressOffset></register>
   <register><name>BROKEN</name><addressOffset>zzz</addressOffset></register>
  </registers></peripheral>
 <peripheral derivedFrom="GPIOA"><name>GPIOB</name><baseAddress>0x40020400</baseAddress></peripheral>
 <peripheral><name>TIM1</name><baseAddress>040010000</baseAddress>
  <registers><cluster><name>CH%s</name><dim>2</dim><dimIncrement>8</dimIncrement><addressOffset>0x10</addressOffset>
   <register><name>CCR</name><addressOffset>0x4</addressOffset></register></cluster></registers></peripheral>
</peripherals></device>"""


def test_svd_parse_derived_dim_cluster():
    dev = svd.parse(SVD_XML)
    assert dev["name"] == "TESTCHIP" and dev["cpu"] == "CM4"
    per = {p.name: p for p in dev["peripherals"]}
    a = {r.name: r for r in per["GPIOA"].registers}
    assert set(a) == {"MODER", "AFR0", "AFR1", "AFR2", "AFR3"}          # кривий регістр пропущено
    assert a["AFR3"].address == 0x40020000 + 0x20 + 12
    assert [r.name for r in per["GPIOB"].registers] == [r.name for r in per["GPIOA"].registers]
    assert per["GPIOB"].registers[0].address == 0x40020400
    tim = {r.name: r.address for r in per["TIM1"].registers}
    assert tim == {"CH0_CCR": 40010000 + 0x14, "CH1_CCR": 40010000 + 0x1C}   # ведучий 0 — десяткове число


def test_svd_field_extract_insert():
    dev = svd.parse(SVD_XML)
    moder = next(r for r in dev["peripherals"][0].registers if r.name == "MODER")
    f5 = next(f for f in moder.fields if f.name == "MODER5")
    assert (f5.offset, f5.width) == (10, 2)
    assert f5.extract(0x00000C00) == 3
    assert f5.insert(0xFFFFFFFF, 1) == 0xFFFFF7FF


def test_builtin_svd_catalog():
    names = svd.builtin_list()
    if not names:
        pytest.skip("pyOCD без svd_data.zip")
    assert len(names) > 50
    dev = svd.load_builtin(next(n for n in names if n.startswith("STM32F103")))
    rcc = next(p for p in dev["peripherals"] if p.name == "RCC")
    assert any(r.name == "CFGR" for r in rcc.registers)


# ------------------------------ змінні з ELF ------------------------------
def test_elf_variables():
    from debug.page import elf_variables
    v = {n: (a, s) for n, a, s in elf_variables(os.path.join(DATA, "fw.elf"))}
    assert v["counter"][1] == 4 and v["temperature"][1] == 4 and v["buf"][1] == 16
