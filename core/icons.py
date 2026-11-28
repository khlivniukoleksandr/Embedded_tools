"""Єдина карта розділів: групи навігації, Fluent-іконки, кольори бейджів. Використовують бокова панель, головний
екран і заголовки сторінок — щоб іконка розділу всюди була однаковою."""
from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from qfluentwidgets import FluentIcon as F

# (група, [(ключ, іконка, назва, опис, колір бейджа)])
SECTIONS = [
    ("", [
        ("home", F.HOME, "Головна", "", "#64748b"),
    ]),
    ("Зв'язок", [
        ("ssh", F.COMMAND_PROMPT, "SSH & SFTP",
         "Термінали, файли, сервіси systemd, GPIO, моніторинг груп пристроїв і метрики", "#0ea5e9"),
        ("serial", F.CONNECT, "Serial-монітор",
         "UART: термінал Text/HEX, живі графіки, пакети з перевіркою CRC, макроси", "#14b8a6"),
        ("iot", F.IOT, "IoT і мережа",
         "MQTT-клієнт і локальний брокер, графіки значень, BLE-сканер і GATT, mDNS-пошук", "#8b5cf6"),
    ]),
    ("Прошивка", [
        ("esp32", F.WIFI, "ESP32 / ESP8266",
         "Чип і flash, прошивка з build/, розділи, NVS, eFuse, core dump", "#f59e0b"),
        ("stm32", F.EMBED, "STM32",
         "UART-загрузчик без утиліт, ST-Link (SWD), USB DFU, верифікація, зняття захисту", "#3b82f6"),
        ("mcu", F.TILES, "Інші МК",
         "RP2040/RP2350 (UF2, picotool), AVR/Arduino, Zephyr/nRF (MCUmgr), ESP OTA по Wi-Fi", "#ec4899"),
    ]),
    ("Залізо", [
        ("debug", F.CODE, "Налагодження",
         "ST-Link / CMSIS-DAP / J-Link: RTT-консоль, регістри з SVD, живі змінні з ELF, SWO", "#ef4444"),
        ("buses", F.LINK, "Шини й адаптери",
         "I2C/SPI через FT232H, Bus Pirate, CH341A; SPI-flash (flashrom); логічний аналізатор", "#22c55e"),
        ("usb", F.FINGERPRINT, "USB і доступ",
         "Підключені USB-пристрої, драйвери, права на порти, хто тримає порт, udev-правила", "#06b6d4"),
    ]),
    ("Розробка", [
        ("build", F.DEVELOPER_TOOLS, "Збірка",
         "PlatformIO / ESP-IDF / CMake / Make: зібрати → прошити → монітор, помилки, розмір", "#f97316"),
        ("boards", F.LAYOUT, "Конструктор плат",
         "Проєкти підключень: плата, датчики, дроти між пінами, перевірка помилок, pins.h", "#a855f7"),
        ("sim", F.ROBOT, "Симулятор пристроїв",
         "Віртуальні GPS, ELRS/CRSF, MAVLink, MSP, Modbus, CAN, свій протокол — без заліза", "#84cc16"),
        ("tools", F.APPLICATION, "Інструменти",
         "CRC, 22 калькулятори схем, C-структури, кодування кадрів, таблиці, розмір прошивки", "#eab308"),
    ]),
]

BY_KEY = {k: (icon, title, desc, color) for _g, items in SECTIONS for k, icon, title, desc, color in items}

# емодзі, якими сторінки викликають PageHeader → ключ розділу
EMOJI_TO_KEY = {"🖥": "ssh", "📟": "serial", "⚡": "esp32", "🔷": "stm32", "🧷": "mcu", "🛠": "build", "🐞": "debug",
                "🧵": "buses", "🔌": "usb", "🧩": "boards", "🧪": "sim", "🧮": "tools", "📡": "iot"}


def icon(key, color=None):
    ic = BY_KEY.get(key)
    if not ic:
        return QIcon()
    return ic[0].icon(color=QColor(color) if color else None)


def badge_pixmap(key, size=40, dark=True):
    """Квадратний бейдж: тонований фон кольору розділу + іконка того ж кольору."""
    _ic, _t, _d, color = BY_KEY.get(key, (F.APPLICATION, "", "", "#64748b"))
    dpr = 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(color)
    bg = QColor(c)
    bg.setAlphaF(0.18 if dark else 0.14)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    pad = size * 0.24
    BY_KEY.get(key, (F.APPLICATION,))[0].icon(color=c).paint(p, int(pad), int(pad), int(size - 2 * pad),
                                                            int(size - 2 * pad))
    p.end()
    return pm
