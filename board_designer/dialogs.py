"""Діалоги конструктора: заготовки коду, прив'язка проєкту до заліза (порт/прошивка/ELF)."""
import os

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QPlainTextEdit, QTabWidget,
                             QVBoxLayout)
from qfluentwidgets import ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton

from core.ui import copy_text, mono_font
from . import export, model


class CodeDialog(QDialog):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"🧾 Заготовка прошивки — {project['name']}")
        self.resize(1000, 760)
        lay = QVBoxLayout(self)
        info = QLabel("Згенеровано з розпіновки проєкту: піни, ініціалізація шин (I2C/SPI/UART) і датчиків, читання значень "
                      "у форматі key=value (одразу видно на вкладці «Графік» Serial-монітора). Це стартова точка — "
                      "перевірте бібліотеки й адреси.")
        info.setWordWrap(True)
        info.setStyleSheet("color: gray;")
        lay.addWidget(info)
        self.tabs = QTabWidget()
        self.texts = {}
        for key, title, fn, ext in (("ino", "Arduino / PlatformIO (.ino)", export.arduino, "ino"),
                                    ("idf", "ESP-IDF (main.c)", export.esp_idf, "c"),
                                    ("mpy", "MicroPython (main.py)", export.micropython, "py"),
                                    ("h", "pins.h", model.pins_header, "h")):
            ed = QPlainTextEdit()
            ed.setFont(mono_font(9.5))
            try:
                ed.setPlainText(fn(project, model) if fn is not model.pins_header else fn(project))
            except Exception as e:
                ed.setPlainText(f"// Помилка генерації: {type(e).__name__}: {e}")
            ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.tabs.addTab(ed, title)
            self.texts[key] = (ed, ext)
        lay.addWidget(self.tabs, 1)
        r = QHBoxLayout()
        r.addStretch(1)
        b = PushButton("📋 Копіювати")
        b.clicked.connect(lambda: copy_text(self._cur()[0].toPlainText()))
        r.addWidget(b)
        b = PrimaryPushButton("💾 Зберегти…")
        b.clicked.connect(self._save)
        r.addWidget(b)
        lay.addLayout(r)
        self.name = project["name"]

    def _cur(self):
        return list(self.texts.values())[self.tabs.currentIndex()]

    def _save(self):
        ed, ext = self._cur()
        default = {"ino": "main.ino", "c": "main.c", "py": "main.py", "h": "pins.h"}[ext]
        p, _ = QFileDialog.getSaveFileName(self, "Зберегти", default, f"*.{ext}")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(ed.toPlainText())


class TargetDialog(QDialog):
    """Порт, швидкість, файл прошивки, ELF — зберігаються в проєкті; кнопки «Прошити» і «Монітор»."""
    flash = pyqtSignal(str, str)
    monitor = pyqtSignal(str, int, str)

    def __init__(self, project, family, parent=None):
        super().__init__(parent)
        self.project = project
        self.family = family
        t = project.setdefault("target", {})
        self.setWindowTitle("🔗 Залізо проєкту")
        self.resize(720, 300)
        lay = QVBoxLayout(self)
        f = QFormLayout()
        self.port = EditableComboBox()
        try:
            from serial_tools.ports import PortWatcher
            for p in PortWatcher.instance().ports:
                self.port.addItem(p.short(), userData=p.device)
        except Exception:
            pass
        self.port.setText(t.get("port", ""))
        f.addRow("Порт:", self.port)
        self.baud = ComboBox()
        for b in ("115200", "9600", "57600", "74880", "230400", "460800", "921600"):
            self.baud.addItem(b)
        self.baud.setCurrentText(str(t.get("baud", 115200)))
        f.addRow("Швидкість монітора:", self.baud)
        self.fw = LineEdit()
        self.fw.setText(t.get("firmware", ""))
        self.fw.setPlaceholderText("firmware.bin / .hex або папка збірки (.pio/build/esp32dev)")
        r = QHBoxLayout()
        r.addWidget(self.fw, 1)
        b = PushButton("📂")
        b.clicked.connect(self._pick_fw)
        r.addWidget(b)
        f.addRow("Прошивка:", r)
        self.elf = LineEdit()
        self.elf.setText(t.get("elf", ""))
        self.elf.setPlaceholderText("для розшифровки падінь у Serial-моніторі (знаходиться автоматично поруч із прошивкою)")
        r = QHBoxLayout()
        r.addWidget(self.elf, 1)
        b = PushButton("📂")
        b.clicked.connect(self._pick_elf)
        r.addWidget(b)
        f.addRow("ELF:", r)
        lay.addLayout(f)
        r = QHBoxLayout()
        r.addStretch(1)
        b = PushButton("⚡ Прошити")
        b.setToolTip("Відкрити сторінку ESP32 / STM32 з цим файлом")
        b.clicked.connect(self._flash)
        r.addWidget(b)
        b = PrimaryPushButton("📟 Відкрити монітор")
        b.clicked.connect(self._monitor)
        r.addWidget(b)
        b = PushButton("Зберегти")
        b.clicked.connect(lambda: (self._store(), self.accept()))
        r.addWidget(b)
        lay.addLayout(r)

    def _pick_fw(self):
        p, _ = QFileDialog.getOpenFileName(self, "Прошивка", os.path.dirname(self.fw.text()), "Прошивка (*.bin *.hex *.elf);;Усі (*)")
        if p:
            self.fw.setText(p)
            if not self.elf.text().strip():
                from serial_tools.crash import guess_elf_near
                e = p if p.endswith(".elf") else guess_elf_near(p)
                if e:
                    self.elf.setText(e)

    def _pick_elf(self):
        p, _ = QFileDialog.getOpenFileName(self, "ELF", os.path.dirname(self.elf.text() or self.fw.text()), "ELF (*.elf *.out *.axf)")
        if p:
            self.elf.setText(p)

    def _port(self):
        i = self.port.currentIndex()
        txt = self.port.text().strip()
        if 0 <= i < self.port.count() and self.port.itemText(i) == txt and self.port.itemData(i):
            return self.port.itemData(i)
        return txt

    def _store(self):
        self.project["target"] = {"port": self._port(), "baud": int(self.baud.currentText()),
                                  "firmware": self.fw.text().strip(), "elf": self.elf.text().strip()}

    def _flash(self):
        self._store()
        self.flash.emit(self.family, self.fw.text().strip())
        self.accept()

    def _monitor(self):
        self._store()
        if not self.elf.text().strip() and self.fw.text().strip():
            from serial_tools.crash import guess_elf_near
            e = guess_elf_near(self.fw.text().strip())
            if e:
                self.elf.setText(e)
                self._store()
        self.monitor.emit(self._port(), int(self.baud.currentText()), self.elf.text().strip())
        self.accept()
