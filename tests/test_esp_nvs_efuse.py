import json

from firmware import esp_extra as x

CSV = """key,type,encoding,value
wifi,namespace,,
ssid,data,string,MyNetwork
retries,data,u8,5
offset,data,i32,-12345
big,data,u64,1234567890123
blob,data,hex2bin,deadbeef0102
cfg,namespace,,
mode,data,u16,513
"""


def test_generate_and_parse_nvs_roundtrip():
    blob = x.generate_nvs(CSV, 0x6000)
    assert len(blob) == 0x6000
    entries, pages = x.parse_nvs(blob)
    got = {(e.namespace, e.key): (e.type, e.value) for e in entries}
    assert got[("wifi", "ssid")] == ("string", "MyNetwork")
    assert got[("wifi", "retries")] == ("u8", 5)
    assert got[("wifi", "offset")] == ("i32", -12345)
    assert got[("wifi", "big")] == ("u64", 1234567890123)
    assert got[("wifi", "blob")] == ("blob", bytes.fromhex("deadbeef0102"))
    assert got[("cfg", "mode")] == ("u16", 513)
    assert all(e.crc_ok for e in entries)
    assert pages[0]["state"] in ("active", "full")


def test_nvs_csv_export_regenerates_same_values():
    entries, _ = x.parse_nvs(x.generate_nvs(CSV, 0x6000))
    again, _ = x.parse_nvs(x.generate_nvs(x.nvs_to_csv(entries), 0x6000))
    assert [(e.namespace, e.key, e.value) for e in again] == [(e.namespace, e.key, e.value) for e in entries]


def test_empty_flash_is_empty_nvs():
    entries, pages = x.parse_nvs(b"\xFF" * 0x3000)
    assert entries == [] and all(p["state"] == "empty" for p in pages)


def _efuse(**vals):
    return json.dumps({k: {"value": v, "category": "security", "readable": True, "writeable": True,
                           "description": k} for k, v in vals.items()})


def test_efuse_clean_chip():
    groups = x.parse_efuse_json(_efuse(SPI_BOOT_CRYPT_CNT="Disable", DIS_DOWNLOAD_MODE=False))
    levels = [lvl for lvl, _ in x.efuse_warnings(groups)]
    assert levels == ["ok"]


def test_efuse_dangerous_bits():
    groups = x.parse_efuse_json(_efuse(FLASH_CRYPT_CNT="0x1", SECURE_BOOT_EN=True, JTAG_DISABLE=True,
                                       DIS_DOWNLOAD_MODE=True))
    levels = sorted(lvl for lvl, _ in x.efuse_warnings(groups))
    assert levels == ["err", "info", "warn", "warn"]


def test_efuse_text_enable_on_c3():
    groups = x.parse_efuse_json(_efuse(SPI_BOOT_CRYPT_CNT="Enable"))
    assert [lvl for lvl, _ in x.efuse_warnings(groups)] == ["warn"]
