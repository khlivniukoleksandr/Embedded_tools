"""Розширення бібліотеки: живлення (батареї, DC-DC, LDO, зарядки), нові датчики/модулі/плати,
параметри компонентів, споживання струму, I2C-адреси.

Параметри компонента (part["params"]): [{key, name, type: float|int|choice|text, default, unit, choices, min, max}]
Значення зберігаються в екземплярі: inst["params"][key].
• pin["volt_param"] — напруга піна береться з параметра (вихід DC-DC, батарея);
• pin["imax_param"] / pin["i_max"] — скільки струму може віддати джерело, мА;
• pin flags "src" — пін є джерелом живлення;
• part["power"] — перетворювач: {"in": [піни], "out": [піни], "type": ldo|buck|boost|buckboost, "eff", "dropout"}
  для плат МК: також "usb" (пін, що отримує 5 В з USB), "i_max" (мА на виході 3V3), "vin" (діапазон входу);
• part["i_ma"] = [типовий, піковий] власний струм, мА (або параметр "i_ma");
• part["i2c"] = [можливі адреси] → параметр "addr".
"""
from .library import GND, M, P, VCC33, VCC5, VCCX

CHEM = {"liion": ("Li-ion / Li-Po", 3.7, 3.0, 4.2), "lifepo4": ("LiFePO4", 3.2, 2.5, 3.65),
        "nimh": ("NiMH", 1.2, 1.0, 1.45), "alk": ("Лужна (AA/AAA)", 1.5, 1.0, 1.6), "lead": ("Свинцева (AGM)", 2.0, 1.75, 2.4),
        "lto": ("LTO (титанат)", 2.4, 1.8, 2.8)}
LED_VF = {"red": ("червоний", 2.0), "yellow": ("жовтий", 2.1), "green": ("зелений", 2.2), "blue": ("синій", 3.0),
          "white": ("білий", 3.0), "ir": ("ІЧ 940 нм", 1.3)}


def PR(key, name, type_="float", default=0, unit="", choices=None, mn=None, mx=None):
    d = {"key": key, "name": name, "type": type_, "default": default, "unit": unit}
    if choices:
        d["choices"] = choices
    if mn is not None:
        d["min"] = mn
    if mx is not None:
        d["max"] = mx
    return d


def ADDR(addrs):
    return PR("addr", "I2C-адреса", "choice", f"0x{addrs[0]:02X}", "", [[f"0x{a:02X}", f"0x{a:02X}"] for a in addrs])


def SRC(name, volt_param="volt", imax_param="i_max", funcs=""):
    d = P(name, "power", funcs, flags=["src"])
    d["volt_param"] = volt_param
    d["imax_param"] = imax_param
    return d


def VIN(name="VIN", lo=4.5, hi=28.0, funcs=""):
    d = P(name, "power", funcs or f"вхід {lo:g}–{hi:g} В")
    d["volt_range"] = [lo, hi]
    return d


def S(name, kind, funcs="", role="", side="L"):
    d = P(name, kind, funcs, role)
    d["side"] = side
    return d


I2C = lambda: [P("SCL", "in", "I2C SCL", "i2c_scl"), P("SDA", "io", "I2C SDA", "i2c_sda")]
SPI = lambda cs="CS": [P("SCK", "in", "SPI SCK", "spi_sck"), P("MOSI", "in", "SPI MOSI", "spi_mosi"),
                       P("MISO", "out", "SPI MISO", "spi_miso"), P(cs, "in", "SPI CS", "spi_cs")]


def with_(part, **kw):
    part.update(kw)
    return part


# ============================== живлення ==============================
POWER = [
    with_(M("battery", "Акумулятор / батарея", "Живлення",
            [SRC("+", funcs="плюс батареї"), GND("−")],
            "Оберіть хімію, кількість банок (послідовно) і ємність — напруга й час роботи порахуються самі.", "#15803d"),
          params=[PR("chem", "Тип", "choice", "liion", "", [[k, v[0]] for k, v in CHEM.items()]),
                  PR("cells", "Банок послідовно (S)", "int", 1, "S", mn=1, mx=12),
                  PR("capacity", "Ємність", "int", 2000, "мА·год", mn=10, mx=100000),
                  PR("i_max", "Макс. струм розряду", "int", 3000, "мА", mn=10, mx=200000)],
          derive="battery"),
    with_(M("psu", "Лабораторний БЖ / адаптер", "Живлення", [SRC("+"), GND("−")],
            "Джерело з фіксованою напругою: блок живлення, адаптер 12 В, лабораторний БЖ.", "#0f766e"),
          params=[PR("volt", "Напруга", "float", 12.0, "В", mn=0.5, mx=60), PR("i_max", "Макс. струм", "int", 2000, "мА")]),
    with_(M("usb_power", "USB-живлення (USB-C/Micro плата)", "Живлення",
            [dict(SRC("VBUS", funcs="5 В з USB"), side="R"), dict(GND(), side="R"), S("D+", "io", "USB", side="L"),
             S("D−", "io", "USB", side="L"), S("CC1", "passive", "5.1 кОм на платі", side="L")],
            "USB-порт ПК: 500 мА (USB2) / 900 мА (USB3); зарядка USB-C: зазвичай 1.5–3 А при 5 В.", "#334155"),
          params=[PR("volt", "Напруга", "float", 5.0, "В", mn=4.5, mx=20), PR("i_max", "Ліміт джерела", "int", 500, "мА")]),
    with_(M("dc_jack", "DC-гніздо 5.5×2.1", "Живлення", [dict(SRC("+"), side="R"), dict(GND("−"), side="R")],
            "Вхід від адаптера; центральний контакт — зазвичай «+».", "#334155"),
          params=[PR("volt", "Напруга адаптера", "float", 12.0, "В", mn=3, mx=36), PR("i_max", "Струм адаптера", "int", 2000, "мА")]),
    with_(M("solar", "Сонячна панель", "Живлення", [dict(SRC("+"), side="R"), dict(GND("−"), side="R")],
            "Напруга холостого ходу вища за номінал (6 В панель → до 7.5 В). Струм залежить від освітлення.", "#1e3a8a"),
          params=[PR("volt", "Напруга (номінал)", "float", 6.0, "В"), PR("i_max", "Струм (сонце)", "int", 300, "мА")]),
    with_(M("lm2596", "DC-DC знижувальний LM2596", "Живлення",
            [VIN("IN+", 4.5, 40), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            "Регульований вихід 1.25–37 В (підстроювальний резистор). До 2 А тривало без радіатора, ККД ~85%.", "#1d4ed8"),
          params=[PR("volt", "Вихідна напруга", "float", 5.0, "В", mn=1.25, mx=37), PR("i_max", "Макс. струм", "int", 2000, "мА")],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.85, "dropout": 1.5}, i_ma=[5, 5]),
    with_(M("mp1584", "DC-DC знижувальний MP1584 (міні)", "Живлення",
            [VIN("IN+", 4.5, 28), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            "Мініатюрний 3 А (реально ~1.5–2 А тривало), ККД до 92%. Вихід — підстроювальним резистором.", "#1d4ed8"),
          params=[PR("volt", "Вихідна напруга", "float", 5.0, "В", mn=0.8, mx=25), PR("i_max", "Макс. струм", "int", 1800, "мА")],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.9, "dropout": 1.0}, i_ma=[1, 1]),
    with_(M("mini360", "DC-DC знижувальний Mini-360", "Живлення",
            [VIN("IN+", 4.75, 23), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            "Крихітний 1.8 А пік (~1 А тривало). Часто «гуляє» вихід — виміряйте мультиметром до підключення.", "#1d4ed8"),
          params=[PR("volt", "Вихідна напруга", "float", 5.0, "В", mn=1.0, mx=17), PR("i_max", "Макс. струм", "int", 1000, "мА")],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.88, "dropout": 1.0}, i_ma=[2, 2]),
    with_(M("mt3608", "DC-DC підвищувальний MT3608", "Живлення",
            [VIN("VIN+", 2.0, 24), GND("VIN−"), dict(SRC("VOUT+"), side="R"), dict(GND("VOUT−"), side="R")],
            "Піднімає напругу (наприклад 3.7 В → 5 В / 12 В). Вхідний струм більший за вихідний! До ~1 А на виході при 5 В.",
            "#7c2d12"),
          params=[PR("volt", "Вихідна напруга", "float", 5.0, "В", mn=2.5, mx=28), PR("i_max", "Макс. вихідний струм", "int", 800, "мА")],
          power={"in": ["VIN+"], "out": ["VOUT+"], "type": "boost", "eff": 0.88}, i_ma=[1, 1]),
    with_(M("xl6009", "DC-DC підвищ./знижув. XL6009", "Живлення",
            [VIN("IN+", 3.0, 32), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            "Buck-boost (SEPIC) модуль: вихід може бути і вищим, і нижчим за вхід. До ~2 А на вході.", "#7c2d12"),
          params=[PR("volt", "Вихідна напруга", "float", 12.0, "В", mn=1.25, mx=35), PR("i_max", "Макс. вихідний струм", "int", 1000, "мА")],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buckboost", "eff": 0.85}, i_ma=[5, 5]),
    with_(M("ams1117", "Лінійний стабілізатор AMS1117", "Живлення",
            [VIN("VIN", 4.5, 15), GND(), dict(SRC("VOUT"), side="R")],
            "LDO: падіння ~1.1 В (для 3.3 В потрібно ≥ 4.5 В на вході). Гріється: P = (Vin − Vout)·I.", "#334155"),
          params=[PR("volt", "Вихід", "choice", "3.3", "В", [["3.3", "3.3 В"], ["5.0", "5.0 В"], ["2.5", "2.5 В"], ["1.8", "1.8 В"],
                                                          ["1.2", "1.2 В"]]),
                  PR("i_max", "Макс. струм", "int", 800, "мА")],
          power={"in": ["VIN"], "out": ["VOUT"], "type": "ldo", "dropout": 1.1}, i_ma=[5, 10]),
    with_(M("ht7333", "LDO HT7333 / ME6211 (мала втрата)", "Живлення",
            [VIN("VIN", 3.4, 12), GND(), dict(SRC("VOUT"), side="R")],
            "Для батарейних пристроїв: власне споживання ~4 мкА, падіння 0.1–0.2 В. HT7333 — до 250 мА, ME6211 — 500 мА.",
            "#334155"),
          params=[PR("volt", "Вихід", "choice", "3.3", "В", [["3.3", "3.3 В"], ["3.0", "3.0 В"], ["2.8", "2.8 В"]]),
                  PR("i_max", "Макс. струм", "int", 250, "мА")],
          power={"in": ["VIN"], "out": ["VOUT"], "type": "ldo", "dropout": 0.15}, i_ma=[0.005, 0.01]),
    with_(M("lm7805", "Стабілізатор L7805 / 78xx (TO-220)", "Живлення",
            [VIN("IN", 7, 35), GND(), dict(SRC("OUT"), side="R")],
            "Класика: падіння 2 В, до 1 А з радіатором. Сильно гріється при великій різниці напруг.", "#111827"),
          params=[PR("volt", "Вихід", "choice", "5.0", "В", [["5.0", "7805 — 5 В"], ["3.3", "LM1117/78M33 — 3.3 В"],
                                                          ["9.0", "7809 — 9 В"], ["12.0", "7812 — 12 В"]]),
                  PR("i_max", "Макс. струм", "int", 1000, "мА")],
          power={"in": ["IN"], "out": ["OUT"], "type": "ldo", "dropout": 2.0}, i_ma=[5, 8]),
    with_(M("tp4056", "Зарядка Li-ion TP4056 (із захистом)", "Живлення",
            [VIN("IN+", 4.5, 5.5, "5 В (USB)"), GND("IN−"), dict(P("B+", "io", "до банки 3.7 В"), side="R"),
             dict(P("B−", "io", "мінус банки"), side="R"), dict(SRC("OUT+", funcs="вихід = напруга банки"), side="R"),
             dict(GND("OUT−"), side="R")],
            "Заряджає одну банку Li-ion 1 А (резистор Rprog 1.2 кОм). Версія з DW01 — захист від переразряду (2.5 В) "
            "і КЗ на виході OUT. Вихід = напруга банки (3.0–4.2 В) → для 3.3 В потрібен LDO з малою втратою.", "#7f1d1d"),
          params=[PR("volt", "Напруга на виході (банка)", "float", 3.7, "В", mn=2.5, mx=4.2),
                  PR("i_max", "Макс. струм виходу", "int", 3000, "мА")], i_ma=[0.01, 1000]),
    with_(M("bms2s", "BMS 2S/3S/4S (балансування)", "Живлення",
            [dict(P("B−", "io"), side="L"), dict(P("BM", "io", "середня точка"), side="L"), dict(P("B+", "io"), side="L"),
             dict(SRC("P+", funcs="вихід збірки"), side="R"), dict(GND("P−"), side="R")],
            "Захист збірки банок: переразряд, перезаряд, КЗ. Струм вибирайте із запасом.", "#7f1d1d"),
          params=[PR("volt", "Напруга збірки", "float", 7.4, "В"), PR("i_max", "Струм захисту", "int", 10000, "мА")]),
    with_(M("level_shifter", "Перетворювач рівнів 3.3↔5 В (4 канали, BSS138)", "Живлення",
            [P("LV", "power", "3.3 В сторона", volt=3.3), P("LV1", "io", "3.3 В лінія 1"), P("LV2", "io"), GND(),
             P("LV3", "io"), P("LV4", "io"),
             dict(P("HV", "power", "5 В сторона", volt=5), side="R"), dict(P("HV1", "io", "5 В лінія 1"), side="R"),
             dict(P("HV2", "io"), side="R"), dict(GND(), side="R"), dict(P("HV3", "io"), side="R"), dict(P("HV4", "io"), side="R")],
            "Двонапрямлений, підходить для I2C, UART, HC-SR04 Echo. Не для швидкого SPI > 2 МГц і WS2812.", "#065f46"),
          i_ma=[0.1, 0.1]),
]

# ============================== пасивні з параметрами ==============================
PASSIVE = [
    with_(M("led", "Світлодіод + резистор", "Пасивні", [P("A (+)", "in", "анод (через резистор)"), P("K (−)", "gnd", "катод")],
            "Оберіть колір і резистор — струм LED порахується від напруги, що на нього подана.", "#dc2626"),
          params=[PR("color", "Колір", "choice", "red", "", [[k, v[0]] for k, v in LED_VF.items()]),
                  PR("r", "Резистор", "int", 220, "Ом", mn=10, mx=100000)], derive="led"),
    with_(M("resistor", "Резистор", "Пасивні", [P("1", "passive"), dict(P("2", "passive"), side="R")],
            "Підтяжка, дільник, обмеження струму.", "#a16207"),
          params=[PR("value", "Номінал", "text", "10к", "Ом"), PR("note", "Призначення", "text", "", "")]),
    with_(M("capacitor", "Конденсатор", "Пасивні", [P("+", "passive"), dict(P("−", "passive"), side="R")],
            "Блокувальний 100 нФ біля кожної мікросхеми; 100–1000 мкФ на живлення моторів/LED-стрічок.", "#1e40af"),
          params=[PR("value", "Ємність", "text", "100нФ", ""), PR("volt", "Напруга", "text", "16 В", "")]),
    with_(M("divider", "Дільник напруги (2 резистори)", "Пасивні",
            [P("IN", "analog", "вхід (висока напруга)"), P("OUT", "out", "→ ADC", "adc"), GND()],
            "Vout = Vin · R2 / (R1 + R2). Для 5 В → 3.3 В: R1 = 1 кОм, R2 = 2 кОм. Для батареї 2S → ADC: 100к/33к.",
            "#a16207"),
          params=[PR("r1", "R1 (верхній)", "int", 10000, "Ом", mn=1), PR("r2", "R2 (до GND)", "int", 20000, "Ом", mn=1)],
          derive="divider"),
    M("mosfet", "MOSFET-модуль (IRF520 / AO3400)", "Виконавчі",
      [P("SIG", "in", "керування (logic-level для 3.3 В — AO3400/IRLZ44N)", "pwm"), GND(), dict(P("V+", "passive", "навантаження +"), side="R"),
       dict(P("V−", "passive", "навантаження − (ключ)"), side="R")],
      "IRF520 від 3.3 В майже не відкривається! Для ESP/STM32 беріть logic-level (AO3400, IRLZ44N). Для індуктивного "
      "навантаження — діод паралельно.", "#334155"),
    M("pc817", "Оптрон PC817 (модуль)", "Пасивні",
      [P("IN+", "in", "через резистор"), P("IN−", "gnd"), dict(P("C", "passive", "колектор"), side="R"),
       dict(P("E", "passive", "емітер"), side="R")], "Гальванічна розв'язка дискретних сигналів.", "#334155"),
]

# ============================== датчики ==============================
SENSORS = [
    with_(M("vl53l0x", "VL53L0X / VL53L1X (лазерний далекомір)", "Датчики",
            [VCCX("VIN")] + [GND()] + I2C() + [dict(P("XSHUT", "in", "вимкнення / зміна адреси"), side="R"),
                                              dict(P("GPIO1", "out", "переривання"), side="R")],
            "ToF до 2 м (L0X) / 4 м (L1X). Кілька штук на одній шині — по черзі XSHUT і зміна адреси програмно.", "#7c3aed"),
          i2c=[0x29], params=[ADDR([0x29, 0x30, 0x31, 0x32])], i_ma=[10, 40]),
    with_(M("bh1750", "BH1750 (освітленість, люкс)", "Датчики", [VCCX(), GND()] + I2C() + [dict(P("ADDR", "in", "GND 0x23 / VCC 0x5C"), side="R")],
            "", "#7c3aed"), i2c=[0x23, 0x5C], params=[ADDR([0x23, 0x5C])], i_ma=[0.12, 0.2]),
    with_(M("aht20", "AHT20 / AHT10 (температура, вологість)", "Датчики", [VCCX(), GND()] + I2C(), "Адреса фіксована 0x38.", "#7c3aed"),
          i2c=[0x38], params=[ADDR([0x38])], i_ma=[0.3, 1]),
    with_(M("sht31", "SHT31 / SHT3x (точна вологість)", "Датчики", [VCCX(), GND()] + I2C() + [dict(P("ADR", "in", "0x44 / 0x45"), side="R"),
                                                                                         dict(P("ALR", "out", "тривога"), side="R")],
            "", "#7c3aed"), i2c=[0x44, 0x45], params=[ADDR([0x44, 0x45])], i_ma=[0.5, 1.5]),
    with_(M("bmp388", "BMP388 / BMP390 (барометр)", "Датчики", [VCCX("VIN"), GND()] + I2C() + [dict(P("SDO", "in", "0x76 / 0x77"), side="R"),
                                                                                         dict(P("INT", "out"), side="R")],
            "Висота з точністю ~0.25 м. Також працює по SPI.", "#7c3aed"), i2c=[0x77, 0x76], params=[ADDR([0x77, 0x76])], i_ma=[0.5, 1]),
    with_(M("max30102", "MAX30102 (пульс, SpO2)", "Датчики", [VCCX("VIN"), GND()] + I2C() + [dict(P("INT", "out"), side="R")],
            "Адреса 0x57 — та сама, що в EEPROM AT24C32 на модулях DS3231!", "#7c3aed"),
          i2c=[0x57], params=[ADDR([0x57])], i_ma=[1, 50]),
    with_(M("ds3231", "Годинник DS3231 + AT24C32", "Датчики", [VCCX(), GND()] + I2C() + [dict(P("SQW", "out", "1 Гц / будильник"), side="R"),
                                                                                    dict(P("32K", "out"), side="R")],
            "RTC 0x68 (конфлікт з MPU-6050 з AD0=GND!) + EEPROM 0x57. Батарейка CR2032.", "#7c3aed"),
          i2c=[0x68], params=[ADDR([0x68])], i_ma=[0.2, 0.6]),
    with_(M("hmc5883", "Магнітометр QMC5883L / HMC5883L", "Датчики", [VCCX(), GND()] + I2C() + [dict(P("DRDY", "out"), side="R")],
            "Більшість «HMC5883L» модулів насправді QMC5883L (адреса 0x0D, а не 0x1E).", "#7c3aed"),
          i2c=[0x0D, 0x1E], params=[ADDR([0x0D, 0x1E])], i_ma=[0.1, 2.6]),
    with_(M("ina226", "INA226 (струм/напруга/потужність)", "Датчики",
            [VCCX(), GND()] + I2C() + [dict(P("VBUS", "analog", "вимір напруги до 36 В"), side="R"),
                                       dict(P("IN+", "io"), side="R"), dict(P("IN−", "io"), side="R"), dict(P("ALE", "out"), side="R")],
            "Адреса 0x40–0x4F (A0/A1). Конфлікт з PCA9685 і INA219 за замовчуванням!", "#7c3aed"),
          i2c=list(range(0x40, 0x50)), params=[ADDR(list(range(0x40, 0x50)))], i_ma=[0.35, 0.5]),
    with_(M("hx711", "HX711 (тензодатчик / ваги)", "Датчики",
            [GND(), P("DT", "out", "дані"), P("SCK", "in", "такт"), VCCX(),
             dict(P("E+", "passive", "тензомост +"), side="R"), dict(P("E−", "passive"), side="R"), dict(P("A−", "passive"), side="R"),
             dict(P("A+", "passive"), side="R")], "Не I2C, хоч і 2 дроти: будь-які два GPIO. 10 або 80 вимірів/с.", "#7c3aed"),
          i_ma=[1.5, 1.5]),
    with_(M("mq2", "Газовий датчик MQ-2 / MQ-135 (модуль)", "Датчики",
            [VCC5(), GND(), P("DO", "out", "поріг (компаратор)"), P("AO", "out", "аналог 0–5 В!", "adc")],
            "Нагрівач ~150 мА, прогрів 1–2 хв (перший раз — 24 год). AO до 5 В → дільник для 3.3 В АЦП.", "#b45309"),
          i_ma=[150, 180]),
    with_(M("pir", "PIR-датчик руху HC-SR501", "Датчики", [VCC5("VCC"), P("OUT", "out", "3.3 В рівень"), GND()],
            "Живлення 5–20 В, вихід 3.3 В (сумісний з ESP/STM). Час утримання й чутливість — підстроювальними.", "#e5e7eb"),
          i_ma=[0.065, 0.1]),
    with_(M("soil", "Ємнісний датчик вологості ґрунту v1.2", "Датчики", [GND(), VCCX(), P("AOUT", "out", "аналог", "adc")],
            "Ємнісний (не корозує), живлення 3.3–5 В. Вихід 1.2–2.5 В — підходить для АЦП.", "#111827"), i_ma=[5, 6]),
    with_(M("acs712", "Датчик струму ACS712 (5/20/30 А)", "Датчики",
            [VCC5(), P("OUT", "out", "аналог: 2.5 В = 0 А", "adc"), GND(), dict(P("IP+", "passive", "силова лінія"), side="R"),
             dict(P("IP−", "passive"), side="R")], "Живлення 5 В, вихід 0.5–4.5 В → для 3.3 В АЦП потрібен дільник.", "#7c3aed"),
          i_ma=[10, 13]),
    with_(M("encoder", "Енкодер KY-040 (з кнопкою)", "Датчики",
            [GND(), VCCX("+"), P("SW", "out", "кнопка"), P("DT", "out", "фаза B"), P("CLK", "out", "фаза A")],
            "Підтяжки 10 кОм на модулі. Для ESP32 — апаратний лічильник PCNT.", "#4b5563"), i_ma=[1, 1]),
    with_(M("joystick", "Джойстик (2 осі + кнопка)", "Датчики",
            [GND(), VCCX("+5V"), P("VRx", "out", "X", "adc"), P("VRy", "out", "Y", "adc"), P("SW", "out", "кнопка (до GND)")],
            "Живіть від 3.3 В, якщо АЦП 3.3 В — інакше крайні положення вийдуть за межі.", "#4b5563"), i_ma=[1, 1]),
    with_(M("keypad4x4", "Мембранна клавіатура 4×4", "Датчики",
            [P(f"R{i}", "io", "рядок") for i in range(1, 5)] + [P(f"C{i}", "io", "стовпець") for i in range(1, 5)],
            "8 GPIO (рядки — виходи, стовпці — входи з підтяжкою) або через PCF8574.", "#111827")),
    with_(M("ttp223", "Сенсорна кнопка TTP223", "Датчики", [P("SIG", "out", "HIGH при дотику"), VCCX(), GND()], "", "#b91c1c"),
          i_ma=[0.01, 0.01]),
    with_(M("ir_rx", "ІЧ-приймач VS1838B / TSOP", "Датчики", [P("OUT", "out", "демодульований 38 кГц"), GND(), VCCX()],
            "Пульти NEC/RC5. Вихід інвертований.", "#111827"), i_ma=[0.5, 1.5]),
]

# ============================== дисплеї ==============================
DISPLAYS = [
    with_(M("lcd1602", "LCD 1602 / 2004 з I2C (PCF8574)", "Дисплеї", [GND(), VCC5()] + [dict(p) for p in reversed(I2C())],
            "Живлення 5 В (від 3.3 В — дуже блідо). Адреса 0x27 (PCF8574T) або 0x3F (PCF8574AT). Шина I2C на модулі "
            "підтягнута до 5 В — для ESP32 зазвичай працює, але надійніше через перетворювач рівнів.", "#1e3a8a"),
          i2c=[0x27, 0x3F], params=[ADDR([0x27, 0x3F] + list(range(0x20, 0x27)))], i_ma=[25, 30]),
    with_(M("tm1637", "TM1637 (4 цифри, 7-сегм.)", "Дисплеї", [P("CLK", "in"), P("DIO", "io"), VCCX(), GND()],
            "Не I2C (схожий двопровідний протокол) — будь-які два GPIO.", "#7f1d1d"), i_ma=[30, 80]),
    with_(M("max7219", "MAX7219 (матриця 8×8 / 8 цифр)", "Дисплеї",
            [VCC5(), GND(), P("DIN", "in", "SPI MOSI", "spi_mosi"), P("CS", "in", "SPI CS", "spi_cs"), P("CLK", "in", "SPI SCK", "spi_sck")],
            "Живлення 5 В, до 300 мА на модуль на повній яскравості. Модулі з'єднуються ланцюжком (DOUT → DIN).", "#7f1d1d"),
          i_ma=[50, 300]),
    with_(M("epaper", "E-paper 2.9\" (SPI, Waveshare/WeAct)", "Дисплеї",
            [VCC33(), GND(), P("DIN", "in", "SPI MOSI", "spi_mosi"), P("CLK", "in", "SPI SCK", "spi_sck"), P("CS", "in", "SPI CS", "spi_cs"),
             P("DC", "in"), P("RST", "in"), P("BUSY", "out")], "Споживає лише під час оновлення. Live-оновлення ~2 с.", "#0f172a"),
          i_ma=[0.01, 8]),
]

# ============================== зв'язок ==============================
COMMS = [
    with_(M("sim800l", "GSM SIM800L", "Модулі зв'язку",
            [dict(P("VCC", "power", "3.4–4.4 В!", volt=4.0), volt_range=[3.4, 4.4]), GND(), P("RXD", "in", "UART RX модуля", "uart_rx"),
             P("TXD", "out", "UART TX модуля", "uart_tx"), P("RST", "in"), dict(P("NET", "passive", "антена"), side="R")],
            "Живлення 3.4–4.4 В з піками 2 А! Напряму від Li-ion банки або DC-DC з конденсатором 1000 мкФ. "
            "Від 5 В чи 3.3 В — не працюватиме/згорить.", "#065f46"), i_ma=[20, 2000]),
    with_(M("rc522", "RFID RC522 (13.56 МГц, SPI)", "Модулі зв'язку",
            [P("SDA(SS)", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"), P("MOSI", "in", "SPI MOSI", "spi_mosi"),
             P("MISO", "out", "SPI MISO", "spi_miso"), P("IRQ", "out"), GND(), P("RST", "in"), VCC33("3.3V")],
            "Лише 3.3 В. Mifare Classic/Ultralight.", "#065f46"), i_ma=[13, 100]),
    with_(M("w5500", "Ethernet W5500 (SPI)", "Модулі зв'язку",
            [VCC33("3.3V"), GND()] + SPI("SCS") + [P("RST", "in"), P("INT", "out")],
            "Апаратний TCP/IP-стек, SPI до 80 МГц. Струм до 130 мА.", "#065f46"), i_ma=[100, 132]),
    with_(M("mcp2515", "CAN MCP2515 + TJA1050 (SPI)", "Модулі зв'язку",
            [P("INT", "out"), P("SCK", "in", "SPI SCK", "spi_sck"), P("SI", "in", "SPI MOSI", "spi_mosi"),
             P("SO", "out", "SPI MISO", "spi_miso"), P("CS", "in", "SPI CS", "spi_cs"), GND(), VCC5(),
             dict(P("CANH", "io"), side="R"), dict(P("CANL", "io"), side="R")],
            "TJA1050 потребує 5 В; SO видає 5 В-рівні — для ESP32 краще версія з SN65HVD230 або живлення MCP2515 від 3.3 В "
            "(перепаювання). Кварц 8 або 16 МГц — вказується в коді.", "#065f46"), i_ma=[10, 75]),
    with_(M("hc05", "Bluetooth HC-05 / HC-06", "Модулі зв'язку",
            [P("EN/KEY", "in", "AT-режим"), dict(VCCX(r="3.6–6 В"), volt_range=[3.6, 6]), GND(),
             P("TXD", "out", "UART TX модуля (3.3 В)", "uart_tx"), P("RXD", "in", "UART RX модуля (3.3 В!)", "uart_rx"), P("STATE", "out")],
            "Класичний Bluetooth SPP, 9600 (HC-06) / 38400 AT (HC-05). RX — 3.3 В логіка (від Arduino 5 В — дільник).",
            "#1e3a8a"), i_ma=[8, 40]),
    with_(M("esp01", "ESP-01 (ESP8266 як Wi-Fi модуль)", "Модулі зв'язку",
            [GND(), P("GPIO2", "io"), P("GPIO0", "io", "LOW = прошивка"), P("RX", "in", "UART RX", "uart_rx"),
             dict(P("TX", "out", "UART TX", "uart_tx"), side="R"), dict(P("EN", "in", "до 3.3 В"), side="R"),
             dict(P("RST", "in"), side="R"), dict(VCC33("3V3"), side="R")],
            "Лише 3.3 В, піки до 300 мА — від 3V3 Arduino Nano не працюватиме. AT-команди 115200.", "#065f46"),
          i_ma=[80, 320]),
    with_(M("nrf24_pa", "nRF24L01+ PA/LNA (з антеною)", "Модулі зв'язку",
            [GND(), VCC33(), P("CE", "in"), P("CSN", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"),
             P("MOSI", "in", "SPI MOSI", "spi_mosi"), P("MISO", "out", "SPI MISO", "spi_miso"), P("IRQ", "out")],
            "Пікові ~115 мА — потрібен окремий 3.3 В стабілізатор / адаптер з AMS1117 і конденсатор.", "#065f46"),
          i_ma=[15, 115]),
    with_(M("dfplayer", "DFPlayer Mini (MP3)", "Модулі зв'язку",
            [dict(VCCX(r="3.2–5 В"), volt_range=[3.2, 5.0]), P("RX", "in", "через 1 кОм", "uart_rx"), P("TX", "out", "", "uart_tx"),
             P("DAC_R", "out"), P("DAC_L", "out"), P("SPK1", "passive", "динамік 3 Вт"), GND(), P("SPK2", "passive")],
            "UART 9600. Динамік до 3 Вт — пікові струми до 500 мА.", "#065f46"), i_ma=[20, 500]),
]

# ============================== виконавчі / розширювачі ==============================
ACTUATORS = [
    with_(M("a4988", "Драйвер крокового A4988 / DRV8825", "Виконавчі",
            [P("EN", "in", "LOW = увімкнено"), P("MS1", "in"), P("MS2", "in"), P("MS3", "in"), P("RST", "in", "з'єднати з SLP"),
             P("SLP", "in"), P("STEP", "in", "імпульси", "pwm"), P("DIR", "in"),
             dict(P("VMOT", "power", "8–35 В мотора"), side="R", volt_range=[8, 35]), dict(GND(), side="R"),
             dict(P("2B", "passive"), side="R"), dict(P("2A", "passive"), side="R"), dict(P("1A", "passive"), side="R"),
             dict(P("1B", "passive"), side="R"), dict(P("VDD", "power", "логіка 3.3–5 В"), side="R", volt_range=[3.0, 5.5]),
             dict(GND(), side="R")],
            "Конденсатор 100 мкФ на VMOT обов'язково! Струм мотора — підстроювальним (Vref). Не від'єднуйте мотор під напругою.",
            "#7e22ce"), params=[PR("i_ma", "Струм мотора", "int", 800, "мА")], i_ma=[800, 1500]),
    with_(M("tb6612", "Драйвер моторів TB6612FNG", "Виконавчі",
            [P("PWMA", "in", "", "pwm"), P("AIN2", "in"), P("AIN1", "in"), P("STBY", "in", "HIGH = працює"), P("BIN1", "in"),
             P("BIN2", "in"), P("PWMB", "in", "", "pwm"), GND(),
             dict(P("VM", "power", "до 13.5 В"), side="R", volt_range=[2.5, 13.5]), dict(P("VCC", "power", "логіка 2.7–5.5 В"),
                                                                                         side="R", volt_range=[2.7, 5.5]),
             dict(GND(), side="R"), dict(P("A01", "passive"), side="R"), dict(P("A02", "passive"), side="R"),
             dict(P("B02", "passive"), side="R"), dict(P("B01", "passive"), side="R")],
            "Ефективніший за L298N (MOSFET): 1.2 А тривало на канал, логіка 3.3 В.", "#b91c1c"),
          params=[PR("i_ma", "Струм моторів", "int", 600, "мА")], i_ma=[600, 2400]),
    with_(M("uln2003", "ULN2003 + 28BYJ-48", "Виконавчі",
            [P("IN1", "in"), P("IN2", "in"), P("IN3", "in"), P("IN4", "in"), dict(VCC5("+5V"), side="R"), dict(GND("−"), side="R")],
            "Мотор 5 В, ~240 мА. Повільний (~15 об/хв), але дешевий і точний.", "#1d4ed8"), i_ma=[240, 300]),
    with_(M("ws2812", "WS2812B стрічка / NeoPixel", "Виконавчі", [VCC5("+5V"), P("DIN", "in", "дані (800 кГц)"), GND()],
            "Резистор 330 Ом у лінію даних, конденсатор 1000 мкФ на живлення. Від 3.3 В логіки працює не завжди — "
            "перетворювач рівня (74AHCT125) або перший піксель від 4.3 В.", "#a16207"),
          params=[PR("count", "Світлодіодів", "int", 8, "шт", mn=1, mx=2000)], derive="ws2812"),
    with_(M("pca9685", "PCA9685 (16 каналів PWM / серво)", "Виконавчі",
            [GND(), P("OE", "in", "LOW = увімкнено"), P("SCL", "in", "I2C SCL", "i2c_scl"), P("SDA", "io", "I2C SDA", "i2c_sda"),
             P("VCC", "power", "логіка 3.3–5 В"), dict(P("V+", "power", "живлення серво 5–6 В"), side="R", volt_range=[4.5, 6])],
            "Адреса 0x40 (конфлікт з INA219/INA226!). Перемички A0–A5 → 0x40–0x7F. 0x70 — All-Call.", "#1e40af"),
          i2c=[0x40 + i for i in range(16)], params=[ADDR([0x40 + i for i in range(16)])], i_ma=[10, 10]),
    with_(M("pcf8574", "PCF8574 (8 GPIO по I2C)", "Виконавчі",
            [VCCX(), GND()] + I2C() + [P("INT", "out")] + [dict(P(f"P{i}", "io"), side="R") for i in range(8)],
            "Адреси 0x20–0x27 (PCF8574) або 0x38–0x3F (PCF8574A). Квазідвонапрямлені виходи: слабкий HIGH.", "#1e40af"),
          i2c=list(range(0x20, 0x28)) + list(range(0x38, 0x40)),
          params=[ADDR(list(range(0x20, 0x28)) + list(range(0x38, 0x40)))], i_ma=[0.1, 25]),
    with_(M("mcp23017", "MCP23017 (16 GPIO по I2C)", "Виконавчі",
            [VCCX(), GND()] + I2C() + [P("RESET", "in", "до VCC"), P("INTA", "out"), P("INTB", "out")]
            + [dict(P(f"A{i}", "io"), side="R") for i in range(8)] + [dict(P(f"B{i}", "io"), side="R") for i in range(8)],
            "Адреси 0x20–0x27 (A0–A2). RESET обов'язково підтягнути до VCC.", "#1e40af"),
          i2c=list(range(0x20, 0x28)), params=[ADDR(list(range(0x20, 0x28)))], i_ma=[1, 25]),
    with_(M("tca9548a", "TCA9548A (I2C-мультиплексор 8 каналів)", "Виконавчі",
            [VCCX("VIN"), GND()] + I2C() + [P("RST", "in")] + [dict(P(f"SD{i}", "io", f"канал {i} SDA"), side="R") for i in range(4)]
            + [dict(P(f"SC{i}", "io", f"канал {i} SCL"), side="R") for i in range(4)],
            "Рішення конфліктів адрес: однакові датчики — на різні канали. Адреса самого мультиплексора 0x70–0x77.", "#1e40af"),
          i2c=list(range(0x70, 0x78)), params=[ADDR(list(range(0x70, 0x78)))], i_ma=[1, 1]),
    with_(M("relay4", "Реле 4 канали (оптопара)", "Виконавчі",
            [GND(), P("IN1", "in", "активний LOW"), P("IN2", "in"), P("IN3", "in"), P("IN4", "in"), VCC5(),
             dict(P("JD-VCC", "power", "живлення котушок 5 В", volt=5), side="R"), dict(P("VCC", "power", "оптопари", volt=5), side="R"),
             dict(GND(), side="R")],
            "Котушки ~70 мА кожна. Для повної розв'язки зніміть перемичку JD-VCC і живіть котушки окремо.", "#1d4ed8"),
          i_ma=[20, 300]),
    with_(M("vibro", "Вібромотор (модуль)", "Виконавчі", [P("IN", "in", "", "pwm"), VCCX(), GND()], "", "#4b5563"), i_ma=[60, 90]),
]

# ============================== плати ==============================
from .library import E, GP, P as _P  # noqa: E402

UNO = {
    "id": "arduino_uno", "name": "Arduino Uno R3 (ATmega328P)", "category": "Плати МК", "family": "avr",
    "color": "#0e7490", "notes": "Логіка 5 В. I2C: A4/A5 (і окремі SDA/SCL біля AREF). Живлення: USB 5 В або Vin/гніздо 7–12 В.",
    "features": [["💡 LED «L»", "D13"], ["🔘 RESET", "кнопка"], ["🔌 USB-B", "ATmega16U2 → UART D0/D1"]],
    "pins": [dict(p, side="L") for p in [
        _P("IOREF", "power", "5 В", volt=5), _P("RESET", "ctrl"), _P("3.3V", "power", "≤ 50 мА", volt=3.3),
        _P("5V", "power", volt=5), _P("GND", "gnd"), _P("GND", "gnd"), _P("Vin", "power", "7–12 В"),
        _P("A0", "io", "ADC0", gpio="A0"), _P("A1", "io", "ADC1", gpio="A1"), _P("A2", "io", "ADC2", gpio="A2"),
        _P("A3", "io", "ADC3", gpio="A3"), _P("A4", "io", "ADC4, I2C SDA", gpio="A4"), _P("A5", "io", "ADC5, I2C SCL", gpio="A5")]]
    + [dict(p, side="R") for p in [
        _P("SCL", "io", "I2C SCL (= A5)", gpio="SCL"), _P("SDA", "io", "I2C SDA (= A4)", gpio="SDA"), _P("AREF", "analog"),
        _P("GND", "gnd"), _P("D13", "io", "SCK, LED", flags=["led"], gpio=13), _P("D12", "io", "MISO", gpio=12),
        _P("D11", "io", "MOSI, PWM", gpio=11), _P("D10", "io", "SS, PWM", gpio=10), _P("D9", "io", "PWM", gpio=9),
        _P("D8", "io", "", gpio=8), _P("D7", "io", "", gpio=7), _P("D6", "io", "PWM", gpio=6), _P("D5", "io", "PWM", gpio=5),
        _P("D4", "io", "", gpio=4), _P("D3", "io", "INT1, PWM", gpio=3), _P("D2", "io", "INT0", gpio=2),
        _P("D1", "io", "UART TX (USB)", gpio=1), _P("D0", "io", "UART RX (USB)", gpio=0)]],
}

D1MINI = {
    "id": "wemos_d1_mini", "name": "Wemos D1 mini (ESP8266)", "category": "Плати МК", "family": "esp8266",
    "color": "#1e293b", "notes": "ESP8266, 4 МБ флешу. A0: 0–3.2 В (дільник на платі). D3/D4/D8 — strapping.",
    "features": [["💡 LED", "GPIO2 / D4 (активний LOW)"], ["🔘 RST", "кнопка"]],
    "pins": [dict(p, side="L") for p in [
        _P("RST", "ctrl"), _P("A0", "io", "ADC 0–3.2 В", gpio="A0"),
        _P("D0", "io", "GPIO16, wake (без PWM/I2C)", gpio=16), _P("D5", "io", "GPIO14, SCK", gpio=14),
        _P("D6", "io", "GPIO12, MISO", gpio=12), _P("D7", "io", "GPIO13, MOSI", gpio=13),
        dict(_P("D8", "io", "GPIO15, CS — має бути LOW при старті", flags=["strap"], gpio=15)), _P("3V3", "power", volt=3.3)]]
    + [dict(p, side="R") for p in [
        _P("TX", "io", "GPIO1 (USB-UART)", gpio=1), _P("RX", "io", "GPIO3 (USB-UART)", gpio=3),
        _P("D1", "io", "GPIO5, I2C SCL", gpio=5), _P("D2", "io", "GPIO4, I2C SDA", gpio=4),
        dict(_P("D3", "io", "GPIO0, FLASH — HIGH при старті", flags=["strap"], gpio=0)),
        dict(_P("D4", "io", "GPIO2, LED — HIGH при старті", flags=["strap", "led"], gpio=2)), _P("GND", "gnd"),
        _P("5V", "power", volt=5)]],
}

ESP32CAM = {
    "id": "esp32_cam", "name": "ESP32-CAM (AI-Thinker)", "category": "Плати МК", "family": "esp32",
    "color": "#1e293b", "notes": "Камера OV2640 + microSD займають більшість GPIO. Прошивка: GPIO0→GND + USB-UART "
                                 "(немає USB на платі). Живлення 5 В ≥ 500 мА, інакше brownout.",
    "features": [["💡 Спалах", "GPIO4 (яскравий білий LED)"], ["💡 Червоний LED", "GPIO33 (активний LOW)"],
                 ["🔘 RST", "кнопка"], ["📷 OV2640", "GPIO5,18,19,21–27,32,34–36,39"], ["💾 microSD", "GPIO2,4,12–15"]],
    "pins": [dict(p, side="L") for p in [
        _P("5V", "power", volt=5), _P("GND", "gnd"), E(12), E(13), E(15), E(14), E(2), E(4)]]
    + [dict(p, side="R") for p in [
        _P("3V3", "power", volt=3.3), dict(E(16), note="PSRAM на ESP32-CAM — не використовувати"), E(0),
        _P("GND", "gnd"), _P("VCC", "power", "3.3/5 В (перемичка)", volt=3.3), E(3, "U0RXD"), E(1, "U0TXD"), _P("GND", "gnd")]],
}

PICO_W_NOTE = "Як Pico, але GP23/24/25/29 зайняті Wi-Fi чіпом; LED — через Wi-Fi чіп (\"LED\")."

EXTRA_BOARDS = [UNO, D1MINI, ESP32CAM]
EXTRA_MODULES = POWER + PASSIVE + SENSORS + DISPLAYS + COMMS + ACTUATORS

# ------------------------------ живлення плат МК ------------------------------
BOARD_POWER = {
    "esp32_devkitc_v4": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 800, "vin": [4.75, 6.0],
                         "dropout": 1.1, "i_ma": [90, 450]},
    "esp32_devkit_v1": {"in": ["VIN"], "out": ["3V3"], "usb": "VIN", "type": "ldo", "i_max": 800, "vin": [4.75, 12.0],
                        "dropout": 1.1, "i_ma": [90, 450]},
    "esp32s3_devkitc1": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 800, "vin": [4.75, 6.0],
                         "dropout": 0.3, "i_ma": [100, 450]},
    "esp32c3_supermini": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 500, "vin": [4.5, 6.0],
                          "dropout": 0.3, "i_ma": [60, 350]},
    "esp8266_nodemcu": {"in": ["VIN"], "out": ["3V3"], "usb": "VIN", "type": "ldo", "i_max": 600, "vin": [4.5, 10.0],
                        "dropout": 1.1, "i_ma": [80, 400]},
    "wemos_d1_mini": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 500, "vin": [4.5, 6.0],
                      "dropout": 0.25, "i_ma": [80, 400]},
    "esp32_cam": {"in": ["5V"], "out": ["3V3", "VCC"], "usb": None, "type": "ldo", "i_max": 600, "vin": [4.75, 5.5],
                  "dropout": 1.1, "i_ma": [180, 600]},
    "stm32_bluepill": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 150, "vin": [4.5, 6.0],
                       "dropout": 0.25, "i_ma": [30, 60]},
    "stm32_blackpill_f411": {"in": ["5V"], "out": ["3V3"], "usb": "5V", "type": "ldo", "i_max": 500, "vin": [4.5, 6.0],
                             "dropout": 0.25, "i_ma": [40, 80]},
    "rp2040_pico": {"in": ["VSYS", "VBUS"], "out": ["3V3(OUT)"], "usb": "VBUS", "type": "buckboost", "eff": 0.9,
                    "i_max": 300, "vin": [1.8, 5.5], "i_ma": [25, 100]},
    "arduino_nano": {"in": ["VIN", "5V"], "out": ["5V", "3V3"], "usb": "5V", "type": "ldo", "i_max": {"5V": 500, "3V3": 50},
                     "vin": [7.0, 12.0], "dropout": 1.2, "i_ma": [20, 50]},
    "arduino_uno": {"in": ["Vin", "5V"], "out": ["5V", "3.3V", "IOREF"], "usb": "5V", "type": "ldo",
                    "i_max": {"5V": 800, "3.3V": 50, "IOREF": 50}, "vin": [7.0, 12.0], "dropout": 1.2, "i_ma": [45, 60]},
}

# споживання вже наявних модулів, мА [типове, пікове]
CURRENTS = {"bme280": [0.5, 1], "mpu6050": [4, 5], "ssd1306": [15, 25], "st7789": [40, 80], "dht22": [1.5, 2.5],
            "ds18b20": [1, 1.5], "hcsr04": [15, 15], "neo6m": [45, 67], "sx1278": [12, 120], "nrf24": [12, 15],
            "max485": [0.5, 2], "sn65hvd230": [10, 17], "sdcard": [20, 100], "ina219": [1, 1], "ads1115": [0.2, 0.3],
            "relay1": [70, 75], "servo": [10, 700], "l298n": [100, 2000], "button": [0, 0], "pot": [0.3, 0.3],
            "buzzer": [20, 30], "usb_uart": [15, 20], "stlink": [10, 10]}
I2C_ADDR = {"bme280": [0x76, 0x77], "mpu6050": [0x68, 0x69], "ssd1306": [0x3C, 0x3D], "ina219": list(range(0x40, 0x50)),
            "ads1115": [0x48, 0x49, 0x4A, 0x4B]}
SOURCES = {"usb_uart": {"3V3": 50, "5V": 500}, "stlink": {"3.3V": 100, "5.0V": 300}}
