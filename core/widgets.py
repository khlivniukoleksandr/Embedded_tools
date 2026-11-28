from core.i18n import _T, _TF
from PyQt6.QtWidgets import QWidget, QHBoxLayout
from PyQt6.QtCore import Qt, pyqtSignal
from qfluentwidgets import LineEdit, TransparentPushButton


class HistoryLineEdit(LineEdit):
    """Поле введення з підтримкою історії команд (Стрілочки ⬆ / ⬇) та Ctrl+C
    для переривання команди, що зараз виконується в терміналі."""

    interrupt_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = []
        self.history_index = -1

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.interrupt_requested.emit()
            return
        if event.key() == Qt.Key.Key_Up:
            if self.history and self.history_index < len(self.history) - 1:
                self.history_index += 1
                self.setText(self.history[len(self.history) - 1 - self.history_index])
            return
        elif event.key() == Qt.Key.Key_Down:
            if self.history_index > 0:
                self.history_index -= 1
                self.setText(self.history[len(self.history) - 1 - self.history_index])
            elif self.history_index == 0:
                self.history_index = -1
                self.clear()
            return
        super().keyPressEvent(event)

    def add_to_history(self, cmd):
        if cmd and (not self.history or self.history[-1] != cmd):
            self.history.append(cmd)
        self.history_index = -1


class QuickMacroBar(QWidget):
    """Панель швидких системних макросів"""

    def __init__(self, execute_callback, parent=None):
        super().__init__(parent)
        self.execute_callback = execute_callback

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        macros = [
            (_T("💾 Диск"), "df -h", _T("Перевірка використання диска")),
            (_T("🧠 ОЗП"), "free -h", _T("Перевірка оперативної пам'яті")),
            (_T("⚙️ Процеси"), "top -bn1 | head -15", _T("Топ системних процесів")),
            (_T("🔌 I2C Сканер"), "i2cdetect -y 1", _T("Сканування шини I2C-1")),
            (_T("🌡️ Температура"),
             "vcgencmd measure_temp 2>/dev/null || awk '{printf \"%.1f°C\\n\", $1/1000}' /sys/class/thermal/thermal_zone0/temp",
             _T("Температура CPU")),
            (_T("🌐 Мережа"), "ip a", _T("Перегляд IP-адрес")),
            (_T("🔌 Порти"), "ss -tuln", _T("Відкриті TCP/UDP порти")),
            ("📊 Uptime", "uptime", _T("Час роботи сервера")),
            (_T("📂 Топ папок"), "du -sh * 2>/dev/null | sort -hr | head -10", _T("Топ 10 папок за об'ємом")),
            (_T("📜 Логи"), "journalctl -n 50 --no-pager", _T("Останні 50 рядків логу")),
            ("♻️ daemon-reload", "sudo systemctl daemon-reload", _T("Перечитати unit-файли systemd (після редагування сервісів)")),
            (_T("🔄 Сервіси"), "systemctl list-units --type=service --state=running --no-pager", _T("Активні служби")),
        ]

        for name, cmd, desc in macros:
            btn = TransparentPushButton(name)
            btn.setToolTip(_TF('<b>Команда:</b> <code>{0}</code><br><b>Опис:</b> {1}', cmd, desc))
            btn.clicked.connect(lambda checked, c=cmd: self.execute_callback(c))
            layout.addWidget(btn)

        layout.addStretch()