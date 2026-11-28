import pytest

from firmware import esp_extra as x

CSV = """
# Name,   Type, SubType, Offset,  Size, Flags
nvs,      data, nvs,     ,        0x5000,
otadata,  data, ota,     ,        0x2000,
phy_init, data, phy,     ,        0x1000,
ota_0,    app,  ota_0,   ,        1M,
ota_1,    app,  ota_1,   ,        1M,
coredump, data, coredump,,        64K,
"""


def test_csv_auto_offsets_and_alignment():
    parts = x.parse_pt_csv(CSV)
    assert [p.name for p in parts] == ["nvs", "otadata", "phy_init", "ota_0", "ota_1", "coredump"]
    assert parts[0].offset == 0x9000
    assert parts[3].offset % 0x10000 == 0          # app вирівнюється на 64K
    assert parts[3].size == 0x100000
    assert [lvl for lvl, _ in x.validate(parts, flash_size=4 << 20)] == ["ok"]


def test_bin_roundtrip_with_md5():
    parts = x.parse_pt_csv(CSV)
    blob = x.build_pt_bin(parts)
    assert len(blob) == x.PT_MAX
    back, md5_ok = x.parse_pt_bin(blob)
    assert md5_ok is True
    assert [(p.name, p.type, p.subtype, p.offset, p.size) for p in back] == \
           [(p.name, p.type, p.subtype, p.offset, p.size) for p in parts]


def test_md5_detects_corruption():
    blob = bytearray(x.build_pt_bin(x.parse_pt_csv(CSV)))
    blob[20] ^= 0xFF                                # зіпсувати розмір першого розділу
    _parts, md5_ok = x.parse_pt_bin(bytes(blob))
    assert md5_ok is False


def test_csv_export_reimports_identically():
    parts = x.parse_pt_csv(CSV)
    again = x.parse_pt_csv(x.to_csv(parts))
    assert [(p.name, p.offset, p.size, p.subtype) for p in again] == [(p.name, p.offset, p.size, p.subtype) for p in parts]


def test_not_a_partition_table():
    with pytest.raises(ValueError):
        x.parse_pt_bin(b"\x00" * 64)
    with pytest.raises(ValueError):
        x.parse_pt_bin(b"\xFF" * 64)


@pytest.mark.parametrize("csv, needle", [
    ("factory, app, factory, 0x10000, 1M\nfactory2, app, factory, 0x80000, 1M\n", ("перекрива", "overlap")),
    ("factory, app, factory, 0x11000, 1M\n", ("вирівн", "not aligned")),
    ("nvs, data, nvs, 0x9000, 0x6000\n", "app"),
    ("factory, app, factory, 0x10000, 8M\n", "flash"),
    ("ota_0, app, ota_0, 0x10000, 1M\nnvs, data, nvs, 0x9000, 0x6000\n", "otadata"),
])
def test_validate_errors(csv, needle):
    msgs = x.validate(x.parse_pt_csv(csv), flash_size=4 << 20)
    needles = needle if isinstance(needle, tuple) else (needle,)     # uk / en
    assert any(lvl == "err" and any(n in txt for n in needles) for lvl, txt in msgs), msgs


def test_csv_errors_report_line():
    with pytest.raises(ValueError, match="2"):
        x.parse_pt_csv("nvs, data, nvs, , 0x5000\nbad, data, nvs, , \n")
    with pytest.raises(ValueError):
        x.parse_pt_csv("a, app, factory, , 1M, wrongflag\n")


@pytest.mark.parametrize("text, value", [("0x1000", 0x1000), ("4K", 4096), ("1M", 1 << 20), ("123", 123), ("", None)])
def test_parse_num(text, value):
    assert x.parse_num(text) == value
