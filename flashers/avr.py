"""AVR через avrdude: пресети плат Arduino, програматори, читання/запис фьюзів, прошивка .hex."""
from core.i18n import _T
import re
import shutil

BOARDS = {
    "uno": (_T("Arduino Uno / Nano (новий загрузчик)"), "atmega328p", "arduino", 115200, False),
    "nano_old": (_T("Arduino Nano (старий загрузчик)"), "atmega328p", "arduino", 57600, False),
    "promini5": ("Pro Mini 5V/16MHz", "atmega328p", "arduino", 57600, False),
    "promini3": ("Pro Mini 3.3V/8MHz", "atmega328p", "arduino", 57600, False),
    "mega": ("Arduino Mega 2560", "atmega2560", "wiring", 115200, False),
    "leonardo": ("Leonardo / Micro / Pro Micro (32U4)", "atmega32u4", "avr109", 57600, True),
    "usbasp_328": (_T("ATmega328P через USBasp"), "atmega328p", "usbasp", 0, False),
    "usbasp_t85": (_T("ATtiny85 через USBasp"), "attiny85", "usbasp", 0, False),
    "usbasp_t13": (_T("ATtiny13 через USBasp"), "attiny13", "usbasp", 0, False),
    "isp_328": (_T("ATmega328P через Arduino as ISP"), "atmega328p", "stk500v1", 19200, False),
    "updi": ("ATtiny 0/1/2-series, AVR-DA/DB (SerialUPDI)", "attiny1614", "serialupdi", 230400, False),
}


def avrdude():
    return shutil.which("avrdude")


def base_args(board, port, mcu=None, programmer=None, baud=None):
    _name, b_mcu, b_prog, b_baud, _touch = BOARDS[board]
    args = ["-p", mcu or b_mcu, "-c", programmer or b_prog]
    if (programmer or b_prog) not in ("usbasp", "usbtiny") and port:
        args += ["-P", port]
    if baud or b_baud:
        args += ["-b", str(baud or b_baud)]
    return args


def flash_args(board, port, hexfile, verify=True, erase=False, **kw):
    a = base_args(board, port, **kw)
    if erase:
        a.append("-e")
    if not verify:
        a.append("-V")
    return a + ["-U", f"flash:w:{hexfile}:i"]


def fuses_read_args(board, port, **kw):
    return base_args(board, port, **kw) + ["-U", "lfuse:r:-:h", "-U", "hfuse:r:-:h", "-U", "efuse:r:-:h"]


def parse_fuses(output):
    vals = re.findall(r"^\s*(0x[0-9a-fA-F]{1,2})\s*$", output, re.M)
    return dict(zip(("lfuse", "hfuse", "efuse"), vals))


def parse_progress(line):
    """'Writing | ################ | 100% 0.50s' → (етап, відсоток)."""
    m = re.search(r"(Reading|Writing)\s*\|\s*#*\s*\|\s*(\d+)%", line)
    return (m.group(1), int(m.group(2))) if m else None


def explain(output):
    low = output.lower()
    if "not in sync" in low or "stk500_recv" in low or "stk500_getsync" in low:
        return (_T("Немає зв'язку із загрузчиком: спробуйте іншу плату в списку (старий загрузчик Nano — 57600), "
                "перевірте порт і що інша програма не тримає його"))
    if "device signature" in low and "expected signature" in low:
        return _T("Сигнатура чипа не збігається з вибраним МК — оберіть правильну плату/чип")
    if "cannot set sck period" in low:
        return _T("USBasp зі старою прошивкою — попередження можна ігнорувати")
    if "permission denied" in low or "insufficient permissions" in low:
        return _T("Немає прав на USB-пристрій — згенеруйте udev-правило на сторінці «USB і доступ»")
    if "could not find usb device" in low:
        return _T("Програматор не знайдено — перевірте підключення і udev-правило")
    return ""
