"""Панель швидких команд: закріплені кнопки + категорії-меню + «Мої команди» (додаються/редагуються користувачем)."""
from core.i18n import _T, _TF
from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QMenu, QMessageBox, QDialog, QVBoxLayout, QListWidget, QCheckBox, QListWidgetItem
)
from qfluentwidgets import (PushButton, TransparentPushButton, TransparentToolButton, LineEdit, PrimaryPushButton,
                            BodyLabel, VerticalSeparator)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.ui import theme_changed
from .menu_icons import menu_action, plain

TEMP_CMD = ("vcgencmd measure_temp 2>/dev/null || "
            "awk '{printf \"%.1f°C\\n\", $1/1000}' /sys/class/thermal/thermal_zone0/temp")

# (назва, команда | "@дія", опис, підтвердження)
CATEGORIES = {
    _T("🖥 Система"): [
        (_T("💾 Диск"), "df -h", _T("Використання дисків"), False),
        (_T("🧠 ОЗП"), "free -h", _T("Оперативна пам'ять"), False),
        (_T("🌡️ Температура CPU"), TEMP_CMD, _T("Температура процесора"), False),
        (_T("⚙️ Процеси (топ CPU)"), "ps aux --sort=-%cpu | head -15", _T("15 найважчих процесів"), False),
        (_T("📊 Uptime і навантаження"), "uptime", _T("Час роботи та load average"), False),
        (_T("📟 Top (інтерактивний)"), "top", _T("Монітор процесів (вихід — q)"), False),
        (_T("🧾 Модель і ядро"), "cat /proc/device-tree/model 2>/dev/null; echo; uname -a", _T("Модель плати та ядро"), False),
        (_T("📀 ОС"), "cat /etc/os-release | head -5", _T("Версія системи"), False),
        (_T("🔎 Процесор"), "lscpu | head -20", _T("Характеристики CPU"), False),
        (_T("👥 Хто увійшов"), "who; echo; last -n 8", _T("Активні та останні входи"), False),
    ],
    _T("🌐 Мережа"): [
        (_T("🌐 IP-адреси"), "ip -br a", _T("Інтерфейси та адреси"), False),
        ("📶 Wi-Fi", "iwconfig 2>/dev/null | grep -v 'no wireless' || nmcli dev wifi", _T("Стан Wi-Fi"), False),
        (_T("🔌 Відкриті порти"), "sudo ss -tulpn", _T("Хто слухає порти"), False),
        (_T("🧭 Маршрути"), "ip route", _T("Таблиця маршрутів"), False),
        (_T("🏓 Пінг 8.8.8.8"), "ping -c 4 8.8.8.8", _T("Перевірка інтернету"), False),
        (_T("🔗 З'єднання (зведення)"), "ss -s", _T("Статистика сокетів"), False),
        ("🧩 DNS", "cat /etc/resolv.conf", _T("Налаштування DNS"), False),
    ],
    _T("⚙️ Сервіси та логи"): [
        (_T("❌ Збійні сервіси"), "systemctl --failed --no-pager", _T("Що не запустилось"), False),
        (_T("🟢 Працюючі сервіси"), "systemctl list-units --type=service --state=running --no-pager", _T("Активні служби"), False),
        ("♻️ daemon-reload", "sudo systemctl daemon-reload", _T("Перечитати unit-файли"), False),
        (_T("⏰ Таймери"), "systemctl list-timers --no-pager", _T("Заплановані задачі systemd"), False),
        (_T("🧯 Помилки з журналу"), "journalctl -p err -b --no-pager | tail -50", _T("Помилки від останнього завантаження"), False),
        (_T("📜 Останні логи"), "journalctl -n 50 --no-pager", _T("50 останніх рядків"), False),
        (_T("🧠 Логи ядра"), "dmesg -T | tail -40", _T("Повідомлення ядра"), False),
        (_T("📡 Логи наживо"), "journalctl -f", _T("Стежити за журналом (Ctrl+C — зупинити)"), False),
        (_T("🗓 Cron користувача"), "crontab -l", _T("Завдання cron"), False),
    ],
    _T("🔌 Залізо"): [
        (_T("🔌 Стан GPIO"), "@gpio", _T("Відкрити вкладку GPIO"), False),
        (_T("🔎 I²C сканер"), "sudo i2cdetect -y 1", _T("Пристрої на шині I²C-1"), False),
        (_T("⚡ Живлення / тротлінг"), "vcgencmd get_throttled", _T("0x0 — усе добре"), False),
        (_T("🔋 Напруга ядра"), "vcgencmd measure_volts core", _T("Напруга живлення ядра"), False),
        (_T("🚀 Частота CPU"), "vcgencmd measure_clock arm", _T("Поточна частота ARM"), False),
        (_T("🔌 USB-пристрої"), "lsusb", _T("Список USB"), False),
        (_T("💽 Диски та розділи"), "lsblk", _T("Блокові пристрої"), False),
        (_T("📷 Камера"), "vcgencmd get_camera", _T("Чи виявлено камеру"), False),
    ],
    _T("📁 Файли"): [
        (_T("📂 Де я"), "pwd; ls -la", _T("Поточна папка"), False),
        (_T("📦 Топ папок за розміром"), "du -h --max-depth=1 . 2>/dev/null | sort -hr | head -15", _T("Що займає місце"), False),
        (_T("🐘 Великі файли (>50 МБ)"), "find . -type f -size +50M -exec ls -lh {} \\; 2>/dev/null | head -20", _T("Пошук важких файлів"), False),
        (_T("🕒 Нещодавно змінені"), "ls -lt | head -15", _T("Найновіші файли"), False),
    ],
    _T("🔄 Живлення ОС"): [
        ("⬆ apt update", "sudo apt update", _T("Оновити списки пакетів"), False),
        (_T("📦 Доступні оновлення"), "apt list --upgradable 2>/dev/null", _T("Що можна оновити"), False),
        (_T("🔁 Перезавантажити"), "sudo reboot", _T("Перезавантаження пристрою"), True),
        (_T("⏻ Вимкнути"), "sudo shutdown -h now", _T("Вимкнення пристрою"), True),
    ],
}
PINNED = [_T("💾 Диск"), _T("🧠 ОЗП"), _T("🌡️ Температура CPU"), _T("🌐 IP-адреси"), _T("🧯 Помилки з журналу"), _T("⚡ Живлення / тротлінг")]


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
        self.setWindowTitle(_T("Мої швидкі команди"))
        self.resize(560, 460)
        self.items = [dict(c) for c in custom_commands()]
        lay = QVBoxLayout(self)
        lay.addWidget(BodyLabel(_T("Підстановка: <b>{dir}</b> — поточна папка файлового менеджера.")))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._load)
        lay.addWidget(self.list, 1)
        self.name = LineEdit()
        self.name.setPlaceholderText(_T("Назва кнопки, напр. 🔄 Перезапуск камери"))
        self.cmd = LineEdit()
        self.cmd.setPlaceholderText(_T("Команда, напр. sudo systemctl restart camera.service"))
        self.confirm = QCheckBox(_T("Питати підтвердження перед виконанням"))
        for w in (self.name, self.cmd, self.confirm):
            lay.addWidget(w)
        row = QHBoxLayout()
        b_add = PushButton(FIF.ADD, plain(_T("➕ Додати / оновити")))
        b_add.clicked.connect(self._save_item)
        b_del = PushButton(FIF.DELETE, plain(_T("🗑 Видалити")))
        b_del.clicked.connect(self._delete)
        row.addWidget(b_add)
        row.addWidget(b_del)
        row.addStretch()
        b_ok = PrimaryPushButton(_T("Готово"))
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
            QMessageBox.warning(self, _T("Команда"), _T("Вкажіть назву й команду."))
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


CATEGORY_ICONS = (FIF.APPLICATION, FIF.GLOBE, FIF.SETTING, FIF.DEVELOPER_TOOLS, FIF.FOLDER, FIF.POWER_BUTTON)


class CommandBar(QWidget):
    """Категорії команд (меню) + «Мої» ліворуч, закріплені команди праворуч; закріплені, що не вміщаються
    по ширині, ховаються (вони все одно є в меню категорій) — панель не розпирає сторінку."""

    def __init__(self, run_cb, actions=None, vars_cb=None, parent=None):
        """run_cb(cmd) — виконати в терміналі; actions — {'gpio': callable}; vars_cb() -> {'dir': '...'}"""
        super().__init__(parent)
        self.run_cb = run_cb
        self.actions = actions or {}
        self.vars_cb = vars_cb
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(2)
        self._pinned = []
        self._menus = []
        self._build()
        bus.changed.connect(self._build)
        theme_changed(self)
        settings.changed.connect(self._on_settings_changed)

    def _on_settings_changed(self):
        if theme_changed(self):
            self._build()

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
                self, _T("Підтвердження"), _TF('Виконати на пристрої:\n\n{0}\n\nПродовжити?', cmd),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.vars_cb and "{" in cmd:
            for k, v in (self.vars_cb() or {}).items():
                cmd = cmd.replace("{" + k + "}", v)
        self.run_cb(cmd)

    def _menu_button(self, icon, text, menu):
        """Пара кнопок для меню: з текстом і лише іконка (для вузької панелі); показується одна з них."""
        wide = TransparentPushButton(icon, text)
        narrow = TransparentToolButton(icon)
        narrow.setToolTip(text)
        for b in (wide, narrow):
            b.clicked.connect(lambda _=False, bt=b, m=menu: m.exec(bt.mapToGlobal(bt.rect().bottomLeft())))
            self.lay.addWidget(b)
        self._menus.append((wide, narrow))

    def _build(self):
        self._clear()
        self._menus = []
        for (cat, items), icon in zip(CATEGORIES.items(), CATEGORY_ICONS):
            menu = QMenu(self)
            for name, cmd, desc, confirm in items:
                a = menu_action(name, menu)
                a.setToolTip(f"{desc}\n{cmd}")
                a.setStatusTip(desc)
                a.triggered.connect(lambda _=False, n=name, c=cmd, cf=confirm: self._run(n, c, cf))
                menu.addAction(a)
            self._menu_button(icon, plain(cat), menu)

        mm = QMenu(self)
        cc = custom_commands()
        for c in cc:
            a = QAction(c["name"], mm)
            a.setToolTip(c["cmd"])
            a.triggered.connect(lambda _=False, n=c["name"], cmd=c["cmd"], cf=c.get("confirm", False): self._run(n, cmd, cf))
            mm.addAction(a)
        if cc:
            mm.addSeparator()
        mm.addAction(menu_action(_T("➕ Додати / керувати командами…"), mm,
                                 lambda: CustomCommandsDialog(self.window()).exec()))
        self._menu_button(FIF.HEART, plain(_T("⭐ Мої ▾")), mm)

        sep = VerticalSeparator()
        sep.setFixedHeight(20)
        self.lay.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)

        self._pinned = []
        for name in PINNED:
            item = self._find(name)
            if not item:
                continue
            b = TransparentPushButton(plain(name))
            b.setToolTip(f"<b>{item[2]}</b><br><code>{item[1]}</code>")
            b.clicked.connect(lambda _=False, n=name, c=item[1], cf=item[3]: self._run(n, c, cf))
            self.lay.addWidget(b)
            self._pinned.append(b)
        self.lay.addStretch()
        step = self.lay.spacing()
        self._wide_width = sum(w.sizeHint().width() + step for w, _n in self._menus) + 16
        self._narrow_width = sum(n.sizeHint().width() + step for _w, n in self._menus) + 16
        # мінімум — категорії іконками; решту (підписи, закріплені команди) показує _fit за наявним місцем
        self.setMinimumWidth(self._narrow_width)
        self._fit()

    def _fit(self):
        wide = self.width() >= self._wide_width
        for w, n in self._menus:
            w.setVisible(wide)
            n.setVisible(not wide)
        free = self.width() - (self._wide_width if wide else self._narrow_width)
        fits = wide
        for b in self._pinned:
            need = b.sizeHint().width() + self.lay.spacing()
            fits = fits and free >= need
            b.setVisible(fits)
            if fits:
                free -= need

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()
