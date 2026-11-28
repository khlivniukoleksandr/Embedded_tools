"""Сторінка «USB і доступ»: дерево USB-пристроїв, драйвери, права на /dev-вузли, хто тримає порт,
конфлікти (brltty / ModemManager) і генератор udev-правил з установкою через pkexec."""
import os
import shlex
import sys
import tempfile

from PyQt6.QtCore import QProcess, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                             QMessageBox, QPlainTextEdit, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout,
                             QWidget)
from qfluentwidgets import CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton

from core.ui import Card, Chip, PageHeader, copy_text, kind_color, mono_font
from serial_tools.ports import PortRegistry, PortWatcher
from . import usb_scan as us

IS_LINUX = sys.platform.startswith("linux")


def _clear_layout(lay):
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w:
            w.hide()            # одразу прибрати з екрана — deleteLater спрацює лише в наступному циклі подій
            w.setParent(None)
            w.deleteLater()
        elif it.layout():
            _clear_layout(it.layout())


def _item(text, color=None, tip=""):
    it = QTableWidgetItem(str(text))
    if color:
        it.setForeground(QColor(color))
    if tip:
        it.setToolTip(tip)
    return it


class UsbPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.devices = []
        self.cur = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        hdr = PageHeader("🔌", "USB і доступ",
                         "Що підключено, який драйвер підхопився, чи є права на порт, хто його тримає — "
                         "і udev-правила, щоб більше не бачити «Permission denied»")
        self.chk_hubs = CheckBox("Показувати хаби")
        self.chk_hubs.stateChanged.connect(lambda *_: self.refresh())
        hdr.right.addWidget(self.chk_hubs)
        b = PushButton("⟳ Оновити")
        b.clicked.connect(self.refresh)
        hdr.right.addWidget(b)
        lay.addWidget(hdr)

        # ---- стан доступу ----
        self.access_card = Card("🛡 Доступ до портів", "Групи поточного користувача і сервіси, що можуть заважати")
        self.groups_row = QHBoxLayout()
        self.groups_row.setSpacing(6)
        self.access_card.body.addLayout(self.groups_row)
        self.access_hint = QLabel("")
        self.access_hint.setWordWrap(True)
        self.access_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.access_card.body.addWidget(self.access_hint)
        self.conflicts_box = QVBoxLayout()
        self.conflicts_box.setSpacing(6)
        self.access_card.body.addLayout(self.conflicts_box)
        lay.addWidget(self.access_card)

        split = QSplitter(Qt.Orientation.Horizontal)
        # ---- таблиця пристроїв ----
        left = Card("🧷 USB-пристрої")
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Пристрій", "VID:PID", "Виробник", "Драйвер", "Вузли /dev"])
        hh = self.table.horizontalHeader()
        for c in (0, 1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setMinimumSectionSize(60)
        self.table.setMinimumWidth(420)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.setMinimumHeight(220)
        left.body.addWidget(self.table, 1)
        self.empty_lbl = QLabel("")
        self.empty_lbl.setStyleSheet("color: gray;")
        self.empty_lbl.setWordWrap(True)
        left.body.addWidget(self.empty_lbl)
        split.addWidget(left)

        # ---- деталі + udev ----
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(10)
        self.det_card = Card("ℹ️ Деталі")
        self.det_grid = QGridLayout()
        self.det_grid.setHorizontalSpacing(14)
        self.det_grid.setVerticalSpacing(4)
        self.det_card.body.addLayout(self.det_grid)
        self.nodes = QTableWidget(0, 5)
        self.nodes.setHorizontalHeaderLabels(["Вузол", "Права", "Власник:група", "Доступ", "Відкритий у"])
        nh = self.nodes.horizontalHeader()
        for c in range(4):
            nh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        nh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.nodes.verticalHeader().setVisible(False)
        self.nodes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.nodes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.nodes.setMaximumHeight(150)
        self.det_card.body.addWidget(self.nodes)
        nb = QHBoxLayout()
        self.btn_release = PushButton("🔓 Звільнити вибраний порт")
        self.btn_release.setToolTip("Якщо порт тримає ця програма — монітор тимчасово його відпустить. "
                                    "Якщо інша — запропоную її завершити")
        self.btn_release.clicked.connect(self.release_selected)
        nb.addWidget(self.btn_release)
        b = PushButton("📋 Копіювати опис")
        b.clicked.connect(lambda: copy_text(self._describe(self.cur)) if self.cur else None)
        nb.addWidget(b)
        nb.addStretch(1)
        self.det_card.body.addLayout(nb)
        rl.addWidget(self.det_card)

        u = Card("📜 udev-правило", "Постійний доступ без sudo і стабільне ім'я порту (/dev/esp32 замість ttyACM0)")
        form = QHBoxLayout()
        self.cmb_mode = ComboBox()
        for val, text in (("uaccess", "Поточному користувачу (uaccess)"), ("plugdev", "Групі plugdev (0660)"),
                          ("all", "Усім (0666)")):
            self.cmb_mode.addItem(text, userData=val)
        self.cmb_mode.currentIndexChanged.connect(self._update_rule)
        form.addWidget(self.cmb_mode)
        self.ed_link = LineEdit()
        self.ed_link.setPlaceholderText("симлінк, напр. esp32 (необов'язково)")
        self.ed_link.textChanged.connect(self._update_rule)
        form.addWidget(self.ed_link, 1)
        u.body.addLayout(form)
        form = QHBoxLayout()
        self.chk_any_pid = CheckBox("Усі PID виробника")
        self.chk_any_pid.stateChanged.connect(self._update_rule)
        form.addWidget(self.chk_any_pid)
        self.chk_mm = CheckBox("Сховати від ModemManager")
        self.chk_mm.setChecked(True)
        self.chk_mm.stateChanged.connect(self._update_rule)
        form.addWidget(self.chk_mm)
        form.addStretch(1)
        u.body.addLayout(form)
        self.rule = QPlainTextEdit()
        self.rule.setFont(mono_font(10))
        self.rule.setMinimumHeight(140)
        u.body.addWidget(self.rule, 1)
        ub = QHBoxLayout()
        b = PushButton("🧰 Набір для всього ембедед-заліза")
        b.setToolTip("ST-Link, J-Link, CMSIS-DAP, ESP, CP210x, CH34x, FTDI, RP2040, Nordic, AVR, sigrok…")
        b.clicked.connect(self._preset_rules)
        ub.addWidget(b)
        ub.addStretch(1)
        b = PushButton("📋 Копіювати")
        b.clicked.connect(lambda: copy_text(self.rule.toPlainText()))
        ub.addWidget(b)
        b = PushButton("💾 Зберегти…")
        b.clicked.connect(self._save_rule)
        ub.addWidget(b)
        self.btn_install = PrimaryPushButton("⚙ Встановити (pkexec)")
        self.btn_install.setToolTip("Скопіювати у /etc/udev/rules.d/ і перезавантажити udev. Система попросить пароль")
        self.btn_install.clicked.connect(self._install_rule)
        self.btn_install.setEnabled(IS_LINUX)
        ub.addWidget(self.btn_install)
        u.body.addLayout(ub)
        self.install_status = QLabel("")
        self.install_status.setWordWrap(True)
        u.body.addWidget(self.install_status)
        rl.addWidget(u, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 4)
        lay.addWidget(split, 1)

        self._rule_file_name = "99-embedded-dev.rules"
        self._proc = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.refresh)
        w = PortWatcher.instance()
        w.changed.connect(lambda *_: self._timer.start())
        w.usb_changed.connect(lambda *_: self._timer.start())
        self.refresh()

    # ------------------------------ дані ------------------------------
    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def refresh(self):
        keep = self.cur.path if self.cur else None
        self.devices = us.scan_usb(include_hubs=self.chk_hubs.isChecked())
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.devices))
        sel = 0
        for r, d in enumerate(self.devices):
            self.table.setItem(r, 0, _item(("★ " if d.known else "") + d.title,
                                           kind_color("ok") if d.known else None, d.hint))
            self.table.setItem(r, 1, _item(d.vidpid))
            self.table.setItem(r, 2, _item(d.vendor))
            drv = ", ".join(d.drivers) or "— немає"
            self.table.setItem(r, 3, _item(drv, None if d.drivers else kind_color("warn"),
                                           "" if d.drivers else "Жоден драйвер ядра не прив'язаний — для ST-Link, "
                                                                "DFU, J-Link це нормально (працюють через libusb)"))
            self.table.setItem(r, 4, _item(", ".join(os.path.basename(n) for n in d.nodes) or "—"))
            if d.path == keep:
                sel = r
        self.table.blockSignals(False)
        if not IS_LINUX:
            self.empty_lbl.setText("Повний перелік USB доступний на Linux. Тут — лише послідовні порти.")
        elif not self.devices:
            self.empty_lbl.setText("USB-пристроїв не знайдено.")
        else:
            self.empty_lbl.setText(f"Пристроїв: {len(self.devices)}. ★ — відома програмі плата або адаптер.")
        if self.devices:
            self.table.selectRow(sel)
            self._on_select()
        else:
            self.cur = None
            self._show_details(None)
        self._refresh_access()

    def _relevant_groups(self):
        groups = []
        for d in self.devices:
            for n in d.nodes:
                a = us.node_access(n)
                if a.exists and a.group not in ("root",) and a.group not in groups and not n.startswith("/dev/hidraw"):
                    groups.append(a.group)
        if not groups:
            st = us.group_status(us.SERIAL_GROUPS)
            groups = [next((g for g in us.SERIAL_GROUPS if st[g] != "nogroup"), "dialout")]
        for g in us.USB_GROUPS:
            if g not in groups:
                groups.append(g)
        return groups

    def _refresh_access(self):
        _clear_layout(self.groups_row)
        user = us.current_user()
        self.groups_row.addWidget(QLabel(f"Користувач <b>{user}</b>:"))
        st = us.group_status(self._relevant_groups())
        hints = []
        labels = {"active": ("✔ {}", "ok"), "relogin": ("⟳ {} — перелогіньтесь", "warn"),
                  "missing": ("✖ {}", "err"), "nogroup": ("— {} (немає в системі)", "dim")}
        for g, s in st.items():
            fmt, kind = labels[s]
            self.groups_row.addWidget(Chip(fmt.format(g), kind))
            if s == "missing" and g != "plugdev":
                hints.append(f"Додайте себе в групу {g}: <code>sudo usermod -aG {g} {user}</code>, потім вийдіть "
                             f"із системи і зайдіть знову.")
            elif s == "relogin":
                hints.append(f"Вас уже додано в {g}, але поточний сеанс старий — вийдіть і зайдіть знову "
                             f"(або <code>newgrp {g}</code> у терміналі).")
        self.groups_row.addStretch(1)
        self.access_hint.setText("<br>".join(hints) if hints else
                                 "Права на послідовні порти є. Для ST-Link / DFU / J-Link (працюють через libusb) "
                                 "може знадобитися udev-правило — його можна згенерувати нижче.")

        _clear_layout(self.conflicts_box)
        for name, kind, text, cmd in us.conflicts():
            row = QHBoxLayout()
            row.addWidget(Chip(name, kind), 0, Qt.AlignmentFlag.AlignTop)
            lbl = QLabel(f"{text} <code>{cmd}</code>")
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            b = PushButton("📋 Команда")
            b.setToolTip(f"Скопіювати в буфер: {cmd}")
            b.clicked.connect(lambda *_, c=cmd: copy_text(c))
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
            self.conflicts_box.addLayout(row)

    # ------------------------------ деталі ------------------------------
    def _on_select(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        r = rows[0].row() if rows else -1
        self.cur = self.devices[r] if 0 <= r < len(self.devices) else None
        self._show_details(self.cur)
        if self.cur:
            name = self.cur.known or self.cur.product or self.cur.product_name or self.cur.vidpid
            fam_link = {"esp": "esp32", "stm32": "stm32", "arduino": "arduino", "rp2040": "pico"}.get(self.cur.family, "")
            self.ed_link.blockSignals(True)
            self.ed_link.setText(fam_link)
            self.ed_link.blockSignals(False)
            self._rule_name = name
        self._update_rule()

    def _show_details(self, d):
        _clear_layout(self.det_grid)
        if not d:
            self.det_grid.addWidget(QLabel("Оберіть пристрій у списку"), 0, 0)
            self.nodes.setRowCount(0)
            return
        rows = [("Назва", d.title), ("Виробник", d.vendor), ("VID:PID", d.vidpid),
                ("За базою usb.ids", " · ".join(x for x in (d.vendor_name, d.product_name) if x) or "—"),
                ("Серійний номер", d.serial or "—"), ("Швидкість", us.speed_text(d.speed) or "—"),
                ("USB", d.usb_version or "—"), ("Клас", us.class_text(d.cls) or "—"),
                ("Живлення", d.max_power or "—"), ("Шина / адреса", f"{d.busnum:03d} / {d.devnum:03d}  ({d.devnode})"),
                ("Порт (sysfs)", d.path)]
        if d.hint:
            rows.append(("Підказка", d.hint))
        ifs = "; ".join(f"{i.name.split(':')[-1]} {us.class_text(i.cls)} → {i.driver or 'без драйвера'}"
                        for i in d.interfaces)
        rows.append(("Інтерфейси", ifs or "—"))
        for r, (k, v) in enumerate(rows):
            kl = QLabel(k)
            kl.setStyleSheet("color: gray;")
            vl = QLabel(str(v))
            vl.setWordWrap(True)
            vl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.det_grid.addWidget(kl, r, 0, Qt.AlignmentFlag.AlignTop)
            self.det_grid.addWidget(vl, r, 1)
        self.det_grid.setColumnStretch(1, 1)

        nodes = list(d.nodes)
        if d.devnode:
            nodes.append(d.devnode)
        self.nodes.setRowCount(len(nodes))
        reg = PortRegistry.instance()
        for r, n in enumerate(nodes):
            a = us.node_access(n)
            hs = us.holders_of(n)
            if not a.exists:
                access, col = "немає вузла", kind_color("warn")
            elif a.readable and a.writable:
                access, col = "✔ читання і запис", kind_color("ok")
            elif a.readable:
                access, col = "◐ лише читання", kind_color("warn")
            else:
                access, col = "✖ немає доступу", kind_color("err")
            who = ", ".join(("ця програма" + (f" ({reg.owner_of(n)})" if reg.owner_of(n) else "")) if h.is_self
                            else f"{h.name} [{h.pid}]" for h in hs) or "—"
            self.nodes.setItem(r, 0, _item(n))
            self.nodes.setItem(r, 1, _item(a.mode or "—"))
            self.nodes.setItem(r, 2, _item(f"{a.owner}:{a.group}" if a.exists else "—"))
            self.nodes.setItem(r, 3, _item(access, col))
            self.nodes.setItem(r, 4, _item(who, kind_color("warn") if hs else None,
                                           "\n".join(f"{h.pid}: {h.cmdline}" for h in hs)))
        if nodes:
            self.nodes.selectRow(0)

    def _describe(self, d):
        lines = [f"{d.title} ({d.vidpid})", f"Виробник: {d.vendor}", f"Серійний: {d.serial or '—'}",
                 f"Швидкість: {us.speed_text(d.speed)}", f"Драйвери: {', '.join(d.drivers) or '—'}",
                 f"Вузли: {', '.join(d.nodes) or '—'}", f"sysfs: {d.path}, {d.devnode}"]
        return "\n".join(lines)

    def release_selected(self):
        r = self.nodes.currentRow()
        if r < 0 or not self.nodes.item(r, 0):
            return
        node = self.nodes.item(r, 0).text()
        hs = us.holders_of(node)
        if not hs:
            QMessageBox.information(self, "Порт вільний", f"{node} зараз ніхто не тримає.")
            return
        for h in hs:
            if h.is_self:
                PortRegistry.instance().request_release(node)
                continue
            ans = QMessageBox.question(
                self, "Завершити процес?",
                f"{node} відкритий у процесі «{h.name}» (PID {h.pid}):\n{h.cmdline[:300]}\n\n"
                f"Надіслати йому SIGTERM? Незбережені дані в ньому можуть втратитися.")
            if ans == QMessageBox.StandardButton.Yes:
                try:
                    us.terminate(h.pid)
                except OSError as e:
                    QMessageBox.warning(self, "Не вдалося", f"{e}")
        QTimer.singleShot(700, self.refresh)

    # ------------------------------ udev ------------------------------
    def _update_rule(self, *_):
        d = self.cur
        if not d:
            return
        pid = None if self.chk_any_pid.isChecked() else d.pid
        link = us.safe_symlink(self.ed_link.text())
        name = getattr(self, "_rule_name", d.vidpid)
        self._rule_file_name = f"99-{us.safe_symlink(link or d.vidpid.replace(':', '-'))}.rules"
        self.rule.setPlainText(us.udev_file([(d.vid, pid, name, link)], self.cmb_mode.currentData(),
                                            self.chk_mm.isChecked()))

    def _preset_rules(self):
        entries = [(v, p, n, "") for v, p, n in us.EMBEDDED_PRESETS]
        self._rule_file_name = "99-embedded-dev.rules"
        self.rule.setPlainText(us.udev_file(entries, self.cmb_mode.currentData(), self.chk_mm.isChecked()))

    def _save_rule(self):
        path, _ = QFileDialog.getSaveFileName(self, "Зберегти udev-правило", self._rule_file_name,
                                              "udev rules (*.rules);;Усі (*)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.rule.toPlainText())

    def _install_rule(self):
        text = self.rule.toPlainText().strip()
        if not text:
            return
        dst = self._rule_file_name
        ans = QMessageBox.question(self, "Встановити udev-правило?",
                                   f"Файл буде записано в /etc/udev/rules.d/{dst}, після чого udev перечитає "
                                   f"правила. Система попросить пароль адміністратора.\n\nПродовжити?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        fd, tmp = tempfile.mkstemp(prefix="edt-udev-", suffix=".rules")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        self._tmp = tmp
        self._proc = QProcess(self)
        self._proc.finished.connect(self._install_done)
        self.btn_install.setEnabled(False)
        self.install_status.setText("⏳ Очікую підтвердження пароля…")
        self._proc.start("pkexec", ["sh", "-c", us.install_command(tmp, dst)])

    def _install_done(self, code, _status):
        err = bytes(self._proc.readAllStandardError()).decode(errors="replace").strip()
        self.btn_install.setEnabled(True)
        try:
            os.remove(self._tmp)
        except OSError:
            pass
        if code == 0:
            self.install_status.setText(f"<span style='color:{kind_color('ok')}'>✔ Встановлено: "
                                        f"/etc/udev/rules.d/{self._rule_file_name}. Перепідключіть пристрій.</span>")
            QTimer.singleShot(1500, self.refresh)
        elif code in (126, 127):
            self.install_status.setText("Скасовано (пароль не введено).")
        else:
            self.install_status.setText(f"<span style='color:{kind_color('err')}'>✖ Помилка ({code}): "
                                        f"{shlex.quote(err)[:300]}</span>")
