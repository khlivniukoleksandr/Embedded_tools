"""Панель швидких команд: закріплені кнопки + категорії-меню + «Мої команди» (додаються/редагуються користувачем)."""
from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QMenu, QMessageBox, QDialog, QVBoxLayout, QListWidget, QCheckBox, QListWidgetItem
)
from qfluentwidgets import PushButton, TransparentPushButton, LineEdit, PrimaryPushButton, BodyLabel

from core.app_settings import settings

TEMP_CMD = ("vcgencmd measure_temp 2>/dev/null || "
            "awk '{printf \"%.1f°C\\n\", $1/1000}' /sys/class/thermal/thermal_zone0/temp")

# (назва, команда | "@дія", опис, підтвердження)
CATEGORIES = {
    "🖥 Система": [
        ("💾 Диск", "df -h", "Використання дисків", False),
        ("🧠 ОЗП", "free -h", "Оперативна пам'ять", False),
        ("🌡️ Температура CPU", TEMP_CMD, "Температура процесора", False),
        ("⚙️ Процеси (топ CPU)", "ps aux --sort=-%cpu | head -15", "15 найважчих процесів", False),
        ("📊 Uptime і навантаження", "uptime", "Час роботи та load average", False),
        ("📟 Top (інтерактивний)", "top", "Монітор процесів (вихід — q)", False),
        ("🧾 Модель і ядро", "cat /proc/device-tree/model 2>/dev/null; echo; uname -a", "Модель плати та ядро", False),
        ("📀 ОС", "cat /etc/os-release | head -5", "Версія системи", False),
        ("🔎 Процесор", "lscpu | head -20", "Характеристики CPU", False),
        ("👥 Хто увійшов", "who; echo; last -n 8", "Активні та останні входи", False),
    ],
    "🌐 Мережа": [
        ("🌐 IP-адреси", "ip -br a", "Інтерфейси та адреси", False),
        ("📶 Wi-Fi", "iwconfig 2>/dev/null | grep -v 'no wireless' || nmcli dev wifi", "Стан Wi-Fi", False),
        ("🔌 Відкриті порти", "sudo ss -tulpn", "Хто слухає порти", False),
        ("🧭 Маршрути", "ip route", "Таблиця маршрутів", False),
        ("🏓 Пінг 8.8.8.8", "ping -c 4 8.8.8.8", "Перевірка інтернету", False),
        ("🔗 З'єднання (зведення)", "ss -s", "Статистика сокетів", False),
        ("🧩 DNS", "cat /etc/resolv.conf", "Налаштування DNS", False),
    ],
    "⚙️ Сервіси та логи": [
        ("❌ Збійні сервіси", "systemctl --failed --no-pager", "Що не запустилось", False),
        ("🟢 Працюючі сервіси", "systemctl list-units --type=service --state=running --no-pager", "Активні служби", False),
        ("♻️ daemon-reload", "sudo systemctl daemon-reload", "Перечитати unit-файли", False),
        ("⏰ Таймери", "systemctl list-timers --no-pager", "Заплановані задачі systemd", False),
        ("🧯 Помилки з журналу", "journalctl -p err -b --no-pager | tail -50", "Помилки від останнього завантаження", False),
        ("📜 Останні логи", "journalctl -n 50 --no-pager", "50 останніх рядків", False),
        ("🧠 Логи ядра", "dmesg -T | tail -40", "Повідомлення ядра", False),
        ("📡 Логи наживо", "journalctl -f", "Стежити за журналом (Ctrl+C — зупинити)", False),
        ("🗓 Cron користувача", "crontab -l", "Завдання cron", False),
    ],
    "🔌 Залізо": [
        ("🔌 Стан GPIO", "@gpio", "Відкрити вкладку GPIO", False),
        ("🔎 I²C сканер", "sudo i2cdetect -y 1", "Пристрої на шині I²C-1", False),
        ("⚡ Живлення / тротлінг", "vcgencmd get_throttled", "0x0 — усе добре", False),
        ("🔋 Напруга ядра", "vcgencmd measure_volts core", "Напруга живлення ядра", False),
        ("🚀 Частота CPU", "vcgencmd measure_clock arm", "Поточна частота ARM", False),
        ("🔌 USB-пристрої", "lsusb", "Список USB", False),
        ("💽 Диски та розділи", "lsblk", "Блокові пристрої", False),
        ("📷 Камера", "vcgencmd get_camera", "Чи виявлено камеру", False),
    ],
    "📁 Файли": [
        ("📂 Де я", "pwd; ls -la", "Поточна папка", False),
        ("📦 Топ папок за розміром", "du -h --max-depth=1 . 2>/dev/null | sort -hr | head -15", "Що займає місце", False),
        ("🐘 Великі файли (>50 МБ)", "find . -type f -size +50M -exec ls -lh {} \\; 2>/dev/null | head -20", "Пошук важких файлів", False),
        ("🕒 Нещодавно змінені", "ls -lt | head -15", "Найновіші файли", False),
    ],
    "🔄 Живлення ОС": [
        ("⬆ apt update", "sudo apt update", "Оновити списки пакетів", False),
        ("📦 Доступні оновлення", "apt list --upgradable 2>/dev/null", "Що можна оновити", False),
        ("🔁 Перезавантажити", "sudo reboot", "Перезавантаження пристрою", True),
        ("⏻ Вимкнути", "sudo shutdown -h now", "Вимкнення пристрою", True),
    ],
}
PINNED = ["💾 Диск", "🧠 ОЗП", "🌡️ Температура CPU", "🌐 IP-адреси", "🧯 Помилки з журналу", "⚡ Живлення / тротлінг"]


class _Bus(QObject):
    changed = pyqtSignal()


bus = _Bus()


def custom_commands():
    cc = settings.get("custom_commands")
    return cc if isinstance(cc, list) else []


class CustomCommandsDialog(QDialog):
    """Додати / змінити / видалити власні швидкі команди."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Мої швидкі команди")
        self.resize(560, 460)
        self.items = [dict(c) for c in custom_commands()]
        lay = QVBoxLayout(self)
        lay.addWidget(BodyLabel("Підстановка: <b>{dir}</b> — поточна папка файлового менеджера."))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._load)
        lay.addWidget(self.list, 1)
        self.name = LineEdit()
        self.name.setPlaceholderText("Назва кнопки, напр. 🔄 Перезапуск камери")
        self.cmd = LineEdit()
        self.cmd.setPlaceholderText("Команда, напр. sudo systemctl restart camera.service")
        self.confirm = QCheckBox("Питати підтвердження перед виконанням")
        for w in (self.name, self.cmd, self.confirm):
            lay.addWidget(w)
        row = QHBoxLayout()
        b_add = PushButton("➕ Додати / оновити")
        b_add.clicked.connect(self._save_item)
        b_del = PushButton("🗑 Видалити")
        b_del.clicked.connect(self._delete)
        row.addWidget(b_add)
        row.addWidget(b_del)
        row.addStretch()
        b_ok = PrimaryPushButton("Готово")
        b_ok.clicked.connect(self._finish)
        row.addWidget(b_ok)
        lay.addLayout(row)
        self._refresh()

    def _refresh(self):
        self.list.clear()
        for c in self.items:
            self.list.addItem(QListWidgetItem(f"{c['name']}   —   {c['cmd']}"))

    def _load(self, row):
        if 0 <= row < len(self.items):
            c = self.items[row]
            self.name.setText(c["name"])
            self.cmd.setText(c["cmd"])
            self.confirm.setChecked(bool(c.get("confirm")))

    def _save_item(self):
        name, cmd = self.name.text().strip(), self.cmd.text().strip()
        if not name or not cmd:
            QMessageBox.warning(self, "Команда", "Вкажіть назву й команду.")
            return
        item = {"name": name, "cmd": cmd, "confirm": self.confirm.isChecked()}
        for i, c in enumerate(self.items):
            if c["name"] == name:
                self.items[i] = item
                break
        else:
            self.items.append(item)
        self._refresh()

    def _delete(self):
        row = self.list.currentRow()
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self._refresh()

    def _finish(self):
        settings.put(custom_commands=self.items)
        bus.changed.emit()
        self.accept()


class CommandBar(QWidget):
    def __init__(self, run_cb, actions=None, vars_cb=None, parent=None):
        """run_cb(cmd) — виконати в терміналі; actions — {'gpio': callable}; vars_cb() -> {'dir': '...'}"""
        super().__init__(parent)
        self.run_cb = run_cb
        self.actions = actions or {}
        self.vars_cb = vars_cb
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(4)
        self._build()
        bus.changed.connect(self._build)

    def _clear(self):
        while self.lay.count():
            it = self.lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _find(self, name):
        for cat in CATEGORIES.values():
            for item in cat:
                if item[0] == name:
                    return item
        return None

    def _run(self, name, cmd, confirm):
        if cmd.startswith("@"):
            cb = self.actions.get(cmd[1:])
            if cb:
                cb()
            return
        if confirm and QMessageBox.question(
                self, "Підтвердження", f"Виконати на пристрої:\n\n{cmd}\n\nПродовжити?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.vars_cb and "{" in cmd:
            for k, v in (self.vars_cb() or {}).items():
                cmd = cmd.replace("{" + k + "}", v)
        self.run_cb(cmd)

    def _build(self):
        self._clear()
        for name in PINNED:
            item = self._find(name)
            if not item:
                continue
            b = TransparentPushButton(name)
            b.setToolTip(f"<b>{item[2]}</b><br><code>{item[1]}</code>")
            b.clicked.connect(lambda _=False, n=name, c=item[1], cf=item[3]: self._run(n, c, cf))
            self.lay.addWidget(b)

        sep = BodyLabel("│")
        sep.setStyleSheet("color:#555;")
        self.lay.addWidget(sep)

        for cat, items in CATEGORIES.items():
            b = PushButton(cat + " ▾")
            menu = QMenu(b)
            for name, cmd, desc, confirm in items:
                a = QAction(name, menu)
                a.setToolTip(f"{desc}\n{cmd}")
                a.setStatusTip(desc)
                a.triggered.connect(lambda _=False, n=name, c=cmd, cf=confirm: self._run(n, c, cf))
                menu.addAction(a)
            b.clicked.connect(lambda _=False, bt=b, m=menu: m.exec(bt.mapToGlobal(bt.rect().bottomLeft())))
            self.lay.addWidget(b)

        mine = PushButton("⭐ Мої ▾")
        mm = QMenu(mine)
        cc = custom_commands()
        for c in cc:
            a = QAction(c["name"], mm)
            a.setToolTip(c["cmd"])
            a.triggered.connect(lambda _=False, n=c["name"], cmd=c["cmd"], cf=c.get("confirm", False): self._run(n, cmd, cf))
            mm.addAction(a)
        if cc:
            mm.addSeparator()
        a_add = QAction("➕ Додати / керувати командами…", mm)
        a_add.triggered.connect(lambda: CustomCommandsDialog(self.window()).exec())
        mm.addAction(a_add)
        mine.clicked.connect(lambda _=False, bt=mine, m=mm: m.exec(bt.mapToGlobal(bt.rect().bottomLeft())))
        self.lay.addWidget(mine)
        self.lay.addStretch()
