"""Вкладка «Скрипти»: збережені скрипти, редактор, запуск (у т.ч. N разів), журнал кроків з PASS/FAIL."""
from core.i18n import _T, _TF
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QSpinBox,
                             QSplitter, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, LineEdit, PrimaryPushButton, PushButton, ToolButton
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.theme import tok
from core.ui import kind_color, mono_font, set_secondary
from . import timefmt
from .scripts import EXAMPLES, ScriptError, ScriptRunner, compile_script, __doc__ as LANG_DOC

KIND_COLOR = {"send": "tx", "recv": "ok", "ok": "ok", "fail": "err", "log": "info", "info": "dim"}


class ScriptPanel(QWidget):
    def __init__(self, io, parent=None):
        super().__init__(parent)
        self.runner = ScriptRunner(io, self)
        self.runner.step.connect(self._on_step)
        self.runner.finished.connect(self._on_finished)
        self.scripts = [dict(s) for s in (settings.get("serial_scripts") or [])]
        self._runs_left = 0
        self._results = []
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 6, 0)
        ll.addWidget(QLabel(_T("<b>Скрипти</b>")))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        ll.addWidget(self.list, 1)
        r = QHBoxLayout()
        b = PushButton(FIF.ADD, _T("Новий"))
        b.clicked.connect(self.new)
        r.addWidget(b)
        self.btn_ex = PushButton(FIF.COPY, _T("Приклади"))
        self.btn_ex.clicked.connect(self._examples)
        r.addWidget(self.btn_ex)
        b = ToolButton(FIF.DELETE)
        b.setToolTip(_T("Видалити скрипт"))
        b.clicked.connect(self.delete)
        r.addWidget(b)
        ll.addLayout(r)
        split.addWidget(left)

        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(6, 0, 6, 0)
        top = QHBoxLayout()
        self.name = LineEdit()
        self.name.setPlaceholderText(_T("назва скрипту"))
        self.name.textEdited.connect(self._store)
        top.addWidget(self.name, 1)
        top.addWidget(QLabel(_T("разів:")))
        self.times = QSpinBox()
        self.times.setRange(1, 100000)
        self.times.setToolTip(_T("Прогнати скрипт кілька разів підряд (стрес-тест, заводська перевірка партії)"))
        top.addWidget(self.times)
        self.btn_run = PrimaryPushButton(FIF.PLAY, _T("Запустити"))
        self.btn_run.setToolTip("F5")
        self.btn_run.clicked.connect(self.run)
        top.addWidget(self.btn_run)
        b = ToolButton(FIF.QUESTION)
        b.setToolTip(_T("Команди мови скриптів"))
        b.clicked.connect(lambda: __import__("PyQt6.QtWidgets", fromlist=["QMessageBox"]).QMessageBox.information(
            self, _T("Мова скриптів"), LANG_DOC))
        top.addWidget(b)
        self.btn_stop = PushButton(FIF.CLOSE, _T("Стоп"))
        self.btn_stop.clicked.connect(self.stop)
        self.btn_stop.setEnabled(False)
        top.addWidget(self.btn_stop)
        ml.addLayout(top)
        self.edit = QPlainTextEdit()
        self.edit.setFont(mono_font(10.5))
        self.edit.setPlaceholderText(LANG_DOC)
        self.edit.setToolTip(LANG_DOC)
        self.edit.textChanged.connect(self._store)
        ml.addWidget(self.edit, 1)
        self.err = CaptionLabel("")
        self.err.setWordWrap(True)
        ml.addWidget(self.err)
        split.addWidget(mid)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        self.summary = QLabel(_T("<b>Результат</b>"))
        rl.addWidget(self.summary)
        self.log = QListWidget()
        self.log.setFont(mono_font(9.5))
        rl.addWidget(self.log, 1)
        b = PushButton(FIF.BROOM, _T("Очистити журнал"))
        b.clicked.connect(lambda: (self.log.clear(), self._results.clear(), self.summary.setText(_T("<b>Результат</b>"))))
        rl.addWidget(b)
        split.addWidget(right)
        split.setSizes([200, 520, 420])
        lay.addWidget(split)
        from PyQt6.QtGui import QKeySequence, QShortcut
        QShortcut(QKeySequence("F5"), self, activated=self.run)
        self._loading = False
        self._fill()
        if not self.scripts:
            self.new(*EXAMPLES[0])

    # ------------------------------ список ------------------------------
    def _fill(self, select=None):
        self.list.blockSignals(True)
        self.list.clear()
        for s in self.scripts:
            self.list.addItem(s.get("name") or "—")
        self.list.blockSignals(False)
        if self.scripts:
            self.list.setCurrentRow(select if select is not None else 0)

    def _select(self, row):
        if 0 <= row < len(self.scripts):
            self._loading = True
            self.name.setText(self.scripts[row].get("name", ""))
            self.edit.setPlainText(self.scripts[row].get("text", ""))
            self._loading = False
            self._validate()

    def _store(self, *_):
        if self._loading:
            return
        row = self.list.currentRow()
        if 0 <= row < len(self.scripts):
            self.scripts[row]["name"] = self.name.text()
            self.scripts[row]["text"] = self.edit.toPlainText()
            it = self.list.item(row)
            if it:
                it.setText(self.name.text() or "—")
            settings.put(serial_scripts=self.scripts)
        self._validate()

    def _validate(self):
        try:
            prog = compile_script(self.edit.toPlainText())
            self.err.setText(_TF("✓ {0} команд", len(prog)) if prog else "")
            set_secondary(self.err)
            return True
        except ScriptError as e:
            self.err.setText("⚠ " + str(e))
            self.err.setTextColor(QColor(tok(False)["danger"]), QColor(tok(True)["danger"]))
            return False

    def new(self, name=None, text=""):
        self.scripts.append({"id": uuid.uuid4().hex[:8], "name": name or _T("Новий скрипт"), "text": text})
        settings.put(serial_scripts=self.scripts)
        self._fill(len(self.scripts) - 1)

    def delete(self):
        row = self.list.currentRow()
        if 0 <= row < len(self.scripts):
            self.scripts.pop(row)
            settings.put(serial_scripts=self.scripts)
            self._fill(max(0, row - 1))

    def _examples(self):
        m = QMenu(self)
        for title, text in EXAMPLES:
            m.addAction(title, lambda t=title, x=text: self.new(t, x))
        m.exec(self.btn_ex.mapToGlobal(self.btn_ex.rect().bottomLeft()))

    # ------------------------------ запуск ------------------------------
    def run(self):
        if self.runner.running or not self._validate():
            return
        self._runs_left = self.times.value()
        self._results = []
        self.log.clear()
        self._start_one()

    def _start_one(self):
        self._runs_left -= 1
        if self.times.value() > 1:
            self._add(time_now(), "info", _TF("── прогін {0} з {1} ──", len(self._results) + 1, self.times.value()))
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        try:
            self.runner.start(self.edit.toPlainText())
        except ScriptError as e:
            self._on_finished(False, str(e), 0.0)

    def stop(self):
        self._runs_left = 0
        self.runner.stop()

    def feed_line(self, ts, text):
        self.runner.feed_line(ts, text)

    def _add(self, ts, kind, text):
        it = QListWidgetItem(f"{timefmt.hms(ts)}  {text}")
        col = kind_color(KIND_COLOR.get(kind, "dim"))
        if col:
            it.setForeground(QColor(col))
        self.log.addItem(it)
        while self.log.count() > 5000:
            self.log.takeItem(0)
        self.log.scrollToBottom()

    def _on_step(self, ts, kind, text):
        self._add(ts, kind, text)

    def _on_finished(self, ok, why, dur):
        self._results.append(ok)
        n, good = len(self._results), sum(self._results)
        col = kind_color("ok" if good == n else "err")
        self.summary.setText(f"<b>{_T('Результат')}:</b> <span style='color:{col}'>"
                             + (("✅ PASS" if ok else "❌ FAIL") if n == 1 else _TF("PASS {0} з {1}", good, n))
                             + f"</span> · {dur:.2f} " + _T("с"))
        if self._runs_left > 0 and (ok or self.times.value() > 1) and why != _T("зупинено"):
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(200, self._start_one)
            return
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)


def time_now():
    import time
    return time.time()
