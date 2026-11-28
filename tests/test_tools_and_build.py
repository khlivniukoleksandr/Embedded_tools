import os

import pytest

from buses import devices, tools
from projects import model
from serial_tools.devtools.calcs import CALCS, num


# ------------------------------ калькулятори ------------------------------
@pytest.mark.parametrize("text, value", [("4.7k", 4700), ("4k7", 4700), ("100n", 1e-7), ("16M", 16e6),
                                         ("3,3", 3.3), ("12V", 12), ("10 kΩ", 1e4), ("", None)])
def test_num_parser(text, value):
    assert num(text) == pytest.approx(value) if value is not None else num(text) is None


@pytest.mark.parametrize("calc", CALCS, ids=lambda c: c["key"])
def test_calculator_defaults_and_junk(calc):
    defaults = {i[0]: i[2] for i in calc["inputs"]}
    out = calc["fn"](dict(defaults))
    rows = out[0] if isinstance(out, tuple) else out
    assert rows, f"{calc['key']}: порожній результат зі значеннями за замовчуванням"
    for junk in ("", "0", "-5", "abc", "1e30"):
        vals = {i[0]: (i[2] if len(i) > 4 else junk) for i in calc["inputs"]}
        try:
            calc["fn"](vals)
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            pass                     # інтерфейс показує це як «перевірте значення»


def test_divider_value():
    div = next(c for c in CALCS if c["key"] == "div")
    out = div["fn"]({"vin": "12", "r1": "100k", "r2": "33k", "vadc": "3.3", "bits": "12"})
    rows = out[0] if isinstance(out, tuple) else out
    assert float(rows[0][1].split()[0]) == pytest.approx(12 * 33 / 133, rel=1e-3)


# ------------------------------ шини ------------------------------
def test_i2c_identify_by_id_register():
    class FakeBus:
        def read_reg(self, addr, reg, n):
            return bytes([0x60]) if (addr, reg) == (0x76, 0xD0) else bytes([0])
    assert devices.i2c_identify(FakeBus(), 0x76).startswith("BME280")
    assert "BME280" in devices.i2c_guess(0x77)


def test_jedec_decode():
    assert "Winbond" in devices.jedec_decode([0xEF, 0x40, 0x18])
    assert "16" in devices.jedec_decode([0xEF, 0x40, 0x18])


VCD = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! D0 $end
$var wire 1 " D1 $end
$upscope $end
$enddefinitions $end
#0
0!
1"
#1000
1!
#2500
0"
0!
"""


def test_parse_vcd():
    scale, data, end = tools.parse_vcd(VCD)
    assert scale == pytest.approx(1e-9) and end == 2500
    assert data["D0"] == [(0, 0), (1000, 1), (2500, 0)]
    assert data["D1"] == [(0, 1), (2500, 0)]


def test_sigrok_and_flashrom_parsers():
    scan = tools.sigrok_scan_parse("fx2lafw:conn=1.7 - Saleae Logic with 8 channels: D0 D1 D2 D3 D4 D5 D6 D7\n")
    assert scan == [("fx2lafw:conn=1.7", "Saleae Logic", ["D0", "D1", "D2", "D3", "D4", "D5", "D6", "D7"])]
    out = 'Found Winbond flash chip "W25Q64BV/W25Q64CV/W25Q64FV" (8192 kB, SPI) on ch341a_spi.'
    assert tools.flashrom_found(out) == [("W25Q64BV/W25Q64CV/W25Q64FV", 8192)]
    assert tools.flashrom_explain("No EEPROM/flash device found.")
    assert tools.flashrom_progress("Reading flash... 42%") == ("Reading", 42)


# ------------------------------ збірка ------------------------------
@pytest.mark.parametrize("files, system", [
    ({"platformio.ini": "[env:esp]\nplatform = espressif32\n"}, "pio"),
    ({"CMakeLists.txt": "include($ENV{IDF_PATH}/tools/cmake/project.cmake)\n"}, "idf"),
    ({"CMakeLists.txt": "project(x C)\n"}, "cmake"),
    ({"Makefile": "all:\n\tarm-none-eabi-gcc main.c\n"}, "make"),
    ({}, "custom"),
])
def test_detect_build_system(tmp_path, files, system):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    assert model.detect_system(str(tmp_path))[0] == system


def test_parse_compiler_diagnostics(tmp_path):
    d = model.parse_diag("\x1b[1msrc/main.c:42:7: \x1b[31merror:\x1b[0m 'x' undeclared", cwd=str(tmp_path))
    assert d.severity == "error"
    assert d.line == 42 and d.col == 7 and d.file == os.path.join(str(tmp_path), "src", "main.c")
    w = model.parse_diag(r"C:\proj\main.c:5:1: warning: unused variable")
    assert w.line == 5
    ln = model.parse_diag("main.c:(.text+0x8): undefined reference to `foo'")
    assert ln is not None
    assert model.parse_diag("CC main.o") is None
