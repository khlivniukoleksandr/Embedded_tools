"""Довідник: відомі I2C-адреси з перевіркою ID-регістрів, JEDEC-коди SPI-flash."""

# адреса → [(назва, (регістр ID, очікуване значення або множина) або None)]
from core.i18n import _T, _TF
I2C_KNOWN = {
    0x0C: [(_T("AK8963 (магнітометр MPU9250)"), (0x00, {0x48}))],
    0x10: [("VEML6075 / VEML7700", None)],
    0x18: [("LIS3DH / MCP9808", None)],
    0x19: [(_T("LIS3DH / LSM303 акселерометр"), (0x0F, {0x33}))],
    0x1C: [("MMC5883 / LIS3MDL", None)],
    0x1D: [("ADXL345 / MMA8452", (0x00, {0xE5}))],
    0x1E: [(_T("HMC5883L / LSM303 магнітометр"), (0x0A, {0x48}))],
    0x20: [(_T("PCF8574 / MCP23017 розширювач"), None)],
    0x23: [(_T("BH1750 світло"), None)],
    0x27: [("PCF8574 (LCD 1602 I2C)", None)],
    0x29: [("VL53L0X / TSL2561 / TCS34725", (0xC0, {0xEE}))],
    0x38: [(_T("AHT10/AHT20 / FT6206 тач"), None)],
    0x39: [("TSL2561 / APDS9960", (0x92, {0xAB, 0x9C}))],
    0x3C: [("SSD1306 / SH1106 OLED", None)],
    0x3D: [("SSD1306 OLED (alt)", None)],
    0x40: [("INA219 / INA226 / HTU21D / PCA9685 / Si7021", None)],
    0x41: [("INA219 (A0)", None)],
    0x44: [("SHT3x / SHT4x", None)],
    0x45: [("SHT3x (alt)", None)],
    0x48: [("ADS1115 / TMP102 / PCF8591 / LM75", None)],
    0x49: [("ADS1115 (alt) / TSL2561", None)],
    0x50: [("EEPROM 24Cxx / AT24", None)],
    0x51: [("EEPROM 24Cxx / PCF8563 RTC", None)],
    0x53: [("ADXL345 (alt)", (0x00, {0xE5}))],
    0x57: [(_T("EEPROM AT24C32 (на модулі DS3231)"), None)],
    0x5A: [("MLX90614 / CCS811 / MPR121", None)],
    0x5B: [("CCS811 (alt)", (0x20, {0x81}))],
    0x5C: [("AM2320 / BH1750 (alt)", None)],
    0x60: [("SI5351 / MPL3115A2 / ATECC608", None)],
    0x68: [("MPU6050 / MPU9250 / ICM-20948", (0x75, {0x68, 0x70, 0x71, 0x73})),
           ("DS3231 / DS1307 RTC", None)],
    0x69: [("MPU6050 (AD0=1) / ICM-20948", (0x75, {0x68, 0x70, 0x71}))],
    0x6A: [("LSM6DS3 / LSM6DSO", (0x0F, {0x69, 0x6A, 0x6C}))],
    0x6B: [("LSM6DS3 (alt)", (0x0F, {0x69, 0x6A, 0x6C}))],
    0x70: [(_T("TCA9548A мультиплексор / HT16K33"), None)],
    0x76: [("BME280 / BMP280 / BME680 / MS5611", (0xD0, {0x60: "BME280", 0x58: "BMP280", 0x61: "BME680"}))],
    0x77: [("BME280 / BMP280 / BMP180 / BME680", (0xD0, {0x60: "BME280", 0x58: "BMP280", 0x55: "BMP180",
                                                      0x61: "BME680"}))],
}


def i2c_guess(addr):
    return " / ".join(n for n, _ in I2C_KNOWN.get(addr, [])) or ""


def i2c_identify(bus, addr):
    """Прочитати ID-регістри відомих чипів за цією адресою. → назва або ''."""
    for name, check in I2C_KNOWN.get(addr, []):
        if not check:
            continue
        reg, expect = check
        try:
            v = bus.read_reg(addr, reg, 1)[0]
        except Exception:
            continue
        if isinstance(expect, dict) and v in expect:
            return f"{expect[v]} (ID 0x{v:02X})"
        if not isinstance(expect, dict) and v in expect:
            return f"{name.split(' / ')[0]} (ID 0x{v:02X})"
    return ""


JEDEC_VENDORS = {0xEF: "Winbond", 0xC8: "GigaDevice", 0xC2: "Macronix", 0x20: "Micron/XMC", 0x01: "Spansion/Cypress",
                 0x1F: "Adesto/Atmel", 0xBF: "SST/Microchip", 0x9D: "ISSI", 0x68: "Boya", 0x85: "Puya", 0x5E: "Zbit",
                 0x0B: "XTX", 0xA1: "Fudan", 0x1C: "EON", 0x46: "XMC", 0xBA: "Zetta", 0x62: "ON Semi"}


def jedec_decode(b):
    """[manuf, type, capacity] → текст."""
    if len(b) < 3 or b[0] in (0x00, 0xFF):
        return _T("немає відповіді (перевірте CS/MISO/живлення 3.3 В)")
    vendor = JEDEC_VENDORS.get(b[0], f"0x{b[0]:02X}")
    size = ""
    if 0x10 <= b[2] <= 0x22:
        n = 1 << b[2]
        size = _TF('{0} МБ ({1} Мбіт)', n // (1024 * 1024), n * 8 // (1024 * 1024)) if n >= 1 << 20 else _TF('{0} КБ', n // 1024)
    return _TF('{0}, тип 0x{1:02X}', vendor, b[1]) + (f", {size}" if size else "")
