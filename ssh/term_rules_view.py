"""Підсвічування і тригери SSH-термінала: контролер правил для TerminalView, діалог редагування з живим переглядом,
кнопки панелі термінала й меню позначок. Ядро без Qt — ssh/term_rules.py."""

import copy
import json
import time

from PyQt6.QtCore import QObject, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    LineEdit,
    ListWidget,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import RADIUS, SPACE, mix, tok
from core.ui import (
    KIND_COLORS_DARK,
    KIND_COLORS_LIGHT,
    EmptyState,
    escape_text_to_bytes,
    mono_font,
    set_kind_color,
    set_secondary,
    theme_changed,
    theme_icon,
)
from serial_tools.triggers import beep

from . import term_rules as core

# частка кольору правила в тлі збігу (режим «тло»): помітно, але текст віддаленої сторони лишається читабельним
BG_TINT = 0.30
# скільки останніх рядків термінала береться для перегляду в діалозі
PREVIEW_LINES = 200
# кнопка «Виконати» у підтвердженні команди стає активною не одразу — щоб Enter, натиснутий під час набору, не
# погодив команду випадково
CONFIRM_ARM_MS = 500
# скільки позначок показувати в меню (решта — через «попередня / наступна»)
MENU_MARKERS = 15
NOTIFY_KIND = {"err": "error", "warn": "warning", "ok": "success"}

STYLE_TITLES = [
    ("", _T("Без підсвічування")),
    ("err", _T("Помилка")),
    ("warn", _T("Попередження")),
    ("ok", _T("Успіх")),
    ("info", _T("Інформація")),
    ("accent", _T("Акцент")),
    ("dim", _T("Приглушено")),
    ("custom", _T("Свій колір…")),
]
MATCH_TITLES = [
    ("contains", _T("Текст")),
    ("word", _T("Ціле слово")),
    ("regex", "Regex"),
]
ACTION_TITLES = [
    ("notify", _T("Сповіщення")),
    ("sound", _T("Звук")),
    ("marker", _T("Позначка")),
    ("copy", _T("Копіювати збіг")),
    ("send", _T("Виконати команду")),
]
PRESET_TITLES = {
    "build": _T("Збірку завершено (make / Gradle)"),
    "oops": _T("Kernel oops / panic"),
    "oom": _T("Не вистачає пам'яті (OOM)"),
    "login": _T("Запрошення входу (login: / Password:)"),
}

SAMPLE = (
    "\x1b[1;32mpi@raspberrypi\x1b[0m:\x1b[1;34m~/fw\x1b[0m$ dmesg | tail -n 6\r\n"
    "[  812.402118] usb 1-1.3: new full-speed USB device number 7 using dwc_otg\r\n"
    "[  812.553771] cdc_acm 1-1.3:1.0: ttyACM0: USB ACM device\r\n"
    "[  845.118203] brcmfmac: brcmf_run_escan: error (-110)\r\n"
    "[  845.120014] WARNING: CPU: 0 PID: 412 at net/wireless/sme.c:756\r\n"
    "[  846.000931] eth0: link up, 1000Mbps, full-duplex, lpa 0xC1E1\r\n"
    "\x1b[1;32mpi@raspberrypi\x1b[0m:\x1b[1;34m~/fw\x1b[0m$ ip -br addr show eth0\r\n"
    "eth0  UP  192.168.1.42/24  fe80::dea6:32ff:fe0b:11c4/64  dc:a6:32:0b:11:c4\r\n"
    "\x1b[1;32mpi@raspberrypi\x1b[0m:\x1b[1;34m~/fw\x1b[0m$ make -j4 flash\r\n"
    "2026-12-25 10:14:03 CC  src/main.c\r\n"
    "src/main.c:88:5: \x1b[1;35mwarning:\x1b[0m unused variable 'rx_len'\r\n"
    "make: *** [Makefile:42: build/app.elf] Error 2\r\n"
    "Tests: 18 passed, 0 failed — done\r\n"
    "\x1b[1;32mpi@raspberrypi\x1b[0m:\x1b[1;34m~/fw\x1b[0m$ "
)


# ----------------------------------------------------------------------------------- збереження
def stored(profile: str) -> tuple[list[dict], list[dict], bool, list[str]]:
    """Збережені правила: (глобальні, профілю, вбудовані увімкнені, id вимкнених вбудованих)."""
    profiles = settings.get("ssh_term_rules_profiles")
    profile_rules = (
        profiles.get(profile) if profile and isinstance(profiles, dict) else []
    )
    builtin_on = settings.get("ssh_term_rules_builtin")
    off = settings.get("ssh_term_rules_builtin_off")
    return (
        core.sanitize_rules(settings.get("ssh_term_rules")),
        core.sanitize_rules(profile_rules),
        True if builtin_on is None else bool(builtin_on),
        [str(x) for x in off] if isinstance(off, list) else [],
    )


def save(
    profile: str,
    global_rules: list[dict],
    profile_rules: list[dict],
    builtin_on: bool,
    off: list[str],
) -> None:
    """Записати правила (settings.changed → усі термінали перечитають їх)."""
    profiles = settings.get("ssh_term_rules_profiles")
    profiles = dict(profiles) if isinstance(profiles, dict) else {}
    if profile:
        if profile_rules:
            profiles[profile] = profile_rules
        else:
            profiles.pop(profile, None)
    settings.update(
        ssh_term_rules=global_rules,
        ssh_term_rules_profiles=profiles,
        ssh_term_rules_builtin=bool(builtin_on),
        ssh_term_rules_builtin_off=list(off),
    )


def _is_dark_bg(bg: str) -> bool:
    return theme.contrast(bg, "#ffffff") > theme.contrast(bg, "#000000")


def style_color(rule: dict, console_bg: str) -> str | None:
    """Колір правила на тлі консолі: семантичні кольори — з таблиці для темного чи світлого тла КОНСОЛІ
    (вона може бути темною і в світлій темі застосунку); акцент — з налаштувань, підтягнутий до читабельного."""
    style = rule.get("style")
    if style == "custom":
        return rule.get("color") or None
    if style == "accent":
        acc = settings.get("accent") or tok()["accent"]
        toward = "#ffffff" if _is_dark_bg(console_bg) else "#000000"
        for step in (0.0, 0.25, 0.45, 0.65):
            c = mix(acc, toward, step) if step else acc
            if theme.contrast(c, console_bg) >= theme.AA_CONTRAST:
                return c
        return c
    table = KIND_COLORS_DARK if _is_dark_bg(console_bg) else KIND_COLORS_LIGHT
    return table.get(style)


def overlay_style(rule: dict, console_bg: str) -> tuple[str | None, str | None, bool]:
    """(колір тексту | None, колір тла | None, жирний) для накладки на комірки збігу."""
    c = style_color(rule, console_bg)
    if not c:
        return None, None, bool(rule.get("bold"))
    if rule.get("mode") == "bg":
        return None, mix(console_bg, c, BG_TINT), bool(rule.get("bold"))
    return c, None, bool(rule.get("bold"))


def swatch(rule: dict, size: int = 14) -> QIcon:
    """Іконка правила для списку: кружок кольору підсвічування або дзвіночок (лише тригер)."""
    bg = settings.get("console_bg") or "#0d1117"
    c = style_color(rule, bg) if core.has_style(rule) else None
    if not c:
        return theme_icon(FIF.RINGER)
    dpr = 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(c))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


def describe(rule: dict) -> str:
    """Короткий опис правила: тип збігу, шаблон, дії."""
    kind = dict(MATCH_TITLES).get(rule.get("cond"), "")
    acts = [dict(ACTION_TITLES)[a] for a in core.rule_actions(rule)]
    pattern = rule.get("text") or "—"
    return f"{kind}: {pattern}" + (f"  →  {', '.join(acts).lower()}" if acts else "")


# ---------------------------------------------------------------------------------- контролер
class TermRules(QObject):
    """Правила одного TerminalView: підсвічування (накладка при малюванні) і тригери на нових даних.
    live=False — правила задаються ззовні (перегляд у діалозі), тригери не виконуються."""

    def __init__(self, view, live: bool = True):
        super().__init__(view)
        self.view = view
        self.live = live
        self.highlighter = core.Highlighter()
        self.engine = core.TriggerEngine()
        self._styles: list[tuple[str | None, str | None, bool]] = []
        self._rules_values = None
        self._profile = None
        self._color_sig = None
        self._confirming: set[str] = set()
        self.session = 0  # +1 на кожну нову сесію: відкладена команда не піде в наступне підключення
        if live:
            self.reload()
            settings.changed.connect(self._on_settings)

    def profile_name(self) -> str:
        cb = getattr(self.view, "profile_name_cb", None)
        return (cb() if cb else "") or ""

    def _connected(self) -> bool:
        cb = getattr(self.view, "connected_cb", None)
        return bool(cb()) if cb else True

    @staticmethod
    def _color_state():
        return theme.signature(), settings.get("console_bg")

    def _on_settings(self):
        # settings.changed приходить на зміну будь-якого ключа — порівнюємо лише свої значення
        values = [settings.get(k) for k in core.SETTINGS_KEYS]
        if values != self._rules_values or self.profile_name() != self._profile:
            self.reload()
        elif self._color_state() != self._color_sig:
            self._recolor()
        else:
            return
        self.view.update()

    def sync_profile(self):
        """Профіль підключення змінився (інше підключення, перейменування) — підхопити його правила."""
        if self.live and self.profile_name() != self._profile:
            self.reload()

    def reload(self):
        """Перечитати правила з налаштувань (і для поточного профілю)."""
        self._rules_values = copy.deepcopy(
            [settings.get(k) for k in core.SETTINGS_KEYS]
        )
        self._profile = self.profile_name()
        g, p, on, off = stored(self._profile)
        rules = core.effective_rules(g, p, on, off)
        self.highlighter.set_rules(rules)
        self.engine.set_rules(rules)
        self._recolor()

    def set_rules(self, rules: list[dict]):
        """Явний набір правил (перегляд у діалозі): лише підсвічування."""
        self.highlighter.set_rules(rules)
        self.engine.set_rules([])
        self._recolor()
        self.view.update()

    def _recolor(self):
        self._color_sig = self._color_state()
        bg = settings.get("console_bg") or "#0d1117"
        self._styles = [overlay_style(r, bg) for r in self.highlighter.rules]

    # ------------------------------------------------------------------ малювання
    def row_overlay(self, row, columns: int) -> dict | None:
        """{стовпчик: (колір тексту, колір тла, жирний)} для рядка екрана pyte або None, якщо збігів немає.
        Результат пошуку кешується за текстом рядка — незмінні рядки при перемальовці не скануються."""
        datas = [
            c.data if (c := row.get(x)) is not None else " " for x in range(columns)
        ]
        text = "".join(datas)
        cols = None  # None — символ i стоїть у стовпчику i (звичайний випадок)
        if len(text) != columns:  # широкі символи (друга половина — "") чи комбіновані
            cols = [x for x, d in enumerate(datas) for _ in d]
        spans = self.highlighter.spans(text.rstrip())
        if not spans:
            return None
        out = {}
        for s, e, idx in spans:
            st = self._styles[idx]
            for k in range(s, e):
                out.setdefault(cols[k] if cols else k, st)
        return out

    # -------------------------------------------------------------------- тригери
    def on_output(self, data: bytes, fullscreen: bool):
        """Нові байти, вже передані емулятору. fullscreen — vim/htop/less: тригери не перевіряються."""
        if not self.live:
            return
        self.sync_profile()
        if not self.engine:
            return
        if fullscreen:
            self.engine.skip(data)
            return
        for fire in self.engine.feed(data):
            self._run(fire)

    def reset(self):
        """Нова сесія: інший профіль, стан «лише раз» і незавершений рядок — з нуля."""
        self.session += 1
        self.engine.reset()
        if self.live:
            self.reload()

    def _title(self, rule: dict) -> str:
        name = rule.get("name") or rule.get("text") or _T("Тригер")
        return f"{self.profile_name() or 'SSH'} · {name}"

    def _run(self, fire: core.Fire):
        rule = fire.rule
        acts = core.rule_actions(rule)
        if "marker" in acts:
            self.view.add_marker_for(
                fire.line,
                fire.lines_after,
                fire.partial,
                rule.get("name") or fire.match,
            )
        if "notify" in acts:
            self.view.rule_notify.emit(
                self._title(rule),
                fire.line.strip()[:240],
                NOTIFY_KIND.get(rule.get("style"), "info"),
            )
        if "sound" in acts:
            beep()
        if "copy" in acts:
            QGuiApplication.clipboard().setText(fire.match)
        if "send" in acts:
            self._send(rule)

    def _send(self, rule: dict):
        payload = rule.get("payload") or ""
        if not payload or not self._connected():
            return
        if not rule.get("confirm", True):
            if self._allow_send(rule):
                self._emit_send(payload)
            return
        if rule["id"] in self._confirming:
            return
        self._confirming.add(rule["id"])
        session = self.session
        # не посеред обробки пакета: модальне вікно запускає власний цикл подій
        QTimer.singleShot(0, lambda: self._confirm(rule, payload, session))

    def _allow_send(self, rule: dict) -> bool:
        if self.engine.allow_send(rule):
            return True
        self.view.rule_notify.emit(
            self._title(rule),
            _T(
                "Команда тригера виконувалась надто часто — правило призупинено до наступного збереження правил."
            ),
            "warning",
        )
        return False

    def _confirm(self, rule: dict, payload: str, session: int):
        try:
            if session != self.session or not self._connected():
                return
            shown = core.show_controls(
                (escape_text_to_bytes(payload) + b"\r").decode("utf-8", "replace")
            )
            box = MessageBox(
                _T("Виконати команду тригера?"),
                _TF(
                    "Правило «{0}» хоче виконати в терміналі:\n\n{1}",
                    rule.get("name") or rule.get("text"),
                    shown,
                ),
                self.view.window(),
            )
            box.yesButton.setText(_T("Виконати"))
            box.cancelButton.setText(_T("Пропустити"))
            # безпечна дія за замовчуванням: Enter = «Пропустити», «Виконати» — активна лише через мить
            box.yesButton.setAutoDefault(False)
            box.cancelButton.setDefault(True)
            box.cancelButton.setFocus()
            box.yesButton.setEnabled(False)
            arm = QTimer(box)
            arm.setSingleShot(True)
            arm.timeout.connect(lambda: box.yesButton.setEnabled(True))
            arm.start(CONFIRM_ARM_MS)
            if not box.exec():
                self.engine.forget(rule)  # відмова не витрачає cooldown і «лише раз»
                return
            if session == self.session and self._connected() and self._allow_send(rule):
                self._emit_send(payload)
        finally:
            self._confirming.discard(rule["id"])

    def _emit_send(self, payload: str):
        self.view.send_bytes.emit(escape_text_to_bytes(payload) + b"\r")

    # ---------------------------------------------------------------------- меню
    def extend_menu(self, menu: QMenu, absrow: int):
        """Пункти правил і позначок для контекстного меню термінала."""
        menu.addSeparator()
        menu.addAction(
            theme_icon(FIF.HIGHTLIGHT),
            _T("Підсвічування і тригери…"),
            lambda: open_rules_dialog(self.view),
        )
        sel = self.view.selected_text().strip()
        a = menu.addAction(
            theme_icon(FIF.ADD),
            _T("Правило з виділеного…"),
            lambda: open_rules_dialog(self.view, new_text=sel),
        )
        a.setEnabled(bool(sel) and "\n" not in sel and len(sel) <= 200)
        sub = menu.addMenu(theme_icon(FIF.FLAG), _T("Позначки"))
        sub.addAction(
            _T("Позначити цей рядок"),
            lambda: self.view.add_marker(absrow, _T("вручну")),
        )
        fill_markers_menu(self.view, sub)


# ------------------------------------------------------------------------- позначки, панель
def fill_markers_menu(view, menu: QMenu):
    """Навігація по позначках і список останніх позначок (від нових до старих)."""
    has = bool(view.marker_rows())
    a = menu.addAction(
        theme_icon(FIF.UP),
        _T("Попередня позначка\tCtrl+Shift+PgUp"),
        lambda: view.goto_marker(-1),
    )
    a.setEnabled(has)
    a = menu.addAction(
        theme_icon(FIF.DOWN),
        _T("Наступна позначка\tCtrl+Shift+PgDown"),
        lambda: view.goto_marker(1),
    )
    a.setEnabled(has)
    items = view.marker_rows()
    if items:
        menu.addSeparator()
        for absrow, m in list(reversed(items))[:MENU_MARKERS]:
            text = f"{time.strftime('%H:%M:%S', time.localtime(m['ts']))}   {m['label'][:60]}"
            menu.addAction(
                theme_icon(FIF.FLAG), text, lambda r=absrow: view.scroll_to_row(r)
            )
        if len(items) > MENU_MARKERS:
            hint = menu.addAction(_TF("… ще {0}", len(items) - MENU_MARKERS))
            hint.setEnabled(False)
        menu.addSeparator()
        menu.addAction(
            theme_icon(FIF.DELETE), _T("Очистити позначки"), view.clear_markers
        )


class TermRulesBar(QWidget):
    """Кнопки над терміналом (кут вкладок): правила, позначки з лічильником, попередня / наступна позначка."""

    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, SPACE["xs"], 0)
        lay.setSpacing(SPACE["xxs"])
        self.btn_rules = TransparentToolButton(FIF.HIGHTLIGHT)
        self.btn_rules.setToolTip(_T("Підсвічування і тригери"))
        self.btn_rules.clicked.connect(lambda: open_rules_dialog(self.view))
        self.btn_prev = TransparentToolButton(FIF.UP)
        self.btn_prev.setToolTip(_T("Попередня позначка (Ctrl+Shift+PgUp)"))
        self.btn_prev.clicked.connect(lambda: self.view.goto_marker(-1))
        self.btn_marks = TransparentPushButton(FIF.FLAG, "0")
        self.btn_marks.setToolTip(_T("Позначки: рядки, позначені тригерами або вручну"))
        self.btn_marks.clicked.connect(self._menu)
        self.btn_next = TransparentToolButton(FIF.DOWN)
        self.btn_next.setToolTip(_T("Наступна позначка (Ctrl+Shift+PgDown)"))
        self.btn_next.clicked.connect(lambda: self.view.goto_marker(1))
        for b in (self.btn_prev, self.btn_marks, self.btn_next, self.btn_rules):
            b.setFixedHeight(28)
            lay.addWidget(b)
        for b in (self.btn_prev, self.btn_next, self.btn_rules):
            b.setFixedWidth(28)
            b.setIconSize(QSize(14, 14))
        self.btn_marks.setIconSize(QSize(14, 14))
        view.markers_changed.connect(self._update)
        self._update()
        self.setMinimumWidth(self.sizeHint().width())

    def _update(self):
        n = len(self.view.marker_rows())
        self.btn_marks.setText(str(n))
        for b in (self.btn_prev, self.btn_next):
            b.setEnabled(n > 0)

    def _menu(self):
        m = QMenu(self)
        fill_markers_menu(self.view, m)
        m.exec(self.btn_marks.mapToGlobal(self.btn_marks.rect().bottomLeft()))


# ---------------------------------------------------------------------------------- діалог
class _Card(QFrame):
    """Картка редактора з заголовком (кольори — з токенів, перефарбовується при зміні теми)."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("trcard")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(SPACE["lg"], SPACE["md"], SPACE["lg"], SPACE["md"])
        self.body.setSpacing(SPACE["sm"])
        self.body.addWidget(StrongBodyLabel(title))
        self._restyle()
        settings.changed.connect(self._restyle)

    def _restyle(self):
        if not theme_changed(self):
            return
        t = tok()
        self.setStyleSheet(
            f"QFrame#trcard {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: {RADIUS['lg']}px; }}"
        )


class _RuleRow(QWidget):
    """Рядок списку правил: перемикач, колір підсвічування, назва й короткий опис."""

    def __init__(self, rule: dict, on_toggle, parent=None):
        super().__init__(parent)
        self.rule = rule
        lay = QHBoxLayout(self)
        lay.setContentsMargins(SPACE["sm"], SPACE["xs"], SPACE["sm"], SPACE["xs"])
        lay.setSpacing(SPACE["sm"])
        self.check = CheckBox()
        self.check.setFixedWidth(28)
        self.check.setChecked(bool(rule.get("enabled", True)))
        self.check.toggled.connect(lambda on: on_toggle(self.rule, on))
        lay.addWidget(self.check)
        self.icon = QLabel()
        self.icon.setFixedSize(14, 14)
        lay.addWidget(self.icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.name = BodyLabel()
        self.desc = set_secondary(CaptionLabel())
        for lab in (self.name, self.desc):
            lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            col.addWidget(lab)
        lay.addLayout(col, 1)
        self.set_rule(rule)

    def set_rule(self, rule: dict):
        self.rule = rule
        self.icon.setPixmap(swatch(rule).pixmap(QSize(14, 14)))
        self._texts = (
            rule.get("name") or rule.get("text") or _T("Без назви"),
            describe(rule),
        )
        self._elide()

    def _elide(self):
        w = max(40, self.name.width())
        for lab, text in zip((self.name, self.desc), self._texts):
            lab.setText(
                lab.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, w)
            )

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()


def _row(*widgets, stretch_first: bool = False) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(SPACE["sm"])
    for i, w in enumerate(widgets):
        lay.addWidget(w, 1 if (stretch_first and i == 0) else 0)
    if not stretch_first:
        lay.addStretch(1)
    return lay


class TermRulesDialog(QDialog):
    """Правила підсвічування і тригерів: глобальні, профілю, вбудовані; редактор і перегляд на зразку / терміналі."""

    def __init__(self, view, parent=None, new_text: str = ""):
        super().__init__(parent)
        self.view = view
        self.profile = view.rules.profile_name() if view is not None else ""
        self.setWindowTitle(_T("Підсвічування і тригери"))
        self.resize(1080, 800)
        self.setMinimumSize(860, 640)
        g, p, on, off = stored(self.profile)
        self.lists = {"global": g, "profile": p, "builtin": core.builtin_rules()}
        for r in self.lists["builtin"]:
            r["enabled"] = r["id"] not in off
        self.builtin_on = on
        self.scope = "profile" if p and self.profile else "global"
        self.cur = -1
        self._loading = False
        self._preview_timer = QTimer(
            self, singleShot=True, interval=150, timeout=self._refresh_preview
        )
        self._build()
        if new_text:
            self.scope = "global"
            self.lists["global"].append(
                core.new_rule(name=new_text[:40], text=new_text, style="accent")
            )
            self._set_scope("global", select=len(self.lists["global"]) - 1)
        else:
            self._set_scope(self.scope, select=0)

    # ------------------------------------------------------------------ побудова
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["xl"], SPACE["lg"], SPACE["xl"], SPACE["lg"])
        root.setSpacing(SPACE["md"])
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(SPACE["xxs"])
        col.addWidget(SubtitleLabel(_T("Підсвічування і тригери")))
        col.addWidget(
            set_secondary(
                CaptionLabel(
                    _T(
                        "Підсвічування фарбує збіги поверх виводу (кольори віддаленої сторони не змінюються); "
                        "тригер виконує дію, коли в терміналі з'являється рядок зі збігом."
                    )
                )
            )
        )
        head.addLayout(col, 1)
        root.addLayout(head)

        self.nav = SegmentedWidget()
        self.nav.addItem("global", _T("Глобальні"), lambda: self._set_scope("global"))
        self.nav.addItem(
            "profile",
            _TF("Профіль «{0}»", self.profile) if self.profile else _T("Профіль"),
            lambda: self._set_scope("profile"),
        )
        self.nav.addItem("builtin", _T("Вбудовані"), lambda: self._set_scope("builtin"))
        if not self.profile:
            self.nav.items["profile"].setEnabled(False)
            self.nav.items["profile"].setToolTip(
                _T("Підключіться через збережений профіль, щоб додати його правила")
            )
        root.addLayout(_row(self.nav))

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_list_side())
        split.addWidget(self._build_editor())
        split.setSizes([380, 680])
        root.addWidget(split, 1)
        root.addWidget(self._build_preview())

        foot = QHBoxLayout()
        foot.setSpacing(SPACE["sm"])
        b = PushButton(FIF.DOWNLOAD, _T("Імпорт…"))
        b.clicked.connect(self._import)
        foot.addWidget(b)
        b = PushButton(FIF.SHARE, _T("Експорт…"))
        b.clicked.connect(self._export)
        foot.addWidget(b)
        foot.addStretch(1)
        b = PushButton(_T("Скасувати"))
        b.clicked.connect(self.reject)
        foot.addWidget(b)
        self.btn_save = PrimaryPushButton(FIF.SAVE, _T("Зберегти"))
        self.btn_save.clicked.connect(self._save)
        foot.addWidget(self.btn_save)
        root.addLayout(foot)

    def _build_list_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, SPACE["sm"], 0)
        lay.setSpacing(SPACE["sm"])
        self.builtin_switch = CheckBox(_T("Увімкнути вбудований набір"))
        self.builtin_switch.setChecked(self.builtin_on)
        self.builtin_switch.toggled.connect(self._on_builtin_switch)
        lay.addWidget(self.builtin_switch)
        self.list_stack = QStackedWidget()
        self.list = ListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._select)
        self.list_stack.addWidget(self.list)
        self.empty = EmptyState(
            FIF.HIGHTLIGHT,
            _T("Правил ще немає"),
            _T("Додайте своє правило або візьміть готове з шаблону."),
            _T("Додати правило"),
        )
        self.empty.action_clicked.connect(self._add)
        self.list_stack.addWidget(self.empty)
        lay.addWidget(self.list_stack, 1)
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["xs"])
        self.btn_add = PushButton(FIF.ADD, _T("Додати"))
        self.btn_add.clicked.connect(self._add)
        self.btn_preset = PushButton(FIF.COPY, _T("Шаблон"))
        self.btn_preset.clicked.connect(self._preset_menu)
        bar.addWidget(self.btn_add)
        bar.addWidget(self.btn_preset)
        bar.addStretch(1)
        self.btn_up = TransparentToolButton(FIF.UP)
        self.btn_up.setToolTip(_T("Вище (вищий пріоритет при перетині)"))
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down = TransparentToolButton(FIF.DOWN)
        self.btn_down.setToolTip(_T("Нижче"))
        self.btn_down.clicked.connect(lambda: self._move(1))
        self.btn_del = TransparentToolButton(FIF.DELETE)
        self.btn_del.setToolTip(_T("Видалити правило"))
        self.btn_del.clicked.connect(self._delete)
        for b in (self.btn_up, self.btn_down, self.btn_del):
            bar.addWidget(b)
        lay.addLayout(bar)
        return w

    def _build_editor(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        inner = QWidget()
        inner.setObjectName("treditor")
        inner.setStyleSheet("QWidget#treditor { background: transparent; }")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(SPACE["sm"], 0, SPACE["xs"], 0)
        lay.setSpacing(SPACE["md"])
        self.editor_note = set_secondary(
            CaptionLabel(
                _T(
                    "Вбудовані правила можна лише вмикати й вимикати. Щоб змінити — візьміть шаблон у «Глобальних»."
                )
            )
        )
        self.editor_note.setWordWrap(True)
        lay.addWidget(self.editor_note)

        c = _Card(_T("Збіг"))
        self.ed_name = LineEdit()
        self.ed_name.setPlaceholderText(_T("Назва правила"))
        self.ed_name.textChanged.connect(self._changed)
        c.body.addWidget(self.ed_name)
        self.ed_text = LineEdit()
        self.ed_text.setFont(mono_font(10))
        self.ed_text.setPlaceholderText(r"error|fail  ·  192\.168\.\d+\.\d+")
        self.ed_text.textChanged.connect(self._changed)
        self.ed_cond = ComboBox()
        for k, t in MATCH_TITLES:
            self.ed_cond.addItem(t, userData=k)
        self.ed_cond.currentIndexChanged.connect(self._changed)
        self.ed_case = CheckBox(_T("Регістр"))
        self.ed_case.setToolTip(_T("Враховувати великі й малі літери"))
        self.ed_case.toggled.connect(self._changed)
        c.body.addLayout(
            _row(self.ed_text, self.ed_cond, self.ed_case, stretch_first=True)
        )
        self.ed_error = CaptionLabel("")
        set_kind_color(self.ed_error, "err")
        self.ed_error.setWordWrap(True)
        c.body.addWidget(self.ed_error)
        lay.addWidget(c)

        c = _Card(_T("Підсвічування"))
        self.ed_style = ComboBox()
        for k, t in STYLE_TITLES:
            self.ed_style.addItem(t, userData=k)
        self.ed_style.currentIndexChanged.connect(self._changed)
        self.ed_color = PushButton(_T("Колір…"))
        self.ed_color.clicked.connect(self._pick_color)
        self.ed_mode = ComboBox()
        self.ed_mode.addItem(_T("Колір тексту"), userData="fg")
        self.ed_mode.addItem(_T("Тло збігу"), userData="bg")
        self.ed_mode.currentIndexChanged.connect(self._changed)
        self.ed_bold = CheckBox(_T("Жирний"))
        self.ed_bold.toggled.connect(self._changed)
        c.body.addLayout(_row(self.ed_style, self.ed_color, self.ed_mode, self.ed_bold))
        lay.addWidget(c)

        c = _Card(_T("Тригер"))
        self.ed_acts = {}
        acts = QGridLayout()
        acts.setHorizontalSpacing(SPACE["lg"])
        acts.setVerticalSpacing(SPACE["sm"])
        for i, (k, t) in enumerate(ACTION_TITLES):
            cb = CheckBox(t)
            cb.toggled.connect(self._changed)
            self.ed_acts[k] = cb
            acts.addWidget(cb, i // 3, i % 3)
        acts.setColumnStretch(3, 1)
        c.body.addLayout(acts)
        self.ed_payload = LineEdit()
        self.ed_payload.setFont(mono_font(10))
        self.ed_payload.setPlaceholderText(_T("команда, напр. root або dmesg | tail"))
        self.ed_payload.textChanged.connect(self._changed)
        self.ed_confirm = CheckBox(_T("Питати перед виконанням"))
        self.ed_confirm.toggled.connect(self._changed)
        self.ed_cooldown = DoubleSpinBox()
        self.ed_cooldown.setRange(0, 86400)
        self.ed_cooldown.setDecimals(1)
        self.ed_cooldown.setSuffix(_T(" с"))
        self.ed_cooldown.valueChanged.connect(self._changed)
        self.ed_rate = SpinBox()
        self.ed_rate.setRange(1, 60)
        self.ed_rate.setToolTip(
            _T("Захист від циклу: якщо команда спрацює частіше — правило призупиниться")
        )
        self.ed_rate.valueChanged.connect(self._changed)
        self.ed_once = CheckBox(_T("Лише раз за сесію"))
        self.ed_once.toggled.connect(self._changed)
        # поля команди — лише коли вибрано «Виконати команду»
        self.send_box = QWidget()
        sb = QVBoxLayout(self.send_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(SPACE["sm"])
        sb.addWidget(self.ed_payload)
        lab_rate = BodyLabel(_T("Команд за хвилину, макс."))
        sb.addLayout(_row(self.ed_confirm, lab_rate, self.ed_rate))
        c.body.addWidget(self.send_box)
        c.body.addLayout(
            _row(BodyLabel(_T("Не частіше ніж раз на")), self.ed_cooldown, self.ed_once)
        )
        self.ed_count = set_secondary(CaptionLabel(""))
        c.body.addWidget(self.ed_count)
        lay.addWidget(c)
        lay.addStretch(1)
        scroll.setWidget(inner)
        self.editor = inner
        return scroll

    def _build_preview(self) -> QWidget:
        from .terminal_widget import TerminalView

        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(SPACE["sm"])
        self.pv_src = SegmentedWidget()
        self.pv_src.addItem("sample", _T("Зразок"), lambda: self._refresh_preview())
        self.pv_src.addItem(
            "term",
            _TF("Термінал · останні {0} рядків", PREVIEW_LINES),
            lambda: self._refresh_preview(),
        )
        self.pv_src.setCurrentItem("sample")
        if self.view is None:
            self.pv_src.items["term"].setEnabled(False)
        self.pv_stats = set_secondary(CaptionLabel(""))
        top = QHBoxLayout()
        top.addWidget(StrongBodyLabel(_T("Перегляд")))
        top.addSpacing(SPACE["sm"])
        top.addWidget(self.pv_src)
        top.addStretch(1)
        top.addWidget(self.pv_stats)
        lay.addLayout(top)
        self.preview = TerminalView(cols=110, rows=9, font_size=13, live_rules=False)
        self.preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.preview.setFixedHeight(self.preview.ch * 9 + 2)
        self.preview.resized.connect(lambda *_: self._preview_timer.start())
        frame = QFrame()
        frame.setObjectName("trpreview")
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(1, 1, 1, 1)
        fl.addWidget(self.preview)
        frame.setStyleSheet(
            f"QFrame#trpreview {{ border: 1px solid {tok()['border_strong']};"
            f" border-radius: {RADIUS['md']}px; background: {settings.get('console_bg')}; }}"
        )
        lay.addWidget(frame)
        return w

    # ------------------------------------------------------------------- список
    def _rules(self) -> list[dict]:
        return self.lists[self.scope]

    def _set_scope(self, scope: str, select: int = 0):
        self.scope = scope
        self.nav.setCurrentItem(scope)
        self._fill(select)

    def _fill(self, select: int = 0):
        self._loading = True
        self.list.clear()
        for r in self._rules():
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 54))
            it.setToolTip(describe(r))
            self.list.addItem(it)
            self.list.setItemWidget(it, _RuleRow(r, self._on_rule_toggled))
        self._loading = False
        builtin = self.scope == "builtin"
        self.builtin_switch.setVisible(builtin)
        self.list.setEnabled(not builtin or self.builtin_on)
        for b in (
            self.btn_add,
            self.btn_preset,
            self.btn_up,
            self.btn_down,
            self.btn_del,
        ):
            b.setVisible(not builtin)
        self.list_stack.setCurrentWidget(self.list if self._rules() else self.empty)
        n = len(self._rules())
        self.cur = -1
        if n:
            self.list.setCurrentRow(max(0, min(select, n - 1)))
        else:
            self._select(-1)
        self._update_nav_counts()
        self._preview_timer.start()

    def _update_nav_counts(self):
        for key, base in (
            ("global", _T("Глобальні")),
            (
                "profile",
                _TF("Профіль «{0}»", self.profile) if self.profile else _T("Профіль"),
            ),
        ):
            n = len(self.lists[key])
            self.nav.items[key].setText(f"{base} · {n}" if n else base)

    def _on_rule_toggled(self, rule: dict, on: bool):
        rule["enabled"] = on
        self._preview_timer.start()

    def _on_builtin_switch(self, on: bool):
        self.builtin_on = on
        self.list.setEnabled(on)
        self._preview_timer.start()

    def _add(self, preset: dict | None = None):
        if self.scope == "builtin":
            self._set_scope("global")
        rule = (
            core.new_rule(**preset)
            if preset
            else core.new_rule(name=_T("Нове правило"), style="accent")
        )
        if len(self._rules()) >= core.MAX_RULES:
            return
        self._rules().append(rule)
        self._fill(len(self._rules()) - 1)
        self.ed_text.setFocus()

    def _preset_menu(self):
        m = QMenu(self)
        for key, title in PRESET_TITLES.items():
            m.addAction(
                title, lambda k=key, t=title: self._add(dict(core.PRESETS[k], name=t))
            )
        m.exec(self.btn_preset.mapToGlobal(self.btn_preset.rect().bottomLeft()))

    def _delete(self):
        if 0 <= self.cur < len(self._rules()) and self.scope != "builtin":
            self._rules().pop(self.cur)
            self._fill(self.cur)

    def _move(self, step: int):
        rules = self._rules()
        i, j = self.cur, self.cur + step
        if self.scope == "builtin" or not (0 <= i < len(rules) and 0 <= j < len(rules)):
            return
        rules[i], rules[j] = rules[j], rules[i]
        self._fill(j)

    # ------------------------------------------------------------------ редактор
    def _select(self, row: int):
        self.cur = row
        rules = self._rules()
        has = 0 <= row < len(rules)
        self.editor.setEnabled(has and self.scope != "builtin")
        self.editor_note.setVisible(self.scope == "builtin")
        r = rules[row] if has else core.new_rule()
        self._loading = True
        self.ed_name.setText(r.get("name", ""))
        self.ed_text.setText(r.get("text", ""))
        self.ed_cond.setCurrentIndex(max(0, self.ed_cond.findData(r.get("cond"))))
        self.ed_case.setChecked(bool(r.get("case")))
        self.ed_style.setCurrentIndex(
            max(0, self.ed_style.findData(r.get("style") or ""))
        )
        self.ed_mode.setCurrentIndex(
            max(0, self.ed_mode.findData(r.get("mode") or "fg"))
        )
        self.ed_bold.setChecked(bool(r.get("bold")))
        acts = core.rule_actions(r)
        for k, cb in self.ed_acts.items():
            cb.setChecked(k in acts)
        self.ed_payload.setText(r.get("payload", ""))
        self.ed_confirm.setChecked(bool(r.get("confirm", True)))
        self.ed_cooldown.setValue(float(r.get("cooldown") or 0))
        self.ed_rate.setValue(int(r.get("max_per_min") or core.DEFAULT_MAX_PER_MIN))
        self.ed_once.setChecked(bool(r.get("once")))
        self._loading = False
        self._sync_editor(r)

    def _sync_editor(self, r: dict):
        style = r.get("style") or ""
        self.ed_color.setVisible(style == "custom")
        if style == "custom" and r.get("color"):
            self.ed_color.setIcon(swatch(r))
        for w in (self.ed_mode, self.ed_bold):
            w.setEnabled(bool(style))
        send = "send" in core.rule_actions(r)
        self.send_box.setVisible(send)
        err = core.rule_error(r)
        self.ed_error.setText(_TF("Помилка в regex: {0}", err) if err else "")
        self.ed_error.setVisible(bool(err))
        counts = self.view.rules.engine.counts if self.view is not None else {}
        n = counts.get(r.get("id"), 0)
        self.ed_count.setText(
            _TF("Спрацювань у цьому терміналі: {0}", n)
            if core.rule_actions(r)
            else _T("Дій не вибрано — правило лише підсвічує.")
        )

    def _changed(self, *_):
        if (
            self._loading
            or not (0 <= self.cur < len(self._rules()))
            or self.scope == "builtin"
        ):
            return
        r = self._rules()[self.cur]
        acts = [k for k, cb in self.ed_acts.items() if cb.isChecked()]
        r.update(
            name=self.ed_name.text().strip(),
            text=self.ed_text.text(),
            cond=self.ed_cond.currentData(),
            case=self.ed_case.isChecked(),
            style=self.ed_style.currentData() or "",
            mode=self.ed_mode.currentData() or "fg",
            bold=self.ed_bold.isChecked(),
            action=acts[0] if acts else "",
            also=acts[1:],
            payload=self.ed_payload.text(),
            confirm=self.ed_confirm.isChecked(),
            cooldown=self.ed_cooldown.value(),
            max_per_min=self.ed_rate.value(),
            once=self.ed_once.isChecked(),
        )
        if r["style"] == "custom" and not r.get("color"):
            r["color"] = settings.get("accent") or "#3b82f6"
        it = self.list.item(self.cur)
        if it is not None:
            it.setToolTip(describe(r))
            self.list.itemWidget(it).set_rule(r)
        self._sync_editor(r)
        self._preview_timer.start()

    def _pick_color(self):
        if not (0 <= self.cur < len(self._rules())):
            return
        r = self._rules()[self.cur]
        c = QColorDialog.getColor(
            QColor(r.get("color") or "#3b82f6"), self, _T("Колір підсвічування")
        )
        if c.isValid():
            r["color"] = c.name()
            self._changed()

    # ------------------------------------------------------------------ перегляд
    def current_rules(self) -> list[dict]:
        off = [r["id"] for r in self.lists["builtin"] if not r.get("enabled", True)]
        return core.effective_rules(
            self.lists["global"], self.lists["profile"], self.builtin_on, off
        )

    def _preview_text(self) -> str:
        if self.pv_src.currentRouteKey() == "term" and self.view is not None:
            lines = self.view.full_text().rstrip("\n").split("\n")[-PREVIEW_LINES:]
            return "\r\n".join(lines)
        return SAMPLE

    def _refresh_preview(self):
        rules = self.current_rules()
        self.preview.rules.set_rules(rules)
        self.preview.reset()
        text = self._preview_text()
        self.preview.feed(text.encode("utf-8"))
        hl = self.preview.rules.highlighter
        lines = [core.clean_line(x) for x in text.split("\n")]
        hits = sum(len(hl.spans(x.rstrip())) for x in lines)
        hit_lines = sum(1 for x in lines if hl.spans(x.rstrip()))
        trig = [
            (r, rx)
            for r in rules
            if core.rule_actions(r) and (rx := core.compile_rule(r))
        ]
        fired = sum(1 for x in lines for _, rx in trig if rx.search(x))
        self.pv_stats.setText(
            _TF(
                "Збігів підсвічування: {0} у {1} рядках · спрацювань тригерів: {2}",
                hits,
                hit_lines,
                fired,
            )
        )

    # -------------------------------------------------------------- імпорт / експорт
    def _export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, _T("Експорт правил"), "ssh-term-rules.json", "JSON (*.json)"
        )
        if not path:
            return
        data = {
            "format": "edt-ssh-term-rules",
            "version": 1,
            "rules": self.lists["global"] + self.lists["profile"],
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, _T("Імпорт правил"), "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            MessageBox(_T("Не вдалося імпортувати"), str(e), self).exec()
            return
        added, commands, rejected = import_rules(
            data, self.lists["global"] if self.scope == "builtin" else self._rules()
        )
        self._set_scope(
            "global" if self.scope == "builtin" else self.scope,
            select=len(self._rules()) - added,
        )
        if commands or rejected:
            MessageBox(
                _T("Імпорт правил"), import_summary(added, commands, rejected), self
            ).exec()

    def _save(self):
        off = [r["id"] for r in self.lists["builtin"] if not r.get("enabled", True)]
        save(
            self.profile,
            self.lists["global"],
            self.lists["profile"],
            self.builtin_on,
            off,
        )
        self.accept()


def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def import_rules(data: object, target: list[dict]) -> tuple[int, int, int]:
    """Додати правила з JSON (експорт цього діалогу, просто список або тригери Serial-монітора) у target.
    Шаблони перевіряються як у редакторі; правила з дією «виконати команду» додаються вимкненими, з підтвердженням
    і лімітами не м'якшими за типові. Повторні id отримують нові.
    Повертає (додано, з них вимкнених правил з командою, відхилено)."""
    items = data.get("rules") if isinstance(data, dict) else data
    ids = {r["id"] for r in target}
    added = commands = rejected = 0
    for r in core.sanitize_rules(items):
        if len(target) >= core.MAX_RULES:
            break
        # умови Serial без тексту (тиша, CRC, поле), помилковий чи небезпечний regex — не беремо
        if (
            r.get("cond") not in core.MATCH_KINDS
            or core.rule_error(r)
            or core.compile_rule(r) is None
        ):
            rejected += 1
            continue
        if r["id"] in ids:
            r["id"] = core.new_rule()["id"]
        if "send" in core.rule_actions(r):
            per_min = int(_number(r.get("max_per_min"), core.DEFAULT_MAX_PER_MIN))
            r.update(
                enabled=False,
                confirm=True,
                max_per_min=max(1, min(per_min, core.DEFAULT_MAX_PER_MIN)),
                cooldown=max(_number(r.get("cooldown"), 0.0), core.DEFAULT_COOLDOWN_S),
            )
            commands += 1
        ids.add(r["id"])
        target.append(r)
        added += 1
    return added, commands, rejected


def import_summary(added: int, commands: int, rejected: int) -> str:
    """Текст підсумку імпорту для користувача."""
    text = _TF("Імпортовано правил: {0}.", added)
    if commands:
        text += "\n\n" + _TF(
            "Правил, що виконують команди: {0} — їх вимкнено. Перевірте команду перед увімкненням.",
            commands,
        )
    if rejected:
        text += "\n\n" + _TF(
            "Пропущено: {0} (помилковий або небезпечний шаблон чи умова, якої немає в терміналі).",
            rejected,
        )
    return text


def open_rules_dialog(view, new_text: str = "") -> bool:
    """Відкрити діалог правил для термінала view; True — правила збережено."""
    dlg = TermRulesDialog(
        view, view.window() if view is not None else None, new_text=new_text
    )
    return bool(dlg.exec())
