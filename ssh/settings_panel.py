"""Вкладка «Налаштування»: тема, кольори, шрифти, поведінка. Усе зберігається в config."""
from core.i18n import _T, _TF
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea, QPushButton, QColorDialog,
    QFontComboBox, QSpinBox, QTextEdit, QFrame, QCheckBox, QMessageBox
)
from qfluentwidgets import CardWidget, SubtitleLabel, BodyLabel, ComboBox, PushButton

from . import ansi_console
from . import profiles_io
from . import secrets_store
from core.app_settings import settings, CONSOLE_PRESETS, ACCENT_PRESETS, config_path


def _swatch_css(color, size=28, selected=False):
    border = "2px solid #ffffff" if selected else "1px solid #888888"
    return f"QPushButton {{ background:{color}; border:{border}; border-radius:6px; min-width:{size}px; max-width:{size}px; min-height:{size}px; max-height:{size}px; }}"


class ColorButton(QPushButton):
    """Кнопка-зразок кольору; клік відкриває вибір кольору."""

    def __init__(self, on_pick, title=_T("Оберіть колір")):
        super().__init__("")
        self._on_pick = on_pick
        self._title = title
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(96, 30)
        self._color = "#000000"
        self.clicked.connect(self._pick)

    def set_color(self, color):
        self._color = color
        lum = QColor(color).lightness()
        txt = "#000000" if lum > 140 else "#ffffff"
        self.setText(color.upper())
        self.setStyleSheet(
            f"QPushButton {{ background:{color}; color:{txt}; border:1px solid #888; border-radius:6px; font-weight:600; }}")

    def _pick(self):
        c = QColorDialog.getColor(QColor(self._color), self, self._title)
        if c.isValid():
            self._on_pick(c.name())


class SettingsPanel(QWidget):
    test_notification = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        lay.addWidget(SubtitleLabel(_T("⚙️ Налаштування")))

        # ---------------- вигляд ----------------
        card = CardWidget()
        g = QGridLayout(card)
        g.setContentsMargins(18, 16, 18, 16)
        g.setHorizontalSpacing(14)
        g.setVerticalSpacing(12)
        g.addWidget(SubtitleLabel(_T("Загальний вигляд")), 0, 0, 1, 3)

        g.addWidget(BodyLabel(_T("Тема")), 1, 0)
        self.theme_combo = ComboBox()
        for text, value in ((_T("Як у системі"), "system"), (_T("Світла"), "light"), (_T("Темна"), "dark")):
            self.theme_combo.addItem(text, userData=value)
        self.theme_combo.currentIndexChanged.connect(
            lambda i: settings.update(theme=self.theme_combo.itemData(i)) if i >= 0 else None)
        g.addWidget(self.theme_combo, 1, 1)

        g.addWidget(BodyLabel(_T("Акцентний колір")), 2, 0)
        sw = QHBoxLayout()
        sw.setSpacing(8)
        self.accent_btns = []
        for col in ACCENT_PRESETS:
            b = QPushButton()
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, c=col: settings.update(accent=c))
            b.setProperty("accent", col)
            self.accent_btns.append(b)
            sw.addWidget(b)
        self.accent_custom = ColorButton(lambda c: settings.update(accent=c), _T("Акцентний колір"))
        sw.addWidget(self.accent_custom)
        sw.addStretch()
        g.addLayout(sw, 2, 1, 1, 2)
        lay.addWidget(card)

        # ---------------- консоль ----------------
        card2 = CardWidget()
        g2 = QGridLayout(card2)
        g2.setContentsMargins(18, 16, 18, 16)
        g2.setHorizontalSpacing(14)
        g2.setVerticalSpacing(12)
        g2.addWidget(SubtitleLabel(_T("Консоль, термінал і редактор файлів")), 0, 0, 1, 3)

        g2.addWidget(BodyLabel(_T("Готова схема")), 1, 0)
        self.preset_combo = ComboBox()
        for key in list(CONSOLE_PRESETS) + ["Власна"]:     # ключ зберігається в конфігу — показуємо переклад
            self.preset_combo.addItem(_T(key), userData=key)
        self.preset_combo.currentIndexChanged.connect(self._on_preset)
        g2.addWidget(self.preset_combo, 1, 1)

        g2.addWidget(BodyLabel(_T("Колір фону")), 2, 0)
        self.bg_btn = ColorButton(lambda c: settings.update(console_bg=c, console_preset="Власна"), _T("Колір фону консолі"))
        g2.addWidget(self.bg_btn, 2, 1, Qt.AlignmentFlag.AlignLeft)

        g2.addWidget(BodyLabel(_T("Колір тексту")), 3, 0)
        self.fg_btn = ColorButton(lambda c: settings.update(console_fg=c, console_preset="Власна"), _T("Колір тексту консолі"))
        g2.addWidget(self.fg_btn, 3, 1, Qt.AlignmentFlag.AlignLeft)

        g2.addWidget(BodyLabel(_T("Шрифт")), 4, 0)
        self.font_combo = QFontComboBox()
        self.font_combo.setFontFilters(QFontComboBox.FontFilter.MonospacedFonts)
        self.font_combo.setMinimumWidth(260)
        self.font_combo.setMinimumHeight(32)
        self.font_combo.currentFontChanged.connect(lambda f: settings.update(console_font=f.family()))
        g2.addWidget(self.font_combo, 4, 1, Qt.AlignmentFlag.AlignLeft)

        g2.addWidget(BodyLabel(_T("Розмір шрифту")), 5, 0)
        self.size_spin = QSpinBox()
        self.size_spin.setMinimumHeight(32)
        self.size_spin.setMinimumWidth(110)
        self.size_spin.setRange(8, 28)
        self.size_spin.setSuffix(" px")
        self.size_spin.valueChanged.connect(lambda v: settings.update(console_font_size=v))
        g2.addWidget(self.size_spin, 5, 1, Qt.AlignmentFlag.AlignLeft)

        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(150)
        g2.addWidget(self.preview, 6, 0, 1, 3)
        lay.addWidget(card2)

        # ---------------- поведінка ----------------
        card3 = CardWidget()
        g3 = QGridLayout(card3)
        g3.setContentsMargins(18, 16, 18, 16)
        g3.setHorizontalSpacing(14)
        g3.addWidget(SubtitleLabel(_T("Файловий менеджер")), 0, 0, 1, 3)
        g3.addWidget(BodyLabel(_T("Утримання перед перенесенням файлу/папки")), 1, 0)
        self.hold_spin = QSpinBox()
        self.hold_spin.setMinimumHeight(32)
        self.hold_spin.setMinimumWidth(110)
        self.hold_spin.setRange(1, 10)
        self.hold_spin.setSuffix(_T(" с"))
        self.hold_spin.valueChanged.connect(lambda v: settings.update(hold_seconds=v))
        g3.addWidget(self.hold_spin, 1, 1, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(card3)

        # ---------------- сповіщення ----------------
        from core.notifier import TIMEOUT_OPTS
        card_n = CardWidget()
        gn = QGridLayout(card_n)
        gn.setContentsMargins(18, 16, 18, 16)
        gn.setHorizontalSpacing(14)
        gn.setVerticalSpacing(10)
        gn.addWidget(SubtitleLabel(_T("🔔 Сповіщення")), 0, 0, 1, 3)
        gn.addWidget(BodyLabel(_T("Де показувати")), 1, 0)
        self.n_mode = ComboBox()
        for code, name in (("auto", _T("Авто: системні, коли вікно згорнуте, інакше у вікні")),
                           ("system", _T("Лише системні")), ("app", _T("Лише у вікні програми")),
                           ("off", _T("Не показувати"))):
            self.n_mode.addItem(name, userData=code)
        self.n_mode.currentIndexChanged.connect(lambda _i: settings.update(notify_mode=self.n_mode.currentData()))
        gn.addWidget(self.n_mode, 1, 1, 1, 2)
        gn.addWidget(BodyLabel(_T("Прибирати через")), 2, 0)
        self.n_timeout = ComboBox()
        for sec in TIMEOUT_OPTS:
            self.n_timeout.addItem(_TF("{0} с", sec) if sec else _T("не прибирати"), userData=sec)
        self.n_timeout.currentIndexChanged.connect(lambda _i: settings.update(notify_timeout=self.n_timeout.currentData()))
        gn.addWidget(self.n_timeout, 2, 1, Qt.AlignmentFlag.AlignLeft)
        self.n_transient = QCheckBox(_T("Не залишати в центрі сповіщень системи (зникли — і все)"))
        self.n_transient.toggled.connect(lambda on: settings.update(notify_transient=on))
        gn.addWidget(self.n_transient, 3, 0, 1, 3)
        self.n_group = QCheckBox(_T("Об'єднувати події, що прийшли одночасно, в одне сповіщення "
                                    "(наприклад, коли зникло кілька пристроїв)"))
        self.n_group.toggled.connect(lambda on: settings.update(notify_group=on))
        gn.addWidget(self.n_group, 4, 0, 1, 3)
        self.n_usb = QCheckBox(_T("Повідомляти про підключення й відключення USB-пристроїв"))
        self.n_usb.toggled.connect(lambda on: settings.update(notify_usb=on))
        gn.addWidget(self.n_usb, 5, 0, 1, 3)
        self.n_hints = QCheckBox(_T("Підказувати статтю чи майстер довідника, коли в лозі типова помилка "
                                    "(наприклад, «Failed to connect» від esptool)"))
        self.n_hints.toggled.connect(lambda on: settings.update(context_hints=on))
        gn.addWidget(self.n_hints, 6, 0, 1, 3)
        b_test = PushButton(_T("🔔 Показати тестове"))
        b_test.clicked.connect(self.test_notification.emit)
        gn.addWidget(b_test, 7, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(card_n)

        # ---------------- безпека ----------------
        card4 = CardWidget()
        g4 = QGridLayout(card4)
        g4.setContentsMargins(18, 16, 18, 16)
        g4.setHorizontalSpacing(14)
        g4.setVerticalSpacing(10)
        g4.addWidget(SubtitleLabel(_T("🔐 Безпека")), 0, 0, 1, 3)
        self.chk_secure = QCheckBox(_T("Зберігати паролі профілів у системному сховищі (а не у файлі)"))
        self.chk_secure.toggled.connect(self._on_secure_toggled)
        g4.addWidget(self.chk_secure, 1, 0, 1, 3)
        self.secure_status = BodyLabel("")
        self.secure_status.setWordWrap(True)
        g4.addWidget(self.secure_status, 2, 0, 1, 3)
        self.btn_migrate = PushButton(_T("🔐 Перенести паролі зараз"))
        self.btn_migrate.clicked.connect(self._migrate_now)
        g4.addWidget(self.btn_migrate, 3, 0)
        lay.addWidget(card4)

        # ---------------- програма: версія, оновлення, ярлик ----------------
        from core import desktop_entry
        from core.version import VERSION
        card5 = CardWidget()
        g5 = QGridLayout(card5)
        g5.setContentsMargins(18, 16, 18, 16)
        g5.setHorizontalSpacing(14)
        g5.setVerticalSpacing(10)
        g5.addWidget(SubtitleLabel(_T("📦 Програма")), 0, 0, 1, 3)
        from core.version import version_label
        g5.addWidget(BodyLabel(_TF('Версія {0}', version_label())), 1, 0)
        self.chk_updates = QCheckBox(_T("Перевіряти оновлення при запуску (запит до GitHub Releases, без ваших даних)"))
        self.chk_updates.toggled.connect(lambda on: settings.update(check_updates=on))
        g5.addWidget(self.chk_updates, 2, 0, 1, 3)
        self.chk_nightly = QCheckBox(_T("Пропонувати nightly-збірки (найсвіжіший код з main, можуть бути нестабільні)"))
        self.chk_nightly.toggled.connect(lambda on: settings.update(update_channel="nightly" if on else "stable"))
        g5.addWidget(self.chk_nightly, 3, 0, 1, 3)
        from core import i18n
        g5.addWidget(BodyLabel("Мова / Language"), 5, 0)
        self.lang_combo = ComboBox()
        for code, name in (("auto", _T("Авто (як у системі)")), ("uk", "Українська"), ("en", "English")):
            self.lang_combo.addItem(name, userData=code)
        self.lang_combo.currentIndexChanged.connect(self._on_language)
        g5.addWidget(self.lang_combo, 5, 1)
        self.lang_note = BodyLabel("")
        self.lang_note.setStyleSheet("color:#7d8590;")
        g5.addWidget(self.lang_note, 5, 2)
        self._lang_at_start = i18n.LANG
        btns = QHBoxLayout()
        b_check = PushButton(_T("🔄 Перевірити зараз"))
        b_check.clicked.connect(self._check_updates_now)
        btns.addWidget(b_check)
        self.btn_menu = PushButton("")
        self.btn_menu.clicked.connect(self._toggle_menu_entry)
        self.btn_menu.setVisible(desktop_entry.supported())
        btns.addWidget(self.btn_menu)
        b_bug = PushButton(_T("🐞 Повідомити про проблему"))
        b_bug.setToolTip(_T("Відкриє на GitHub новий issue з версією програми й системою (без ваших даних)"))
        b_bug.clicked.connect(self._report_problem)
        btns.addWidget(b_bug)
        b_log = PushButton(_T("📄 Журнал збоїв"))
        b_log.clicked.connect(self._open_crash_log)
        btns.addWidget(b_log)
        btns.addStretch()
        g5.addLayout(btns, 4, 0, 1, 3)
        lay.addWidget(card5)
        self._refresh_menu_btn()

        row = QHBoxLayout()
        btn_reset = PushButton(_T("↩ Скинути до стандартних"))
        btn_reset.clicked.connect(settings.reset)
        row.addWidget(btn_reset)
        path_lbl = BodyLabel(_TF('Конфіг: {0}', config_path()))
        path_lbl.setStyleSheet("color:#7d8590;")
        path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(path_lbl, 1)
        lay.addLayout(row)
        lay.addStretch()

        settings.changed.connect(self.refresh)
        self.refresh()
        self._refresh_security()

    def _report_problem(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from core import crash_report
        QDesktopServices.openUrl(QUrl(crash_report.issue_url("", "")))

    def _open_crash_log(self):
        import os
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from core.app_paths import data_file
        path = data_file("crash.log")
        if not os.path.exists(path):
            open(path, "a").close()
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _check_updates_now(self):
        w = self.window()
        if hasattr(w, "check_updates"):
            w.check_updates(manual=True)

    def _refresh_menu_btn(self):
        from core import desktop_entry
        self.btn_menu.setText(_T("🗑 Прибрати з меню програм") if desktop_entry.installed() else _T("📌 Додати в меню програм"))

    def _toggle_menu_entry(self):
        from core import desktop_entry
        try:
            if desktop_entry.installed():
                desktop_entry.uninstall()
            else:
                path = desktop_entry.install()
                QMessageBox.information(self, _T("Меню програм"), _TF("Ярлик створено:\n{0}\n\nПрограма з'явиться в меню (іноді — після повторного входу в систему). Якщо перемістите файл програми — натисніть кнопку ще раз.", path))
        except OSError as e:
            QMessageBox.warning(self, _T("Меню програм"), _TF('Не вдалося: {0}', e))
        self._refresh_menu_btn()

    def _refresh_security(self):
        avail = secrets_store.available()
        n_plain = profiles_io.plaintext_count()
        self.chk_secure.blockSignals(True)
        self.chk_secure.setChecked(bool(settings.get("secure_passwords")) and avail)
        self.chk_secure.setEnabled(avail)
        self.chk_secure.blockSignals(False)
        if avail:
            txt = _TF('✅ Сховище: <b>{0}</b>.', secrets_store.backend_name())
            if n_plain:
                txt += _TF(" <span style='color:#f87171'>⚠ Паролів у файлі відкритим текстом: {0}.</span>", n_plain)
            else:
                txt += _T(" Усі паролі захищені.")
        else:
            txt = (_TF('⚠️ Системне сховище недоступне: {0}. Паролі зберігаються у файлі профілів відкритим текстом{1}.', secrets_store.backend_name(), _TF(' ({0} шт.)', n_plain) if n_plain else ''))
        self.secure_status.setText(txt)
        self.btn_migrate.setEnabled(avail and n_plain > 0)

    def _on_secure_toggled(self, on):
        if on:
            settings.put(secure_passwords=True)
            n = profiles_io.migrate_plaintext_passwords()
            if n:
                QMessageBox.information(self, _T("Безпека"), _TF('{0} паролів перенесено в системне сховище.', n))
        else:
            r = QMessageBox.question(
                self, _T("Вимкнути захист"),
                _T("Паролі будуть записані у файл профілів ВІДКРИТИМ ТЕКСТОМ.\nПродовжити?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                self._refresh_security()
                return
            settings.put(secure_passwords=False)
            profiles_io.save_profiles(profiles_io.load_profiles(force=True))
        self._refresh_security()

    def _migrate_now(self):
        n = profiles_io.migrate_plaintext_passwords()
        QMessageBox.information(self, _T("Безпека"), _TF('Перенесено паролів: {0}', n))
        self._refresh_security()

    def _on_preset(self, idx):
        name = self.preset_combo.itemData(idx)
        if name in CONSOLE_PRESETS:
            settings.apply_preset(name)

    def _on_language(self, _i):
        from core import i18n
        code = self.lang_combo.currentData() or "auto"
        settings.update(language=code)
        changed = i18n.resolve_language(code) != self._lang_at_start
        # обидві мовою, бо користувач міг щойно обрати незнайому йому мову
        self.lang_note.setText("↻ Перезапустіть програму / Restart the app" if changed else "")

    def refresh(self):
        s = settings
        theme_index = self.theme_combo.findData(s.get("theme"))
        for w, v in ((self.theme_combo, max(theme_index, 0)),):
            w.blockSignals(True)
            w.setCurrentIndex(v)
            w.blockSignals(False)
        acc = s.get("accent")
        for b in self.accent_btns:
            b.setStyleSheet(_swatch_css(b.property("accent"), selected=(b.property("accent").lower() == acc.lower())))
        self.accent_custom.set_color(acc)
        for w, val in ((self.n_mode, s.get("notify_mode")), (self.n_timeout, s.get("notify_timeout"))):
            w.blockSignals(True)
            i = w.findData(val)
            w.setCurrentIndex(i if i >= 0 else 0)
            w.blockSignals(False)
        for w, key in ((self.n_transient, "notify_transient"), (self.n_group, "notify_group"), (self.n_usb, "notify_usb"),
                       (self.n_hints, "context_hints")):
            w.blockSignals(True)
            w.setChecked(bool(s.get(key)))
            w.blockSignals(False)
        self.chk_updates.blockSignals(True)
        self.chk_updates.setChecked(bool(s.get("check_updates")))
        self.chk_updates.blockSignals(False)
        self.chk_nightly.blockSignals(True)
        self.chk_nightly.setChecked(s.get("update_channel") == "nightly")
        self.chk_nightly.blockSignals(False)
        self.lang_combo.blockSignals(True)
        i = self.lang_combo.findData(s.get("language") or "auto")
        self.lang_combo.setCurrentIndex(max(0, i))
        self.lang_combo.blockSignals(False)

        self.preset_combo.blockSignals(True)
        i = self.preset_combo.findData(s.get("console_preset"))
        self.preset_combo.setCurrentIndex(i if i >= 0 else self.preset_combo.count() - 1)
        self.preset_combo.blockSignals(False)
        self.bg_btn.set_color(s.get("console_bg"))
        self.fg_btn.set_color(s.get("console_fg"))

        self.font_combo.blockSignals(True)
        self.font_combo.setCurrentFont(QFont(s.get("console_font")))
        self.font_combo.blockSignals(False)
        self.size_spin.blockSignals(True)
        self.size_spin.setValue(int(s.get("console_font_size")))
        self.size_spin.blockSignals(False)
        self.hold_spin.blockSignals(True)
        self.hold_spin.setValue(int(s.get("hold_seconds")))
        self.hold_spin.blockSignals(False)
        self._render_preview()

    def _render_preview(self):
        bg, fg = settings.get("console_bg"), settings.get("console_fg")
        pal = ansi_console.palette_for(bg)
        fam, size = settings.get("console_font"), int(settings.get("console_font_size"))
        self.preview.setStyleSheet(
            f"QTextEdit {{ background:{bg}; color:{fg}; border:1px solid #666; border-radius:8px; padding:8px;"
            f" font-family:'{fam}',monospace; font-size:{size}px; }}")

        def c(code, text, bold=False):
            return f'<span style="color:{pal[code]};{"font-weight:700;" if bold else ""}">{text}</span>'
        html = (
            _TF('{0}:{1}$ ls -la<br>drwxr-xr-x  2 user user 4096 {2}<br>-rwxr-xr-x  1 user user  512 {3}<br>{4} {5} {6} звичайний текст', c(32, "user@raspberrypi", True), c(34, "~/projects", True), c(34, "boxes", True), c(32, "start.sh", True), c(31, _T("[ПОМИЛКА]")), c(33, _T("[УВАГА]")), c(36, _T("[СИСТЕМА]")))
        )
        self.preview.setHtml(html)
