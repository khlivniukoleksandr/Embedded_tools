"""Вкладка «Тригери»: список правил, редактор, журнал спрацювань."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                             QHBoxLayout, QHeaderView, QLabel, QListWidget, QSplitter, QTableWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, ComboBox, LineEdit, PushButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import mono_font, set_secondary

from core.app_settings import settings
from . import timefmt
from .triggers import ACTION_KINDS, COND_KINDS, OPS, describe_action, describe_cond, new_rule

PRESETS = [
    (_T("Помилка в лозі → звук + мітка"), dict(name=_T("Помилки"), cond="level", level="err", action="sound",
                                               also=["marker"], cooldown=1)),
    (_T("Плата перезавантажилась → сповіщення"), dict(name=_T("Перезапуск"), cond="regex",
                                                       text=r"rst:0x|Brownout|Guru Meditation|boot:0x|Reset reason",
                                                       action="notify", also=["marker"], cooldown=3)),
    (_T("Тиша 10 с → сповіщення"), dict(name=_T("Пристрій мовчить"), cond="silence", seconds=10, action="notify")),
    (_T("temp > 60 → сповіщення"), dict(name=_T("Перегрів"), cond="field", field="temp", op=">", value=60,
                                        action="notify", cooldown=30)),
    (_T("«login:» → надіслати root"), dict(name=_T("Автологін"), cond="contains", text="login:", action="send",
                                          payload="root", cooldown=5)),
    (_T("Помилка → почати запис"), dict(name=_T("Запис при збої"), cond="level", level="err", action="rec_start",
                                        cooldown=60)),
]


class RuleDialog(QDialog):
    def __init__(self, rule, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Тригер"))
        self.setMinimumWidth(520)
        self.rule = dict(rule)
        f = QFormLayout(self)
        self.name = LineEdit()
        self.name.setText(rule.get("name", ""))
        self.name.setPlaceholderText(_T("назва (необов'язково)"))
        f.addRow(_T("Назва"), self.name)
        self.cond = ComboBox()
        for k, t in COND_KINDS:
            self.cond.addItem(t, userData=k)
        self.cond.setCurrentIndex(max(0, self.cond.findData(rule.get("cond"))))
        f.addRow(_T("Якщо"), self.cond)
        self.text = LineEdit()
        self.text.setText(rule.get("text", ""))
        self.row_text = self._row(f, _T("Текст"), self.text)
        frow = QHBoxLayout()
        self.field = LineEdit()
        self.field.setPlaceholderText("temp")
        self.field.setText(rule.get("field", ""))
        self.op = ComboBox()
        self.op.addItems(list(OPS))
        self.op.setCurrentText(rule.get("op", ">"))
        self.value = QDoubleSpinBox()
        self.value.setRange(-1e12, 1e12)
        self.value.setDecimals(3)
        self.value.setValue(float(rule.get("value") or 0))
        frow.addWidget(self.field, 1)
        frow.addWidget(self.op)
        frow.addWidget(self.value, 1)
        self.row_field = self._row(f, _T("Поле"), frow)
        self.level = ComboBox()
        self.level.addItem(_T("лише ERROR"), userData="err")
        self.level.addItem(_T("ERROR і WARN"), userData="warn")
        self.level.setCurrentIndex(max(0, self.level.findData(rule.get("level", "err"))))
        self.row_level = self._row(f, _T("Рівень"), self.level)
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(0.5, 86400)
        self.seconds.setSuffix(_T(" с"))
        self.seconds.setValue(float(rule.get("seconds") or 5))
        self.row_sec = self._row(f, _T("Тиша"), self.seconds)
        self.action = ComboBox()
        for k, t in ACTION_KINDS:
            self.action.addItem(t, userData=k)
        self.action.setCurrentIndex(max(0, self.action.findData(rule.get("action"))))
        f.addRow(_T("То"), self.action)
        prow = QHBoxLayout()
        self.payload = LineEdit()
        self.payload.setText(rule.get("payload", ""))
        self.payload.setPlaceholderText(_T("команда (\\n, \\xNN) або HEX"))
        self.hex = QCheckBox("HEX")
        self.hex.setChecked(bool(rule.get("hex")))
        prow.addWidget(self.payload, 1)
        prow.addWidget(self.hex)
        self.row_payload = self._row(f, _T("Дані"), prow)
        also = QHBoxLayout()
        self.also = {}
        for k in ("sound", "marker", "notify"):
            c = QCheckBox(dict(ACTION_KINDS)[k])
            c.setChecked(k in (rule.get("also") or []))
            self.also[k] = c
            also.addWidget(c)
        also.addStretch(1)
        f.addRow(_T("А також"), also)
        self.cooldown = QDoubleSpinBox()
        self.cooldown.setRange(0, 86400)
        self.cooldown.setSuffix(_T(" с"))
        self.cooldown.setValue(float(rule.get("cooldown") or 0))
        self.cooldown.setToolTip(_T("Не спрацьовувати частіше, ніж раз на цей час"))
        f.addRow(_T("Не частіше ніж раз на"), self.cooldown)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.cond.currentIndexChanged.connect(self._sync)
        self.action.currentIndexChanged.connect(self._sync)
        self._form = f
        self._sync()

    def _row(self, form, label, w):
        lab = QLabel(label)
        if isinstance(w, QHBoxLayout):
            holder = QWidget()
            w.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(w)
            w = holder
        form.addRow(lab, w)
        return (lab, w)

    def _sync(self):
        c = self.cond.currentData()
        for row, on in ((self.row_text, c in ("contains", "regex", "proto")), (self.row_field, c == "field"),
                        (self.row_level, c == "level"), (self.row_sec, c == "silence"),
                        (self.row_payload, self.action.currentData() == "send")):
            for w in row:
                w.setVisible(on)
        self.text.setPlaceholderText({"regex": r"rst:0x|panic", "proto": _T("тип, напр. HEARTBEAT (порожньо — будь-який)")}
                                     .get(c, _T("текст")))

    def result_rule(self):
        r = dict(self.rule)
        r.update(name=self.name.text().strip(), cond=self.cond.currentData(), text=self.text.text(),
                 field=self.field.text().strip(), op=self.op.currentText(), value=self.value.value(),
                 level=self.level.currentData(), seconds=self.seconds.value(), action=self.action.currentData(),
                 payload=self.payload.text(), hex=self.hex.isChecked(), cooldown=self.cooldown.value(),
                 also=[k for k, c in self.also.items() if c.isChecked() and k != self.action.currentData()])
        return r


class TriggerPanel(QWidget):
    changed = pyqtSignal(list)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        b = PushButton(FIF.ADD, _T("Тригер"))
        b.clicked.connect(self.add)
        bar.addWidget(b)
        self.btn_preset = PushButton(FIF.COPY, _T("З шаблону"))
        self.btn_preset.clicked.connect(self._preset_menu)
        bar.addWidget(self.btn_preset)
        b = PushButton(FIF.EDIT, _T("Змінити"))
        b.clicked.connect(self.edit)
        bar.addWidget(b)
        b = PushButton(FIF.DELETE, _T("Видалити"))
        b.clicked.connect(self.remove)
        bar.addWidget(b)
        bar.addStretch(1)
        hint = CaptionLabel(_T("Правила перевіряються для кожного прийнятого рядка, повідомлення протоколу й пакета — "
                         "навіть коли відкрита інша вкладка."))
        set_secondary(hint)
        hint.setWordWrap(True)
        bar.addWidget(hint, 2)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", _T("Назва"), _T("Якщо"), _T("То"), _T("Спрацювань")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit())
        self.table.itemChanged.connect(self._toggled)
        split.addWidget(self.table)
        lw = QWidget()
        ll = QVBoxLayout(lw)
        ll.setContentsMargins(0, 4, 0, 0)
        ll.addWidget(QLabel(_T("<b>Журнал спрацювань</b>")))
        self.log = QListWidget()
        self.log.setFont(mono_font(9.5))
        ll.addWidget(self.log, 1)
        split.addWidget(lw)
        split.setSizes([260, 200])
        lay.addWidget(split, 1)
        # new_rule доповнює відсутні поля (зокрема id — старі/ручні конфіги могли бути без нього)
        self.rules = [new_rule(**r) for r in (settings.get("serial_triggers") or []) if isinstance(r, dict)]
        engine.set_rules(self.rules)
        engine.fired.connect(self._on_fired)
        self._fill()

    def _fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.rules))
        for i, r in enumerate(self.rules):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if r.get("enabled", True) else Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, chk)
            for c, v in ((1, r.get("name") or "—"), (2, describe_cond(r)), (3, describe_action(r)),
                         (4, str(self.engine.counts.get(r["id"], 0)))):
                self.table.setItem(i, c, QTableWidgetItem(v))
        self.table.blockSignals(False)

    def _save(self):
        settings.put(serial_triggers=self.rules)
        self.engine.set_rules(self.rules)
        self._fill()
        self.changed.emit(self.rules)

    def _toggled(self, item):
        if item.column() == 0 and item.row() < len(self.rules):
            self.rules[item.row()]["enabled"] = item.checkState() == Qt.CheckState.Checked
            self._save()

    def _cur(self):
        r = self.table.currentRow()
        return r if 0 <= r < len(self.rules) else -1

    def add(self, preset=None):
        dlg = RuleDialog(new_rule(**(preset or {})), self)
        if dlg.exec():
            self.rules.append(dlg.result_rule())
            self._save()

    def add_rule(self, **kw):
        """Без діалогу (для тестів і шаблонів)."""
        r = new_rule(**kw)
        self.rules.append(r)
        self._save()
        return r

    def edit(self):
        i = self._cur()
        if i < 0:
            return
        dlg = RuleDialog(self.rules[i], self)
        if dlg.exec():
            self.rules[i] = dlg.result_rule()
            self._save()

    def remove(self):
        i = self._cur()
        if i >= 0:
            self.rules.pop(i)
            self._save()

    def _preset_menu(self):
        from PyQt6.QtWidgets import QMenu
        m = QMenu(self)
        for title, kw in PRESETS:
            m.addAction(title, lambda kw=kw: self.add(dict(kw)))
        m.exec(self.btn_preset.mapToGlobal(self.btn_preset.rect().bottomLeft()))

    def _on_fired(self, rule, ctx):
        self.log.insertItem(0, f"{timefmt.hms(time.time())}  ⚡ {rule.get('name') or describe_cond(rule)}"
                               f"  →  {describe_action(rule)}   |  {ctx[:160]}")
        while self.log.count() > 500:
            self.log.takeItem(self.log.count() - 1)
        for i, r in enumerate(self.rules):
            if r["id"] == rule["id"]:
                it = self.table.item(i, 4)
                if it:
                    it.setText(str(self.engine.counts.get(r["id"], 0)))

    def count_text(self):
        n = len([r for r in self.rules if r.get("enabled", True)])
        return _TF("Тригери ({0})", n) if n else _T("Тригери")
