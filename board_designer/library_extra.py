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
from core.i18n import _T, _TF
from .library import GND, M, P, VCC33, VCC5, VCCX

CHEM = {"liion": ("Li-ion / Li-Po", 3.7, 3.0, 4.2), "lifepo4": ("LiFePO4", 3.2, 2.5, 3.65),
        "nimh": ("NiMH", 1.2, 1.0, 1.45), "alk": (_T("Лужна (AA/AAA)"), 1.5, 1.0, 1.6), "lead": (_T("Свинцева (AGM)"), 2.0, 1.75, 2.4),
        "lto": (_T("LTO (титанат)"), 2.4, 1.8, 2.8)}
LED_VF = {"red": (_T("червоний"), 2.0), "yellow": (_T("жовтий"), 2.1), "green": (_T("зелений"), 2.2), "blue": (_T("синій"), 3.0),
          "white": (_T("білий"), 3.0), "ir": (_T("ІЧ 940 нм"), 1.3)}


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
    return PR("addr", _T("I2C-адреса"), "choice", f"0x{addrs[0]:02X}", "", [[f"0x{a:02X}", f"0x{a:02X}"] for a in addrs])


def SRC(name, volt_param="volt", imax_param="i_max", funcs=""):
    d = P(name, "power", funcs, flags=["src"])
    d["volt_param"] = volt_param
    d["imax_param"] = imax_param
    return d


def VIN(name="VIN", lo=4.5, hi=28.0, funcs=""):
    d = P(name, "power", funcs or _TF('вхід {0:g}–{1:g} В', lo, hi))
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
    with_(M("battery", _T("Акумулятор / батарея"), _T("Живлення"),
            [SRC("+", funcs=_T("плюс батареї")), GND("−")],
            _T("Оберіть хімію, кількість банок (послідовно) і ємність — напруга й час роботи порахуються самі."), "#15803d"),
          params=[PR("chem", _T("Тип"), "choice", "liion", "", [[k, v[0]] for k, v in CHEM.items()]),
                  PR("cells", _T("Банок послідовно (S)"), "int", 1, "S", mn=1, mx=12),
                  PR("capacity", _T("Ємність"), "int", 2000, _T("мА·год"), mn=10, mx=100000),
                  PR("i_max", _T("Макс. струм розряду"), "int", 3000, _T("мА"), mn=10, mx=200000)],
          derive="battery"),
    with_(M("psu", _T("Лабораторний БЖ / адаптер"), _T("Живлення"), [SRC("+"), GND("−")],
            _T("Джерело з фіксованою напругою: блок живлення, адаптер 12 В, лабораторний БЖ."), "#0f766e"),
          params=[PR("volt", _T("Напруга"), "float", 12.0, _T("В"), mn=0.5, mx=60), PR("i_max", _T("Макс. струм"), "int", 2000, _T("мА"))]),
    with_(M("usb_power", _T("USB-живлення (USB-C/Micro плата)"), _T("Живлення"),
            [dict(SRC("VBUS", funcs=_T("5 В з USB")), side="R"), dict(GND(), side="R"), S("D+", "io", "USB", side="L"),
             S("D−", "io", "USB", side="L"), S("CC1", "passive", _T("5.1 кОм на платі"), side="L")],
            _T("USB-порт ПК: 500 мА (USB2) / 900 мА (USB3); зарядка USB-C: зазвичай 1.5–3 А при 5 В."), "#334155"),
          params=[PR("volt", _T("Напруга"), "float", 5.0, _T("В"), mn=4.5, mx=20), PR("i_max", _T("Ліміт джерела"), "int", 500, _T("мА"))]),
    with_(M("dc_jack", _T("DC-гніздо 5.5×2.1"), _T("Живлення"), [dict(SRC("+"), side="R"), dict(GND("−"), side="R")],
            _T("Вхід від адаптера; центральний контакт — зазвичай «+»."), "#334155"),
          params=[PR("volt", _T("Напруга адаптера"), "float", 12.0, _T("В"), mn=3, mx=36), PR("i_max", _T("Струм адаптера"), "int", 2000, _T("мА"))]),
    with_(M("solar", _T("Сонячна панель"), _T("Живлення"), [dict(SRC("+"), side="R"), dict(GND("−"), side="R")],
            _T("Напруга холостого ходу вища за номінал (6 В панель → до 7.5 В). Струм залежить від освітлення."), "#1e3a8a"),
          params=[PR("volt", _T("Напруга (номінал)"), "float", 6.0, _T("В")), PR("i_max", _T("Струм (сонце)"), "int", 300, _T("мА"))]),
    with_(M("lm2596", _T("DC-DC знижувальний LM2596"), _T("Живлення"),
            [VIN("IN+", 4.5, 40), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            _T("Регульований вихід 1.25–37 В (підстроювальний резистор). До 2 А тривало без радіатора, ККД ~85%."), "#1d4ed8"),
          params=[PR("volt", _T("Вихідна напруга"), "float", 5.0, _T("В"), mn=1.25, mx=37), PR("i_max", _T("Макс. струм"), "int", 2000, _T("мА"))],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.85, "dropout": 1.5}, i_ma=[5, 5]),
    with_(M("mp1584", _T("DC-DC знижувальний MP1584 (міні)"), _T("Живлення"),
            [VIN("IN+", 4.5, 28), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            _T("Мініатюрний 3 А (реально ~1.5–2 А тривало), ККД до 92%. Вихід — підстроювальним резистором."), "#1d4ed8"),
          params=[PR("volt", _T("Вихідна напруга"), "float", 5.0, _T("В"), mn=0.8, mx=25), PR("i_max", _T("Макс. струм"), "int", 1800, _T("мА"))],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.9, "dropout": 1.0}, i_ma=[1, 1]),
    with_(M("mini360", _T("DC-DC знижувальний Mini-360"), _T("Живлення"),
            [VIN("IN+", 4.75, 23), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            _T("Крихітний 1.8 А пік (~1 А тривало). Часто «гуляє» вихід — виміряйте мультиметром до підключення."), "#1d4ed8"),
          params=[PR("volt", _T("Вихідна напруга"), "float", 5.0, _T("В"), mn=1.0, mx=17), PR("i_max", _T("Макс. струм"), "int", 1000, _T("мА"))],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buck", "eff": 0.88, "dropout": 1.0}, i_ma=[2, 2]),
    with_(M("mt3608", _T("DC-DC підвищувальний MT3608"), _T("Живлення"),
            [VIN("VIN+", 2.0, 24), GND("VIN−"), dict(SRC("VOUT+"), side="R"), dict(GND("VOUT−"), side="R")],
            _T("Піднімає напругу (наприклад 3.7 В → 5 В / 12 В). Вхідний струм більший за вихідний! До ~1 А на виході при 5 В."),
            "#7c2d12"),
          params=[PR("volt", _T("Вихідна напруга"), "float", 5.0, _T("В"), mn=2.5, mx=28), PR("i_max", _T("Макс. вихідний струм"), "int", 800, _T("мА"))],
          power={"in": ["VIN+"], "out": ["VOUT+"], "type": "boost", "eff": 0.88}, i_ma=[1, 1]),
    with_(M("xl6009", _T("DC-DC підвищ./знижув. XL6009"), _T("Живлення"),
            [VIN("IN+", 3.0, 32), GND("IN−"), dict(SRC("OUT+"), side="R"), dict(GND("OUT−"), side="R")],
            _T("Buck-boost (SEPIC) модуль: вихід може бути і вищим, і нижчим за вхід. До ~2 А на вході."), "#7c2d12"),
          params=[PR("volt", _T("Вихідна напруга"), "float", 12.0, _T("В"), mn=1.25, mx=35), PR("i_max", _T("Макс. вихідний струм"), "int", 1000, _T("мА"))],
          power={"in": ["IN+"], "out": ["OUT+"], "type": "buckboost", "eff": 0.85}, i_ma=[5, 5]),
    with_(M("ams1117", _T("Лінійний стабілізатор AMS1117"), _T("Живлення"),
            [VIN("VIN", 4.5, 15), GND(), dict(SRC("VOUT"), side="R")],
            _T("LDO: падіння ~1.1 В (для 3.3 В потрібно ≥ 4.5 В на вході). Гріється: P = (Vin − Vout)·I."), "#334155"),
          params=[PR("volt", _T("Вихід"), "choice", "3.3", _T("В"), [["3.3", _T("3.3 В")], ["5.0", _T("5.0 В")], ["2.5", _T("2.5 В")], ["1.8", _T("1.8 В")],
                                                          ["1.2", _T("1.2 В")]]),
                  PR("i_max", _T("Макс. струм"), "int", 800, _T("мА"))],
          power={"in": ["VIN"], "out": ["VOUT"], "type": "ldo", "dropout": 1.1}, i_ma=[5, 10]),
    with_(M("ht7333", _T("LDO HT7333 / ME6211 (мала втрата)"), _T("Живлення"),
            [VIN("VIN", 3.4, 12), GND(), dict(SRC("VOUT"), side="R")],
            _T("Для батарейних пристроїв: власне споживання ~4 мкА, падіння 0.1–0.2 В. HT7333 — до 250 мА, ME6211 — 500 мА."),
            "#334155"),
          params=[PR("volt", _T("Вихід"), "choice", "3.3", _T("В"), [["3.3", _T("3.3 В")], ["3.0", _T("3.0 В")], ["2.8", _T("2.8 В")]]),
                  PR("i_max", _T("Макс. струм"), "int", 250, _T("мА"))],
          power={"in": ["VIN"], "out": ["VOUT"], "type": "ldo", "dropout": 0.15}, i_ma=[0.005, 0.01]),
    with_(M("lm7805", _T("Стабілізатор L7805 / 78xx (TO-220)"), _T("Живлення"),
            [VIN("IN", 7, 35), GND(), dict(SRC("OUT"), side="R")],
            _T("Класика: падіння 2 В, до 1 А з радіатором. Сильно гріється при великій різниці напруг."), "#111827"),
          params=[PR("volt", _T("Вихід"), "choice", "5.0", _T("В"), [["5.0", _T("7805 — 5 В")], ["3.3", _T("LM1117/78M33 — 3.3 В")],
                                                          ["9.0", _T("7809 — 9 В")], ["12.0", _T("7812 — 12 В")]]),
                  PR("i_max", _T("Макс. струм"), "int", 1000, _T("мА"))],
          power={"in": ["IN"], "out": ["OUT"], "type": "ldo", "dropout": 2.0}, i_ma=[5, 8]),
    with_(M("tp4056", _T("Зарядка Li-ion TP4056 (із захистом)"), _T("Живлення"),
            [VIN("IN+", 4.5, 5.5, _T("5 В (USB)")), GND("IN−"), dict(P("B+", "io", _T("до банки 3.7 В")), side="R"),
             dict(P("B−", "io", _T("мінус банки")), side="R"), dict(SRC("OUT+", funcs=_T("вихід = напруга банки")), side="R"),
             dict(GND("OUT−"), side="R")],
            _T("Заряджає одну банку Li-ion 1 А (резистор Rprog 1.2 кОм). Версія з DW01 — захист від переразряду (2.5 В) "
            "і КЗ на виході OUT. Вихід = напруга банки (3.0–4.2 В) → для 3.3 В потрібен LDO з малою втратою."), "#7f1d1d"),
          params=[PR("volt", _T("Напруга на виході (банка)"), "float", 3.7, _T("В"), mn=2.5, mx=4.2),
                  PR("i_max", _T("Макс. струм виходу"), "int", 3000, _T("мА"))], i_ma=[0.01, 1000]),
    with_(M("bms2s", _T("BMS 2S/3S/4S (балансування)"), _T("Живлення"),
            [dict(P("B−", "io"), side="L"), dict(P("BM", "io", _T("середня точка")), side="L"), dict(P("B+", "io"), side="L"),
             dict(SRC("P+", funcs=_T("вихід збірки")), side="R"), dict(GND("P−"), side="R")],
            _T("Захист збірки банок: переразряд, перезаряд, КЗ. Струм вибирайте із запасом."), "#7f1d1d"),
          params=[PR("volt", _T("Напруга збірки"), "float", 7.4, _T("В")), PR("i_max", _T("Струм захисту"), "int", 10000, _T("мА"))]),
    with_(M("level_shifter", _T("Перетворювач рівнів 3.3↔5 В (4 канали, BSS138)"), _T("Живлення"),
            [P("LV", "power", _T("3.3 В сторона"), volt=3.3), P("LV1", "io", _T("3.3 В лінія 1")), P("LV2", "io"), GND(),
             P("LV3", "io"), P("LV4", "io"),
             dict(P("HV", "power", _T("5 В сторона"), volt=5), side="R"), dict(P("HV1", "io", _T("5 В лінія 1")), side="R"),
             dict(P("HV2", "io"), side="R"), dict(GND(), side="R"), dict(P("HV3", "io"), side="R"), dict(P("HV4", "io"), side="R")],
            _T("Двонапрямлений, підходить для I2C, UART, HC-SR04 Echo. Не для швидкого SPI > 2 МГц і WS2812."), "#065f46"),
          i_ma=[0.1, 0.1]),
]

# ============================== пасивні з параметрами ==============================
PASSIVE = [
    with_(M("led", _T("Світлодіод + резистор"), _T("Пасивні"), [P("A (+)", "in", _T("анод (через резистор)")), P("K (−)", "gnd", _T("катод"))],
            _T("Оберіть колір і резистор — струм LED порахується від напруги, що на нього подана."), "#dc2626"),
          params=[PR("color", _T("Колір"), "choice", "red", "", [[k, v[0]] for k, v in LED_VF.items()]),
                  PR("r", _T("Резистор"), "int", 220, _T("Ом"), mn=10, mx=100000)], derive="led"),
    with_(M("resistor", _T("Резистор"), _T("Пасивні"), [P("1", "passive"), dict(P("2", "passive"), side="R")],
            _T("Підтяжка, дільник, обмеження струму."), "#a16207"),
          params=[PR("value", _T("Номінал"), "text", _T("10к"), _T("Ом")), PR("note", _T("Призначення"), "text", "", "")]),
    with_(M("capacitor", _T("Конденсатор"), _T("Пасивні"), [P("+", "passive"), dict(P("−", "passive"), side="R")],
            _T("Блокувальний 100 нФ біля кожної мікросхеми; 100–1000 мкФ на живлення моторів/LED-стрічок."), "#1e40af"),
          params=[PR("value", _T("Ємність"), "text", _T("100нФ"), ""), PR("volt", _T("Напруга"), "text", _T("16 В"), "")]),
    with_(M("divider", _T("Дільник напруги (2 резистори)"), _T("Пасивні"),
            [P("IN", "analog", _T("вхід (висока напруга)")), P("OUT", "out", "→ ADC", "adc"), GND()],
            _T("Vout = Vin · R2 / (R1 + R2). Для 5 В → 3.3 В: R1 = 1 кОм, R2 = 2 кОм. Для батареї 2S → ADC: 100к/33к."),
            "#a16207"),
          params=[PR("r1", _T("R1 (верхній)"), "int", 10000, _T("Ом"), mn=1), PR("r2", _T("R2 (до GND)"), "int", 20000, _T("Ом"), mn=1)],
          derive="divider"),
    M("mosfet", _T("MOSFET-модуль (IRF520 / AO3400)"), _T("Виконавчі"),
      [P("SIG", "in", _T("керування (logic-level для 3.3 В — AO3400/IRLZ44N)"), "pwm"), GND(), dict(P("V+", "passive", _T("навантаження +")), side="R"),
       dict(P("V−", "passive", _T("навантаження − (ключ)")), side="R")],
      _T("IRF520 від 3.3 В майже не відкривається! Для ESP/STM32 беріть logic-level (AO3400, IRLZ44N). Для індуктивного "
      "навантаження — діод паралельно."), "#334155"),
    M("pc817", _T("Оптрон PC817 (модуль)"), _T("Пасивні"),
      [P("IN+", "in", _T("через резистор")), P("IN−", "gnd"), dict(P("C", "passive", _T("колектор")), side="R"),
       dict(P("E", "passive", _T("емітер")), side="R")], _T("Гальванічна розв'язка дискретних сигналів."), "#334155"),
]

# ============================== датчики ==============================
SENSORS = [
    with_(M("vl53l0x", _T("VL53L0X / VL53L1X (лазерний далекомір)"), _T("Датчики"),
            [VCCX("VIN")] + [GND()] + I2C() + [dict(P("XSHUT", "in", _T("вимкнення / зміна адреси")), side="R"),
                                              dict(P("GPIO1", "out", _T("переривання")), side="R")],
            _T("ToF до 2 м (L0X) / 4 м (L1X). Кілька штук на одній шині — по черзі XSHUT і зміна адреси програмно."), "#7c3aed"),
          i2c=[0x29], params=[ADDR([0x29, 0x30, 0x31, 0x32])], i_ma=[10, 40]),
    with_(M("bh1750", _T("BH1750 (освітленість, люкс)"), _T("Датчики"), [VCCX(), GND()] + I2C() + [dict(P("ADDR", "in", "GND 0x23 / VCC 0x5C"), side="R")],
            "", "#7c3aed"), i2c=[0x23, 0x5C], params=[ADDR([0x23, 0x5C])], i_ma=[0.12, 0.2]),
    with_(M("aht20", _T("AHT20 / AHT10 (температура, вологість)"), _T("Датчики"), [VCCX(), GND()] + I2C(), _T("Адреса фіксована 0x38."), "#7c3aed"),
          i2c=[0x38], params=[ADDR([0x38])], i_ma=[0.3, 1]),
    with_(M("sht31", _T("SHT31 / SHT3x (точна вологість)"), _T("Датчики"), [VCCX(), GND()] + I2C() + [dict(P("ADR", "in", "0x44 / 0x45"), side="R"),
                                                                                         dict(P("ALR", "out", _T("тривога")), side="R")],
            "", "#7c3aed"), i2c=[0x44, 0x45], params=[ADDR([0x44, 0x45])], i_ma=[0.5, 1.5]),
    with_(M("bmp388", _T("BMP388 / BMP390 (барометр)"), _T("Датчики"), [VCCX("VIN"), GND()] + I2C() + [dict(P("SDO", "in", "0x76 / 0x77"), side="R"),
                                                                                         dict(P("INT", "out"), side="R")],
            _T("Висота з точністю ~0.25 м. Також працює по SPI."), "#7c3aed"), i2c=[0x77, 0x76], params=[ADDR([0x77, 0x76])], i_ma=[0.5, 1]),
    with_(M("max30102", _T("MAX30102 (пульс, SpO2)"), _T("Датчики"), [VCCX("VIN"), GND()] + I2C() + [dict(P("INT", "out"), side="R")],
            _T("Адреса 0x57 — та сама, що в EEPROM AT24C32 на модулях DS3231!"), "#7c3aed"),
          i2c=[0x57], params=[ADDR([0x57])], i_ma=[1, 50]),
    with_(M("ds3231", _T("Годинник DS3231 + AT24C32"), _T("Датчики"), [VCCX(), GND()] + I2C() + [dict(P("SQW", "out", _T("1 Гц / будильник")), side="R"),
                                                                                    dict(P("32K", "out"), side="R")],
            _T("RTC 0x68 (конфлікт з MPU-6050 з AD0=GND!) + EEPROM 0x57. Батарейка CR2032."), "#7c3aed"),
          i2c=[0x68], params=[ADDR([0x68])], i_ma=[0.2, 0.6]),
    with_(M("hmc5883", _T("Магнітометр QMC5883L / HMC5883L"), _T("Датчики"), [VCCX(), GND()] + I2C() + [dict(P("DRDY", "out"), side="R")],
            _T("Більшість «HMC5883L» модулів насправді QMC5883L (адреса 0x0D, а не 0x1E)."), "#7c3aed"),
          i2c=[0x0D, 0x1E], params=[ADDR([0x0D, 0x1E])], i_ma=[0.1, 2.6]),
    with_(M("ina226", _T("INA226 (струм/напруга/потужність)"), _T("Датчики"),
            [VCCX(), GND()] + I2C() + [dict(P("VBUS", "analog", _T("вимір напруги до 36 В")), side="R"),
                                       dict(P("IN+", "io"), side="R"), dict(P("IN−", "io"), side="R"), dict(P("ALE", "out"), side="R")],
            _T("Адреса 0x40–0x4F (A0/A1). Конфлікт з PCA9685 і INA219 за замовчуванням!"), "#7c3aed"),
          i2c=list(range(0x40, 0x50)), params=[ADDR(list(range(0x40, 0x50)))], i_ma=[0.35, 0.5]),
    with_(M("hx711", _T("HX711 (тензодатчик / ваги)"), _T("Датчики"),
            [GND(), P("DT", "out", _T("дані")), P("SCK", "in", _T("такт")), VCCX(),
             dict(P("E+", "passive", _T("тензомост +")), side="R"), dict(P("E−", "passive"), side="R"), dict(P("A−", "passive"), side="R"),
             dict(P("A+", "passive"), side="R")], _T("Не I2C, хоч і 2 дроти: будь-які два GPIO. 10 або 80 вимірів/с."), "#7c3aed"),
          i_ma=[1.5, 1.5]),
    with_(M("mq2", _T("Газовий датчик MQ-2 / MQ-135 (модуль)"), _T("Датчики"),
            [VCC5(), GND(), P("DO", "out", _T("поріг (компаратор)")), P("AO", "out", _T("аналог 0–5 В!"), "adc")],
            _T("Нагрівач ~150 мА, прогрів 1–2 хв (перший раз — 24 год). AO до 5 В → дільник для 3.3 В АЦП."), "#b45309"),
          i_ma=[150, 180]),
    with_(M("pir", _T("PIR-датчик руху HC-SR501"), _T("Датчики"), [VCC5("VCC"), P("OUT", "out", _T("3.3 В рівень")), GND()],
            _T("Живлення 5–20 В, вихід 3.3 В (сумісний з ESP/STM). Час утримання й чутливість — підстроювальними."), "#e5e7eb"),
          i_ma=[0.065, 0.1]),
    with_(M("soil", _T("Ємнісний датчик вологості ґрунту v1.2"), _T("Датчики"), [GND(), VCCX(), P("AOUT", "out", _T("аналог"), "adc")],
            _T("Ємнісний (не корозує), живлення 3.3–5 В. Вихід 1.2–2.5 В — підходить для АЦП."), "#111827"), i_ma=[5, 6]),
    with_(M("acs712", _T("Датчик струму ACS712 (5/20/30 А)"), _T("Датчики"),
            [VCC5(), P("OUT", "out", _T("аналог: 2.5 В = 0 А"), "adc"), GND(), dict(P("IP+", "passive", _T("силова лінія")), side="R"),
             dict(P("IP−", "passive"), side="R")], _T("Живлення 5 В, вихід 0.5–4.5 В → для 3.3 В АЦП потрібен дільник."), "#7c3aed"),
          i_ma=[10, 13]),
    with_(M("encoder", _T("Енкодер KY-040 (з кнопкою)"), _T("Датчики"),
            [GND(), VCCX("+"), P("SW", "out", _T("кнопка")), P("DT", "out", _T("фаза B")), P("CLK", "out", _T("фаза A"))],
            _T("Підтяжки 10 кОм на модулі. Для ESP32 — апаратний лічильник PCNT."), "#4b5563"), i_ma=[1, 1]),
    with_(M("joystick", _T("Джойстик (2 осі + кнопка)"), _T("Датчики"),
            [GND(), VCCX("+5V"), P("VRx", "out", "X", "adc"), P("VRy", "out", "Y", "adc"), P("SW", "out", _T("кнопка (до GND)"))],
            _T("Живіть від 3.3 В, якщо АЦП 3.3 В — інакше крайні положення вийдуть за межі."), "#4b5563"), i_ma=[1, 1]),
    with_(M("keypad4x4", _T("Мембранна клавіатура 4×4"), _T("Датчики"),
            [P(f"R{i}", "io", _T("рядок")) for i in range(1, 5)] + [P(f"C{i}", "io", _T("стовпець")) for i in range(1, 5)],
            _T("8 GPIO (рядки — виходи, стовпці — входи з підтяжкою) або через PCF8574."), "#111827")),
    with_(M("ttp223", _T("Сенсорна кнопка TTP223"), _T("Датчики"), [P("SIG", "out", _T("HIGH при дотику")), VCCX(), GND()], "", "#b91c1c"),
          i_ma=[0.01, 0.01]),
    with_(M("ir_rx", _T("ІЧ-приймач VS1838B / TSOP"), _T("Датчики"), [P("OUT", "out", _T("демодульований 38 кГц")), GND(), VCCX()],
            _T("Пульти NEC/RC5. Вихід інвертований."), "#111827"), i_ma=[0.5, 1.5]),
]

# ============================== дисплеї ==============================
DISPLAYS = [
    with_(M("lcd1602", _T("LCD 1602 / 2004 з I2C (PCF8574)"), _T("Дисплеї"), [GND(), VCC5()] + [dict(p) for p in reversed(I2C())],
            _T("Живлення 5 В (від 3.3 В — дуже блідо). Адреса 0x27 (PCF8574T) або 0x3F (PCF8574AT). Шина I2C на модулі "
            "підтягнута до 5 В — для ESP32 зазвичай працює, але надійніше через перетворювач рівнів."), "#1e3a8a"),
          i2c=[0x27, 0x3F], params=[ADDR([0x27, 0x3F] + list(range(0x20, 0x27)))], i_ma=[25, 30]),
    with_(M("tm1637", _T("TM1637 (4 цифри, 7-сегм.)"), _T("Дисплеї"), [P("CLK", "in"), P("DIO", "io"), VCCX(), GND()],
            _T("Не I2C (схожий двопровідний протокол) — будь-які два GPIO."), "#7f1d1d"), i_ma=[30, 80]),
    with_(M("max7219", _T("MAX7219 (матриця 8×8 / 8 цифр)"), _T("Дисплеї"),
            [VCC5(), GND(), P("DIN", "in", "SPI MOSI", "spi_mosi"), P("CS", "in", "SPI CS", "spi_cs"), P("CLK", "in", "SPI SCK", "spi_sck")],
            _T("Живлення 5 В, до 300 мА на модуль на повній яскравості. Модулі з'єднуються ланцюжком (DOUT → DIN)."), "#7f1d1d"),
          i_ma=[50, 300]),
    with_(M("epaper", "E-paper 2.9\" (SPI, Waveshare/WeAct)", _T("Дисплеї"),
            [VCC33(), GND(), P("DIN", "in", "SPI MOSI", "spi_mosi"), P("CLK", "in", "SPI SCK", "spi_sck"), P("CS", "in", "SPI CS", "spi_cs"),
             P("DC", "in"), P("RST", "in"), P("BUSY", "out")], _T("Споживає лише під час оновлення. Live-оновлення ~2 с."), "#0f172a"),
          i_ma=[0.01, 8]),
]

# ============================== зв'язок ==============================
COMMS = [
    with_(M("sim800l", "GSM SIM800L", _T("Модулі зв'язку"),
            [dict(P("VCC", "power", _T("3.4–4.4 В!"), volt=4.0), volt_range=[3.4, 4.4]), GND(), P("RXD", "in", _T("UART RX модуля"), "uart_rx"),
             P("TXD", "out", _T("UART TX модуля"), "uart_tx"), P("RST", "in"), dict(P("NET", "passive", _T("антена")), side="R")],
            _T("Живлення 3.4–4.4 В з піками 2 А! Напряму від Li-ion банки або DC-DC з конденсатором 1000 мкФ. "
            "Від 5 В чи 3.3 В — не працюватиме/згорить."), "#065f46"), i_ma=[20, 2000]),
    with_(M("rc522", _T("RFID RC522 (13.56 МГц, SPI)"), _T("Модулі зв'язку"),
            [P("SDA(SS)", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"), P("MOSI", "in", "SPI MOSI", "spi_mosi"),
             P("MISO", "out", "SPI MISO", "spi_miso"), P("IRQ", "out"), GND(), P("RST", "in"), VCC33("3.3V")],
            _T("Лише 3.3 В. Mifare Classic/Ultralight."), "#065f46"), i_ma=[13, 100]),
    with_(M("w5500", "Ethernet W5500 (SPI)", _T("Модулі зв'язку"),
            [VCC33("3.3V"), GND()] + SPI("SCS") + [P("RST", "in"), P("INT", "out")],
            _T("Апаратний TCP/IP-стек, SPI до 80 МГц. Струм до 130 мА."), "#065f46"), i_ma=[100, 132]),
    with_(M("mcp2515", "CAN MCP2515 + TJA1050 (SPI)", _T("Модулі зв'язку"),
            [P("INT", "out"), P("SCK", "in", "SPI SCK", "spi_sck"), P("SI", "in", "SPI MOSI", "spi_mosi"),
             P("SO", "out", "SPI MISO", "spi_miso"), P("CS", "in", "SPI CS", "spi_cs"), GND(), VCC5(),
             dict(P("CANH", "io"), side="R"), dict(P("CANL", "io"), side="R")],
            _T("TJA1050 потребує 5 В; SO видає 5 В-рівні — для ESP32 краще версія з SN65HVD230 або живлення MCP2515 від 3.3 В "
            "(перепаювання). Кварц 8 або 16 МГц — вказується в коді."), "#065f46"), i_ma=[10, 75]),
    with_(M("hc05", "Bluetooth HC-05 / HC-06", _T("Модулі зв'язку"),
            [P("EN/KEY", "in", _T("AT-режим")), dict(VCCX(r=_T("3.6–6 В")), volt_range=[3.6, 6]), GND(),
             P("TXD", "out", _T("UART TX модуля (3.3 В)"), "uart_tx"), P("RXD", "in", _T("UART RX модуля (3.3 В!)"), "uart_rx"), P("STATE", "out")],
            _T("Класичний Bluetooth SPP, 9600 (HC-06) / 38400 AT (HC-05). RX — 3.3 В логіка (від Arduino 5 В — дільник)."),
            "#1e3a8a"), i_ma=[8, 40]),
    with_(M("esp01", _T("ESP-01 (ESP8266 як Wi-Fi модуль)"), _T("Модулі зв'язку"),
            [GND(), P("GPIO2", "io"), P("GPIO0", "io", _T("LOW = прошивка")), P("RX", "in", "UART RX", "uart_rx"),
             dict(P("TX", "out", "UART TX", "uart_tx"), side="R"), dict(P("EN", "in", _T("до 3.3 В")), side="R"),
             dict(P("RST", "in"), side="R"), dict(VCC33("3V3"), side="R")],
            _T("Лише 3.3 В, піки до 300 мА — від 3V3 Arduino Nano не працюватиме. AT-команди 115200."), "#065f46"),
          i_ma=[80, 320]),
    with_(M("nrf24_pa", _T("nRF24L01+ PA/LNA (з антеною)"), _T("Модулі зв'язку"),
            [GND(), VCC33(), P("CE", "in"), P("CSN", "in", "SPI CS", "spi_cs"), P("SCK", "in", "SPI SCK", "spi_sck"),
             P("MOSI", "in", "SPI MOSI", "spi_mosi"), P("MISO", "out", "SPI MISO", "spi_miso"), P("IRQ", "out")],
            _T("Пікові ~115 мА — потрібен окремий 3.3 В стабілізатор / адаптер з AMS1117 і конденсатор."), "#065f46"),
          i_ma=[15, 115]),
    with_(M("dfplayer", "DFPlayer Mini (MP3)", _T("Модулі зв'язку"),
            [dict(VCCX(r=_T("3.2–5 В")), volt_range=[3.2, 5.0]), P("RX", "in", _T("через 1 кОм"), "uart_rx"), P("TX", "out", "", "uart_tx"),
             P("DAC_R", "out"), P("DAC_L", "out"), P("SPK1", "passive", _T("динамік 3 Вт")), GND(), P("SPK2", "passive")],
            _T("UART 9600. Динамік до 3 Вт — пікові струми до 500 мА."), "#065f46"), i_ma=[20, 500]),
]

# ============================== виконавчі / розширювачі ==============================
ACTUATORS = [
    with_(M("a4988", _T("Драйвер крокового A4988 / DRV8825"), _T("Виконавчі"),
            [P("EN", "in", _T("LOW = увімкнено")), P("MS1", "in"), P("MS2", "in"), P("MS3", "in"), P("RST", "in", _T("з'єднати з SLP")),
             P("SLP", "in"), P("STEP", "in", _T("імпульси"), "pwm"), P("DIR", "in"),
             dict(P("VMOT", "power", _T("8–35 В мотора")), side="R", volt_range=[8, 35]), dict(GND(), side="R"),
             dict(P("2B", "passive"), side="R"), dict(P("2A", "passive"), side="R"), dict(P("1A", "passive"), side="R"),
             dict(P("1B", "passive"), side="R"), dict(P("VDD", "power", _T("логіка 3.3–5 В")), side="R", volt_range=[3.0, 5.5]),
             dict(GND(), side="R")],
            _T("Конденсатор 100 мкФ на VMOT обов'язково! Струм мотора — підстроювальним (Vref). Не від'єднуйте мотор під напругою."),
            "#7e22ce"), params=[PR("i_ma", _T("Струм мотора"), "int", 800, _T("мА"))], i_ma=[800, 1500]),
    with_(M("tb6612", _T("Драйвер моторів TB6612FNG"), _T("Виконавчі"),
            [P("PWMA", "in", "", "pwm"), P("AIN2", "in"), P("AIN1", "in"), P("STBY", "in", _T("HIGH = працює")), P("BIN1", "in"),
             P("BIN2", "in"), P("PWMB", "in", "", "pwm"), GND(),
             dict(P("VM", "power", _T("до 13.5 В")), side="R", volt_range=[2.5, 13.5]), dict(P("VCC", "power", _T("логіка 2.7–5.5 В")),
                                                                                         side="R", volt_range=[2.7, 5.5]),
             dict(GND(), side="R"), dict(P("A01", "passive"), side="R"), dict(P("A02", "passive"), side="R"),
             dict(P("B02", "passive"), side="R"), dict(P("B01", "passive"), side="R")],
            _T("Ефективніший за L298N (MOSFET): 1.2 А тривало на канал, логіка 3.3 В."), "#b91c1c"),
          params=[PR("i_ma", _T("Струм моторів"), "int", 600, _T("мА"))], i_ma=[600, 2400]),
    with_(M("uln2003", "ULN2003 + 28BYJ-48", _T("Виконавчі"),
            [P("IN1", "in"), P("IN2", "in"), P("IN3", "in"), P("IN4", "in"), dict(VCC5("+5V"), side="R"), dict(GND("−"), side="R")],
            _T("Мотор 5 В, ~240 мА. Повільний (~15 об/хв), але дешевий і точний."), "#1d4ed8"), i_ma=[240, 300]),
    with_(M("ws2812", _T("WS2812B стрічка / NeoPixel"), _T("Виконавчі"), [VCC5("+5V"), P("DIN", "in", _T("дані (800 кГц)")), GND()],
            _T("Резистор 330 Ом у лінію даних, конденсатор 1000 мкФ на живлення. Від 3.3 В логіки працює не завжди — "
            "перетворювач рівня (74AHCT125) або перший піксель від 4.3 В."), "#a16207"),
          params=[PR("count", _T("Світлодіодів"), "int", 8, _T("шт"), mn=1, mx=2000)], derive="ws2812"),
    with_(M("pca9685", _T("PCA9685 (16 каналів PWM / серво)"), _T("Виконавчі"),
            [GND(), P("OE", "in", _T("LOW = увімкнено")), P("SCL", "in", "I2C SCL", "i2c_scl"), P("SDA", "io", "I2C SDA", "i2c_sda"),
             P("VCC", "power", _T("логіка 3.3–5 В")), dict(P("V+", "power", _T("живлення серво 5–6 В")), side="R", volt_range=[4.5, 6])],
            _T("Адреса 0x40 (конфлікт з INA219/INA226!). Перемички A0–A5 → 0x40–0x7F. 0x70 — All-Call."), "#1e40af"),
          i2c=[0x40 + i for i in range(16)], params=[ADDR([0x40 + i for i in range(16)])], i_ma=[10, 10]),
    with_(M("pcf8574", _T("PCF8574 (8 GPIO по I2C)"), _T("Виконавчі"),
            [VCCX(), GND()] + I2C() + [P("INT", "out")] + [dict(P(f"P{i}", "io"), side="R") for i in range(8)],
            _T("Адреси 0x20–0x27 (PCF8574) або 0x38–0x3F (PCF8574A). Квазідвонапрямлені виходи: слабкий HIGH."), "#1e40af"),
          i2c=list(range(0x20, 0x28)) + list(range(0x38, 0x40)),
          params=[ADDR(list(range(0x20, 0x28)) + list(range(0x38, 0x40)))], i_ma=[0.1, 25]),
    with_(M("mcp23017", _T("MCP23017 (16 GPIO по I2C)"), _T("Виконавчі"),
            [VCCX(), GND()] + I2C() + [P("RESET", "in", _T("до VCC")), P("INTA", "out"), P("INTB", "out")]
            + [dict(P(f"A{i}", "io"), side="R") for i in range(8)] + [dict(P(f"B{i}", "io"), side="R") for i in range(8)],
            _T("Адреси 0x20–0x27 (A0–A2). RESET обов'язково підтягнути до VCC."), "#1e40af"),
          i2c=list(range(0x20, 0x28)), params=[ADDR(list(range(0x20, 0x28)))], i_ma=[1, 25]),
    with_(M("tca9548a", _T("TCA9548A (I2C-мультиплексор 8 каналів)"), _T("Виконавчі"),
            [VCCX("VIN"), GND()] + I2C() + [P("RST", "in")] + [dict(P(f"SD{i}", "io", _TF('канал {0} SDA', i)), side="R") for i in range(4)]
            + [dict(P(f"SC{i}", "io", _TF('канал {0} SCL', i)), side="R") for i in range(4)],
            _T("Рішення конфліктів адрес: однакові датчики — на різні канали. Адреса самого мультиплексора 0x70–0x77."), "#1e40af"),
          i2c=list(range(0x70, 0x78)), params=[ADDR(list(range(0x70, 0x78)))], i_ma=[1, 1]),
    with_(M("relay4", _T("Реле 4 канали (оптопара)"), _T("Виконавчі"),
            [GND(), P("IN1", "in", _T("активний LOW")), P("IN2", "in"), P("IN3", "in"), P("IN4", "in"), VCC5(),
             dict(P("JD-VCC", "power", _T("живлення котушок 5 В"), volt=5), side="R"), dict(P("VCC", "power", _T("оптопари"), volt=5), side="R"),
             dict(GND(), side="R")],
            _T("Котушки ~70 мА кожна. Для повної розв'язки зніміть перемичку JD-VCC і живіть котушки окремо."), "#1d4ed8"),
          i_ma=[20, 300]),
    with_(M("vibro", _T("Вібромотор (модуль)"), _T("Виконавчі"), [P("IN", "in", "", "pwm"), VCCX(), GND()], "", "#4b5563"), i_ma=[60, 90]),
]

# ============================== плати ==============================
from .library import E, GP, P as _P  # noqa: E402

UNO = {
    "id": "arduino_uno", "name": "Arduino Uno R3 (ATmega328P)", "category": _T("Плати МК"), "family": "avr",
    "color": "#0e7490", "notes": _T("Логіка 5 В. I2C: A4/A5 (і окремі SDA/SCL біля AREF). Живлення: USB 5 В або Vin/гніздо 7–12 В."),
    "features": [["💡 LED «L»", "D13"], ["🔘 RESET", _T("кнопка")], ["🔌 USB-B", "ATmega16U2 → UART D0/D1"]],
    "pins": [dict(p, side="L") for p in [
        _P("IOREF", "power", _T("5 В"), volt=5), _P("RESET", "ctrl"), _P("3.3V", "power", _T("≤ 50 мА"), volt=3.3),
        _P("5V", "power", volt=5), _P("GND", "gnd"), _P("GND", "gnd"), _P("Vin", "power", _T("7–12 В")),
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
    "id": "wemos_d1_mini", "name": "Wemos D1 mini (ESP8266)", "category": _T("Плати МК"), "family": "esp8266",
    "color": "#1e293b", "notes": _T("ESP8266, 4 МБ флешу. A0: 0–3.2 В (дільник на платі). D3/D4/D8 — strapping."),
    "features": [["💡 LED", _T("GPIO2 / D4 (активний LOW)")], ["🔘 RST", _T("кнопка")]],
    "pins": [dict(p, side="L") for p in [
        _P("RST", "ctrl"), _P("A0", "io", _T("ADC 0–3.2 В"), gpio="A0"),
        _P("D0", "io", _T("GPIO16, wake (без PWM/I2C)"), gpio=16), _P("D5", "io", "GPIO14, SCK", gpio=14),
        _P("D6", "io", "GPIO12, MISO", gpio=12), _P("D7", "io", "GPIO13, MOSI", gpio=13),
        dict(_P("D8", "io", _T("GPIO15, CS — має бути LOW при старті"), flags=["strap"], gpio=15)), _P("3V3", "power", volt=3.3)]]
    + [dict(p, side="R") for p in [
        _P("TX", "io", "GPIO1 (USB-UART)", gpio=1), _P("RX", "io", "GPIO3 (USB-UART)", gpio=3),
        _P("D1", "io", "GPIO5, I2C SCL", gpio=5), _P("D2", "io", "GPIO4, I2C SDA", gpio=4),
        dict(_P("D3", "io", _T("GPIO0, FLASH — HIGH при старті"), flags=["strap"], gpio=0)),
        dict(_P("D4", "io", _T("GPIO2, LED — HIGH при старті"), flags=["strap", "led"], gpio=2)), _P("GND", "gnd"),
        _P("5V", "power", volt=5)]],
}

ESP32CAM = {
    "id": "esp32_cam", "name": "ESP32-CAM (AI-Thinker)", "category": _T("Плати МК"), "family": "esp32",
    "color": "#1e293b", "notes": _T("Камера OV2640 + microSD займають більшість GPIO. Прошивка: GPIO0→GND + USB-UART "
                                 "(немає USB на платі). Живлення 5 В ≥ 500 мА, інакше brownout."),
    "features": [[_T("💡 Спалах"), _T("GPIO4 (яскравий білий LED)")], [_T("💡 Червоний LED"), _T("GPIO33 (активний LOW)")],
                 ["🔘 RST", _T("кнопка")], ["📷 OV2640", "GPIO5,18,19,21–27,32,34–36,39"], ["💾 microSD", "GPIO2,4,12–15"]],
    "pins": [dict(p, side="L") for p in [
        _P("5V", "power", volt=5), _P("GND", "gnd"), E(12), E(13), E(15), E(14), E(2), E(4)]]
    + [dict(p, side="R") for p in [
        _P("3V3", "power", volt=3.3), dict(E(16), note=_T("PSRAM на ESP32-CAM — не використовувати")), E(0),
        _P("GND", "gnd"), _P("VCC", "power", _T("3.3/5 В (перемичка)"), volt=3.3), E(3, "U0RXD"), E(1, "U0TXD"), _P("GND", "gnd")]],
}

PICO_W_NOTE = _T("Як Pico, але GP23/24/25/29 зайняті Wi-Fi чіпом; LED — через Wi-Fi чіп (\"LED\").")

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
