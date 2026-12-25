"""Оформлення й навчання конструктора: права панель з розділами, покрокова екскурсія інтерфейсом,
довідка з прийомами і навчальний проєкт-приклад."""
from core.i18n import _T, _TF
import uuid

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QStackedWidget, QTabWidget, QTextBrowser,
                             QVBoxLayout, QWidget)
from qfluentwidgets import FluentIcon as FIF, PrimaryPushButton, PushButton, SegmentedWidget

from core.app_settings import settings
from core.theme import FONT_PX, RADIUS, SPACE, color, qcolor
from core.ui import EmptyState as BaseEmptyState
from . import library, model

# кольори «червоний / жовтий кант» у текстах довідки й екскурсії (частина перекладних рядків) → токени теми
_HTML_COLORS = {"#ef4444": "danger", "#f59e0b": "warning"}


def themed_html(text):
    """Підставити в HTML довідки кольори поточної теми замість зашитих у перекладний текст."""
    for literal, name in _HTML_COLORS.items():
        text = text.replace(literal, color(name))
    return text


# ================================ права панель ================================
class SidePanel(QWidget):
    """Чотири розділи (сегменти) замість семи вкладок; «Аналіз» містить розпіновку, живлення й перевірку."""

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.seg = SegmentedWidget()
        lay.addWidget(self.seg)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.pages = {}
        self.titles = {}
        self.analysis = QTabWidget()
        self.analysis.setDocumentMode(True)

    def add_page(self, key, text, w):
        self.pages[key] = w
        self.titles[key] = text
        self.stack.addWidget(w)
        self.seg.addItem(routeKey=key, text=text, onClick=lambda *_, k=key: self.show_page(k))
        if len(self.pages) == 1:
            self.seg.setCurrentItem(key)

    def add_analysis(self, w, text, icon=None):
        if icon is None:
            return self.analysis.addTab(w, text)
        return self.analysis.addTab(w, icon.icon(), text)

    def show_page(self, key):
        w = self.pages[key]
        self.stack.setCurrentWidget(w)
        if self.seg.currentRouteKey() != key:
            self.seg.setCurrentItem(key)

    def setCurrentWidget(self, w):
        for k, pw in self.pages.items():
            if pw is w:
                self.show_page(k)
                return
        i = self.analysis.indexOf(w)
        if i >= 0:
            self.show_page("analysis")
            self.analysis.setCurrentIndex(i)

    def set_title(self, key, text):
        it = self.seg.items.get(key)
        if it:
            it.setText(text)
            it.adjustSize()

    def current_key(self):
        return self.seg.currentRouteKey()


# ================================ екскурсія ================================
class Tour(QWidget):
    """Покрокова підказка поверх сторінки: затемнення з «вікном» навколо елемента + картка з поясненням."""
    finished = pyqtSignal()

    def __init__(self, host, steps):
        super().__init__(host)
        self.host = host
        self.steps = steps
        self.i = 0
        self.hole = QRect()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # екскурсія живе кілька секунд — кольори теми беруться один раз при створенні
        self.card = QFrame(self)
        self.card.setObjectName("tourCard")
        self.card.setStyleSheet(
            f"#tourCard {{ background: {color('elevated')}; border: 2px solid {color('accent')};"
            f" border-radius: {RADIUS['xl']}px; }}"
            f"#tourCard QLabel {{ color: {color('text')}; background: transparent; border: none; }}")
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(SPACE["xl"] - 6, SPACE["lg"], SPACE["xl"] - 6, SPACE["lg"])
        cl.setSpacing(SPACE["sm"])
        self.counter = QLabel()
        self.counter.setStyleSheet(f"color: {color('accent_text')}; font-size: {FONT_PX['caption']}px;"
                                   f" font-weight: 600; letter-spacing: 0.5px;")
        cl.addWidget(self.counter)
        self.title = QLabel()
        self.title.setStyleSheet(f"font-size: {FONT_PX['subtitle']}px; font-weight: 700;")
        self.title.setWordWrap(True)
        cl.addWidget(self.title)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setStyleSheet(f"font-size: {FONT_PX['body']}px; line-height: 140%;")
        cl.addWidget(self.text)
        r = QHBoxLayout()
        self.btn_skip = PushButton(_T("Пропустити"))
        self.btn_skip.clicked.connect(self.close_tour)
        r.addWidget(self.btn_skip)
        r.addStretch(1)
        self.btn_back = PushButton(_T("← Назад"))
        self.btn_back.clicked.connect(lambda: self.go(self.i - 1))
        r.addWidget(self.btn_back)
        self.btn_next = PrimaryPushButton(_T("Далі →"))
        self.btn_next.clicked.connect(self._next)
        r.addWidget(self.btn_next)
        cl.addLayout(r)
        host.installEventFilter(self)

    def start(self):
        self.setGeometry(self.host.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.go(0)

    def eventFilter(self, obj, e):
        if obj is self.host and e.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.host.rect())
            self._place()
        return False

    def _next(self):
        if self.i >= len(self.steps) - 1:
            self.close_tour()
        else:
            self.go(self.i + 1)

    def go(self, i):
        self.i = max(0, min(len(self.steps) - 1, i))
        st = self.steps[self.i]
        if st.get("before"):
            st["before"]()
        self.counter.setText(_TF('Крок {0} / {1}', self.i + 1, len(self.steps)))
        self.title.setText(st["title"])
        self.text.setText(themed_html(st["text"]))
        self.btn_back.setEnabled(self.i > 0)
        self.btn_next.setText(_T("Готово ✓") if self.i == len(self.steps) - 1 else _T("Далі →"))
        self._place()

    def _place(self):
        st = self.steps[self.i]
        t = st.get("target")
        w = t() if callable(t) else t
        if w is not None and w.isVisible():
            tl = w.mapTo(self.host, QPoint(0, 0))
            self.hole = QRect(tl, w.size()).adjusted(-6, -6, 6, 6).intersected(self.rect().adjusted(4, 4, -4, -4))
        else:
            self.hole = QRect()
        cw = 400
        self.card.setFixedWidth(cw)
        self.card.adjustSize()
        ch = self.card.sizeHint().height()
        R = self.rect()
        h = self.hole
        if h.isNull():
            pos = QPoint((R.width() - cw) // 2, (R.height() - ch) // 2)
        elif R.right() - h.right() > cw + 24:
            pos = QPoint(h.right() + 16, h.top())
        elif h.left() > cw + 24:
            pos = QPoint(h.left() - cw - 16, h.top())
        elif R.bottom() - h.bottom() > ch + 24:
            pos = QPoint(h.left(), h.bottom() + 16)
        elif h.top() > ch + 24:
            pos = QPoint(h.left(), h.top() - ch - 16)
        else:   # великий елемент — картка всередині, ближче до низу
            pos = QPoint(h.left() + (h.width() - cw) // 2, h.bottom() - ch - 24)
        pos.setX(max(12, min(R.width() - cw - 12, pos.x())))
        pos.setY(max(12, min(R.height() - ch - 12, pos.y())))
        self.card.move(pos)
        self.card.raise_()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRect(QRectF(self.rect()))
        if not self.hole.isNull():
            hp = QPainterPath()
            hp.addRoundedRect(QRectF(self.hole), 10, 10)
            path = path.subtracted(hp)
        p.fillPath(path, QColor(0, 0, 0, 150))
        if not self.hole.isNull():
            p.setPen(QPen(qcolor("accent"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.hole), 10, 10)

    def mousePressEvent(self, e):
        e.accept()

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.close_tour()
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._next()
        elif k == Qt.Key.Key_Left:
            self.go(self.i - 1)

    def close_tour(self):
        self.host.removeEventFilter(self)
        settings.put(board_tour_done=True)
        self.hide()
        self.finished.emit()
        self.deleteLater()


# ================================ довідка ================================
HELP_HTML = _T("""
<h2>Конструктор плат — шпаргалка</h2>
<h3>🧱 Як зібрати схему</h3>
<ol>
<li><b>Проєкт</b> — «＋ Новий проєкт», одразу оберіть плату (ESP32, STM32, Arduino…). Зберігається автоматично.</li>
<li><b>Компоненти</b> — розділ «📚 Бібліотека»: перетягніть на полотно або двічі клікніть. Пошук: «BME», «реле», «LoRa».</li>
<li><b>Дроти</b> — клік по піну, потім клік по іншому піну. Esc — скасувати.</li>
<li><b>Параметри</b> — виділіть компонент → «✏ Властивості»: підпис, колір LED, резистор, ємність батареї, мітки пінів.</li>
<li><b>Перевірка</b> — «🔎 Аналіз → Перевірка»: конфлікти пінів, strap-піни, 5 В на 3.3 В вході, адреси I2C, перевантаження живлення. Клік по рядку — показати на схемі.</li>
</ol>
<h3>🖱 Миша і клавіші</h3>
<table cellpadding="3">
<tr><td><b>Клік по піну → клік по піну</b></td><td>дріт</td></tr>
<tr><td><b>Подвійний клік</b> по компоненту / дроту</td><td>властивості / колір і підпис дроту</td></tr>
<tr><td><b>Колесо</b></td><td>масштаб</td></tr>
<tr><td><b>Середня кнопка</b> або <b>Shift + перетягування</b></td><td>рух полотна</td></tr>
<tr><td><b>Delete</b></td><td>видалити виділене</td></tr>
<tr><td><b>Ctrl+Z / Ctrl+Y</b></td><td>скасувати / повторити</td></tr>
<tr><td><b>Ctrl+0</b></td><td>вписати все</td></tr>
<tr><td><b>Ctrl+S</b></td><td>зберегти зараз (і так зберігається само)</td></tr>
<tr><td><b>Esc</b></td><td>скасувати дріт</td></tr>
</table>
<h3>🧭 Що де</h3>
<ul>
<li><b>📌 Розпіновка</b> — таблиця всіх пінів МК, куди підключено; кнопки pins.h / Markdown.</li>
<li><b>⚡ Живлення</b> — струм на кожній шині, запас перетворювачів, час роботи від батареї.</li>
<li><b>🧾 Код</b> — заготовка прошивки (Arduino, ESP-IDF, MicroPython) з вашої розпіновки.</li>
<li><b>🔗 Залізо</b> — порт і файл прошивки проєкту: прошити й відкрити монітор одним кліком.</li>
<li><b>▶ Симуляція</b> — запустити прошивку в емуляторі (STM32 — Renode, ESP32 — QEMU) і побачити рівні пінів і світлодіоди на схемі.</li>
<li><b>📁 Файл</b> — імпорт розпіновки з CubeMX (.ioc); експорт PNG/SVG/PDF, BOM, KiCad netlist.</li>
<li><b>🧩 Свій компонент</b> — плата або модуль, яких немає в бібліотеці: піни, функції, напруга.</li>
</ul>
<h3>💡 Поради</h3>
<ul>
<li>Мітка піна (LED_STATUS, RELAY_1) потрапляє в pins.h і заготовку коду — давайте зрозумілі назви.</li>
<li>Кольоровий кант навколо піна: <span style="color:#ef4444">червоний</span> — помилка, <span style="color:#f59e0b">жовтий</span> — попередження або strap-пін.</li>
<li>Зелений підпис під компонентом — його струм споживання; червоний — проблема з живленням.</li>
<li>Правий клік по проєкту в списку — перейменувати, дублювати, видалити.</li>
</ul>
""")


class HelpDialog(QDialog):
    def __init__(self, parent=None, on_tour=None, on_example=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Конструктор плат — довідка"))
        self.resize(720, 680)
        lay = QVBoxLayout(self)
        tb = QTextBrowser()
        tb.setOpenExternalLinks(True)
        tb.setHtml(themed_html(HELP_HTML))
        lay.addWidget(tb, 1)
        r = QHBoxLayout()
        if on_tour:
            b = PushButton(_T("🧭 Екскурсія інтерфейсом"))
            b.clicked.connect(lambda: (self.accept(), on_tour()))
            r.addWidget(b)
        if on_example:
            b = PushButton(_T("🎓 Відкрити приклад"))
            b.clicked.connect(lambda: (self.accept(), on_example()))
            r.addWidget(b)
        r.addStretch(1)
        b = PrimaryPushButton(_T("Закрити"))
        b.clicked.connect(self.accept)
        r.addWidget(b)
        lay.addLayout(r)


# ================================ порожній стан ================================
class EmptyState(BaseEmptyState):
    """Що показати замість полотна, коли проєкт не відкрито: спільний порожній стан + другорядні дії."""

    def __init__(self, on_new, on_example, on_tour, on_open):
        super().__init__(FIF.LAYOUT, _T("Почніть зі схеми підключення"),
                         _T("Плата мікроконтролера, датчики, модулі й дроти між пінами. Конструктор перевірить конфлікти пінів "
                            "і живлення, згенерує pins.h і заготовку коду, а прошивку можна запустити в емуляторі."),
                         _T("Новий проєкт"))
        self.hint_label.setMaximumWidth(520)
        self.button.setIcon(FIF.ADD)
        self.action_clicked.connect(on_new)
        lay = self.layout()
        box = QVBoxLayout()
        box.setSpacing(SPACE["sm"])
        for icon, text, tip, fn in (
                (FIF.EDUCATION, _T("Відкрити навчальний приклад"), _T("Метеостанція на ESP32: датчик, LED, кнопка, реле"),
                 on_example),
                (FIF.HELP, _T("Екскурсія інтерфейсом — 1 хвилина"), "", on_tour),
                (FIF.FOLDER, _T("Відкрити файл проєкту…"), "", on_open)):
            b = PushButton(icon, text)
            b.setToolTip(tip)
            b.setMinimumWidth(300)
            b.clicked.connect(fn)
            box.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.insertSpacing(lay.count() - 1, SPACE["sm"])
        lay.insertLayout(lay.count() - 1, box)


# ================================ навчальний приклад ================================
EXAMPLE = {
    "name": _T("Приклад — метеостанція ESP32"),
    "parts": [("U1", "esp32_devkit_v1", 0, 0, _T("Головна плата"), {}),
              ("BME1", "bme280", 480, -40, _T("Датчик T/H/P"), {}),
              ("LED1", "led", 480, 220, _T("Статус"), {"color": "green", "r": 220}),
              ("SW1", "button", 480, 400, _T("Кнопка режиму"), {}),
              ("K1", "relay1", 480, 560, _T("Вентилятор"), {})],
    "wires": [("BME1", "VIN", "U1", "3V3", "#ef4444"), ("BME1", "GND", "U1", "GND", "#64748b"),
              ("BME1", "SCL", "U1", "D22", "#eab308"), ("BME1", "SDA", "U1", "D21", "#3b82f6"),
              ("LED1", "A (+)", "U1", "D18", "#22c55e"), ("LED1", "K (−)", "U1", "GND", "#64748b"),
              ("SW1", "1", "U1", "D4", "#a855f7"), ("SW1", "2", "U1", "GND", "#64748b"),
              ("K1", "VCC", "U1", "VIN", "#ef4444"), ("K1", "GND", "U1", "GND", "#64748b"),
              ("K1", "IN", "U1", "D19", "#f97316")],
    "labels": {("U1", "D18"): "LED_STATUS", ("U1", "D4"): "BTN_MODE", ("U1", "D19"): "RELAY_FAN",
               ("U1", "D21"): "I2C_SDA", ("U1", "D22"): "I2C_SCL"},
    "notes": [(-20, -170, _T("Навчальний приклад. Клікніть по піну, потім по іншому — з'явиться дріт. "
                          "Двічі клікніть по компоненту — властивості. Видаляйте, змінюйте — це ваша копія.\n"
                          "«Аналіз → Перевірка» підкаже: реле + ESP32 на піку споживають більше, ніж дає USB-порт."))],
}


def build_example():
    """→ готовий проєкт (dict) з EXAMPLE. Компоненти, яких немає в бібліотеці, пропускаються."""
    p = model.new_project(EXAMPLE["name"])
    ids = {}
    for ref, pid, x, y, label, params in EXAMPLE["parts"]:
        part = library.get(pid)
        if not part:
            continue
        p["parts"].setdefault(pid, dict(part))
        iid = model.next_ref(p, part)
        ids[ref] = (iid, part)
        inst = {"id": iid, "part": pid, "x": x, "y": y, "label": label, "pin_labels": {}, "pin_names": {},
                "notes": "", "mirror": False}
        if params:
            inst["params"] = dict(params)
        p["instances"].append(inst)

    def pin(ref, name):
        iid, part = ids[ref]
        return [iid, next(i for i, q in enumerate(part["pins"]) if q["name"] == name)]
    for a, an, b, bn, col in EXAMPLE["wires"]:
        if a in ids and b in ids:
            try:
                p["wires"].append({"id": uuid.uuid4().hex[:8], "a": pin(a, an), "b": pin(b, bn), "color": col, "label": ""})
            except StopIteration:
                pass
    for (ref, name), lab in EXAMPLE["labels"].items():
        if ref in ids:
            try:
                i = pin(ref, name)[1]
            except StopIteration:
                continue
            inst = next(x for x in p["instances"] if x["id"] == ids[ref][0])
            inst["pin_labels"][str(i)] = lab
    for x, y, text in EXAMPLE["notes"]:
        p.setdefault("notes_items", []).append({"id": uuid.uuid4().hex[:8], "x": x, "y": y, "w": 420, "text": text,
                                                "color": "#fef08a"})
    return p
