"""Єдина карта розділів: групи навігації, Fluent-іконки, кольори бейджів. Використовують бокова панель, головний
екран і заголовки сторінок — щоб іконка розділу всюди була однаковою."""
from core.i18n import _T
from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from qfluentwidgets import FluentIcon as F

# (група, [(ключ, іконка, назва, опис, колір бейджа)])
SECTIONS = [
    ("", [
        ("home", F.HOME, _T("Головна"), "", "#64748b"),
    ]),
    (_T("Зв'язок"), [
        ("ssh", F.COMMAND_PROMPT, "SSH & SFTP",
         _T("Термінали, файли, сервіси systemd, GPIO, моніторинг груп пристроїв і метрики"), "#0ea5e9"),
        ("serial", F.CONNECT, _T("Serial-монітор"),
         _T("UART: термінал Text/HEX, графіки, пакети з CRC, тригери, скрипти-автотести, кілька портів, запис"), "#14b8a6"),
        ("ros2", F.GAME, "ROS 2",
         _T("Робот і карта з цілями Nav2, граф, теми й графіки, actions, lifecycle, launch, rosbag, micro-ROS, міст із Serial"),
         "#22d3ee"),
        ("drones", F.AIRPLANE, _T("Дрони"),
         _T("MAVLink-станція (ArduPilot/PX4), Betaflight/INAV CLI, ELRS, DroneCAN, логи польотів, SITL, PX4 ↔ ROS 2"),
         "#e11d48"),
        ("iot", F.IOT, _T("IoT і мережа"),
         _T("MQTT і брокер, BLE, mDNS; пристрої в мережі, сканер портів, ping із графіком, трасування, Wake-on-LAN"),
         "#8b5cf6"),
    ]),
    (_T("Прошивка"), [
        ("esp32", F.WIFI, "ESP32 / ESP8266",
         _T("Чип і flash, прошивка з build/, розділи, NVS, eFuse, core dump"), "#f59e0b"),
        ("stm32", F.EMBED, "STM32",
         _T("UART-загрузчик без утиліт, ST-Link (SWD), USB DFU, верифікація, зняття захисту"), "#3b82f6"),
        ("mcu", F.TILES, _T("Інші МК"),
         _T("RP2040/RP2350 (UF2, picotool), AVR/Arduino, Zephyr/nRF (MCUmgr), ESP OTA по Wi-Fi"), "#ec4899"),
        ("linux", F.LEAF, _T("Linux-плати"),
         _T("Luckfox Pico: підключення USB-кабелем без драйверів, перше налаштування, SSH, піни, мережа, прошивка"),
         "#f97316"),
    ]),
    (_T("Залізо"), [
        ("debug", F.CODE, _T("Налагодження"),
         _T("ST-Link / CMSIS-DAP / J-Link: RTT-консоль, регістри з SVD, живі змінні з ELF, SWO"), "#ef4444"),
        ("buses", F.LINK, _T("Шини й адаптери"),
         _T("I2C/SPI через FT232H, Bus Pirate, CH341A; SPI-flash (flashrom); логічний аналізатор"), "#22c55e"),
        ("usb", F.FINGERPRINT, _T("USB і доступ"),
         _T("Підключені USB-пристрої, драйвери, права на порти, хто тримає порт, udev-правила"), "#06b6d4"),
        ("cameras", F.CAMERA, _T("Камери"),
         _T("ESP32-CAM, Raspberry Pi по SSH, USB, RTSP/ONVIF: перегляд 2×2, знімки, запис, налаштування сенсора"),
         "#f43f5e"),
    ]),
    (_T("Розробка"), [
        ("build", F.DEVELOPER_TOOLS, _T("Збірка"),
         _T("PlatformIO / ESP-IDF / CMake / Make: зібрати → прошити → монітор, помилки, розмір"), "#f97316"),
        ("boards", F.LAYOUT, _T("Конструктор плат"),
         _T("Проєкти підключень: плата, датчики, дроти між пінами, перевірка помилок, pins.h"), "#a855f7"),
        ("sim", F.ROBOT, _T("Симулятор пристроїв"),
         _T("Віртуальні GPS, ELRS/CRSF, MAVLink, MSP, Modbus, CAN, свій протокол — без заліза"), "#84cc16"),
        ("tools", F.APPLICATION, _T("Інструменти"),
         _T("CRC, 22 калькулятори схем, C-структури, кодування кадрів, таблиці, розмір прошивки"), "#eab308"),
        ("reference", F.LIBRARY, _T("Довідник"),
         _T("Шпаргалки: UART, I2C-адреси, SPI, CAN, ESP32, STM32, Raspberry Pi; команди з вставкою в термінал, нотатки"),
         "#10b981"),
    ]),
]

BY_KEY = {k: (icon, title, desc, color) for _g, items in SECTIONS for k, icon, title, desc, color in items}

# емодзі, якими сторінки викликають PageHeader → ключ розділу
EMOJI_TO_KEY = {"🖥": "ssh", "📟": "serial", "⚡": "esp32", "🔷": "stm32", "🧷": "mcu", "🛠": "build", "🐞": "debug",
                "🧵": "buses", "🔌": "usb", "🧩": "boards", "🧪": "sim", "🧮": "tools", "📡": "iot",
                "📷": "cameras", "🐧": "linux", "📚": "reference",
                "🐢": "ros2", "🚁": "drones"}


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
