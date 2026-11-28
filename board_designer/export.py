"""Генерація з проєкту плати: заготовки прошивки (Arduino / ESP-IDF / MicroPython), BOM, KiCad-netlist;
імпорт розпіновки з STM32CubeMX (.ioc)."""
from core.i18n import _T, _TF
import csv
import io
import re
import time

from . import library, power

# бібліотека Arduino, include, оголошення, ініціалізація, читання в loop() (формат key=value — для «Графіка»)
ARDUINO = {
    "bme280": ("Adafruit BME280", ["Adafruit_BME280.h"], "Adafruit_BME280 {o};",
               _T('if (!{o}.begin({addr}, &Wire)) Serial.println("{ref}: BME280 не знайдено ({addr})");'),
               'Serial.printf("{p}temp=%.2f {p}hum=%.1f {p}press=%.1f\\n", {o}.readTemperature(), {o}.readHumidity(), {o}.readPressure() / 100.0);'),
    "bmp388": ("Adafruit BMP3XX", ["Adafruit_BMP3XX.h"], "Adafruit_BMP3XX {o};",
               _T('if (!{o}.begin_I2C({addr})) Serial.println("{ref}: BMP388 не знайдено");'),
               'if ({o}.performReading()) Serial.printf("{p}press=%.2f {p}temp=%.2f\\n", {o}.pressure / 100.0, {o}.temperature);'),
    "mpu6050": ("Adafruit MPU6050", ["Adafruit_MPU6050.h"], "Adafruit_MPU6050 {o};",
                _T('if (!{o}.begin({addr})) Serial.println("{ref}: MPU6050 не знайдено");'),
                'sensors_event_t a, g, t; {o}.getEvent(&a, &g, &t);\n  Serial.printf("{p}ax=%.2f {p}ay=%.2f {p}az=%.2f {p}gx=%.2f\\n", a.acceleration.x, a.acceleration.y, a.acceleration.z, g.gyro.x);'),
    "ssd1306": ("Adafruit SSD1306", ["Adafruit_GFX.h", "Adafruit_SSD1306.h"], "Adafruit_SSD1306 {o}(128, 64, &Wire, -1);",
                _T('if (!{o}.begin(SSD1306_SWITCHCAPVCC, {addr})) Serial.println("{ref}: OLED не знайдено");\n  {o}.clearDisplay(); {o}.setTextColor(SSD1306_WHITE); {o}.setCursor(0, 0); {o}.println("Hello"); {o}.display();'), ""),
    "lcd1602": ("LiquidCrystal I2C", ["LiquidCrystal_I2C.h"], "LiquidCrystal_I2C {o}({addr}, 16, 2);",
                '{o}.init(); {o}.backlight(); {o}.print("Hello");', ""),
    "aht20": ("Adafruit AHTX0", ["Adafruit_AHTX0.h"], "Adafruit_AHTX0 {o};", _T('if (!{o}.begin()) Serial.println("{ref}: AHT20 не знайдено");'),
              'sensors_event_t h, t; {o}.getEvent(&h, &t);\n  Serial.printf("{p}temp=%.2f {p}hum=%.1f\\n", t.temperature, h.relative_humidity);'),
    "sht31": ("Adafruit SHT31", ["Adafruit_SHT31.h"], "Adafruit_SHT31 {o};", _T('if (!{o}.begin({addr})) Serial.println("{ref}: SHT31 не знайдено");'),
              'Serial.printf("{p}temp=%.2f {p}hum=%.1f\\n", {o}.readTemperature(), {o}.readHumidity());'),
    "bh1750": ("BH1750 (claws)", ["BH1750.h"], "BH1750 {o}({addr});", '{o}.begin();', 'Serial.printf("{p}lux=%.1f\\n", {o}.readLightLevel());'),
    "ina219": ("Adafruit INA219", ["Adafruit_INA219.h"], "Adafruit_INA219 {o}({addr});", _T('if (!{o}.begin()) Serial.println("{ref}: INA219 не знайдено");'),
               'Serial.printf("{p}V=%.3f {p}mA=%.1f\\n", {o}.getBusVoltage_V(), {o}.getCurrent_mA());'),
    "ina226": ("INA226 (Rob Tillaart)", ["INA226.h"], "INA226 {o}({addr});", '{o}.begin(); {o}.setMaxCurrentShunt(1, 0.1);',
               'Serial.printf("{p}V=%.3f {p}mA=%.1f\\n", {o}.getBusVoltage(), {o}.getCurrent_mA());'),
    "ads1115": ("Adafruit ADS1X15", ["Adafruit_ADS1X15.h"], "Adafruit_ADS1115 {o};", _T('if (!{o}.begin({addr})) Serial.println("{ref}: ADS1115 не знайдено");'),
                'Serial.printf("{p}a0=%d\\n", {o}.readADC_SingleEnded(0));'),
    "vl53l0x": ("Adafruit VL53L0X", ["Adafruit_VL53L0X.h"], "Adafruit_VL53L0X {o};", _T('if (!{o}.begin()) Serial.println("{ref}: VL53L0X не знайдено");'),
                'Serial.printf("{p}mm=%d\\n", {o}.readRange());'),
    "ds3231": ("RTClib", ["RTClib.h"], "RTC_DS3231 {o};", _T('if (!{o}.begin()) Serial.println("{ref}: DS3231 не знайдено");'), ""),
    "hmc5883": ("QMC5883LCompass", ["QMC5883LCompass.h"], "QMC5883LCompass {o};", '{o}.init();',
                '{o}.read(); Serial.printf("{p}azimuth=%d\\n", {o}.getAzimuth());'),
    "pca9685": ("Adafruit PWM Servo Driver", ["Adafruit_PWMServoDriver.h"], "Adafruit_PWMServoDriver {o}({addr});",
                '{o}.begin(); {o}.setPWMFreq(50);', ""),
    "mcp23017": ("Adafruit MCP23017", ["Adafruit_MCP23X17.h"], "Adafruit_MCP23X17 {o};", _T('if (!{o}.begin_I2C({addr})) Serial.println("{ref}: MCP23017 не знайдено");'), ""),
    "pcf8574": ("PCF8574 (Rob Tillaart)", ["PCF8574.h"], "PCF8574 {o}({addr});", '{o}.begin();', ""),
    "max30102": ("SparkFun MAX3010x", ["MAX30105.h"], "MAX30105 {o};", _T('if (!{o}.begin(Wire)) Serial.println("{ref}: MAX30102 не знайдено");\n  {o}.setup();'),
                 'Serial.printf("{p}ir=%lu\\n", {o}.getIR());'),
    "dht22": ("DHT sensor library", ["DHT.h"], "DHT {o}({OUT}, DHT22);", "{o}.begin();",
              'Serial.printf("{p}temp=%.1f {p}hum=%.1f\\n", {o}.readTemperature(), {o}.readHumidity());'),
    "ds18b20": ("DallasTemperature + OneWire", ["OneWire.h", "DallasTemperature.h"],
                "OneWire {o}_bus({DQ});\nDallasTemperature {o}(&{o}_bus);", "{o}.begin();",
                '{o}.requestTemperatures(); Serial.printf("{p}temp=%.2f\\n", {o}.getTempCByIndex(0));'),
    "hcsr04": (None, [], "", "pinMode({Trig}, OUTPUT); pinMode({Echo}, INPUT);",
               'digitalWrite({Trig}, LOW); delayMicroseconds(2); digitalWrite({Trig}, HIGH); delayMicroseconds(10); digitalWrite({Trig}, LOW);\n'
               '  Serial.printf("{p}cm=%.1f\\n", pulseIn({Echo}, HIGH, 30000) / 58.0);'),
    "neo6m": ("TinyGPSPlus", ["TinyGPSPlus.h"], "TinyGPSPlus {o};", "",
              'while ({uart}.available()) {o}.encode({uart}.read());\n  if ({o}.location.isUpdated()) Serial.printf("{p}lat=%.6f {p}lon=%.6f {p}sats=%d\\n", {o}.location.lat(), {o}.location.lng(), {o}.satellites.value());'),
    "sx1278": ("LoRa (Sandeep Mistry)", ["LoRa.h"], "", _T('LoRa.setPins({NSS}, {RST}, {DIO0});\n  if (!LoRa.begin(433E6)) Serial.println("{ref}: LoRa не знайдено");'), ""),
    "nrf24": ("RF24", ["RF24.h"], "RF24 {o}({CE}, {CSN});", _T('if (!{o}.begin()) Serial.println("{ref}: nRF24 не відповідає");'), ""),
    "nrf24_pa": ("RF24", ["RF24.h"], "RF24 {o}({CE}, {CSN});", _T('if (!{o}.begin()) Serial.println("{ref}: nRF24 не відповідає");\n  {o}.setPALevel(RF24_PA_LOW);'), ""),
    "rc522": ("MFRC522", ["MFRC522.h"], "MFRC522 {o}({SDA(SS)}, {RST});", "{o}.PCD_Init();",
              'if ({o}.PICC_IsNewCardPresent() && {o}.PICC_ReadCardSerial()) {{ Serial.print("{ref} UID:"); for (byte i = 0; i < {o}.uid.size; i++) Serial.printf(" %02X", {o}.uid.uidByte[i]); Serial.println(); }}'),
    "ws2812": ("Adafruit NeoPixel", ["Adafruit_NeoPixel.h"], "Adafruit_NeoPixel {o}({count}, {DIN}, NEO_GRB + NEO_KHZ800);",
               "{o}.begin(); {o}.setBrightness(40); {o}.show();", ""),
    "servo": ("ESP32Servo / Servo", ["{servo_h}"], "Servo {o};", _T("{o}.attach({SIG (оранж.)});"), ""),
    "tm1637": ("TM1637 (Avishay Orpaz)", ["TM1637Display.h"], "TM1637Display {o}({CLK}, {DIO});", "{o}.setBrightness(5); {o}.showNumberDec(1234);", ""),
    "hx711": ("HX711 (Bogdan Necula)", ["HX711.h"], "HX711 {o};", "{o}.begin({DT}, {SCK});",
              'if ({o}.is_ready()) Serial.printf("{p}raw=%ld\\n", {o}.read());'),
    "max7219": ("MD_Parola / LedControl", ["LedControl.h"], "LedControl {o}({DIN}, {CLK}, {CS}, 1);", "{o}.shutdown(0, false); {o}.setIntensity(0, 4);", ""),
    "led": (None, [], "", "pinMode({A (+)}, OUTPUT);", ""),
    "relay1": (None, [], "", _T("pinMode({IN}, OUTPUT); digitalWrite({IN}, HIGH);   // більшість модулів: LOW = увімкнено"), ""),
    "mosfet": (None, [], "", "pinMode({SIG}, OUTPUT);", ""),
    "buzzer": (None, [], "", "pinMode({+}, OUTPUT);", ""),
    "vibro": (None, [], "", "pinMode({IN}, OUTPUT);", ""),
    "button": (None, [], "", _T("pinMode({1}, INPUT_PULLUP);   // натиснуто = LOW"), 'Serial.printf("{p}btn=%d\\n", !digitalRead({1}));'),
    "ttp223": (None, [], "", "pinMode({SIG}, INPUT);", 'Serial.printf("{p}touch=%d\\n", digitalRead({SIG}));'),
    "pir": (None, [], "", "pinMode({OUT}, INPUT);", 'Serial.printf("{p}motion=%d\\n", digitalRead({OUT}));'),
    "pot": (None, [], "", "", _T('Serial.printf("{p}pot=%d\\n", analogRead({W (повзунок)}));')),
    "soil": (None, [], "", "", 'Serial.printf("{p}soil=%d\\n", analogRead({AOUT}));'),
    "joystick": (None, [], "", "pinMode({SW}, INPUT_PULLUP);", 'Serial.printf("{p}x=%d {p}y=%d\\n", analogRead({VRx}), analogRead({VRy}));'),
    "mq2": (None, [], "", "", 'Serial.printf("{p}gas=%d\\n", analogRead({AO}));'),
    "acs712": (None, [], "", "", 'Serial.printf("{p}raw=%d\\n", analogRead({OUT}));'),
    "divider": (None, [], "", "", 'Serial.printf("{p}vin=%.3f\\n", analogReadMilliVolts({OUT}) / 1000.0 / {ratio});'),
    "a4988": (None, [], "", "pinMode({STEP}, OUTPUT); pinMode({DIR}, OUTPUT);", ""),
    "uln2003": (_T("Stepper (вбудована)"), ["Stepper.h"], "Stepper {o}(2048, {IN1}, {IN3}, {IN2}, {IN4});", "{o}.setSpeed(10);", ""),
    "encoder": (None, [], "", "pinMode({CLK}, INPUT); pinMode({DT}, INPUT); pinMode({SW}, INPUT_PULLUP);", ""),
}
UART_BAUD = {"neo6m": 9600, "hc05": 9600, "dfplayer": 9600, "sim800l": 9600, "esp01": 115200, "max485": 9600,
             "usb_uart": 115200}


def _ident(s):
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(s).upper()).strip("_")
    return s if s and not s[0].isdigit() else "P_" + s


def _mcu(project, model):
    for inst in project["instances"]:
        part = model.part_of(project, inst)
        if library.is_mcu(part):
            return inst, part
    return None, None


def connections(project, model):
    """→ (mcu_inst, mcu_part, [ {inst, part, params, pins: {pin_name: gpio}, roles: {pin_name: role}} ], buses)"""
    mi, mp = _mcu(project, model)
    if not mi:
        return None, None, [], {}
    ns = model.nets(project)
    gpio_of_net = {}
    for k, n in enumerate(ns):
        for r in n["pins"]:
            if r[0] == mi["id"]:
                _, _, pi = model.pin_info(project, *r)
                if pi and pi.get("gpio") is not None and pi["kind"] not in ("power", "gnd"):
                    gpio_of_net[k] = pi["gpio"]
    devs = []
    buses = {"i2c": set(), "spi": {}, "uart": []}
    for inst in project["instances"]:
        if inst is mi:
            continue
        part = model.part_of(project, inst)
        if library.is_mcu(part):
            continue
        pins, roles = {}, {}
        for i, p in enumerate(part["pins"]):
            for k, n in enumerate(ns):
                if (inst["id"], i) in n["pins"] and k in gpio_of_net:
                    pins[p["name"]] = gpio_of_net[k]
                    roles[p["name"]] = p.get("role", "")
        if not pins and part.get("category") in (_T("Живлення"),):
            continue
        d = {"inst": inst, "part": part, "params": power.inst_params(part, inst), "pins": pins, "roles": roles}
        devs.append(d)
        sda = [g for n, g in pins.items() if roles.get(n) == "i2c_sda"]
        scl = [g for n, g in pins.items() if roles.get(n) == "i2c_scl"]
        if sda and scl:
            buses["i2c"].add((sda[0], scl[0]))
        sck = [g for n, g in pins.items() if roles.get(n) == "spi_sck"]
        if sck:
            mosi = [g for n, g in pins.items() if roles.get(n) == "spi_mosi"]
            miso = [g for n, g in pins.items() if roles.get(n) == "spi_miso"]
            buses["spi"].setdefault(sck[0], {"mosi": mosi[0] if mosi else None, "miso": miso[0] if miso else None})
        tx = [g for n, g in pins.items() if roles.get(n) == "uart_tx"]      # TX модуля → RX МК
        rx = [g for n, g in pins.items() if roles.get(n) == "uart_rx"]
        if tx or rx:
            buses["uart"].append({"dev": inst["id"], "mcu_rx": tx[0] if tx else None, "mcu_tx": rx[0] if rx else None,
                                  "baud": UART_BAUD.get(part.get("id"), 9600)})
    return mi, mp, devs, buses


def _pin_expr(fam, g):
    if fam == "stm32":
        return str(g)            # PB7 — STM32duino розуміє
    return str(g)


def arduino(project, model):
    mi, mp, devs, buses = connections(project, model)
    if not mi:
        return _T("// Додайте плату мікроконтролера в проєкт.")
    fam = mp.get("family")
    esp = fam in ("esp32", "esp32s3", "esp32c3")
    libs, incs, defs, globs, setup, loop = [], ["Arduino.h"], [], [], [], []
    if buses["i2c"]:
        incs.append("Wire.h")
    if buses["spi"]:
        incs.append("SPI.h")
    # піни
    for d in devs:
        ref = d["inst"]["id"]
        base = _ident(d["inst"].get("label") or ref)
        for pn, g in d["pins"].items():
            defs.append(f"#define {base}_{_ident(pn.split('(')[0])} {_pin_expr(fam, g)}")
    # шини
    for k, (sda, scl) in enumerate(sorted(buses["i2c"], key=str)):
        defs.append(f"#define I2C{k}_SDA {sda}")
        defs.append(f"#define I2C{k}_SCL {scl}")
        if k == 0:
            if esp or fam == "esp8266":
                setup.append(f"Wire.begin(I2C0_SDA, I2C0_SCL);")
            elif fam in ("stm32", "rp2040"):
                setup.append("Wire.setSDA(I2C0_SDA); Wire.setSCL(I2C0_SCL); Wire.begin();")
            else:
                setup.append(_T("Wire.begin();   // AVR: SDA=A4, SCL=A5 (фіксовано)"))
        else:
            setup.append(_TF('// друга шина I2C{0}: Wire1.begin(I2C{1}_SDA, I2C{2}_SCL) (ESP32) — і передайте &Wire1 у begin() датчиків', k, k, k))
    for sck, sp in buses["spi"].items():
        if esp:
            setup.append(f"SPI.begin({sck}, {sp['miso'] if sp['miso'] is not None else -1}, {sp['mosi'] if sp['mosi'] is not None else -1});")
        else:
            setup.append("SPI.begin();")
        break
    uart_name = {}
    hw = ["Serial2", "Serial1"] if esp else ["Serial1", "Serial2"]
    for k, u in enumerate(buses["uart"]):
        name = hw[k] if k < len(hw) else f"Serial{k + 1}"
        uart_name[u["dev"]] = name
        if esp:
            setup.append(f"{name}.begin({u['baud']}, SERIAL_8N1, {u['mcu_rx'] if u['mcu_rx'] is not None else -1}, "
                         f"{u['mcu_tx'] if u['mcu_tx'] is not None else -1});   // {u['dev']}")
        elif fam == "stm32":
            globs.append(f"HardwareSerial {name}({u['mcu_rx']}, {u['mcu_tx']});   // {u['dev']}: RX, TX")
            setup.append(f"{name}.begin({u['baud']});")
        elif fam == "avr":
            if "SoftwareSerial.h" not in incs:
                incs.append("SoftwareSerial.h")
            name = f"ss_{_ident(u['dev']).lower()}"
            uart_name[u["dev"]] = name
            globs.append(f"SoftwareSerial {name}({u['mcu_rx']}, {u['mcu_tx']});   // {u['dev']}: RX, TX")
            setup.append(f"{name}.begin({u['baud']});")
        else:
            setup.append(_TF('{0}.begin({1});   // {2} — перевірте піни UART для цієї плати', name, u['baud'], u['dev']))
    # пристрої
    for d in devs:
        pid = d["part"].get("id")
        ref = d["inst"]["id"]
        spec = ARDUINO.get(pid)
        o = _ident(d["inst"].get("label") or ref).lower()
        prefix = (o + "_") if sum(1 for x in devs if x["part"].get("id") == pid) > 1 else ""
        fmt = {"o": o, "ref": ref, "p": prefix, "addr": d["params"].get("addr", "0x00"),
               "uart": uart_name.get(ref, "Serial2"), "count": d["params"].get("count", 8),
               "ratio": f"{d['params'].get('ratio', 1):.4f}",
               "servo_h": "ESP32Servo.h" if esp else "Servo.h"}
        base = _ident(d["inst"].get("label") or ref)
        for pn in d["part"]["pins"]:
            g = d["pins"].get(pn["name"])
            fmt[pn["name"]] = f"{base}_{_ident(pn['name'].split('(')[0])}" if g is not None else _TF('/*{0}: не підключено*/ -1', pn['name'])

        def F(t):
            try:
                return re.sub(r"\{([^{}]+)\}", lambda m: str(fmt.get(m.group(1), m.group(0))), t).replace("{{", "{").replace("}}", "}")
            except Exception:
                return t
        if not spec:
            if d["pins"]:
                setup.append(f"// {ref} ({d['part']['name']}): " + ", ".join(f"{k}→{v}" for k, v in d["pins"].items()))
            continue
        lib, inc, glob, st, lp = spec
        if lib and lib not in libs:
            libs.append(lib)
        for h in inc:
            h = F(h)
            if h not in incs:
                incs.append(h)
        if glob:
            globs.append(F(glob) + f"   // {ref}")
        if st:
            setup.append(F(st))
        if lp:
            loop.append(F(lp))
    lines = [_TF('// Проєкт «{0}» — заготовка скетчу (Embedded Dev Toolkit, {1})', project['name'], time.strftime('%Y-%m-%d')),
             _TF('// Плата: {0}', mp['name'])]
    if libs:
        lines.append(_T("// Бібліотеки (Arduino IDE → Library Manager / PlatformIO lib_deps): ") + ", ".join(libs))
    lines.append(_T("// У loop() дані друкуються як key=value — їх одразу малює вкладка «Графік» Serial-монітора."))
    lines.append("")
    lines += [f"#include <{h}>" for h in incs]
    lines += ["", _T("// ---------- піни ----------")] + defs + ["", _T("// ---------- об'єкти ----------")] + globs
    lines += ["", "void setup() {", "  Serial.begin(115200);", "  delay(200);"] + ["  " + x.replace("\n", "\n  ") for x in setup]
    lines += ['  Serial.println("setup done");', "}", "", "void loop() {"] + ["  " + x for x in loop] + ["  delay(1000);", "}", ""]
    return "\n".join(lines)


def esp_idf(project, model):
    mi, mp, devs, buses = connections(project, model)
    if not mi:
        return _T("// Додайте плату мікроконтролера в проєкт.")
    outs, ins = [], []
    for d in devs:
        for pn, g in d["pins"].items():
            if not isinstance(g, int):
                continue
            role = d["roles"].get(pn, "")
            pk = next((p["kind"] for p in d["part"]["pins"] if p["name"] == pn), "io")
            if role:
                continue
            (outs if pk == "in" else ins).append((g, f"{d['inst']['id']}.{pn}"))
    L = [_TF('// Проєкт «{0}» — заготовка main.c для ESP-IDF 5.x (Embedded Dev Toolkit)', project['name']),
         _TF('// Плата: {0}', mp['name']), "#include <stdio.h>", '#include "freertos/FreeRTOS.h"', '#include "freertos/task.h"',
         '#include "driver/gpio.h"', '#include "esp_log.h"']
    if buses["i2c"]:
        L.append('#include "driver/i2c_master.h"')
    if buses["uart"]:
        L.append('#include "driver/uart.h"')
    if buses["spi"]:
        L.append('#include "driver/spi_master.h"')
    L += ["", 'static const char *TAG = "app";', ""]
    for d in devs:
        for pn, g in d["pins"].items():
            L.append(f"#define {_ident(d['inst'].get('label') or d['inst']['id'])}_{_ident(pn.split('(')[0])} GPIO_NUM_{g}"
                     if isinstance(g, int) else f"// {d['inst']['id']}.{pn} → {g}")
    L += ["", "void app_main(void)", "{"]
    if outs:
        mask = " | ".join(f"(1ULL << {g})" for g, _ in outs)
        L += [_T("    // виходи: ") + ", ".join(n for _, n in outs),
              f"    gpio_config_t out = {{.pin_bit_mask = {mask}, .mode = GPIO_MODE_OUTPUT}};", "    gpio_config(&out);"]
    if ins:
        mask = " | ".join(f"(1ULL << {g})" for g, _ in ins)
        L += [_T("    // входи: ") + ", ".join(n for _, n in ins),
              f"    gpio_config_t in = {{.pin_bit_mask = {mask}, .mode = GPIO_MODE_INPUT, .pull_up_en = GPIO_PULLUP_ENABLE}};",
              "    gpio_config(&in);"]
    for k, (sda, scl) in enumerate(sorted(buses["i2c"], key=str)):
        L += [f"    i2c_master_bus_config_t bus{k}_cfg = {{.i2c_port = {k}, .sda_io_num = {sda}, .scl_io_num = {scl},",
              "        .clk_source = I2C_CLK_SRC_DEFAULT, .glitch_ignore_cnt = 7, .flags.enable_internal_pullup = true};",
              f"    i2c_master_bus_handle_t bus{k};", f"    ESP_ERROR_CHECK(i2c_new_master_bus(&bus{k}_cfg, &bus{k}));"]
        for d in devs:
            if d["part"].get("i2c") and any(d["roles"].get(n) == "i2c_sda" and g == sda for n, g in d["pins"].items()):
                a = d["params"].get("addr", "0x00")
                L.append(_TF('    ESP_LOGI(TAG, "{0} ({1}) @ {2}: %s", i2c_master_probe(bus{3}, {4}, 100) == ESP_OK ? "OK" : "немає відповіді");', d['inst']['id'], d['part']['name'], a, k, a))
    for k, u in enumerate(buses["uart"]):
        port = k + 1
        L += [f"    // {u['dev']}", f"    uart_config_t u{port} = {{.baud_rate = {u['baud']}, .data_bits = UART_DATA_8_BITS, "
              ".parity = UART_PARITY_DISABLE, .stop_bits = UART_STOP_BITS_1, .flow_ctrl = UART_HW_FLOWCTRL_DISABLE};",
              f"    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_{port}, 2048, 0, 0, NULL, 0));",
              f"    ESP_ERROR_CHECK(uart_param_config(UART_NUM_{port}, &u{port}));",
              f"    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_{port}, {u['mcu_tx'] if u['mcu_tx'] is not None else -1}, "
              f"{u['mcu_rx'] if u['mcu_rx'] is not None else -1}, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));"]
    for sck, sp in buses["spi"].items():
        L += [f"    spi_bus_config_t spi = {{.sclk_io_num = {sck}, .mosi_io_num = {sp['mosi'] if sp['mosi'] is not None else -1}, "
              f".miso_io_num = {sp['miso'] if sp['miso'] is not None else -1}, .quadwp_io_num = -1, .quadhd_io_num = -1}};",
              "    ESP_ERROR_CHECK(spi_bus_initialize(SPI2_HOST, &spi, SPI_DMA_CH_AUTO));",
              _T("    // далі: spi_bus_add_device() для кожного пристрою з його CS")]
        break
    L += ["", "    while (1) {", '        ESP_LOGI(TAG, "alive");', "        vTaskDelay(pdMS_TO_TICKS(1000));", "    }", "}", ""]
    return "\n".join(L)


def micropython(project, model):
    mi, mp, devs, buses = connections(project, model)
    if not mi:
        return _T("# Додайте плату мікроконтролера в проєкт.")
    L = [_TF('# Проєкт «{0}» — заготовка main.py для MicroPython (Embedded Dev Toolkit)', project['name']), _TF('# Плата: {0}', mp['name']),
         "from machine import Pin, I2C, UART, SPI, ADC, PWM", "import time", ""]
    for k, (sda, scl) in enumerate(sorted(buses["i2c"], key=str)):
        L += [f"i2c{k} = I2C({k}, sda=Pin({sda!r}), scl=Pin({scl!r}), freq=400000)",
              f"print('I2C{k}:', [hex(a) for a in i2c{k}.scan()])"]
    for k, u in enumerate(buses["uart"]):
        pins = "".join(f", {n}={g!r}" for n, g in (("tx", u["mcu_tx"]), ("rx", u["mcu_rx"])) if g is not None)
        L.append(f"uart{k + 1} = UART({k + 1}, baudrate={u['baud']}{pins})   # {u['dev']}")
    for d in devs:
        pid = d["part"].get("id")
        ref = _ident(d["inst"].get("label") or d["inst"]["id"]).lower()
        for pn, g in d["pins"].items():
            role = d["roles"].get(pn, "")
            if role.startswith(("i2c", "uart", "spi_sck", "spi_mosi", "spi_miso")):
                continue
            pk = next((p["kind"] for p in d["part"]["pins"] if p["name"] == pn), "io")
            nm = f"{ref}_{_ident(pn.split('(')[0]).lower()}"
            if role == "adc" or pid in ("pot", "soil", "mq2", "acs712", "divider"):
                L.append(f"{nm} = ADC(Pin({g!r}))")
            elif role == "pwm" and pid in ("servo",):
                L.append(f"{nm} = PWM(Pin({g!r}), freq=50)")
            elif pk == "in" or role in ("spi_cs",):
                L.append(f"{nm} = Pin({g!r}, Pin.OUT)")
            else:
                L.append(f"{nm} = Pin({g!r}, Pin.IN, Pin.PULL_UP)")
    L += ["", "while True:", _T("    # друкуйте key=value — їх малює вкладка «Графік» Serial-монітора"), "    time.sleep(1)", ""]
    return "\n".join(L)


# ============================== BOM / KiCad ==============================
def bom_rows(project, model):
    groups = {}
    for inst in project["instances"]:
        part = model.part_of(project, inst)
        b = power.badge(part, inst)
        key = (part.get("id") or part["name"], b)
        g = groups.setdefault(key, {"name": part["name"], "category": part.get("category", ""), "refs": [], "value": b,
                                    "doc": part.get("doc", ""), "notes": []})
        g["refs"].append(inst["id"])
        if inst.get("label"):
            g["notes"].append(f"{inst['id']}: {inst['label']}")
    rows = sorted(groups.values(), key=lambda g: (g["category"] != _T("Плати МК"), g["category"], g["name"]))
    return rows


def bom_csv(project, model):
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow([_T("К-сть"), _T("Позначення"), _T("Компонент"), _T("Параметри"), _T("Категорія"), _T("Примітки"), _T("Документація")])
    for g in bom_rows(project, model):
        w.writerow([len(g["refs"]), ", ".join(g["refs"]), g["name"], g["value"], g["category"], "; ".join(g["notes"]), g["doc"]])
    return "﻿" + out.getvalue()


def bom_markdown(project, model):
    L = [f"# BOM — {project['name']}", "", _T("| К-сть | Позначення | Компонент | Параметри | Категорія |"), "|---|---|---|---|---|"]
    for g in bom_rows(project, model):
        L.append(f"| {len(g['refs'])} | {', '.join(g['refs'])} | {g['name']} | {g['value']} | {g['category']} |")
    pa = power.analyze(project, model)
    if pa["rails"]:
        L += ["", _T("## Живлення"), "", _T("| Шина | Напруга | Джерело | Навантаження (тип./пік.) | Запас |"), "|---|---|---|---|---|"]
        for r in pa["rails"]:
            cap = r.get("cap")
            L.append(_TF('| {0} | {1} В | {2} | {3:.0f} / {4:.0f} мА | {5} |', r['name'], r['volt'] if r['volt'] is not None else '?', ', '.join(s['title'] for s in r['sources']) or '—', r['load'][0], r['load'][1], _TF('{0:.0f} мА', cap) if cap else '—'))
    return "\n".join(L) + "\n"


def kicad_netlist(project, model):
    """KiCad netlist (s-вираз, версія E): компоненти й мережі — для звірки або старту схеми в Eeschema/Pcbnew."""
    def q(s):
        return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'
    L = ["(export (version \"E\")", f"  (design (source {q(project['name'])}) (date {q(time.strftime('%Y-%m-%d %H:%M'))})"
         " (tool \"Embedded Dev Toolkit\"))", "  (components"]
    for inst in project["instances"]:
        part = model.part_of(project, inst)
        L.append(f"    (comp (ref {q(inst['id'])}) (value {q(part['name'])}) (footprint \"\")"
                 f" (fields (field (name \"Label\") {q(inst.get('label', ''))})))")
    L.append("  )")
    L.append("  (nets")
    for k, n in enumerate(model.nets(project), 1):
        L.append(f"    (net (code \"{k}\") (name {q('/' + n['name'])})")
        for r in n["pins"]:
            inst, part, pi = model.pin_info(project, *r)
            L.append(f"      (node (ref {q(r[0])}) (pin \"{r[1] + 1}\") (pinfunction {q(pi['name'] if pi else '?')}))")
        L.append("    )")
    L += ["  )", ")", ""]
    return "\n".join(L)


# ============================== STM32CubeMX .ioc ==============================
def parse_ioc(text):
    """→ (mcu_name, {pin: {"label", "signal", "mode"}})"""
    mcu = ""
    pins = {}
    for ln in text.splitlines():
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k, v = k.strip(), v.strip()
        if k in ("Mcu.UserName", "Mcu.Name") and not mcu:
            mcu = v
        m = re.match(r"^(P[A-K]\d{1,2})(?:-[^.]+)?\.(GPIO_Label|Signal|Mode|GPIO_PuPd|GPIOParameters)$", k)
        if m:
            d = pins.setdefault(m.group(1), {})
            d[{"GPIO_Label": "label", "Signal": "signal", "Mode": "mode", "GPIO_PuPd": "pull"}.get(m.group(2), "x")] = v
    return mcu, pins


def apply_ioc(project, model, inst, pins):
    """Мітки пінів STM32 з .ioc. → кількість застосованих."""
    part = model.part_of(project, inst)
    labels = inst.setdefault("pin_labels", {})
    notes = []
    n = 0
    for i, p in enumerate(part["pins"]):
        g = p.get("gpio") if isinstance(p.get("gpio"), str) else None
        names = {p["name"], g} | ({p.get("funcs", "").split(",")[0].strip()} if p.get("kind") == "io" else set())
        hit = next((pins[x] for x in names if x and x in pins), None)
        if not hit:
            continue
        sig = hit.get("signal", "")
        lab = hit.get("label") or (sig if sig and not sig.startswith("GPIO_") else "")
        if not lab and sig.startswith("GPIO_"):
            lab = {"GPIO_Output": "OUT", "GPIO_Input": "IN", "GPIO_EXTI": "EXTI", "GPIO_Analog": "ANALOG"}.get(sig.split("[")[0], sig)
            lab = f"{p['name']}_{lab}"
        if lab:
            labels[str(i)] = lab
            n += 1
            if sig and hit.get("label"):
                notes.append(f"{p['name']}: {hit['label']} ({sig})")
    if notes:
        inst["notes"] = (inst.get("notes", "") + "\nCubeMX: " + "; ".join(notes)).strip()
    return n


def board_for_mcu(mcu):
    m = (mcu or "").upper()
    if "F103" in m:
        return "stm32_bluepill"
    if "F411" in m or "F401" in m:
        return "stm32_blackpill_f411"
    return None
