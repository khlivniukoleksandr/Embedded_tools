"""Вікно редагування профілю (замість рядка полів) та вікно масового редагування кількох профілів."""
import copy
import os

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QTabWidget, QWidget, QPushButton, QLabel, QFileDialog,
    QMessageBox, QCheckBox, QButtonGroup
)
from qfluentwidgets import (
    LineEdit, PasswordLineEdit, EditableComboBox, ComboBox, PrimaryPushButton, PushButton, TextEdit, RadioButton,
    BodyLabel
)

from . import profiles_io
from . import ssh_connect

COLORS = ["", "#ef4444", "#f97316", "#eab308", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899"]
NO_JUMP = "— без проміжного сервера —"


def _swatch_css(color, selected):
    bg = color or "transparent"
    border = "2px solid #ffffff" if selected else "1px solid #888888"
    txt = "" if color else "∅"
    return (f"QPushButton {{ background:{bg}; border:{border}; border-radius:12px; min-width:24px; max-width:24px;"
            f" min-height:24px; max-height:24px; color:#999; }}"), txt


class _TestThread(QThread):
    done = pyqtSignal(bool, str)

    def __init__(self, target, jump):
        super().__init__()
        self.target, self.jump = target, jump

    def run(self):
        c = None
        try:
            c = ssh_connect.connect(self.target, self.jump, timeout=8)
            i, o, e = c.exec_command("hostname; uname -sr", timeout=8)
            out = o.read().decode("utf-8", errors="replace").strip().replace("\n", " • ")
            self.done.emit(True, out or "підключено")
        except Exception as ex:
            self.done.emit(False, str(ex))
        finally:
            try:
                if c:
                    c.close()
            except Exception:
                pass


class ProfileEditorDialog(QDialog):
    def __init__(self, parent, name="", profile=None, groups=(), other_profiles=(), title=None):
        super().__init__(parent)
        self.original_name = name
        self.setWindowTitle(title or ("Редагування профілю" if name else "Новий профіль"))
        self.resize(640, 600)
        p = copy.deepcopy(profiles_io.DEFAULT_PROFILE)
        p.update(profile or {})
        self._color = p.get("color", "")
        self._test_thread = None
        self._existing = set(profiles_io.load_profiles().keys())

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # ---------------- Основне ----------------
        t1 = QWidget()
        f1 = QFormLayout(t1)
        f1.setContentsMargins(16, 16, 16, 12)
        f1.setVerticalSpacing(10)
        self.name_in = LineEdit()
        self.name_in.setText(name)
        self.name_in.setPlaceholderText("Напр. Raspberry Pi #1")
        f1.addRow("Назва профілю *", self.name_in)

        self.group_in = EditableComboBox()
        self.group_in.addItems([""] + [g for g in groups if g])
        self.group_in.setText(p.get("group", ""))
        self.group_in.setPlaceholderText("Група (напр. Lab, Servers) — можна ввести нову")
        f1.addRow("Група", self.group_in)

        self.tags_in = LineEdit()
        self.tags_in.setText(", ".join(p.get("tags", [])))
        self.tags_in.setPlaceholderText("через кому: польовий, дрон, тест")
        f1.addRow("Теги", self.tags_in)

        sw = QHBoxLayout()
        sw.setSpacing(6)
        self.swatches = []
        for col in COLORS:
            b = QPushButton()
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, c=col: self._set_color(c))
            b.setProperty("c", col)
            self.swatches.append(b)
            sw.addWidget(b)
        sw.addStretch()
        w = QWidget()
        w.setLayout(sw)
        f1.addRow("Колір мітки", w)

        self.fav_in = QCheckBox("⭐ Додати в обрані")
        self.fav_in.setChecked(bool(p.get("favorite")))
        f1.addRow("", self.fav_in)

        self.host_in = LineEdit()
        self.host_in.setText(p.get("host", ""))
        self.host_in.setPlaceholderText("192.168.1.100 або example.com")
        self.port_in = LineEdit()
        self.port_in.setText(str(p.get("port", 22)))
        self.port_in.setFixedWidth(90)
        hp = QHBoxLayout()
        hp.addWidget(self.host_in, 1)
        hp.addWidget(BodyLabel("Порт"))
        hp.addWidget(self.port_in)
        w2 = QWidget()
        w2.setLayout(hp)
        f1.addRow("Host / IP *", w2)

        self.user_in = LineEdit()
        self.user_in.setText(p.get("username", ""))
        self.user_in.setPlaceholderText("root")
        f1.addRow("Користувач *", self.user_in)

        self.r_pass = RadioButton("Пароль")
        self.r_key = RadioButton("SSH-ключ")
        grp = QButtonGroup(self)
        grp.addButton(self.r_pass)
        grp.addButton(self.r_key)
        (self.r_key if p.get("auth_type") == "key" else self.r_pass).setChecked(True)
        ar = QHBoxLayout()
        ar.addWidget(self.r_pass)
        ar.addWidget(self.r_key)
        ar.addStretch()
        w3 = QWidget()
        w3.setLayout(ar)
        f1.addRow("Авторизація", w3)

        self.pass_in = PasswordLineEdit()
        self.pass_in.setText(p.get("password", ""))
        self.pass_in.setPlaceholderText("Пароль (зберігається у системному сховищі)")
        f1.addRow("Пароль", self.pass_in)

        self.key_in = LineEdit()
        self.key_in.setText(p.get("key_path", ""))
        self.key_in.setPlaceholderText("Шлях до приватного ключа")
        btn_key = PushButton("📂")
        btn_key.setFixedWidth(42)
        btn_key.clicked.connect(self._browse_key)
        kr = QHBoxLayout()
        kr.addWidget(self.key_in, 1)
        kr.addWidget(btn_key)
        self.key_row = QWidget()
        self.key_row.setLayout(kr)
        f1.addRow("Файл ключа", self.key_row)
        self.r_pass.toggled.connect(self._toggle_auth)
        self._toggle_auth()
        tabs.addTab(t1, "Основне")

        # ---------------- Додатково ----------------
        t2 = QWidget()
        f2 = QFormLayout(t2)
        f2.setContentsMargins(16, 16, 16, 12)
        f2.setVerticalSpacing(10)
        self.start_in = LineEdit()
        self.start_in.setText(p.get("start_dir", ""))
        self.start_in.setPlaceholderText("/home/pi/projects (порожньо — домашня папка)")
        f2.addRow("Стартова папка", self.start_in)
        self.post_in = LineEdit()
        self.post_in.setText(p.get("post_cmd", ""))
        self.post_in.setPlaceholderText("напр.: source venv/bin/activate   або   sudo -v")
        f2.addRow("Команда після входу", self.post_in)
        self.jump_in = ComboBox()
        self.jump_in.addItem(NO_JUMP)
        for n in other_profiles:
            if n != name:
                self.jump_in.addItem(n)
        j = p.get("jump", "")
        i = self.jump_in.findText(j) if j else 0
        self.jump_in.setCurrentIndex(i if i >= 0 else 0)
        f2.addRow("Проміжний сервер (jump host)", self.jump_in)
        hint = BodyLabel("Jump host — інший збережений профіль, через який відкривається з'єднання "
                         "(коли пристрій не видно з вашої мережі напряму).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#7d8590;")
        f2.addRow("", hint)
        tabs.addTab(t2, "Додатково")

        # ---------------- Нотатки ----------------
        t3 = QWidget()
        l3 = QVBoxLayout(t3)
        l3.setContentsMargins(16, 16, 16, 12)
        self.notes_in = TextEdit()
        self.notes_in.setPlainText(p.get("notes", ""))
        self.notes_in.setPlaceholderText("Нотатки: де стоїть пристрій, для чого, особливості…")
        l3.addWidget(self.notes_in)
        tabs.addTab(t3, "Нотатки")

        # ---------------- кнопки ----------------
        self.test_lbl = BodyLabel("")
        self.test_lbl.setWordWrap(True)
        root.addWidget(self.test_lbl)
        row = QHBoxLayout()
        self.btn_test = PushButton("🔍 Перевірити з'єднання")
        self.btn_test.clicked.connect(self._test)
        row.addWidget(self.btn_test)
        row.addStretch()
        btn_cancel = PushButton("Скасувати")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = PrimaryPushButton("💾 Зберегти")
        btn_ok.clicked.connect(self._accept)
        btn_ok.setDefault(True)
        row.addWidget(btn_cancel)
        row.addWidget(btn_ok)
        root.addLayout(row)
        self._set_color(self._color)

    # ----------------------------------------------------------- helpers
    def _set_color(self, c):
        self._color = c
        for b in self.swatches:
            css, txt = _swatch_css(b.property("c"), b.property("c") == c)
            b.setStyleSheet(css)
            b.setText(txt)

    def _toggle_auth(self):
        key = self.r_key.isChecked()
        self.pass_in.setEnabled(not key)
        self.key_row.setEnabled(key)

    def _browse_key(self):
        path, _ = QFileDialog.getOpenFileName(self, "Оберіть приватний ключ", os.path.expanduser("~/.ssh"))
        if path:
            self.key_in.setText(path)

    def _port(self):
        try:
            v = int(self.port_in.text().strip() or "22")
            if 1 <= v <= 65535:
                return v
        except ValueError:
            pass
        return None

    def result_profile(self):
        jump = self.jump_in.currentText()
        return {
            "host": self.host_in.text().strip(),
            "port": self._port() or 22,
            "username": self.user_in.text().strip(),
            "auth_type": "key" if self.r_key.isChecked() else "password",
            "password": self.pass_in.text() if not self.r_key.isChecked() else "",
            "key_path": self.key_in.text().strip() if self.r_key.isChecked() else "",
            "group": self.group_in.text().strip(),
            "tags": [t.strip() for t in self.tags_in.text().split(",") if t.strip()],
            "color": self._color,
            "notes": self.notes_in.toPlainText(),
            "start_dir": self.start_in.text().strip(),
            "post_cmd": self.post_in.text().strip(),
            "jump": "" if jump == NO_JUMP else jump,
            "favorite": self.fav_in.isChecked(),
        }

    def result_name(self):
        return self.name_in.text().strip()

    def _validate(self):
        name = self.result_name()
        if not name:
            return "Вкажіть назву профілю."
        if name != self.original_name and name in self._existing:
            return f"Профіль «{name}» вже існує."
        if not self.host_in.text().strip():
            return "Вкажіть Host / IP."
        if not self.user_in.text().strip():
            return "Вкажіть користувача."
        if self._port() is None:
            return "Порт має бути числом 1–65535."
        if self.r_key.isChecked() and not self.key_in.text().strip():
            return "Вкажіть файл ключа."
        return None

    def _accept(self):
        err = self._validate()
        if err:
            QMessageBox.warning(self, "Перевірте дані", err)
            return
        self.accept()

    # -------------------------------------------------------------- test
    def _test(self):
        if self._test_thread and self._test_thread.isRunning():
            return
        if not self.host_in.text().strip() or not self.user_in.text().strip():
            self.test_lbl.setText("⚠️ Вкажіть Host і користувача.")
            return
        prof = self.result_profile()
        jump = None
        if prof["jump"]:
            jump = profiles_io.resolve_jump(prof)
        self.test_lbl.setText("⏳ Підключення…")
        self.test_lbl.setStyleSheet("")
        self.btn_test.setEnabled(False)
        self._test_thread = _TestThread(prof, jump)
        self._test_thread.done.connect(self._test_done)
        self._test_thread.start()

    def _test_done(self, ok, msg):
        self.btn_test.setEnabled(True)
        self.test_lbl.setText(("✅ Успішно: " if ok else "❌ Помилка: ") + msg)
        self.test_lbl.setStyleSheet("color:#4ade80;" if ok else "color:#f87171;")

    def done(self, r):
        try:
            if self._test_thread and self._test_thread.isRunning():
                self._test_thread.wait(9000)
        except Exception:
            pass
        super().done(r)


class BulkEditDialog(QDialog):
    """Змінити однакові поля одразу в кількох профілях (лише ті, біля яких стоїть галочка)."""

    def __init__(self, parent, count, groups=()):
        super().__init__(parent)
        self.setWindowTitle(f"Змінити {count} профілів")
        self.resize(480, 320)
        lay = QVBoxLayout(self)
        lay.addWidget(BodyLabel(f"Буде змінено профілів: <b>{count}</b>. Позначте поля, які треба застосувати."))
        form = QFormLayout()
        form.setVerticalSpacing(10)

        def row(label, widget):
            cb = QCheckBox()
            widget.setEnabled(False)
            cb.toggled.connect(widget.setEnabled)
            h = QHBoxLayout()
            h.addWidget(cb)
            h.addWidget(widget, 1)
            w = QWidget()
            w.setLayout(h)
            form.addRow(label, w)
            return cb, widget

        self.user = LineEdit()
        self.pw = PasswordLineEdit()
        self.group = EditableComboBox()
        self.group.addItems([""] + [g for g in groups if g])
        self.add_tags = LineEdit()
        self.add_tags.setPlaceholderText("через кому")
        self.start = LineEdit()
        self.cb_user, _ = row("Користувач", self.user)
        self.cb_pw, _ = row("Пароль", self.pw)
        self.cb_group, _ = row("Група", self.group)
        self.cb_tags, _ = row("Додати теги", self.add_tags)
        self.cb_start, _ = row("Стартова папка", self.start)
        lay.addLayout(form)
        btns = QHBoxLayout()
        btns.addStretch()
        c = PushButton("Скасувати")
        c.clicked.connect(self.reject)
        ok = PrimaryPushButton("Застосувати")
        ok.clicked.connect(self.accept)
        btns.addWidget(c)
        btns.addWidget(ok)
        lay.addLayout(btns)

    def changes(self):
        ch = {}
        if self.cb_user.isChecked():
            ch["username"] = self.user.text().strip()
        if self.cb_pw.isChecked():
            ch["password"] = self.pw.text()
            ch["auth_type"] = "password"
        if self.cb_group.isChecked():
            ch["group"] = self.group.text().strip()
        if self.cb_start.isChecked():
            ch["start_dir"] = self.start.text().strip()
        tags = [t.strip() for t in self.add_tags.text().split(",") if t.strip()] if self.cb_tags.isChecked() else []
        return ch, tags
