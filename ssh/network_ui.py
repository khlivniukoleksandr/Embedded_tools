"""Цеглинки панелі «Мережа і Bluetooth»: фонові задачі, іконки сигналу, рядок списку пріоритетів
та діалоги підключення до Wi-Fi і налаштування IPv4. Кольори — лише з дизайн-токенів core/theme.py."""

from __future__ import annotations

import time
from collections.abc import Callable

from PyQt6 import sip
from PyQt6.QtCore import QModelIndex, QObject, QRectF, QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    LineEdit,
    MessageBoxBase,
    PasswordLineEdit,
    SpinBox,
    SubtitleLabel,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS
from core.ui import set_font_px, set_secondary

from .netctl.models import (
    Ipv4Config,
    NetctlError,
    SavedConn,
    check_ipv4_config,
    check_ssid,
    check_wifi_password,
)

#: Пороги сигналу (0..100) для 1..4 поділок — як у Windows: ≥75 — повний сигнал
SIGNAL_STEPS = (1, 25, 50, 75)
PRIORITY_ROW_H = 56


# ---------------------------------------------------------------- фонові задачі


class Task(QThread):
    """Виконує fn() у робочому потоці; result(ok, value_or_message). Текст помилки — без секретів:
    NetctlError уже містить готове повідомлення, для решти показуємо лише тип винятку."""

    result = pyqtSignal(bool, object)

    def __init__(self, fn: Callable[[], object]):
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        ok, value = call_safely(self.fn)
        self.result.emit(ok, value)


def call_safely(fn: Callable[[], object]) -> tuple[bool, object]:
    """fn() → (True, результат) або (False, повідомлення для користувача)."""
    try:
        return True, fn()
    except NetctlError as e:
        return False, str(e)
    except Exception as e:  # noqa: BLE001 — показуємо тип (у тексті paramiko можуть бути адреси/шляхи ключів)
        return False, _TF("Помилка: {0}", type(e).__name__)


def start_task(
    owner: QObject,
    fn: Callable[[], object],
    on_done: Callable[[object], None],
    on_fail: Callable[[str], None],
    inline: bool = False,
) -> None:
    """Запускає fn у QThread і викликає on_done/on_fail у GUI-потоці (якщо owner ще живий).
    inline=True — синхронно (тести й офскрін-рендер). Посилання на потоки тримає owner._tasks."""
    if inline:
        ok, value = call_safely(fn)
        (on_done if ok else on_fail)(value)  # type: ignore[arg-type]
        return
    task = Task(fn)
    tasks: set[Task] = owner.__dict__.setdefault("_tasks", set())
    tasks.add(task)

    def deliver(ok: bool, value: object) -> None:
        if sip.isdeleted(owner):
            return
        (on_done if ok else on_fail)(value)  # type: ignore[arg-type]

    task.result.connect(deliver)
    task.finished.connect(lambda: tasks.discard(task))
    task.start()


def wait_tasks(owner: QObject, total_ms: int = 2000) -> None:
    """Дочекатися фонових задач owner (при закритті вкладки) — один спільний бюджет часу на всі задачі."""
    deadline = time.monotonic() + total_ms / 1000
    for t in list(owner.__dict__.get("_tasks", ())):
        left_ms = int((deadline - time.monotonic()) * 1000)
        if left_ms <= 0:
            return
        t.wait(left_ms)


# ---------------------------------------------------------------- іконки


def signal_level(signal: int) -> int:
    """Сила сигналу 0..100 → кількість заповнених поділок 0..4."""
    return sum(1 for s in SIGNAL_STEPS if signal >= s)


def signal_pixmap(signal: int, size: int = 20, secured: bool = False) -> QPixmap:
    """Чотири стовпчики сигналу (заповнені — колір тексту) і, для захищених мереж, маленький замок."""
    t = theme.tok()
    dpr = 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    level = signal_level(signal)
    bar_w = size * 0.15
    gap = size * 0.07
    for i in range(4):
        h = size * (0.3 + 0.2 * i) * 0.92
        x = size * 0.04 + i * (bar_w + gap)
        p.setBrush(QColor(t["text"]) if i < level else theme.qcolor("border_strong"))
        p.drawRoundedRect(
            QRectF(x, size * 0.94 - h, bar_w, h), bar_w * 0.35, bar_w * 0.35
        )
    if secured:
        _draw_lock(p, size, QColor(t["text"]), QColor(t["surface"]))
    p.end()
    return pm


def _draw_lock(p: QPainter, size: int, fg: QColor, bg: QColor) -> None:
    w = size * 0.36
    x, y = size - w - 0.5, size * 0.52
    body = QRectF(x, y + w * 0.38, w, w * 0.62)
    p.setBrush(bg)
    p.drawRoundedRect(body.adjusted(-1.5, -w * 0.5, 1.5, 1.5), 2, 2)
    p.setBrush(fg)
    p.drawRoundedRect(body, 1.5, 1.5)
    pen = p.pen()
    pen.setColor(fg)
    pen.setWidthF(max(1.2, size * 0.07))
    pen.setStyle(Qt.PenStyle.SolidLine)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    r = QRectF(x + w * 0.2, y, w * 0.6, w * 0.7)
    path.moveTo(r.left(), r.center().y() + w * 0.05)
    path.arcTo(r, 180, -180)
    path.lineTo(r.right(), r.center().y() + w * 0.05)
    p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)


def signal_icon(signal: int, secured: bool = False) -> QIcon:
    return QIcon(signal_pixmap(signal, 20, secured))


def band_text(freq_mhz: int | None) -> str:
    """Частота → «2,4 ГГц» / «5 ГГц» / «6 ГГц» ("" — невідомо)."""
    if not freq_mhz:
        return ""
    if freq_mhz < 3000:
        return _T("2,4 ГГц")
    if freq_mhz < 5925:
        return _T("5 ГГц")
    return _T("6 ГГц")


_BT_ICONS = (
    ("headset", FIF.HEADPHONE),
    ("headphone", FIF.HEADPHONE),
    ("audio", FIF.SPEAKERS),
    ("phone", FIF.PHONE),
    ("gaming", FIF.GAME),
    ("computer", FIF.TILES),
    ("video", FIF.VIDEO),
    ("camera", FIF.CAMERA),
)


def bt_icon(icon_name: str) -> FIF:
    """BlueZ Icon (audio-headset, input-keyboard, phone…) → FluentIcon."""
    name = icon_name.lower()
    for key, icon in _BT_ICONS:
        if key in name:
            return icon
    return FIF.BLUETOOTH


def conn_kind_icon(kind: str) -> FIF:
    return {
        "ethernet": FIF.CONNECT,
        "wifi": FIF.WIFI,
        "bluetooth": FIF.BLUETOOTH,
        "gsm": FIF.PHONE,
        "cdma": FIF.PHONE,
    }.get(kind, FIF.GLOBE)


def conn_kind_text(kind: str) -> str:
    return {
        "ethernet": "Ethernet",
        "wifi": "Wi-Fi",
        "bluetooth": "Bluetooth",
        "gsm": _T("Мобільна мережа"),
        "cdma": _T("Мобільна мережа"),
    }.get(kind, kind)


# ---------------------------------------------------------------- список пріоритетів


class PriorityDelegate(QStyledItemDelegate):
    """Рядок списку пріоритетів: ручка перетягування, номер, іконка типу, назва й підпис, бейдж «Активне».
    Дані елемента: Qt.UserRole — SavedConn, Qt.UserRole+1 — пристрій активного підключення ("" — неактивне)."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), PRIORITY_ROW_H)

    def paint(
        self,
        p: QPainter | None,
        option: QStyleOptionViewItem | None,
        index: QModelIndex,
    ) -> None:
        if p is None or option is None:
            return
        conn: SavedConn = index.data(Qt.ItemDataRole.UserRole)
        device: str = index.data(Qt.ItemDataRole.UserRole + 1) or ""
        t = theme.tok()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(option.rect).adjusted(1, 3, -1, -3)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        p.setPen(QColor(t["accent"]) if selected else theme.qcolor("border"))
        p.setBrush(theme.qcolor("surface_alt") if hover else QColor(t["surface"]))
        p.drawRoundedRect(r, RADIUS["md"], RADIUS["md"])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["text_disabled"]))
        for row in range(3):  # ручка «⋮⋮»
            for col in range(2):
                p.drawEllipse(
                    QRectF(
                        r.left() + 12 + col * 5, r.center().y() - 6 + row * 5, 2.4, 2.4
                    )
                )
        rank = QRectF(r.left() + 30, r.center().y() - 12, 24, 24)
        p.setBrush(theme.qcolor("accent_soft"))
        p.drawEllipse(rank)
        p.setPen(QColor(t["accent_text"]))
        f = QFont(option.font)
        f.setPixelSize(FONT_PX["caption"])
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.drawText(rank, Qt.AlignmentFlag.AlignCenter, str(index.row() + 1))
        conn_kind_icon(conn.kind).icon(color=QColor(t["text"])).paint(
            p, int(r.left() + 66), int(r.center().y() - 10), 20, 20
        )
        self._paint_texts(p, option, r, conn, device, t)
        p.restore()

    def _paint_texts(
        self,
        p: QPainter,
        option: QStyleOptionViewItem,
        r: QRectF,
        conn: SavedConn,
        device: str,
        t: dict[str, str],
    ) -> None:
        x = r.left() + 100
        badge_w = 0.0
        if device:
            f = QFont(option.font)
            f.setPixelSize(FONT_PX["caption"])
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            text = _T("Активне")
            badge_w = p.fontMetrics().horizontalAdvance(text) + 20
            b = QRectF(r.right() - badge_w - 12, r.center().y() - 11, badge_w, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("success_soft"))
            p.drawRoundedRect(b, 11, 11)
            p.setPen(QColor(t["success"]))
            p.drawText(b, Qt.AlignmentFlag.AlignCenter, text)
        width = r.right() - x - badge_w - 24
        f = QFont(option.font)
        f.setPixelSize(FONT_PX["body"])
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(t["text"]))
        title = p.fontMetrics().elidedText(
            conn.name, Qt.TextElideMode.ElideRight, int(width)
        )
        p.drawText(
            QRectF(x, r.top() + 8, width, 20), Qt.AlignmentFlag.AlignVCenter, title
        )
        f.setPixelSize(FONT_PX["caption"])
        f.setWeight(QFont.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(t["text_secondary"]))
        parts = [conn_kind_text(conn.kind)]
        if device:
            parts.append(device)
        parts.append(
            _TF("метрика {0}", conn.route_metric)
            if conn.route_metric is not None
            else _T("метрика: авто")
        )
        sub = p.fontMetrics().elidedText(
            " · ".join(parts), Qt.TextElideMode.ElideRight, int(width)
        )
        p.drawText(
            QRectF(x, r.top() + 27, width, 18), Qt.AlignmentFlag.AlignVCenter, sub
        )


# ---------------------------------------------------------------- діалоги


def _error_label() -> CaptionLabel:
    lbl = CaptionLabel("")
    lbl.setWordWrap(True)
    lbl.setTextColor(
        QColor(theme.tok(False)["danger"]), QColor(theme.tok(True)["danger"])
    )
    lbl.hide()
    return lbl


def _field(title: str, widget: QWidget) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(12)
    lbl = BodyLabel(title)
    lbl.setFixedWidth(120)
    lay.addWidget(lbl)
    lay.addWidget(widget, 1)
    return box


class WifiConnectDialog(MessageBoxBase):
    """Підключення до Wi-Fi: пароль (з кнопкою «показати») або SSID+пароль для прихованої мережі.
    validate() перевіряє SSID і пароль валідаторами netctl — помилку показує під полями, діалог не закривається."""

    def __init__(
        self,
        parent: QWidget,
        ssid: str = "",
        secured: bool = True,
        hidden: bool = False,
    ):
        super().__init__(parent)
        self.hidden = hidden
        title = _T("Прихована мережа") if hidden else _TF("Підключення до «{0}»", ssid)
        self.viewLayout.addWidget(
            set_font_px(
                SubtitleLabel(title), FONT_PX["subtitle"], QFont.Weight.DemiBold
            )
        )
        hint = (
            _T("Введіть точну назву мережі (SSID) і пароль, якщо він є.")
            if hidden
            else _T("Введіть пароль мережі. Пароль не зберігається в журналі.")
        )
        self.viewLayout.addWidget(set_secondary(CaptionLabel(hint)))
        self.ssid_edit = LineEdit()
        self.ssid_edit.setText(ssid)
        self.ssid_edit.setPlaceholderText(_T("Назва мережі"))
        self.ssid_edit.setVisible(hidden)
        self.viewLayout.addWidget(self.ssid_edit)
        self.password_edit = PasswordLineEdit()
        self.password_edit.setPlaceholderText(
            _T("Пароль (8–63 символи)") if secured or hidden else _T("Відкрита мережа")
        )
        self.password_edit.setEnabled(secured or hidden)
        self.viewLayout.addWidget(self.password_edit)
        self.error = _error_label()
        self.viewLayout.addWidget(self.error)
        self.yesButton.setText(_T("Підключитись"))
        self.cancelButton.setText(_T("Скасувати"))
        self.widget.setMinimumWidth(420)
        (self.ssid_edit if hidden else self.password_edit).setFocus()

    def ssid(self) -> str:
        return self.ssid_edit.text()

    def password(self) -> str:
        return self.password_edit.text()

    def validate(self) -> bool:
        try:
            check_ssid(self.ssid())
            check_wifi_password(self.password())
        except NetctlError as e:
            self.error.setText(str(e))
            self.error.show()
            return False
        return True


class IpConfigDialog(MessageBoxBase):
    """IPv4 підключення: DHCP (автоматично) або вручну (адреса/префікс/шлюз/DNS), заповнене з parse_conn_ipv4."""

    def __init__(self, parent: QWidget, name: str, cfg: Ipv4Config):
        super().__init__(parent)
        self.viewLayout.addWidget(
            set_font_px(
                SubtitleLabel(_TF("Параметри IP: {0}", name)),
                FONT_PX["subtitle"],
                QFont.Weight.DemiBold,
            )
        )
        self.viewLayout.addWidget(
            set_secondary(
                CaptionLabel(
                    _T(
                        "Зміни застосовуються із захистом: якщо зв'язок пропаде, налаштування буде відкочено."
                    )
                )
            )
        )
        self.mode = ComboBox()
        self.mode.addItems([_T("Автоматично (DHCP)"), _T("Вручну")])
        self.mode.setCurrentIndex(1 if cfg.method == "manual" else 0)
        self.mode.currentIndexChanged.connect(self._sync)
        self.viewLayout.addWidget(_field(_T("Режим"), self.mode))
        address, _, prefix = (cfg.addresses[0] if cfg.addresses else "").partition("/")
        self.address = LineEdit()
        self.address.setPlaceholderText("192.168.1.50")
        self.address.setText(address)
        self.prefix = SpinBox()
        self.prefix.setRange(1, 32)
        self.prefix.setValue(int(prefix) if prefix.isdigit() else 24)
        self.gateway = LineEdit()
        self.gateway.setPlaceholderText("192.168.1.1")
        self.gateway.setText(cfg.gateway)
        self.dns = LineEdit()
        self.dns.setPlaceholderText("1.1.1.1, 8.8.8.8")
        self.dns.setText(", ".join(cfg.dns))
        self.manual_rows = [
            _field(_T("IP-адреса"), self.address),
            _field(_T("Префікс мережі"), self.prefix),
            _field(_T("Шлюз"), self.gateway),
            _field("DNS", self.dns),
        ]
        for row in self.manual_rows:
            self.viewLayout.addWidget(row)
        self.error = _error_label()
        self.viewLayout.addWidget(self.error)
        self.yesButton.setText(_T("Зберегти"))
        self.cancelButton.setText(_T("Скасувати"))
        self.widget.setMinimumWidth(460)
        self._sync()

    def _sync(self) -> None:
        for row in self.manual_rows:
            row.setEnabled(self.is_manual())

    def is_manual(self) -> bool:
        return self.mode.currentIndex() == 1

    def values(self) -> tuple[str, int, str, list[str]]:
        """(адреса, префікс, шлюз, [dns…]) з полів форми."""
        dns = [
            d.strip() for d in self.dns.text().replace(";", ",").split(",") if d.strip()
        ]
        return (
            self.address.text().strip(),
            self.prefix.value(),
            self.gateway.text().strip(),
            dns,
        )

    def validate(self) -> bool:
        if not self.is_manual():
            return True
        try:
            check_ipv4_config(*self.values())
        except NetctlError as e:
            self.error.setText(str(e))
            self.error.show()
            return False
        return True


def caption_row(text: str) -> CaptionLabel:
    """Другорядний підпис із переносом (пояснення під картками)."""
    lbl = set_secondary(CaptionLabel(text))
    lbl.setWordWrap(True)
    return lbl
