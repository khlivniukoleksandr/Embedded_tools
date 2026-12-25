"""Вкладка «Система» SSH-сесії: шапка і підрозділи (Процеси, Журнали, Пакети, Безпека) з лінивим завантаженням.

Контракт підрозділу (SUBPAGES): клас `Cls(host)` — QWidget із хуками on_connected(), on_reconnected(),
on_disconnected(), shutdown(). Модуль імпортується і клас створюється лише при першому показі підрозділу;
якщо модуля ще немає або він падає при імпорті/створенні — замість нього показується порожній стан
«Розділ недоступний». Одразу після створення, якщо SSH уже підключено, контейнер викликає on_connected().
Видимість підрозділу перемикається setVisible(), тож панелі можуть покладатися на showEvent/hideEvent
(наприклад, оновлювати дані лише поки підрозділ на екрані).

Тут же — спільні для підрозділів цеглинки: SudoGate (root / NOPASSWD / пароль sudo з перевіркою), сповіщення."""

from __future__ import annotations

import importlib
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    InfoBar,
    InfoBarPosition,
    MessageBoxBase,
    SegmentedWidget,
    SubtitleLabel,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import FONT_PX, RADIUS
from core.ui import EmptyState, set_font_px, set_secondary, theme_changed

from .netctl.models import NetctlError, Runner, last_line
from .netctl.runner import SshRunner
from .network_ui import start_task

CONTENT_MAX_W = 1280
#: Спільний бюджет часу на зупинку фонових задач усіх підрозділів при закритті вкладки, с
SHUTDOWN_BUDGET_S = 2.5
#: Скільки місця в шапці лишити під іконку й назву, щоб перемикач підрозділів стояв поруч, px
NAV_INLINE_MIN_TITLE_W = 260


@dataclass(frozen=True)
class SubPage:
    """Запис реєстру підрозділів: ключ, назва, іконка, модуль і клас панелі."""

    key: str
    title: str
    icon: FIF
    module: str
    cls: str


SUBPAGES: tuple[SubPage, ...] = (
    SubPage(
        "processes",
        _T("Процеси"),
        FIF.APPLICATION,
        "ssh.system_processes",
        "ProcessesPanel",
    ),
    SubPage("logs", _T("Журнали"), FIF.DOCUMENT, "ssh.system_logs", "LogsPanel"),
    SubPage(
        "packages", _T("Пакети"), FIF.LIBRARY, "ssh.system_packages", "PackagesPanel"
    ),
    SubPage(
        "security", _T("Безпека"), FIF.CERTIFICATE, "ssh.system_audit", "AuditPanel"
    ),
)


def _bundle_hint() -> None:  # pragma: no cover — ніколи не викликається
    """Статичні імпорти для PyInstaller: importlib.import_module() з рядком він не відстежує, а байткод цієї функції
    аналізує — тож модулі підрозділів потраплять у збірку."""
    from . import system_audit, system_logs, system_packages, system_processes  # noqa: F401


def load_subpage(page: SubPage) -> type[QWidget]:
    """Імпортує модуль підрозділу і повертає клас панелі (ImportError/AttributeError — розділу немає)."""
    module = importlib.import_module(page.module)
    cls = getattr(module, page.cls)
    if not isinstance(cls, type) or not issubclass(cls, QWidget):
        raise TypeError(page.cls)
    return cls


def header_badge(icon: FIF, size: int = 40) -> QPixmap:
    """Іконка розділу в тонованому заокругленому квадраті — як у шапці «Мережа і Bluetooth»."""
    t = theme.tok()
    pm = QPixmap(QSize(size * 2, size * 2))
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(theme.qcolor("accent_soft"))
    p.drawRoundedRect(QRectF(0, 0, size, size), RADIUS["lg"], RADIUS["lg"])
    pad = size // 4
    icon.icon(color=QColor(t["accent_text"])).paint(
        p, pad, pad, size - 2 * pad, size - 2 * pad
    )
    p.end()
    return pm


def host_connected(host: Any) -> bool:
    """Чи є живе SSH-з'єднання (як у NetworkPanel._connected)."""
    return bool(getattr(host, "ssh_client", None)) and not getattr(
        host, "_connection_loss_handled", False
    )


# ---------------------------------------------------------------- спільне: sudo, сповіщення

#: Перевірка прав на платі: uid, наявність sudo, чи працює sudo без пароля (NOPASSWD / закешований timestamp)
SUDO_PROBE_CMD = "id -u; command -v sudo >/dev/null 2>&1 && echo has_sudo && sudo -n true 2>/dev/null && echo nopw"


def parse_sudo_probe(out: str) -> tuple[bool, bool, bool]:
    """Вивід SUDO_PROBE_CMD → (root, є sudo, без пароля). Невідомий uid → не root."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    root = bool(lines) and lines[0] == "0"
    return root, "has_sudo" in lines, "nopw" in lines


class SudoGate:
    """Стан sudo однієї SSH-сесії для підрозділу: root → без sudo; NOPASSWD → без пароля; інакше пароль
    від host._get_sudo_password() і ОДНА перевірка validate_sudo() на підключення (невірний пароль скидає кеш).

    acquire(on_ready, on_fail) — асинхронно (start_task) віддає Runner із потрібними правами; on_fail("") —
    користувач скасував введення пароля. reset() — при новому підключенні/відключенні."""

    def __init__(
        self,
        owner: QWidget,
        host: Any,
        runner_factory: Callable[[str | None, bool], Runner],
    ):
        self.owner = owner
        self.host = host
        self.runner_factory = runner_factory
        self.reset()

    @property
    def inline(self) -> bool:
        """Синхронні задачі (тести) — як у панелі-власника."""
        return bool(getattr(self.owner, "inline", False))

    def reset(self) -> None:
        self.probed = False
        self.is_root = False
        self.has_sudo = False
        self.nopasswd = False
        self.validated = False

    def acquire(
        self, on_ready: Callable[[Runner], None], on_fail: Callable[[str], None]
    ) -> None:
        if not self.probed:
            run = self.runner_factory(None, False)

            def probe() -> object:
                code, out = run(SUDO_PROBE_CMD, False)
                if code == -1:
                    raise NetctlError(last_line(out) or _T("Плата не відповідає"))
                return parse_sudo_probe(out)

            start_task(
                self.owner,
                probe,
                lambda r: self._probed(r, on_ready, on_fail),
                on_fail,
                self.inline,
            )
            return
        self._continue(on_ready, on_fail)

    def _probed(
        self,
        res: object,
        on_ready: Callable[[Runner], None],
        on_fail: Callable[[str], None],
    ) -> None:
        assert isinstance(res, tuple)
        self.is_root, self.has_sudo, self.nopasswd = res
        self.probed = True
        self._continue(on_ready, on_fail)

    def _continue(
        self, on_ready: Callable[[Runner], None], on_fail: Callable[[str], None]
    ) -> None:
        if self.is_root:
            on_ready(self.runner_factory(None, True))
            return
        if not self.has_sudo:
            on_fail(_T("На платі немає sudo — дія потребує прав root"))
            return
        if self.nopasswd:
            on_ready(self.runner_factory(None, False))
            return
        host = self.host
        pw = host._get_sudo_password()
        if pw is None:
            on_fail("")
            return
        run = self.runner_factory(pw, False)
        if self.validated:
            on_ready(run)
            return

        def check() -> object:
            return bool(run.validate_sudo())

        def checked(ok: object) -> None:
            if not ok:
                host._sudo_pw_cache = None
                on_fail(_T("Невірний пароль sudo"))
                return
            self.validated = True
            on_ready(run)

        start_task(self.owner, check, checked, on_fail, self.inline)


def ssh_runner_factory(host: Any) -> Callable[[str | None, bool], Runner]:
    """Фабрика SshRunner для поточного SSH-клієнта хоста (клієнт береться в момент виклику — після перепідключення
    він новий)."""

    def make(pw: str | None, is_root: bool) -> Runner:
        return SshRunner(host.ssh_client, pw, is_root)

    return make


def toast(owner: QWidget, ok: bool, title: str, text: str) -> None:
    fn = InfoBar.success if ok else InfoBar.error
    fn(
        title,
        text,
        duration=4000 if ok else 8000,
        position=InfoBarPosition.TOP_RIGHT,
        parent=owner,
    )


def notify(owner: QWidget, title: str, text: str, kind: str) -> None:
    """Центр сповіщень застосунку (Notifier найближчого предка) + спливаюче повідомлення в панелі."""
    if kind in ("success", "error", "danger"):
        toast(owner, kind == "success", title, text)
    else:
        InfoBar.info(
            title, text, duration=6000, position=InfoBarPosition.TOP_RIGHT, parent=owner
        )
    w = owner.parent()
    while w is not None:
        notifier = getattr(w, "notifier", None)
        if notifier is not None and hasattr(notifier, "show_message"):
            notifier.show_message(title, text, kind)
            return
        w = w.parent()


def host_log(host: Any, text: str) -> None:
    log = getattr(host, "log", None)
    if callable(log):
        log(text)


class ConfirmDialog(MessageBoxBase):
    """Підтвердження дії: заголовок, пояснення, довільні віджети (add_widget), блок попередження danger і, за потреби,
    прапорець «Я розумію наслідки», без якого кнопка підтвердження неактивна (ack)."""

    def __init__(
        self,
        parent: QWidget,
        title: str,
        text: str,
        yes: str = "",
        danger: str = "",
        ack: str = "",
    ):
        super().__init__(parent)
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(
            set_font_px(
                SubtitleLabel(title), FONT_PX["subtitle"], QFont.Weight.DemiBold
            )
        )
        self.text_label = BodyLabel(text)
        self.text_label.setWordWrap(True)
        self.text_label.setVisible(bool(text))
        self.viewLayout.addWidget(self.text_label)
        self.extra = QVBoxLayout()
        self.extra.setSpacing(8)
        self.viewLayout.addLayout(self.extra)
        self.danger = QLabel(danger)
        self.danger.setObjectName("confirmdanger")
        self.danger.setWordWrap(True)
        self.danger.setVisible(bool(danger))
        t = theme.tok()
        self.danger.setStyleSheet(
            f"QLabel#confirmdanger {{ color: {t['danger']}; background: {t['danger_soft']};"
            f" border: 1px solid {t['danger_border']}; border-radius: {RADIUS['md']}px; padding: 8px 10px; }}"
        )
        self.viewLayout.addWidget(self.danger)
        self.ack = CheckBox(ack)
        self.ack.setVisible(bool(ack))
        self.viewLayout.addWidget(self.ack)
        self.yesButton.setText(yes or _T("Продовжити"))
        self.cancelButton.setText(_T("Скасувати"))
        if ack:
            self.yesButton.setEnabled(False)
            self.ack.stateChanged.connect(
                lambda _s: self.yesButton.setEnabled(self.ack.isChecked())
            )
        self.widget.setMinimumWidth(460)
        self.widget.setMaximumWidth(620)

    def add_widget(self, w: QWidget) -> QWidget:
        self.extra.addWidget(w)
        return w


# ---------------------------------------------------------------- контейнер


class SystemPanel(QWidget):
    """Вкладка «Система». host — SSHFileManager (ssh_client, connected_user, log, _get_sudo_password).
    Хуки: on_connected / on_reconnected / on_disconnected / shutdown — пересилаються створеним підрозділам."""

    def __init__(self, host: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.pages: dict[str, QWidget] = {}
        self.failed: set[str] = set()
        self.current = ""
        self._build()
        theme_changed(self)
        settings.changed.connect(self._on_settings)
        self._update_header()

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(0)
        wrap = QHBoxLayout()
        wrap.addStretch(1)
        self.column = QWidget()
        self.column.setMaximumWidth(CONTENT_MAX_W)
        wrap.addWidget(self.column, 100)
        wrap.addStretch(1)
        outer.addLayout(wrap, 1)
        col = QVBoxLayout(self.column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        self.nav = SegmentedWidget()
        for page in SUBPAGES:
            self.nav.addItem(
                page.key, page.title, lambda k=page.key: self.show_page(k), page.icon
            )
        col.addWidget(self._build_header())
        # вузька колонка: перемикач підрозділів переїжджає з шапки в окремий рядок під нею
        self.nav_row = QWidget()
        row = QHBoxLayout(self.nav_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        self.nav_row.hide()
        col.addWidget(self.nav_row)
        self.stack = QVBoxLayout()
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.setSpacing(0)
        col.addLayout(self.stack, 1)
        self.nav.setCurrentItem(SUBPAGES[0].key)
        self.current = SUBPAGES[0].key

    def _build_header(self) -> QWidget:
        box = QFrame()
        box.setObjectName("sysheader")
        self.header = box
        lay = QHBoxLayout(box)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        self.header_icon = QLabel()
        self.header_icon.setFixedSize(40, 40)
        lay.addWidget(self.header_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(
            set_font_px(
                SubtitleLabel(_T("Система")),
                FONT_PX["subtitle"] + 2,
                QFont.Weight.DemiBold,
            )
        )
        self.header_sub = set_secondary(CaptionLabel(""))
        texts.addWidget(self.header_sub)
        lay.addLayout(texts, 1)
        self.header_right = QHBoxLayout()
        self.header_right.setSpacing(8)
        self.header_right.addWidget(self.nav, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(self.header_right)
        self._style_header()
        return box

    def _style_header(self) -> None:
        t = theme.tok()
        self.header.setStyleSheet(
            f"QFrame#sysheader {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )
        self.header_icon.setPixmap(header_badge(FIF.SPEED_HIGH))

    def _update_header(self) -> None:
        if not host_connected(self.host):
            self.header_sub.setText(_T("Немає підключення"))
            return
        user = getattr(self.host, "connected_user", "") or ""
        creds = getattr(self.host, "connection_credentials", None) or {}
        where = creds.get("host", "") if isinstance(creds, dict) else ""
        self.header_sub.setText(f"{user}@{where}" if user and where else user or where)

    def resizeEvent(self, e: Any) -> None:
        super().resizeEvent(e)
        self._place_nav()

    def _place_nav(self) -> None:
        """Перемикач у шапці, якщо поруч із назвою вистачає місця, інакше — окремим рядком."""
        inline = (
            self.column.width() >= self.nav.sizeHint().width() + NAV_INLINE_MIN_TITLE_W
        )
        row = self.nav_row.layout()
        assert row is not None
        if inline and self.nav.parent() is not self.header:
            self.header_right.addWidget(self.nav, 0, Qt.AlignmentFlag.AlignVCenter)
            self.nav_row.hide()
        elif not inline and self.nav.parent() is not self.nav_row:
            row.insertWidget(0, self.nav)
            self.nav_row.show()

    def _on_settings(self) -> None:
        if theme_changed(self):
            self._style_header()

    # ------------------------------------------------------------ підрозділи
    def show_page(self, key: str) -> None:
        """Перемкнути підрозділ; панель створюється при першому показі."""
        self.current = key
        self.nav.setCurrentItem(key)
        if self.isVisible():
            self._ensure(key)
        for k, w in self.pages.items():
            w.setVisible(k == key)

    def page(self, key: str) -> QWidget | None:
        return self.pages.get(key)

    def _ensure(self, key: str) -> QWidget:
        w = self.pages.get(key)
        if w is not None:
            return w
        spec = next(p for p in SUBPAGES if p.key == key)
        try:
            w = load_subpage(spec)(self.host)
        except Exception as e:  # noqa: BLE001 — модуля ще немає або він зламаний: показуємо заглушку
            self.failed.add(key)
            host_log(
                self.host,
                _TF(
                    "[СИСТЕМА] Розділ «{0}» недоступний: {1}",
                    spec.title,
                    type(e).__name__,
                ),
            )
            w = EmptyState(
                spec.icon,
                _T("Розділ недоступний"),
                _T("Цей розділ ще не встановлено в цій версії програми."),
            )
            w.setMinimumHeight(280)
        w.setVisible(False)
        self.stack.addWidget(w, 1)
        self.pages[key] = w
        if key not in self.failed and host_connected(self.host):
            self._call(w, "on_connected")
        return w

    @staticmethod
    def _call(w: QWidget, hook: str) -> None:
        fn = getattr(w, hook, None)
        if callable(fn):
            fn()

    def _forward(self, hook: str) -> None:
        for key, w in self.pages.items():
            if key not in self.failed:
                self._call(w, hook)

    def showEvent(self, e: object) -> None:
        super().showEvent(e)  # type: ignore[arg-type]
        self._ensure(self.current)
        for k, w in self.pages.items():
            w.setVisible(k == self.current)

    # ------------------------------------------------------------ хуки хоста
    def on_connected(self) -> None:
        self._update_header()
        self._forward("on_connected")

    def on_reconnected(self) -> None:
        self._update_header()
        self._forward("on_reconnected")

    def on_disconnected(self) -> None:
        self._update_header()
        self._forward("on_disconnected")

    def shutdown(self) -> None:
        """Закриття вкладки: один спільний бюджет SHUTDOWN_BUDGET_S на всі підрозділи. Підрозділ, чий shutdown()
        приймає deadline (time.monotonic()), отримує залишок бюджету; інші викликаються без аргументів."""
        deadline = time.monotonic() + SHUTDOWN_BUDGET_S
        for key, w in self.pages.items():
            if key in self.failed:
                continue
            fn = getattr(w, "shutdown", None)
            if not callable(fn):
                continue
            try:
                if "deadline" in inspect.signature(fn).parameters:
                    fn(deadline=deadline)
                else:
                    fn()
            except Exception:  # noqa: BLE001, S112 — закриття вкладки не має зупинятися на одному підрозділі
                continue
