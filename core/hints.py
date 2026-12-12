"""Підказки з довідника за текстом логів: «Failed to connect to ESP32» → майстер «Плата не прошивається».

Будь-який лог (LogView, Serial-монітор) викликає check(text); при збігу хаб шле suggest(url, назва, причина).
Вікно показує ненав'язливу плашку з кнопкою «Відкрити». Одна й та сама підказка — не частіше ніж раз на COOLDOWN с."""
import re
import time

from PyQt6.QtCore import QObject, pyqtSignal

from core.i18n import _T

COOLDOWN = 600

# (регулярний вираз, посилання в довідник, що пропонуємо, чому)
RULES = [
    (r"Failed to connect to (ESP|Espressif)|Timed out waiting for packet header|Wrong boot mode detected",
     "ts:flash/chip,esp_port,esp_err,esp_boot", _T("Майстер: ESP32 не входить у режим прошивки"),
     _T("esptool не може підключитися до чипа")),
    (r"[Bb]rownout detector", "ts:flash/chip,esp_port,esp_err,esp_nostart,esp_brownout",
     _T("Майстер: просідання живлення (brownout)"), _T("ESP32 перезавантажується через просідання живлення")),
    (r"Guru Meditation Error|rst:0x10 \(RTCWDT_RTC_RESET\)|invalid header: 0x",
     "ts:flash/chip,esp_port,esp_err,esp_nostart,esp_bootloop", _T("Майстер: ESP32 у циклі перезавантаження"),
     _T("прошивка падає одразу після старту")),
    (r"(could not open port|Permission denied).*(tty|COM\d)|\[Errno 13\].*tty",
     "ts:flash/chip,esp_port,esp_err,perm", _T("Майстер: немає доступу до порту"),
     _T("порт зайнятий або бракує прав (dialout)")),
    (r"stk500_recv\(\)|stk500_getsync\(\)|programmer is not responding",
     "ts:flash/chip,avr_err,avr_sync", _T("Майстер: avrdude не бачить загрузчик"),
     _T("Arduino не відповідає на прошивку")),
    (r"[Dd]evice signature = 0x000000|[Ii]nvalid device signature", "ts:flash/chip,avr_err,avr_sig",
     _T("Майстер: ISP не бачить чип"), _T("неправильний підпис пристрою AVR")),
    (r"No ST-?LINK detected|Unable to get core ID|No STM32 target found|Error: init mode failed|"
     r"Error: open failed|DEV_TARGET_NOT_FOUND|Target no device found",
     "ts:flash/chip,stm_how,stm_swd,stm_swd_wire", _T("Майстер: SWD не бачить STM32"),
     _T("програматор не знаходить мікроконтролер")),
    (r"[Rr]ead ?[Oo]ut [Pp]rotection|RDP level 1|Flash memory is (read )?protected", "ts:flash/chip,stm_how,stm_swd,stm_rdp",
     _T("Майстер: увімкнено захист від читання"), _T("flash STM32 захищена (RDP)")),
    (r"Failed to init device|Timeout waiting for bootloader|Unexpected reply from device",
     "ts:flash/chip,stm_how,stm_uart,stm_uart_more", _T("Майстер: системний загрузчик STM32 не відповідає"),
     _T("stm32flash не отримує відповідь")),
    (r"Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED", "ts:ssh/err,hostkey",
     _T("Майстер: змінився ключ хоста"), _T("пристрій перепрошили — SSH пам'ятає старий ключ")),
    (r"device descriptor read/64, error -71|unable to enumerate USB device", "ts:flash/chip,esp_port,noport_cable,noport_dmesg,noport_power",
     _T("Майстер: помилки USB"), _T("пристрій погано визначається на USB")),
    (r"No I2C devices found|I2C.*(NACK|nack)|i2c.*[Tt]ime ?out|Wire.*(error|Error) [2-5]\b", "ts:i2c",
     _T("Майстер: I2C нічого не бачить"), _T("пристрій на шині I2C не відповідає")),
]
_COMPILED = [(re.compile(rx), url, title, why) for rx, url, title, why in RULES]
# Грубий фільтр: один пошук по всіх правилах; детальний перебір — лише якщо щось збіглося (рідко)
_ANY = re.compile("|".join(f"(?:{rx})" for rx, *_ in RULES))


def match(text):
    """→ (url, назва, причина) першого правила, що збіглося, або None."""
    if not text or len(text) > 4000:
        text = (text or "")[-4000:]
    if not _ANY.search(text):
        return None
    for rx, url, title, why in _COMPILED:
        if rx.search(text):
            return url, title, why
    return None


class _Hub(QObject):
    suggest = pyqtSignal(str, str, str)     # url, назва, причина

    def __init__(self):
        super().__init__()
        self._last = {}
        self.enabled = True

    def check(self, text):
        if not self.enabled:
            return
        m = match(text)
        if not m:
            return
        now = time.monotonic()
        if now - self._last.get(m[0], -COOLDOWN - 1) < COOLDOWN:
            return
        self._last[m[0]] = now
        self.suggest.emit(*m)


_hub = None


def hub():
    global _hub
    if _hub is None:
        _hub = _Hub()
    return _hub


def check(text):
    try:
        hub().check(str(text))
    except RuntimeError:        # QApplication вже знищено
        pass
