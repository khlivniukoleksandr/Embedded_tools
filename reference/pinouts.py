"""Розпіновки плат: дані + малювання (інтерактивний віджет і статична картинка для статей).

Плата — дві колонки пінів (як DIP), зверху позначка роз'єму USB / антени. Пін: (назва, [функції], примітка).
Категорія функції визначається за префіксом (ADC…, I2C…, SPI… тощо) — від неї колір і фільтр."""
from core.i18n import _T

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QToolTip, QWidget

from core.theme import tok

# ------------------------------------------------------------------ категорії
CATEGORIES = [  # ключ, назва, колір
    ("power", _T("Живлення"), "#ef4444"),
    ("gnd", "GND", "#6b7280"),
    ("adc", "ADC", "#22c55e"),
    ("pwm", "PWM", "#a855f7"),
    ("i2c", "I2C", "#3b82f6"),
    ("spi", "SPI", "#f59e0b"),
    ("uart", "UART", "#ec4899"),
    ("can", "CAN / USB", "#06b6d4"),
    ("debug", "SWD / JTAG", "#14b8a6"),
    ("touch", "Touch / DAC", "#84cc16"),
    ("strap", "Strapping", "#f97316"),
    ("ctrl", _T("Скидання"), "#eab308"),
    ("gpio", "GPIO", "#94a3b8"),
]
CAT_COLOR = {k: c for k, _n, c in CATEGORIES}


def category(func):
    f = func.upper()
    for prefixes, cat in (
            (("ADC", "ANALOG"), "adc"), (("PWM", "TIM"), "pwm"), (("I2C",), "i2c"),
            (("SPI", "VSPI", "HSPI"), "spi"), (("UART", "USART"), "uart"), (("CAN", "USB"), "can"),
            (("SWD", "JT", "NJT", "SWO"), "debug"), (("TOUCH", "DAC"), "touch"), (("STRAP", "IN ONLY"), "strap"),
            (("RESET", "NRST", "RUN"), "ctrl"), (("3.3V", "5V", "VBAT", "VREF"), "power")):
        if f.startswith(prefixes):
            return cat
    return "gpio"


def pin_category(label, funcs):
    lab = label.upper()
    if lab in ("GND", "AGND", "G"):
        return "gnd"
    if lab in ("3V3", "5V", "VIN", "VBUS", "VSYS", "3V3_EN", "ADC_VREF", "AREF", "VB", "3V3(OUT)"):
        return "power"
    if lab in ("EN", "RST", "RUN", "R", "NRST"):
        return "ctrl"
    cats = [category(f) for f in funcs if not f.upper().startswith(("GPIO", "GP"))]
    return cats[0] if cats else "gpio"


# ------------------------------------------------------------------ плати
def _pico_pin(n):
    f = [f"GP{n}"]
    if n % 4 in (0, 1):
        f.append(f"UART{((n // 4) + 1) // 2 % 2} {'TX' if n % 4 == 0 else 'RX'}")
    f.append(f"I2C{(n // 2) % 2} {'SDA' if n % 2 == 0 else 'SCL'}")
    spi = 0 if (n < 8 or 16 <= n < 24) else 1
    f.append(f"SPI{spi} {('RX', 'CSn', 'SCK', 'TX')[n % 4]}")
    f.append(f"PWM{(n >> 1) & 7}{'AB'[n & 1]}")
    if n in (26, 27, 28):
        f.insert(1, f"ADC{n - 26}")
    return (f"GP{n}", f, "")


def _pico_side(items):
    return [_pico_pin(int(x[2:])) if isinstance(x, str) and x.startswith("GP") else x for x in items]


BOARDS = {
    "esp32-devkit": {
        "name": "ESP32 DevKit V1 (30 pin)",
        "top": _T("📶 антена"),
        "bottom": "USB",
        "note": _T("Логіка 3,3 В, не толерантна до 5 В. ШІМ (LEDC) — на будь-якому виході. ADC2 не працює з увімкненим Wi-Fi. "
                "GPIO6…11 зайняті flash і на гребінку не виведені."),
        "left": [
            ("EN", ["RESET"], _T("Скидання, активний низький рівень (кнопка EN).")),
            ("VP", ["GPIO36", "ADC1_0", "IN ONLY"], _T("Лише вхід, без підтяжок.")),
            ("VN", ["GPIO39", "ADC1_3", "IN ONLY"], _T("Лише вхід, без підтяжок.")),
            ("D34", ["GPIO34", "ADC1_6", "IN ONLY"], _T("Лише вхід, без підтяжок.")),
            ("D35", ["GPIO35", "ADC1_7", "IN ONLY"], _T("Лише вхід, без підтяжок.")),
            ("D32", ["GPIO32", "ADC1_4", "TOUCH9"], ""),
            ("D33", ["GPIO33", "ADC1_5", "TOUCH8"], ""),
            ("D25", ["GPIO25", "ADC2_8", "DAC1"], ""),
            ("D26", ["GPIO26", "ADC2_9", "DAC2"], ""),
            ("D27", ["GPIO27", "ADC2_7", "TOUCH7"], ""),
            ("D14", ["GPIO14", "ADC2_6", "HSPI SCK", "TOUCH6"], _T("Під час старту видає ШІМ-сигнал.")),
            ("D12", ["GPIO12", "ADC2_5", "HSPI MISO", "STRAP"],
             _T("MTDI: високий рівень при старті → flash 1,8 В, плата не стартує.")),
            ("D13", ["GPIO13", "ADC2_4", "HSPI MOSI", "TOUCH4"], ""),
            ("GND", [], ""),
            ("VIN", ["5V IN"], _T("Вхід 5 В (паралельно з USB через діод).")),
        ],
        "right": [
            ("D23", ["GPIO23", "VSPI MOSI"], ""),
            ("D22", ["GPIO22", "I2C SCL"], _T("Типовий SCL у Arduino.")),
            ("TX0", ["GPIO1", "UART0 TX"], _T("Консоль і прошивка — не займайте.")),
            ("RX0", ["GPIO3", "UART0 RX"], _T("Консоль і прошивка — не займайте.")),
            ("D21", ["GPIO21", "I2C SDA"], _T("Типовий SDA у Arduino.")),
            ("D19", ["GPIO19", "VSPI MISO"], ""),
            ("D18", ["GPIO18", "VSPI SCK"], ""),
            ("D5", ["GPIO5", "VSPI CS", "STRAP"], _T("Strapping (таймінг SDIO), під час старту видає ШІМ.")),
            ("TX2", ["GPIO17", "UART2 TX"], ""),
            ("RX2", ["GPIO16", "UART2 RX"], ""),
            ("D4", ["GPIO4", "ADC2_0", "TOUCH0"], ""),
            ("D2", ["GPIO2", "ADC2_2", "STRAP", "LED"],
             _T("Вбудований світлодіод. Для входу в прошивку має бути низьким або вільним.")),
            ("D15", ["GPIO15", "ADC2_3", "HSPI CS", "STRAP"], _T("MTDO: керує логом ROM при старті.")),
            ("GND", [], ""),
            ("3V3", ["3.3V OUT"], _T("Вихід стабілізатора 3,3 В.")),
        ],
    },
    "pico": {
        "name": "Raspberry Pi Pico / Pico W",
        "top": "USB",
        "bottom": "SWD: SWCLK · GND · SWDIO",
        "numbering": "pico",
        "note": _T("Логіка 3,3 В, не толерантна до 5 В. ШІМ — на кожному GPIO. Вбудований світлодіод — GP25 "
                "(на Pico W — Pin(\"LED\") через Wi-Fi чип)."),
        "left": _pico_side(["GP0", "GP1", ("GND", [], ""), "GP2", "GP3", "GP4", "GP5", ("GND", [], ""), "GP6", "GP7",
                            "GP8", "GP9", ("GND", [], ""), "GP10", "GP11", "GP12", "GP13", ("GND", [], ""), "GP14",
                            "GP15"]),
        "right": _pico_side([
            ("VBUS", ["5V USB"], _T("5 В з USB.")),
            ("VSYS", ["5V IN"], _T("Головний вхід живлення 1,8…5,5 В.")),
            ("GND", [], ""),
            ("3V3_EN", ["3.3V EN"], _T("На GND — вимикає стабілізатор 3,3 В.")),
            ("3V3", ["3.3V OUT"], _T("Вихід 3,3 В, до ~300 мА для периферії.")),
            ("ADC_VREF", ["VREF"], _T("Опорна напруга АЦП.")),
            "GP28", ("AGND", [], _T("Земля АЦП.")), "GP27", "GP26",
            ("RUN", ["RESET"], _T("На GND — скидання.")),
            "GP22", ("GND", [], ""), "GP21", "GP20", "GP19", "GP18", ("GND", [], ""), "GP17", "GP16"]),
    },
    "bluepill": {
        "name": "STM32F103C8 «Blue Pill»",
        "top": "USB",
        "bottom": "SWD: 3V3 · SWDIO (PA13) · SWCLK (PA14) · GND",
        "note": _T("Логіка 3,3 В. Піни FT (більшість, крім PA0…PA7, PB0, PB1, PC13…PC15) витримують 5 В як входи. "
                "PC13 — світлодіод (активний низький), не більше 3 мА."),
        "left": [
            ("GND", [], ""), ("GND", [], ""), ("3V3", ["3.3V"], ""), ("R", ["NRST"], _T("Скидання.")),
            ("B11", ["PB11", "USART3 RX", "I2C2 SDA"], ""), ("B10", ["PB10", "USART3 TX", "I2C2 SCL"], ""),
            ("B1", ["PB1", "ADC9", "TIM3_CH4"], ""), ("B0", ["PB0", "ADC8", "TIM3_CH3"], ""),
            ("A7", ["PA7", "ADC7", "SPI1 MOSI", "TIM3_CH2"], ""), ("A6", ["PA6", "ADC6", "SPI1 MISO", "TIM3_CH1"], ""),
            ("A5", ["PA5", "ADC5", "SPI1 SCK"], ""), ("A4", ["PA4", "ADC4", "SPI1 NSS"], ""),
            ("A3", ["PA3", "ADC3", "USART2 RX", "TIM2_CH4"], ""), ("A2", ["PA2", "ADC2", "USART2 TX", "TIM2_CH3"], ""),
            ("A1", ["PA1", "ADC1", "TIM2_CH2"], ""), ("A0", ["PA0", "ADC0", "TIM2_CH1"], _T("Також WKUP.")),
            ("C15", ["PC15", "OSC32 OUT"], ""), ("C14", ["PC14", "OSC32 IN"], ""),
            ("C13", ["PC13", "LED"], _T("Світлодіод, активний низький; струм до 3 мА.")),
            ("VB", ["VBAT"], _T("Живлення RTC від батарейки.")),
        ],
        "right": [
            ("3V3", ["3.3V"], ""), ("GND", [], ""), ("5V", ["5V IN"], _T("Вхід 5 В на стабілізатор.")),
            ("B9", ["PB9", "TIM4_CH4", "I2C1 SDA (remap)", "CAN TX (remap)"], ""),
            ("B8", ["PB8", "TIM4_CH3", "I2C1 SCL (remap)", "CAN RX (remap)"], ""),
            ("B7", ["PB7", "I2C1 SDA", "TIM4_CH2", "USART1 RX (remap)"], ""),
            ("B6", ["PB6", "I2C1 SCL", "TIM4_CH1", "USART1 TX (remap)"], ""),
            ("B5", ["PB5", "SPI1 MOSI (remap)"], ""),
            ("B4", ["PB4", "NJTRST", "SPI1 MISO (remap)"], _T("Після скидання зайнятий JTAG — звільняється в налаштуваннях AFIO.")),
            ("B3", ["PB3", "JTDO / SWO", "SPI1 SCK (remap)"], _T("Після скидання зайнятий JTAG.")),
            ("A15", ["PA15", "JTDI", "SPI1 NSS (remap)"], _T("Після скидання зайнятий JTAG.")),
            ("A12", ["PA12", "USB D+", "CAN TX"], _T("На платі є підтяжка 1,5 кОм (часто помилкова 10 кОм).")),
            ("A11", ["PA11", "USB D−", "CAN RX"], ""),
            ("A10", ["PA10", "USART1 RX", "TIM1_CH3"], _T("Вбудований загрузчик UART.")),
            ("A9", ["PA9", "USART1 TX", "TIM1_CH2"], _T("Вбудований загрузчик UART.")),
            ("A8", ["PA8", "TIM1_CH1", "MCO"], ""),
            ("B15", ["PB15", "SPI2 MOSI"], ""), ("B14", ["PB14", "SPI2 MISO"], ""),
            ("B13", ["PB13", "SPI2 SCK"], ""), ("B12", ["PB12", "SPI2 NSS"], ""),
        ],
    },
    "arduino-nano": {
        "name": "Arduino Nano (ATmega328P)",
        "top": "USB",
        "bottom": "ICSP",
        "note": _T("Логіка 5 В. ШІМ — D3, D5, D6, D9, D10, D11. A6 і A7 — лише аналогові входи. "
                "D0/D1 зайняті USB-UART мостом під час прошивки."),
        "left": [
            ("D13", ["SPI SCK", "LED"], _T("Вбудований світлодіод.")), ("3V3", ["3.3V OUT"], _T("Від USB-моста, до ~50 мА.")),
            ("AREF", ["VREF"], _T("Опорна напруга АЦП.")),
            ("A0", ["ADC0"], ""), ("A1", ["ADC1"], ""), ("A2", ["ADC2"], ""), ("A3", ["ADC3"], ""),
            ("A4", ["ADC4", "I2C SDA"], ""), ("A5", ["ADC5", "I2C SCL"], ""),
            ("A6", ["ANALOG ONLY"], _T("Лише аналоговий вхід.")), ("A7", ["ANALOG ONLY"], _T("Лише аналоговий вхід.")),
            ("5V", ["5V"], ""), ("RST", ["RESET"], ""), ("GND", [], ""), ("VIN", ["5V IN"], _T("Вхід 7…12 В на стабілізатор.")),
        ],
        "right": [
            ("D12", ["SPI MISO"], ""), ("D11", ["SPI MOSI", "PWM"], ""), ("D10", ["SPI SS", "PWM"], ""),
            ("D9", ["PWM"], ""), ("D8", [], ""), ("D7", [], ""), ("D6", ["PWM"], ""), ("D5", ["PWM"], ""),
            ("D4", [], ""), ("D3", ["PWM", "INT1"], ""), ("D2", ["INT0"], ""), ("GND", [], ""), ("RST", ["RESET"], ""),
            ("RX0", ["UART RX"], _T("D0, зайнятий USB-мостом.")), ("TX1", ["UART TX"], _T("D1, зайнятий USB-мостом.")),
        ],
    },
    "rpi-40": {
        "name": _T("Raspberry Pi — 40-пінова гребінка"),
        "top": _T("SD-карта / край плати"),
        "bottom": "USB / Ethernet",
        "numbering": "pi",
        "note": _T("Усі GPIO — 3,3 В, не толерантні до 5 В, до ~16 мА на пін. Ліва колонка — непарні піни (1 біля "
                "квадратного паду), права — парні."),
        "left": [
            ("3V3", ["3.3V"], ""), ("GPIO2", ["I2C1 SDA"], _T("Має підтяжку 1,8 кОм на платі.")),
            ("GPIO3", ["I2C1 SCL"], _T("Має підтяжку 1,8 кОм на платі.")), ("GPIO4", ["GPCLK0", "1-Wire"], ""),
            ("GND", [], ""), ("GPIO17", [], ""), ("GPIO27", [], ""), ("GPIO22", [], ""), ("3V3", ["3.3V"], ""),
            ("GPIO10", ["SPI0 MOSI"], ""), ("GPIO9", ["SPI0 MISO"], ""), ("GPIO11", ["SPI0 SCLK"], ""),
            ("GND", [], ""), ("GPIO0", ["ID_SD"], _T("EEPROM HAT — не займайте.")), ("GPIO5", [], ""), ("GPIO6", [], ""),
            ("GPIO13", ["PWM1"], ""), ("GPIO19", ["PWM1", "SPI1 MISO", "PCM FS"], ""), ("GPIO26", [], ""),
            ("GND", [], ""),
        ],
        "right": [
            ("5V", ["5V"], _T("Напряму від блока живлення.")), ("5V", ["5V"], ""), ("GND", [], ""),
            ("GPIO14", ["UART TX"], _T("Консоль (enable_uart=1).")), ("GPIO15", ["UART RX"], ""),
            ("GPIO18", ["PWM0", "PCM CLK"], ""), ("GND", [], ""), ("GPIO23", [], ""), ("GPIO24", [], ""),
            ("GND", [], ""), ("GPIO25", [], ""), ("GPIO8", ["SPI0 CE0"], ""), ("GPIO7", ["SPI0 CE1"], ""),
            ("GPIO1", ["ID_SC"], _T("EEPROM HAT — не займайте.")), ("GND", [], ""), ("GPIO12", ["PWM0"], ""),
            ("GND", [], ""), ("GPIO16", ["SPI1 CE2"], ""), ("GPIO20", ["SPI1 MOSI", "PCM DIN"], ""),
            ("GPIO21", ["SPI1 SCLK", "PCM DOUT"], ""),
        ],
    },
}


def board_name(bid):
    b = BOARDS.get(bid)
    return _T(b["name"]) if b else bid


def pin_number(board, side, i):
    num = board.get("numbering")
    if num == "pi":
        return 2 * i + (1 if side == "left" else 2)
    if num == "pico":
        return i + 1 if side == "left" else 40 - i
    return None


def matches(label, funcs, cats):
    if not cats:
        return True
    return pin_category(label, funcs) in cats or any(category(f) in cats for f in funcs)


def tooltip(board, side, i):
    label, funcs, note = board[side][i]
    n = pin_number(board, side, i)
    head = f"<b>{label}</b>" + (f" &nbsp;<span style='color:gray'>{_T('пін')} {n}</span>" if n else "")
    chips = "<br>".join(f"<span style='color:{CAT_COLOR[category(f)]}'>■</span> {f}" for f in funcs)
    return head + ("<br>" + chips if chips else "") + (f"<br><i>{_T(note)}</i>" if note else "")


# ------------------------------------------------------------------ малювання
ROW_H = 24
BOARD_W = 132
LABEL_W = 64
CHIP_GAP = 4


class _Painter:
    """Спільне малювання для віджета й картинки. Повертає прямокутники пінів для наведення."""

    def __init__(self, board, dark, max_chips=4, cats=None, hover=None):
        self.b, self.dark, self.max_chips, self.cats, self.hover = board, dark, max_chips, cats or set(), hover
        self.font = QFont()
        self.font.setPointSizeF(8.5)
        self.bold = QFont(self.font)
        self.bold.setBold(True)
        self.fm = QFontMetrics(self.font)

    def chip_w(self, text):
        return self.fm.horizontalAdvance(text) + 10

    def side_width(self):
        w = 0
        for side in ("left", "right"):
            for label, funcs, _n in self.b[side]:
                fs = [f for f in funcs if f not in (label, "P" + label)][:self.max_chips]
                w = max(w, sum(self.chip_w(f) + CHIP_GAP for f in fs))
        return LABEL_W + 10 + w + 10

    def size(self):
        rows = max(len(self.b["left"]), len(self.b["right"]))
        return int(2 * self.side_width() + BOARD_W), int(rows * ROW_H + 136)

    def paint(self, p):
        W, H = self.size()
        sw = self.side_width()
        rows = max(len(self.b["left"]), len(self.b["right"]))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = tok(self.dark)
        fg, muted = QColor(k["text"]), QColor(k["text_secondary"])
        # плата
        bx, by = sw, 34
        board = QRectF(bx, by, BOARD_W, rows * ROW_H + 24)
        p.setPen(QPen(QColor("#0b3d2e" if self.dark else "#14532d"), 1.5))
        p.setBrush(QColor("#0f5132" if self.dark else "#1f6f43"))
        p.drawRoundedRect(board, 10, 10)
        # роз'єм зверху
        p.setBrush(QColor("#c0c4cc"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bx + BOARD_W / 2 - 22, by - 10, 44, 18), 3, 3)
        p.setFont(self.bold)
        p.setPen(muted)
        p.drawText(QRectF(0, 0, W, 24), Qt.AlignmentFlag.AlignCenter, _T(self.b.get("top", "")))
        p.drawText(QRectF(0, board.bottom() + 6, W, 20), Qt.AlignmentFlag.AlignCenter, _T(self.b.get("bottom", "")))
        p.setPen(QColor(255, 255, 255, 150))
        p.save()
        p.translate(board.center())
        p.rotate(-90)
        p.drawText(QRectF(-board.height() / 2, -12, board.height(), 24), Qt.AlignmentFlag.AlignCenter,
                   _T(self.b["name"]))
        p.restore()
        rects = []
        for side in ("left", "right"):
            for i, (label, funcs, _note) in enumerate(self.b[side]):
                y = by + 12 + i * ROW_H
                on = matches(label, funcs, self.cats)
                hov = self.hover == (side, i)
                p.setOpacity(1.0 if on else 0.22)
                pc = QColor(CAT_COLOR[pin_category(label, funcs)])
                # пад
                px = bx + 8 if side == "left" else bx + BOARD_W - 22
                p.setPen(QPen(QColor("#d4af37"), 1.5))
                p.setBrush(QColor("#1b1b1b"))
                p.drawEllipse(QRectF(px, y + 5, 14, 14))
                n = pin_number(self.b, side, i)
                if n:
                    p.setFont(self.font)
                    p.setPen(QColor(255, 255, 255, 170))
                    nx = px + 18 if side == "left" else px - 22
                    p.drawText(QRectF(nx, y, 20, ROW_H), Qt.AlignmentFlag.AlignVCenter |
                               (Qt.AlignmentFlag.AlignLeft if side == "left" else Qt.AlignmentFlag.AlignRight), str(n))
                # назва піна
                lx = bx - LABEL_W - 8 if side == "left" else bx + BOARD_W + 8
                lr = QRectF(lx, y + 3, LABEL_W, ROW_H - 6)
                p.setPen(QPen(QColor("white") if hov else pc, 2 if hov else 1.2))
                if hov:
                    bg, tc = pc, QColor("white")
                elif self.dark:
                    bg, tc = pc.darker(260), QColor("white")
                else:
                    bg, tc = QColor(pc).lighter(185), QColor("#111827")
                p.setBrush(bg)
                p.drawRoundedRect(lr, 4, 4)
                p.setFont(self.bold)
                p.setPen(tc)
                p.drawText(lr, Qt.AlignmentFlag.AlignCenter, label)
                # лінія від назви до пада
                p.setPen(QPen(muted, 1))
                if side == "left":
                    p.drawLine(QPointF(lr.right(), y + ROW_H / 2), QPointF(px, y + ROW_H / 2))
                else:
                    p.drawLine(QPointF(px + 14, y + ROW_H / 2), QPointF(lr.left(), y + ROW_H / 2))
                # функції
                fs = [f for f in funcs if f not in (label, "P" + label)][:self.max_chips]
                p.setFont(self.font)
                x = lr.left() - 6 if side == "left" else lr.right() + 6
                for f in fs:
                    cw = self.chip_w(f)
                    cr = QRectF(x - cw if side == "left" else x, y + 4, cw, ROW_H - 8)
                    col = QColor(CAT_COLOR[category(f)])
                    path = QPainterPath()
                    path.addRoundedRect(cr, 7, 7)
                    p.fillPath(path, col)
                    p.setPen(QColor("white"))
                    p.drawText(cr, Qt.AlignmentFlag.AlignCenter, f)
                    x = x - cw - CHIP_GAP if side == "left" else x + cw + CHIP_GAP
                left, right = (x, px + 14) if side == "left" else (px, x)
                rects.append(((side, i), QRectF(left, y, right - left, ROW_H)))
        p.setOpacity(1.0)
        # легенда
        p.setFont(self.font)
        x, y = 10.0, H - 50
        for key, name, col in CATEGORIES:
            t = _T(name)
            cw = self.chip_w(t)
            if x + cw > W - 10:
                x, y = 10.0, y + 24
            r = QRectF(x, y, cw, 18)
            p.setOpacity(1.0 if (not self.cats or key in self.cats) else 0.3)
            path = QPainterPath()
            path.addRoundedRect(r, 7, 7)
            p.fillPath(path, QColor(col))
            p.setPen(QColor("white"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
            x += cw + 6
        p.setOpacity(1.0)
        return rects


def render_image(bid, dark=True, max_width=820):
    """Статична картинка для статті (QImage) або None."""
    b = BOARDS.get(bid)
    if not b:
        return None
    pt = _Painter(b, dark, max_chips=3)
    w, h = pt.size()
    img = QImage(w * 2, h * 2, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img)
    p.scale(2, 2)
    pt.paint(p)
    p.end()
    img.setDevicePixelRatio(2.0)
    if w > max_width:
        img = img.scaledToWidth(max_width * 2, Qt.TransformationMode.SmoothTransformation)
        img.setDevicePixelRatio(2.0)
    return img


class PinoutWidget(QWidget):
    """Інтерактивна розпіновка: наведення — підказка з усіма функціями, фільтр за категоріями."""
    pin_hovered = pyqtSignal(str)

    def __init__(self, bid="esp32-devkit", dark=True, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.dark = dark
        self.cats = set()
        self.hover = None
        self._rects = []
        self.set_board(bid)

    def set_board(self, bid):
        self.bid = bid
        self.board = BOARDS[bid]
        self.hover = None
        w, h = _Painter(self.board, self.dark).size()
        self.setMinimumSize(w, h)
        self.update()

    def set_filter(self, cats):
        self.cats = set(cats)
        self.update()

    def set_dark(self, dark):
        self.dark = dark
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        w, _h = _Painter(self.board, self.dark).size()
        p.translate(max(0, (self.width() - w) / 2), 0)
        self._offset = max(0, (self.width() - w) / 2)
        self._rects = _Painter(self.board, self.dark, cats=self.cats, hover=self.hover).paint(p)
        p.end()

    def mouseMoveEvent(self, e):
        pos = e.position() - QPointF(getattr(self, "_offset", 0), 0)
        hit = next((key for key, r in self._rects if r.contains(pos)), None)
        if hit != self.hover:
            self.hover = hit
            self.update()
        if hit:
            QToolTip.showText(e.globalPosition().toPoint(), tooltip(self.board, *hit), self)
            self.pin_hovered.emit(self.board[hit[0]][hit[1]][0])
        else:
            QToolTip.hideText()

    def leaveEvent(self, e):
        self.hover = None
        self.update()
