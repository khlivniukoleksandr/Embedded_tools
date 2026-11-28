from core.i18n import _T, _TF
import os
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QMessageBox
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from qfluentwidgets import (
    SubtitleLabel, ProgressBar, PushButton, PrimaryPushButton,
    LineEdit, PasswordLineEdit, TextEdit
)
from core.styles import TERMINAL_STYLE

class SudoPasswordDialog(QDialog):
    """Нормальний інтерактивний запит sudo-пароля."""
    def __init__(self, parent=None, prompt="[sudo] password for user:", user=""):
        super().__init__(parent)
        self.setWindowTitle(_T("Sudo — потрібен пароль"))
        self.resize(480, 190)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        title = SubtitleLabel(_T("🔐 Потрібен пароль sudo"))
        title.setStyleSheet("color: #facc15;")
        layout.addWidget(title)

        text = prompt.strip() or "[sudo] password:"
        if user and user not in text:
            text = _TF('{0}\nКористувач: {1}', text, user)

        label = SubtitleLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)

        self.password_input = PasswordLineEdit()
        self.password_input.setPlaceholderText(_T("Введіть пароль sudo…"))
        self.password_input.returnPressed.connect(self.accept)
        layout.addWidget(self.password_input)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = PushButton(_T("Скасувати"))
        cancel.clicked.connect(self.reject)
        ok = PrimaryPushButton(_T("Продовжити"))
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

        self.password_input.setFocus()

    def password(self):
        return self.password_input.text()


class ConnectionStatusDialog(QDialog):
    """Вікно відстеження прогресу підключення"""
    def __init__(self, parent, host, port, user):
        super().__init__(parent)
        self.setWindowTitle(_T("Статус підключення"))
        self.resize(420, 180)
        self.setModal(True)
        self.target = f"{user}@{host}:{port}"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        self.status_label = SubtitleLabel(_TF('Підключення до {0}...', self.target))
        self.status_label.setStyleSheet("color: #38bdf8;")
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.status_label)

        self.progress_bar = ProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFixedHeight(6)
        layout.addWidget(self.progress_bar)

        self.btn_close = PushButton(_T("Скасувати"))
        self.btn_close.clicked.connect(self.reject)
        layout.addWidget(self.btn_close)

    def set_success(self):
        self.progress_bar.hide()
        self.status_label.setText(_TF('Успішно підключено!'))
        self.status_label.setStyleSheet("color: #4ade80;")
        self.btn_close.setText(_T("ОК"))

    def set_error(self, err_msg):
        self.progress_bar.hide()
        self.status_label.setText(_TF('❌ Невдале підключення!\n\n{0}', err_msg))
        self.status_label.setStyleSheet("color: #f87171;")
        self.btn_close.setText(_T("Закрити"))


class ScriptExecutionDialog(QDialog):
    """Вікно виводу логів виконання скрипта в реальному часі"""
    def __init__(self, parent, script_name):
        super().__init__(parent)
        self.setWindowTitle(_TF('Виконання — {0}', script_name))
        self.resize(720, 480)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        self.status_label = SubtitleLabel(_TF('Виконується: {0}...', script_name))
        self.status_label.setStyleSheet("color: #38bdf8;")
        layout.addWidget(self.status_label)

        self.progress_bar = ProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFixedHeight(6)
        layout.addWidget(self.progress_bar)

        self.log_edit = TextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setStyleSheet(TERMINAL_STYLE)
        layout.addWidget(self.log_edit)

        self.btn_close = PushButton(_T("Виконується..."))
        self.btn_close.setEnabled(False)
        self.btn_close.clicked.connect(self.accept)
        layout.addWidget(self.btn_close)

    def append_log(self, text):
        self.log_edit.append(text)

    def set_finished(self, exit_code):
        self.progress_bar.hide()
        if exit_code == 0:
            self.status_label.setText(_T("✅ Скрипт успішно виконано!"))
            self.status_label.setStyleSheet("color: #4ade80;")
            self.btn_close.setText(_T("ОК"))
        else:
            self.status_label.setText(_TF('❌ Завершено з помилкою (Код: {0})', exit_code))
            self.status_label.setStyleSheet("color: #f87171;")
            self.btn_close.setText(_T("Закрити"))
        self.btn_close.setEnabled(True)


class CreateServiceDialog(QDialog):
    """Форма створення Systemd сервісу"""
    def __init__(self, parent, default_dir, default_user):
        super().__init__(parent)
        self.setWindowTitle(_T("Створення Systemd Сервісу"))
        self.resize(560, 400)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        form = QFormLayout()
        form.setSpacing(12)

        self.name_input = LineEdit()
        self.name_input.setPlaceholderText(_T("my_app (без .service)"))

        self.desc_input = LineEdit()
        self.desc_input.setText("My Custom Systemd Service")

        self.exec_input = LineEdit()
        self.exec_input.setPlaceholderText(_T("/usr/bin/python3 main.py або ./script.sh"))

        self.workdir_input = LineEdit()
        self.workdir_input.setText(default_dir)

        self.user_input = LineEdit()
        self.user_input.setText(default_user or "root")

        form.addRow(_T("Назва сервісу:*"), self.name_input)
        form.addRow(_T("Опис:"), self.desc_input)
        form.addRow(_T("Команда (ExecStart):*"), self.exec_input)
        form.addRow(_T("Робоча папка:"), self.workdir_input)
        form.addRow(_T("Користувач:"), self.user_input)

        layout.addLayout(form)

        btn_box = QHBoxLayout()
        self.btn_cancel = PushButton(_T("Скасувати"))
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_create = PrimaryPushButton(_T("Створити сервіс"))
        self.btn_create.clicked.connect(self.validate_and_accept)

        btn_box.addStretch()
        btn_box.addWidget(self.btn_cancel)
        btn_box.addWidget(self.btn_create)

        layout.addLayout(btn_box)

    def validate_and_accept(self):
        if not self.name_input.text().strip():
            QMessageBox.warning(self, _T("Увага"), _T("Вкажіть назву сервісу!"))
            return
        if not self.exec_input.text().strip():
            QMessageBox.warning(self, _T("Увага"), _T("Вкажіть команду запуску!"))
            return
        self.accept()

    def get_data(self):
        srv_name = self.name_input.text().strip()
        if not srv_name.endswith(".service"):
            srv_name += ".service"

        return {
            "name": srv_name,
            "description": self.desc_input.text().strip(),
            "exec": self.exec_input.text().strip(),
            "workdir": self.workdir_input.text().strip(),
            "user": self.user_input.text().strip()
        }


class RemoteFileEditorDialog(QDialog):
    """Вбудований онлайн-редактор текстових файлів через SFTP"""
    def __init__(self, parent, sftp_client, remote_path):
        super().__init__(parent)
        self.sftp = sftp_client
        self.remote_path = remote_path
        self.setWindowTitle(_TF('Редактор — {0}', os.path.basename(remote_path)))
        self.resize(920, 640)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        self.path_info = SubtitleLabel(_TF('📄 Файл: {0}', self.remote_path))
        self.path_info.setStyleSheet("color: #38bdf8;")
        layout.addWidget(self.path_info)

        self.text_edit = TextEdit()
        self.text_edit.setFont(QFont("Consolas", 11))
        self.text_edit.setStyleSheet(TERMINAL_STYLE)
        layout.addWidget(self.text_edit)

        btn_layout = QHBoxLayout()
        self.btn_save = PrimaryPushButton(_T("💾 Зберегти зміни"))
        self.btn_save.clicked.connect(self.save_file)

        self.btn_cancel = PushButton(_T("Скасувати"))
        self.btn_cancel.clicked.connect(self.reject)

        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addWidget(self.btn_save)
        layout.addLayout(btn_layout)

        self.load_file()

    def load_file(self):
        try:
            with self.sftp.open(self.remote_path, 'r') as f:
                content = f.read().decode('utf-8', errors='replace')
                self.text_edit.setPlainText(content)
        except Exception as e:
            QMessageBox.critical(self, _T("Помилка читання"), _TF('Не вдалося відкрити файл:\n{0}', str(e)))
            self.reject()

    def save_file(self):
        try:
            content = self.text_edit.toPlainText()
            with self.sftp.open(self.remote_path, 'w') as f:
                f.write(content.encode('utf-8'))
            QMessageBox.information(self, _T("Успіх"), _T("Файл успішно збережено!"))
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, _T("Помилка збереження"), _TF('Не вдалося зберегти:\n{0}', str(e)))