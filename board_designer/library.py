"""Бібліотека компонентів конструктора: плати МК з розпіновкою (функції, strapping, обмеження) і модулі/датчики.

Формат компонента (dict, зберігається і в проєкті — проєкти самодостатні):
    id, name, category, family (esp32 | esp32s3 | esp32c3 | esp8266 | stm32 | rp2040 | avr | module),
    color, width (необов'язково), doc (посилання), notes,
    pins: [{name, side: L|R|T|B, kind, funcs, role, volt, flags, gpio}],
    features: [[назва, пін/опис]]   — LED, кнопки BOOT/RESET тощо (показуються на корпусі)
kind:  power | gnd | io | in | out | analog | nc | ctrl
role (для перевірок): i2c_sda i2c_scl spi_sck spi_mosi spi_miso spi_cs uart_tx uart_rx pwm adc 1wire
flags: flash | strap | input_only | led | usb | swd | adc2 | ft (5V-tolerant) | psram
"""
import copy
import json
import os

from core.app_paths import data_file


def P(name, kind="io", funcs="", role="", volt=None, flags=(), gpio=None, side=None):
    d = {"name": name, "kind": kind, "funcs": funcs, "role": role, "flags": list(flags)}
    if volt is not None:
        d["volt"] = volt
    if gpio is not None:
        d["gpio"] = gpio
    if side:
        d["side"] = side
    return d


def _sides(left, right, top=(), bottom=()):
    out = []
    for side, pins in (("L", left), ("R", right), ("T", top), ("B", bottom)):
        for p in pins:
            p = dict(p)
            p["side"] = side
            out.append(p)
    return out


# ============================== ESP32 (класичний) ==============================
ESP32_INFO = {
    0: ("ADC2_1, TOUCH1, CLK_OUT1", ["strap"], "Strapping: має бути HIGH при старті (LOW = режим прошивки). Кнопка BOOT."),
    1: ("U0TXD — USB-UART (лог/прошивка)", [], "Зайнятий USB-UART: вивід логу при завантаженні"),
    2: ("ADC2_2, TOUCH2, HSPI_WP", ["strap"], "Strapping: має бути LOW/вільним для прошивки. На багатьох платах — LED"),
    3: ("U0RXD — USB-UART", [], "Зайнятий USB-UART"),
    4: ("ADC2_0, TOUCH0, HSPI_HD", ["adc2"], ""),
    5: ("VSPI_CS, PWM на старті", ["strap"], "Strapping (SDIO timing), видає PWM під час завантаження"),
    6: ("SPI flash CLK", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — підключено до SPI-флешу"),
    7: ("SPI flash D0", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — SPI-флеш"),
    8: ("SPI flash D1", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — SPI-флеш"),
    9: ("SPI flash D2", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — SPI-флеш"),
    10: ("SPI flash D3", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — SPI-флеш"),
    11: ("SPI flash CMD", ["flash"], "НЕ ВИКОРИСТОВУВАТИ — SPI-флеш"),
    12: ("ADC2_5, TOUCH5, HSPI_MISO, MTDI", ["strap", "adc2"],
         "Strapping MTDI: HIGH при старті вмикає 1.8 В для флешу → плата не завантажиться! Не підтягувати вгору"),
    13: ("ADC2_4, TOUCH4, HSPI_MOSI", ["adc2"], ""),
    14: ("ADC2_6, TOUCH6, HSPI_CLK", ["adc2"], "Видає PWM під час завантаження"),
    15: ("ADC2_3, TOUCH3, HSPI_CS, MTDO", ["strap", "adc2"], "Strapping: LOW вимикає лог завантаження. Видає PWM на старті"),
    16: ("U2RXD", ["psram"], "На модулях WROVER — зайнятий PSRAM"),
    17: ("U2TXD", ["psram"], "На модулях WROVER — зайнятий PSRAM"),
    18: ("VSPI_CLK (SCK)", [], ""), 19: ("VSPI_MISO", [], ""), 21: ("I2C SDA (типово)", [], ""),
    22: ("I2C SCL (типово)", [], ""), 23: ("VSPI_MOSI", [], ""),
    25: ("DAC1, ADC2_8", ["adc2"], ""), 26: ("DAC2, ADC2_9", ["adc2"], ""), 27: ("ADC2_7, TOUCH7", ["adc2"], ""),
    32: ("ADC1_4, TOUCH9, XTAL32_P", [], ""), 33: ("ADC1_5, TOUCH8, XTAL32_N", [], ""),
    34: ("ADC1_6 — лише вхід", ["input_only"], "Лише ВХІД, без внутрішніх підтяжок"),
    35: ("ADC1_7 — лише вхід", ["input_only"], "Лише ВХІД, без внутрішніх підтяжок"),
    36: ("ADC1_0 (SENSOR_VP) — лише вхід", ["input_only"], "Лише ВХІД, без внутрішніх підтяжок"),
    39: ("ADC1_3 (SENSOR_VN) — лише вхід", ["input_only"], "Лише ВХІД, без внутрішніх підтяжок"),
}


def E(gpio, label=None):
    funcs, flags, note = ESP32_INFO.get(gpio, ("", [], ""))
    d = P(label or f"GPIO{gpio}", "in" if "input_only" in flags else "io", funcs, flags=flags, gpio=gpio)
    if note:
        d["note"] = note
    return d


ESP32_DEVKITC = {
    "id": "esp32_devkitc_v4", "name": "ESP32-DevKitC V4 (38 пінів)", "category": "Плати МК", "family": "esp32",
    "color": "#1e293b", "doc": "https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32/esp32-devkitc/",
    "notes": "ESP32-WROOM-32. Логіка 3.3 В (не 5 V tolerant!). USB-UART CP2102/CH340. ADC2 не працює разом з Wi-Fi.",
    "features": [["💡 LED живлення", "лише індикатор 3V3 (на V4 немає LED на GPIO)"], ["🔘 BOOT", "GPIO0"],
                 ["🔘 EN (RESET)", "EN"], ["🔌 USB-UART", "GPIO1 / GPIO3"]],
    "pins": _sides(
        [P("3V3", "power", "вихід LDO 3.3 В", volt=3.3), P("EN", "ctrl", "Reset (активний LOW), кнопка EN"),
         E(36, "VP·GPIO36"), E(39, "VN·GPIO39"), E(34), E(35), E(32), E(33), E(25), E(26), E(27), E(14), E(12),
         P("GND", "gnd"), E(13), E(9, "SD2·GPIO9"), E(10, "SD3·GPIO10"), E(11, "CMD·GPIO11"),
         P("5V", "power", "вхід/вихід 5 В від USB", volt=5)],
        [P("GND", "gnd"), E(23), E(22), E(1, "TX·GPIO1"), E(3, "RX·GPIO3"), E(21), P("GND", "gnd"), E(19), E(18), E(5),
         E(17), E(16), E(4), E(0), E(2), E(15), E(8, "SD1·GPIO8"), E(7, "SD0·GPIO7"), E(6, "CLK·GPIO6")]),
}

ESP32_DEVKIT_V1 = {
    "id": "esp32_devkit_v1", "name": "ESP32 DevKit V1 / DOIT (30 пінів)", "category": "Плати МК", "family": "esp32",
    "color": "#1e293b", "notes": "Найпоширеніша «китайська» плата ESP32. Синій LED на GPIO2.",
    "features": [["💡 LED (синій)", "GPIO2"], ["🔘 BOOT", "GPIO0"], ["🔘 EN (RESET)", "EN"]],
    "pins": _sides(
        [P("EN", "ctrl", "Reset (активний LOW)"), E(36, "VP·GPIO36"), E(39, "VN·GPIO39"), E(34, "D34"), E(35, "D35"),
         E(32, "D32"), E(33, "D33"), E(25, "D25"), E(26, "D26"), E(27, "D27"), E(14, "D14"), E(12, "D12"), E(13, "D13"),
         P("GND", "gnd"), P("VIN", "power", "вхід 5 В (до LDO)", volt=5)],
        [E(23, "D23"), E(22, "D22"), E(1, "TX0·GPIO1"), E(3, "RX0·GPIO3"), E(21, "D21"), E(19, "D19"), E(18, "D18"),
         E(5, "D5"), E(17, "TX2·GPIO17"), E(16, "RX2·GPIO16"), E(4, "D4"), E(2, "D2"), E(15, "D15"), P("GND", "gnd"),
         P("3V3", "power", "вихід 3.3 В", volt=3.3)]),
}
for _p in ESP32_DEVKIT_V1["pins"]:
    if _p.get("gpio") == 2:
        _p["flags"] = _p["flags"] + ["led"]

# ============================== ESP32-S3 ==============================
S3_INFO = {
    0: ("BOOT", ["strap"], "Strapping: LOW при старті = режим прошивки (кнопка BOOT)"),
    3: ("ADC1_2, TOUCH3, JTAG sel", ["strap"], "Strapping (вибір джерела JTAG)"),
    45: ("VSPI voltage", ["strap"], "Strapping: напруга флешу. Не тягнути вгору"),
    46: ("ROM log", ["strap"], "Strapping: лише вхід при старті; LOW для прошивки"),
    19: ("USB D−", ["usb"], "Нативний USB (USB-OTG/USB-Serial-JTAG)"), 20: ("USB D+", ["usb"], "Нативний USB"),
    43: ("U0TXD", [], "UART0 — USB-UART міст (порт «UART»)"), 44: ("U0RXD", [], "UART0"),
    35: ("SPIIO6 / Octal PSRAM", ["psram"], "Зайнятий на модулях з Octal PSRAM (N8R8, N16R8)"),
    36: ("SPIIO7 / Octal PSRAM", ["psram"], "Зайнятий Octal PSRAM"), 37: ("SPIDQS / Octal PSRAM", ["psram"], "Зайнятий Octal PSRAM"),
    39: ("MTCK (JTAG)", [], ""), 40: ("MTDO (JTAG)", [], ""), 41: ("MTDI (JTAG)", [], ""), 42: ("MTMS (JTAG)", [], ""),
    48: ("RGB LED (DevKitC-1 v1.0)", ["led"], "Адресний RGB-світлодіод WS2812 на v1.0 (на v1.1 — GPIO38)"),
    38: ("RGB LED (DevKitC-1 v1.1)", [], ""),
}


def S3(g):
    f, fl, n = S3_INFO.get(g, ("", [], ""))
    adc = f"ADC1_{g - 1}" if 1 <= g <= 10 else f"ADC2_{g - 11}" if 11 <= g <= 20 else ""
    t = f"TOUCH{g}" if 1 <= g <= 14 else ""
    funcs = ", ".join(x for x in (adc, t, f) if x)
    d = P(f"GPIO{g}", "io", funcs, flags=fl + (["adc2"] if 11 <= g <= 20 else []), gpio=g)
    if n:
        d["note"] = n
    return d


ESP32S3_DEVKITC = {
    "id": "esp32s3_devkitc1", "name": "ESP32-S3-DevKitC-1 (44 піни)", "category": "Плати МК", "family": "esp32s3",
    "color": "#1e293b", "doc": "https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32s3/esp32-s3-devkitc-1/",
    "notes": "Два USB: «UART» (CP2102 → GPIO43/44) і «USB» (нативний, GPIO19/20). Будь-який GPIO можна призначити на I2C/SPI/UART.",
    "features": [["🌈 RGB LED", "GPIO48 (v1.0) / GPIO38 (v1.1)"], ["🔘 BOOT", "GPIO0"], ["🔘 RST", "EN"]],
    "pins": _sides(
        [P("3V3", "power", volt=3.3), P("3V3", "power", volt=3.3), P("RST", "ctrl", "EN / Reset"), S3(4), S3(5),
         S3(6), S3(7), S3(15), S3(16), S3(17), S3(18), S3(8), S3(3), S3(46), S3(9), S3(10), S3(11), S3(12), S3(13),
         S3(14), P("5V", "power", volt=5), P("GND", "gnd")],
        [P("GND", "gnd"), dict(S3(43), name="TX·GPIO43"), dict(S3(44), name="RX·GPIO44"), S3(1), S3(2), S3(42),
         S3(41), S3(40), S3(39), S3(38), S3(37), S3(36), S3(35), S3(0), S3(45), S3(48), S3(47), S3(21), S3(20),
         S3(19), P("GND", "gnd"), P("GND", "gnd")]),
}

# ============================== ESP32-C3 SuperMini ==============================
C3_INFO = {2: ("ADC1_2", ["strap"], "Strapping: HIGH при старті"), 8: ("LED (синій, активний LOW)", ["strap", "led"],
           "Strapping: має бути HIGH при старті для прошивки через UART"), 9: ("BOOT", ["strap"], "Кнопка BOOT, strapping"),
           20: ("U0RXD", [], ""), 21: ("U0TXD", [], ""), 0: ("ADC1_0, XTAL32_P", [], ""), 1: ("ADC1_1, XTAL32_N", [], ""),
           3: ("ADC1_3", [], ""), 4: ("ADC1_4, MTMS", [], ""), 5: ("ADC2_0, MTDI", ["adc2"], ""), 6: ("MTCK", [], ""),
           7: ("MTDO", [], ""), 10: ("", [], "")}


def C3(g):
    f, fl, n = C3_INFO.get(g, ("", [], ""))
    d = P(f"GPIO{g}", "io", f, flags=fl, gpio=g)
    if n:
        d["note"] = n
    return d


ESP32C3_SUPERMINI = {
    "id": "esp32c3_supermini", "name": "ESP32-C3 SuperMini", "category": "Плати МК", "family": "esp32c3",
    "color": "#1e293b", "notes": "Нативний USB (GPIO18/19 не виведені). Логіка 3.3 В.",
    "features": [["💡 LED", "GPIO8 (активний LOW)"], ["🔘 BOOT", "GPIO9"], ["🔘 RST", "EN"]],
    "pins": _sides([P("5V", "power", volt=5), P("GND", "gnd"), P("3V3", "power", volt=3.3), C3(4), C3(3), C3(2),
                    C3(1), C3(0)],
                   [C3(5), C3(6), C3(7), C3(8), C3(9), C3(10), dict(C3(20), name="RX·GPIO20"), dict(C3(21), name="TX·GPIO21")]),
}

# ============================== ESP8266 NodeMCU ==============================
ESP8266_NODEMCU = {
    "id": "esp8266_nodemcu", "name": "ESP8266 NodeMCU v3", "category": "Плати МК", "family": "esp8266",
    "color": "#1e293b", "notes": "Один АЦП (A0, на платі 0–3.3 В). I2C/SPI програмні на будь-яких GPIO, але типові — D1/D2.",
    "features": [["💡 LED", "GPIO2 / D4 (активний LOW)"], ["🔘 FLASH", "GPIO0 / D3"], ["🔘 RST", "RST"]],
    "pins": _sides(
        [P("A0", "analog", "ADC0 (0–3.3 В на платі)", role="adc"), P("RSV", "nc"), P("RSV", "nc"),
         P("SD3·GPIO10", "io", "flash D3", flags=["flash"], gpio=10), P("SD2·GPIO9", "io", "flash D2", flags=["flash"], gpio=9),
         P("SD1", "nc", "flash", flags=["flash"]), P("CMD", "nc", "flash", flags=["flash"]), P("SD0", "nc", "flash", flags=["flash"]),
         P("CLK", "nc", "flash", flags=["flash"]), P("GND", "gnd"), P("3V3", "power", volt=3.3), P("EN", "ctrl"),
         P("RST", "ctrl", "Reset"), P("GND", "gnd"), P("VIN", "power", "вхід 5 В", volt=5)],
        [dict(P("D0·GPIO16", "io", "WAKE (deep sleep → RST), без PWM/I2C/переривань", gpio=16)),
         P("D1·GPIO5", "io", "I2C SCL (типово)", gpio=5), P("D2·GPIO4", "io", "I2C SDA (типово)", gpio=4),
         dict(P("D3·GPIO0", "io", "FLASH-кнопка", flags=["strap"], gpio=0), note="Strapping: HIGH при старті"),
         dict(P("D4·GPIO2", "io", "LED, TXD1", flags=["strap", "led"], gpio=2), note="Strapping: HIGH при старті"),
         P("3V3", "power", volt=3.3), P("GND", "gnd"), P("D5·GPIO14", "io", "HSPI SCK", gpio=14),
         P("D6·GPIO12", "io", "HSPI MISO", gpio=12), P("D7·GPIO13", "io", "HSPI MOSI, RXD2", gpio=13),
         dict(P("D8·GPIO15", "io", "HSPI CS, TXD2", flags=["strap"], gpio=15), note="Strapping: LOW при старті (є підтяжка вниз)"),
         P("RX·GPIO3", "io", "U0RXD", gpio=3), P("TX·GPIO1", "io", "U0TXD", gpio=1), P("GND", "gnd"), P("3V3", "power", volt=3.3)]),
}

# ============================== STM32 ==============================
F103 = {
    "PA0": "ADC0, TIM2_CH1, WKUP", "PA1": "ADC1, TIM2_CH2", "PA2": "USART2_TX, ADC2, TIM2_CH3",
    "PA3": "USART2_RX, ADC3, TIM2_CH4", "PA4": "SPI1_NSS, ADC4", "PA5": "SPI1_SCK, ADC5", "PA6": "SPI1_MISO, ADC6, TIM3_CH1",
    "PA7": "SPI1_MOSI, ADC7, TIM3_CH2", "PA8": "TIM1_CH1, MCO", "PA9": "USART1_TX, TIM1_CH2", "PA10": "USART1_RX, TIM1_CH3",
    "PA11": "USB D−, CAN_RX", "PA12": "USB D+, CAN_TX", "PA15": "JTDI, SPI1_NSS (remap)", "PB0": "ADC8, TIM3_CH3",
    "PB1": "ADC9, TIM3_CH4", "PB3": "JTDO, SPI1_SCK (remap)", "PB4": "NJTRST, SPI1_MISO (remap)",
    "PB5": "I2C1_SMBA, SPI1_MOSI (remap)", "PB6": "I2C1_SCL, TIM4_CH1, USART1_TX (remap)",
    "PB7": "I2C1_SDA, TIM4_CH2, USART1_RX (remap)", "PB8": "TIM4_CH3, I2C1_SCL (remap), CAN_RX (remap)",
    "PB9": "TIM4_CH4, I2C1_SDA (remap), CAN_TX (remap)", "PB10": "I2C2_SCL, USART3_TX", "PB11": "I2C2_SDA, USART3_RX",
    "PB12": "SPI2_NSS", "PB13": "SPI2_SCK", "PB14": "SPI2_MISO", "PB15": "SPI2_MOSI",
    "PC13": "LED (активний LOW), лише слабкий вихід 3 мА", "PC14": "OSC32_IN", "PC15": "OSC32_OUT",
    "PA13": "SWDIO", "PA14": "SWCLK",
}
F103_FT = {"PA8", "PA9", "PA10", "PA11", "PA12", "PA13", "PA14", "PA15", "PB3", "PB4", "PB6", "PB7", "PB8", "PB9",
           "PB10", "PB11", "PB12", "PB13", "PB14", "PB15"}
F411 = {
    "PA0": "ADC0, TIM2_CH1/TIM5_CH1, WKUP, KEY", "PA1": "ADC1, TIM2_CH2", "PA2": "USART2_TX, ADC2", "PA3": "USART2_RX, ADC3",
    "PA4": "SPI1_NSS, ADC4", "PA5": "SPI1_SCK, ADC5", "PA6": "SPI1_MISO, ADC6", "PA7": "SPI1_MOSI, ADC7",
    "PA8": "I2C3_SCL, TIM1_CH1, MCO1", "PA9": "USART1_TX, USB VBUS", "PA10": "USART1_RX", "PA11": "USB D−, USART6_TX",
    "PA12": "USB D+, USART6_RX", "PA15": "SPI1_NSS/SPI3_NSS, JTDI", "PB0": "ADC8, TIM3_CH3", "PB1": "ADC9, TIM3_CH4",
    "PB2": "BOOT1", "PB3": "I2C2_SDA, SPI3_SCK, SWO", "PB4": "I2C3_SDA, SPI3_MISO", "PB5": "SPI3_MOSI, I2C1_SMBA",
    "PB6": "I2C1_SCL, USART1_TX, TIM4_CH1", "PB7": "I2C1_SDA, USART1_RX, TIM4_CH2", "PB8": "I2C1_SCL, TIM4_CH3",
    "PB9": "I2C1_SDA, TIM4_CH4", "PB10": "I2C2_SCL, SPI2_SCK", "PB12": "SPI2_NSS", "PB13": "SPI2_SCK", "PB14": "SPI2_MISO",
    "PB15": "SPI2_MOSI", "PC13": "LED (активний LOW)", "PC14": "OSC32_IN", "PC15": "OSC32_OUT",
}


def ST(name, table, ft=()):
    funcs = table.get(name, "")
    flags = []
    if name in ("PA13", "PA14"):
        flags.append("swd")
    if name == "PC13":
        flags.append("led")
    if name in ("PA11", "PA12"):
        flags.append("usb")
    if name in ft:
        flags.append("ft")
    kind = "io"
    return P(name, kind, funcs, flags=flags, gpio=name)


BLUEPILL = {
    "id": "stm32_bluepill", "name": "STM32 Blue Pill (F103C8T6)", "category": "Плати МК", "family": "stm32",
    "color": "#1e3a8a", "notes": "72 МГц, 64/128 КБ флешу. Логіка 3.3 В; FT-піни витримують 5 В. Прошивка: ST-Link (SWD) або UART1 (PA9/PA10) з BOOT0=1.",
    "features": [["💡 LED", "PC13 (активний LOW)"], ["🔘 RESET", "R"], ["⚙ BOOT0 / BOOT1", "перемички"],
                 ["🔌 SWD", "3V3 · SWDIO(PA13) · SWCLK(PA14) · GND"]],
    "pins": _sides(
        [ST(n, F103, F103_FT) for n in ("PB12", "PB13", "PB14", "PB15", "PA8", "PA9", "PA10", "PA11", "PA12", "PA15",
                                        "PB3", "PB4", "PB5", "PB6", "PB7", "PB8", "PB9")]
        + [P("5V", "power", volt=5), P("GND", "gnd"), P("3V3", "power", volt=3.3)],
        [P("VBAT", "power", "батарея RTC", volt=3.3)] + [ST(n, F103, F103_FT) for n in
                                                          ("PC13", "PC14", "PC15", "PA0", "PA1", "PA2", "PA3", "PA4",
                                                           "PA5", "PA6", "PA7", "PB0", "PB1", "PB10", "PB11")]
        + [P("R", "ctrl", "NRST"), P("3V3", "power", volt=3.3), P("GND", "gnd"), P("GND", "gnd")],
        top=[P("3V3", "power", "SWD", volt=3.3), P("SWDIO", "io", "PA13", flags=["swd"]), P("SWCLK", "io", "PA14", flags=["swd"]),
             P("GND", "gnd", "SWD")]),
}

BLACKPILL = {
    "id": "stm32_blackpill_f411", "name": "STM32 Black Pill (F411CEU6, WeAct)", "category": "Плати МК",
    "family": "stm32", "color": "#111827",
    "notes": "100 МГц, 512 КБ флешу. USB DFU вбудований (утримувати BOOT0 при RESET). Логіка 3.3 В.",
    "features": [["💡 LED", "PC13 (активний LOW)"], ["🔘 KEY", "PA0"], ["🔘 BOOT0", "кнопка"], ["🔘 NRST", "кнопка"],
                 ["🔌 SWD", "3V3 · SWDIO · SWCLK · GND"]],
    "pins": _sides(
        [P("VB", "power", "VBAT", volt=3.3)] + [ST(n, F411) for n in ("PC13", "PC14", "PC15")] + [P("R", "ctrl", "NRST")]
        + [ST(n, F411) for n in ("PA0", "PA1", "PA2", "PA3", "PA4", "PA5", "PA6", "PA7", "PB0", "PB1", "PB2", "PB10")]
        + [P("3V3", "power", volt=3.3), P("G", "gnd"), P("5V", "power", volt=5)],
        [ST(n, F411) for n in ("PB12", "PB13", "PB14", "PB15", "PA8", "PA9", "PA10", "PA11", "PA12", "PA15", "PB3",
                               "PB4", "PB5", "PB6", "PB7", "PB8", "PB9")]
        + [P("5V", "power", volt=5), P("G", "gnd"), P("3V3", "power", volt=3.3)],
        top=[P("3V3", "power", volt=3.3), P("SWDIO", "io", "PA13", flags=["swd"]), P("SWCLK", "io", "PA14", flags=["swd"]),
             P("GND", "gnd")]),
}


# ============================== RP2040 Pico ==============================
def GP(n):
    i2c = f"I2C{(n // 2) % 2} {'SDA' if n % 2 == 0 else 'SCL'}"
    spi = f"SPI{(n // 8) % 2} {['RX', 'CSn', 'SCK', 'TX'][n % 4]}"
    uart = f"UART{((n + 4) // 8) % 2} {'TX' if n % 4 == 0 else 'RX'}" if n % 4 in (0, 1) else ""
    adc = f"ADC{n - 26}" if n >= 26 else ""
    funcs = ", ".join(x for x in (adc, i2c, spi, uart) if x)
    return P(f"GP{n}", "io", funcs, gpio=n)


PICO = {
    "id": "rp2040_pico", "name": "Raspberry Pi Pico (RP2040)", "category": "Плати МК", "family": "rp2040",
    "color": "#14532d", "notes": "Логіка 3.3 В (не 5 V tolerant). Прошивка: утримувати BOOTSEL і підключити USB → диск RPI-RP2.",
    "features": [["💡 LED", "GP25"], ["🔘 BOOTSEL", "кнопка (USB-диск)"], ["🔌 SWD", "SWCLK · GND · SWDIO (знизу)"]],
    "pins": _sides(
        [GP(0), GP(1), P("GND", "gnd"), GP(2), GP(3), GP(4), GP(5), P("GND", "gnd"), GP(6), GP(7), GP(8), GP(9),
         P("GND", "gnd"), GP(10), GP(11), GP(12), GP(13), P("GND", "gnd"), GP(14), GP(15)],
        [P("VBUS", "power", "5 В з USB", volt=5), P("VSYS", "power", "вхід 1.8–5.5 В", volt=5), P("GND", "gnd"),
         P("3V3_EN", "ctrl", "LOW вимикає 3V3"), P("3V3(OUT)", "power", volt=3.3), P("ADC_VREF", "analog"), GP(28),
         P("AGND", "gnd"), GP(27), GP(26), P("RUN", "ctrl", "Reset (LOW)"), GP(22), P("GND", "gnd"), GP(21), GP(20),
         GP(19), GP(18), P("GND", "gnd"), GP(17), GP(16)]),
}

# ============================== Arduino Nano ==============================
NANO = {
    "id": "arduino_nano", "name": "Arduino Nano (ATmega328P)", "category": "Плати МК", "family": "avr",
    "color": "#0e7490", "notes": "Логіка 5 В! Датчики 3.3 В підключайте через рівневий перетворювач. A6/A7 — лише аналогові входи.",
    "features": [["💡 LED", "D13"], ["🔘 RESET", "кнопка"]],
    "pins": _sides(
        [P("D12", "io", "MISO", gpio=12), P("D11", "io", "MOSI, PWM", gpio=11), P("D10", "io", "SS, PWM", gpio=10),
         P("D9", "io", "PWM", gpio=9), P("D8", "io", "", gpio=8), P("D7", "io", "", gpio=7), P("D6", "io", "PWM", gpio=6),
         P("D5", "io", "PWM", gpio=5), P("D4", "io", "", gpio=4), P("D3", "io", "INT1, PWM", gpio=3),
         P("D2", "io", "INT0", gpio=2), P("GND", "gnd"), P("RST", "ctrl"), P("RX0", "io", "UART RX (USB)", gpio=0),
         P("TX1", "io", "UART TX (USB)", gpio=1)],
        [P("D13", "io", "SCK, LED", flags=["led"], gpio=13), P("3V3", "power", "вихід 3.3 В (≤50 мА)", volt=3.3),
         P("AREF", "analog"), P("A0", "io", "ADC0", gpio="A0"), P("A1", "io", "ADC1", gpio="A1"), P("A2", "io", "ADC2", gpio="A2"),
         P("A3", "io", "ADC3", gpio="A3"), P("A4", "io", "ADC4, I2C SDA", gpio="A4"), P("A5", "io", "ADC5, I2C SCL", gpio="A5"),
         P("A6", "analog", "лише ADC", gpio="A6", flags=["input_only"]), P("A7", "analog", "лише ADC", gpio="A7", flags=["input_only"]),
         P("5V", "power", volt=5), P("RST", "ctrl"), P("GND", "gnd"), P("VIN", "power", "7–12 В", volt=12)]),
}


# ============================== модулі / датчики ==============================
def M(id_, name, cat, pins, notes="", color="#374151", features=None, volt=3.3, doc=""):
    out = []
    for p in pins:
        q = dict(p)
        q.setdefault("side", "L")
        out.append(q)
    return {"id": id_, "name": name, "category": cat, "family": "module", "color": color, "notes": notes,
            "features": features or [], "pins": out, "doc": doc}


VCC33 = lambda n="VCC": P(n, "power", "3.3 В", volt=3.3)
VCC5 = lambda n="VCC": P(n, "power", "5 В", volt=5)
VCCX = lambda n="VCC", r="3.3–5 В": dict(P(n, "power", r), volt_range=[3.3, 5])
GND = lambda n="GND": P(n, "gnd")

MODULES = [
    M("bme280", "BME280 / BMP280 (I2C)", "Датчики", [VCCX("VIN"), GND(), P("SCL", "in", "I2C SCL", "i2c_scl"),
      P("SDA", "io", "I2C SDA", "i2c_sda"), dict(P("CSB", "in", "HIGH = I2C"), side="R"), dict(P("SDO", "in", "адреса: GND 0x76 / VCC 0x77"), side="R")],
      "Температура, вологість, тиск. Адреса 0x76/0x77. На більшості модулів є підтяжки I2C.", "#7c3aed"),
    M("mpu6050", "MPU-6050 (GY-521)", "Датчики", [VCCX(), GND(), P("SCL", "in", "I2C SCL", "i2c_scl"),
      P("SDA", "io", "I2C SDA", "i2c_sda"), dict(P("XDA", "io", "aux I2C"), side="R"), dict(P("XCL", "io", "aux I2C"), side="R"),
      dict(P("AD0", "in", "адреса 0x68/0x69"), side="R"), dict(P("INT", "out", "переривання"), side="R")],
      "Акселерометр + гіроскоп, I2C 0x68.", "#7c3aed"),
    M("ssd1306", "OLED SSD1306 128×64 (I2C)", "Дисплеї", [GND(), VCCX(), P("SCL", "in", "I2C SCL", "i2c_scl"),
      P("SDA", "io", "I2C SDA", "i2c_sda")], "Адреса 0x3C (іноді 0x3D).", "#0f172a"),
    M("st7789", "TFT ST7789 / ILI9341 (SPI)", "Дисплеї", [GND(), VCCX(), P("SCL/SCK", "in", "SPI SCK", "spi_sck"),
      P("SDA/MOSI", "in", "SPI MOSI", "spi_mosi"), P("RES", "in", "reset"), P("DC", "in", "дані/команда"),
      P("CS", "in", "SPI CS", "spi_cs"), P("BLK", "in", "підсвітка (PWM)", "pwm")], "", "#0f172a"),
    M("dht22", "DHT22 / AM2302 (модуль)", "Датчики", [VCCX("+"), P("OUT", "io", "1-wire-подібний", "1wire"), GND("−")],
      "Опитування не частіше 1 разу на 2 с. На модулі є підтяжка 10 кОм.", "#e5e7eb"),
    M("ds18b20", "DS18B20 (1-Wire)", "Датчики", [GND(), P("DQ", "io", "1-Wire", "1wire"), VCCX("VDD")],
      "Потрібна підтяжка 4.7 кОм DQ→VDD. Кілька датчиків — на одну лінію.", "#111827"),
    M("hcsr04", "HC-SR04 (ультразвук)", "Датчики", [VCC5(), P("Trig", "in", "імпульс 10 мкс"), P("Echo", "out", "5 В вихід!"), GND()],
      "Echo видає 5 В — для ESP32/STM32 (3.3 В) потрібен дільник або HC-SR04P (3.3 В).", "#1d4ed8"),
    M("neo6m", "GPS NEO-6M / M8N (UART)", "Модулі зв'язку", [VCCX(), P("RX", "in", "UART RX модуля", "uart_rx"),
      P("TX", "out", "UART TX модуля", "uart_tx"), GND(), dict(P("PPS", "out", "1 імпульс/с"), side="R")],
      "9600 8N1 за замовчуванням. TX модуля → RX мікроконтролера.", "#065f46"),
    M("sx1278", "LoRa SX1276/78 (Ra-02, SPI)", "Модулі зв'язку", [VCC33("3.3V"), GND(), P("NSS", "in", "SPI CS", "spi_cs"),
      P("SCK", "in", "SPI SCK", "spi_sck"), P("MOSI", "in", "SPI MOSI", "spi_mosi"), P("MISO", "out", "SPI MISO", "spi_miso"),
      dict(P("RST", "in", "reset"), side="R"), dict(P("DIO0", "out", "IRQ (TxDone/RxDone)"), side="R"),
      dict(P("DIO1", "out", "IRQ"), side="R")], "Лише 3.3 В! Не вмикати без антени.", "#065f46"),
    M("nrf24", "nRF24L01+ (SPI)", "Модулі зв'язку", [GND(), VCC33(), P("CE", "in", "chip enable"),
      P("CSN", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"), P("MOSI", "in", "SPI MOSI", "spi_mosi"),
      P("MISO", "out", "SPI MISO", "spi_miso"), P("IRQ", "out", "переривання")],
      "Живлення лише 3.3 В; бажано конденсатор 10–100 мкФ біля модуля.", "#065f46"),
    M("max485", "RS-485 MAX485", "Модулі зв'язку", [P("RO", "out", "вихід приймача → RX МК", "uart_tx"),
      P("RE", "in", "LOW = прийом"), P("DE", "in", "HIGH = передача"), P("DI", "in", "вхід передавача ← TX МК", "uart_rx"),
      dict(VCC5(), side="R"), dict(P("B", "io", "лінія B"), side="R"), dict(P("A", "io", "лінія A"), side="R"), dict(GND(), side="R")],
      "RE і DE зазвичай об'єднують на одному GPIO. Для 3.3 В — MAX3485.", "#065f46"),
    M("sn65hvd230", "CAN SN65HVD230", "Модулі зв'язку", [VCC33("3V3"), GND(), P("CTX", "in", "← CAN TX МК"),
      P("CRX", "out", "→ CAN RX МК"), dict(P("CANH", "io"), side="R"), dict(P("CANL", "io"), side="R")],
      "Трансивер CAN 3.3 В (ESP32 TWAI, STM32 bxCAN).", "#065f46"),
    M("sdcard", "microSD (SPI)", "Модулі зв'язку", [P("CS", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"),
      P("MOSI", "in", "SPI MOSI", "spi_mosi"), P("MISO", "out", "SPI MISO", "spi_miso"), VCCX(), GND()], "", "#334155"),
    M("ina219", "INA219 (струм/напруга, I2C)", "Датчики", [VCCX(), GND(), P("SCL", "in", "I2C SCL", "i2c_scl"),
      P("SDA", "io", "I2C SDA", "i2c_sda"), dict(P("VIN+", "io", "до джерела"), side="R"), dict(P("VIN−", "io", "до навантаження"), side="R")],
      "Адреса 0x40. Шунт 0.1 Ом → до 3.2 А.", "#7c3aed"),
    M("ads1115", "ADS1115 (16-біт АЦП, I2C)", "Датчики", [VCCX("VDD"), GND(), P("SCL", "in", "I2C SCL", "i2c_scl"),
      P("SDA", "io", "I2C SDA", "i2c_sda"), P("ADDR", "in", "адреса"), P("ALRT", "out"),
      dict(P("A0", "analog"), side="R"), dict(P("A1", "analog"), side="R"), dict(P("A2", "analog"), side="R"),
      dict(P("A3", "analog"), side="R")], "", "#7c3aed"),
    M("relay1", "Реле 1 канал (модуль)", "Виконавчі", [VCC5("VCC"), GND(), P("IN", "in", "керування (часто активний LOW)"),
      dict(P("COM", "passive"), side="R"), dict(P("NO", "passive"), side="R"), dict(P("NC", "passive"), side="R")],
      "Котушка 5 В: живлення від 5V, а не 3V3. Вхід IN зазвичай працює і від 3.3 В.", "#1d4ed8"),
    M("servo", "Сервопривод SG90 / MG90S", "Виконавчі", [P("GND (коричн.)", "gnd"), P("V+ (черв.)", "power", "4.8–6 В", volt=5),
      P("SIG (оранж.)", "in", "PWM 50 Гц, 1–2 мс", "pwm")], "Живлення від окремого 5 В (струм до 0.7 А), спільна GND з МК.", "#1e40af"),
    M("ws2812", "WS2812B стрічка / NeoPixel", "Виконавчі", [VCC5("+5V"), P("DIN", "in", "дані (800 кГц)"), GND()],
      "Резистор 330 Ом у лінію даних, конденсатор 1000 мкФ на живлення. Від 3.3 В логіки працює не завжди.", "#a16207"),
    M("l298n", "Драйвер моторів L298N", "Виконавчі", [P("ENA", "in", "PWM мотор A", "pwm"), P("IN1", "in"), P("IN2", "in"),
      P("IN3", "in"), P("IN4", "in"), P("ENB", "in", "PWM мотор B", "pwm"), dict(P("12V", "power", "живлення моторів", volt=12), side="R"),
      dict(GND(), side="R"), dict(P("5V", "power", "вихід 5 В (якщо перемичка)", volt=5), side="R"),
      dict(P("OUT1", "passive"), side="R"), dict(P("OUT2", "passive"), side="R"), dict(P("OUT3", "passive"), side="R"),
      dict(P("OUT4", "passive"), side="R")], "", "#b91c1c"),
    M("led", "Світлодіод + резистор", "Пасивні", [P("A (+)", "in", "анод через резистор 220–1к"), P("K (−)", "gnd", "катод")],
      "Резистор: (Vcc − 2 В) / 10 мА ≈ 130 Ом для 3.3 В.", "#dc2626"),
    M("button", "Кнопка", "Пасивні", [P("1", "passive"), P("2", "passive")],
      "Типово: між GPIO і GND, з внутрішньою підтяжкою вгору (INPUT_PULLUP).", "#4b5563"),
    M("pot", "Потенціометр", "Пасивні", [VCCX("1 (VCC)"), P("W (повзунок)", "out", "→ ADC", "adc"), GND("3 (GND)")], "", "#4b5563"),
    M("buzzer", "Зумер", "Виконавчі", [P("+", "in", "GPIO / PWM", "pwm"), GND("−")], "Пасивний — PWM, активний — просто HIGH.", "#111827"),
    M("ams1117", "Стабілізатор AMS1117-3.3", "Живлення", [P("VIN", "power", "4.5–12 В", volt=5), GND(),
      dict(P("VOUT", "power", "3.3 В", volt=3.3), side="R")], "", "#334155"),
    M("battery", "Акумулятор / джерело", "Живлення", [dict(P("+", "power", "", volt=3.7)), GND("−")], "", "#15803d"),
    M("usb_uart", "USB-UART адаптер (CH340/CP2102)", "Модулі зв'язку", [GND(), P("TXD", "out", "→ RX плати", "uart_tx"),
      P("RXD", "in", "← TX плати", "uart_rx"), P("3V3", "power", volt=3.3), P("5V", "power", volt=5), P("DTR", "out"), P("RTS", "out")],
      "TX адаптера → RX плати, RX адаптера → TX плати, спільна GND.", "#0f172a"),
    M("stlink", "ST-Link V2 (SWD)", "Модулі зв'язку", [P("SWDIO", "io", "SWD"), P("SWCLK", "out", "SWD"), GND(),
      P("3.3V", "power", volt=3.3), dict(P("RST", "out"), side="R"), dict(P("5.0V", "power", volt=5), side="R")], "", "#0f172a"),
]

BOARDS = [ESP32_DEVKITC, ESP32_DEVKIT_V1, ESP32S3_DEVKITC, ESP32C3_SUPERMINI, ESP8266_NODEMCU, BLUEPILL, BLACKPILL,
          PICO, NANO]

USER_FILE = "board_parts.json"


def generic_module(n_left=4, n_right=0, name="Модуль"):
    pins = [P(f"P{i + 1}", "io", side="L") for i in range(n_left)] + [P(f"P{n_left + i + 1}", "io", side="R") for i in range(n_right)]
    return {"id": "", "name": name, "category": "Власні", "family": "module", "color": "#374151", "notes": "",
            "features": [], "pins": pins}


def user_parts():
    try:
        with open(data_file(USER_FILE), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_user_part(part):
    parts = [p for p in user_parts() if p.get("id") != part["id"]]
    parts.append(part)
    with open(data_file(USER_FILE), "w", encoding="utf-8") as f:
        json.dump(parts, f, ensure_ascii=False, indent=1)


def delete_user_part(pid):
    parts = [p for p in user_parts() if p.get("id") != pid]
    with open(data_file(USER_FILE), "w", encoding="utf-8") as f:
        json.dump(parts, f, ensure_ascii=False, indent=1)


def all_parts():
    out = {}
    for p in BOARDS + MODULES:
        out[p["id"]] = p
    for p in user_parts():
        p = dict(p)
        p["user"] = True
        out[p["id"]] = p
    return out


def get(pid):
    return copy.deepcopy(all_parts().get(pid))


def is_mcu(part):
    return part.get("family") not in (None, "", "module")


# ============================== розширення: живлення, параметри, нові компоненти ==============================
from .library_extra import (ADDR, BOARD_POWER, CURRENTS, EXTRA_BOARDS, EXTRA_MODULES, I2C_ADDR,  # noqa: E402
                            SOURCES)

_extra_ids = {m["id"] for m in EXTRA_MODULES}
MODULES = [m for m in MODULES if m["id"] not in _extra_ids] + EXTRA_MODULES
BOARDS = BOARDS + EXTRA_BOARDS


def _decorate():
    for b in BOARDS:
        pw = BOARD_POWER.get(b["id"])
        if not pw:
            continue
        b["power"] = pw
        b["i_ma"] = pw["i_ma"]
        first = True
        for name in pw["in"]:
            for p in b["pins"]:
                if p["name"] == name and p["kind"] == "power":
                    if first:
                        p["volt_range"] = list(pw["vin"])
                    elif p.get("volt"):
                        p["volt_range"] = [round(p["volt"] * 0.95, 2), round(p["volt"] * 1.1, 2)]
            first = False
        imax = pw["i_max"]
        for name in pw["out"]:
            for p in b["pins"]:
                if p["name"] == name and p["kind"] == "power":
                    p["i_max"] = imax.get(name) if isinstance(imax, dict) else imax
    for m in MODULES:
        if m["id"] in CURRENTS:
            m.setdefault("i_ma", CURRENTS[m["id"]])
        if m["id"] in I2C_ADDR and "i2c" not in m:
            m["i2c"] = I2C_ADDR[m["id"]]
            m.setdefault("params", []).append(ADDR(I2C_ADDR[m["id"]]))
        if m["id"] in SOURCES:
            for p in m["pins"]:
                if p["name"] in SOURCES[m["id"]]:
                    p["flags"] = list(set(p.get("flags", [])) | {"src"})
                    p["i_max"] = SOURCES[m["id"]][p["name"]]


_decorate()

UPGRADE_KEYS = ("power", "params", "i_ma", "i2c", "derive")
PIN_UPGRADE_KEYS = ("volt_param", "imax_param", "volt_range", "i_max")


def upgrade_part(part):
    """Проєкти, збережені старішою версією, отримують нові властивості вбудованих компонентів
    (живлення, параметри, I2C-адреси), якщо розпіновка не змінювалась."""
    lib = {p["id"]: p for p in BOARDS + MODULES}.get(part.get("id"))
    if not lib or part.get("user") or len(lib["pins"]) != len(part.get("pins", [])):
        return part
    for k in UPGRADE_KEYS:
        if k in lib and k not in part:
            part[k] = copy.deepcopy(lib[k])
    for p, lp in zip(part["pins"], lib["pins"]):
        for k in PIN_UPGRADE_KEYS:
            if k in lp and k not in p:
                p[k] = copy.deepcopy(lp[k])
        if "src" in lp.get("flags", []) and "src" not in p.get("flags", []):
            p["flags"] = list(p.get("flags", [])) + ["src"]
    return part
