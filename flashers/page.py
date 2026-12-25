"""Сторінка «Інші МК»: RP2040/RP2350 (UF2, picotool), AVR/Arduino (avrdude), Zephyr/nRF (MCUmgr), ESP OTA по Wi-Fi."""
from core.i18n import _T, _TF
import os
import subprocess
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                             QProgressBar, QSizePolicy, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit, PasswordLineEdit, PrimaryPushButton,
                            PushButton, SpinBox, ToolButton)

from core.app_settings import settings
from core.ui import Card, LogView, PageHeader, StatusBadge, field, human_size, mono_font, set_secondary
from firmware.common import Cancelled, FirmwareJob, PortLease, PortPicker
from . import avr, espota, smp, uf2


def _file_row(key, title, filt):
    """Рядок «файл + кнопка вибору» з пам'яттю останнього шляху."""
    w = QWidget()
    r = QHBoxLayout(w)
    r.setContentsMargins(0, 0, 0, 0)
    ed = LineEdit()
    ed.setPlaceholderText(title)
    ed.setText(settings.get(key) or "")
    ed.textChanged.connect(lambda t: settings.put(**{key: t}))
    r.addWidget(ed, 1)
    b = ToolButton(FIF.FOLDER)
    b.setToolTip(_T("Обрати файл"))

    def pick():
        p, _ = QFileDialog.getOpenFileName(w, title, os.path.dirname(ed.text()), filt)
        if p:
            ed.setText(p)
    b.clicked.connect(pick)
    r.addWidget(b)
    return w, ed


class FlashersPage(QWidget):
    notify = pyqtSignal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.job = None
        self._lease = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        lay.addWidget(PageHeader("🧷", _T("Інші мікроконтролери"),
                                 _T("RP2040/RP2350 (UF2), AVR/Arduino (avrdude), Zephyr/nRF через MCUmgr, "
                                 "оновлення ESP32/ESP8266 по Wi-Fi (OTA)")))
        self.action_buttons = []
        self.log = LogView()          # створюється до вкладок: вони пишуть у лог під час побудови
        self.log.setMinimumHeight(120)
        self.log.setPlaceholderText(_T("Тут з'явиться вивід утиліт: копіювання UF2, avrdude, MCUmgr, OTA…"))
        # бажана висота логу не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        self.log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_rp(), "RP2040 / UF2")
        self.tabs.addTab(self._build_avr(), "AVR / Arduino")
        self.tabs.addTab(self._build_smp(), "Zephyr / nRF (MCUmgr)")
        self.tabs.addTab(self._build_ota(), "ESP OTA (Wi-Fi)")
        lay.addWidget(self.tabs)
        r = QHBoxLayout()
        r.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(True)
        r.addWidget(self.progress, 1)
        self.job_state = StatusBadge(_T("Очікування"), "neutral")
        r.addWidget(self.job_state)
        self.btn_cancel = PushButton(FIF.CLOSE, _T("Скасувати"))
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(lambda: self.job and self.job.cancel())
        r.addWidget(self.btn_cancel)
        lay.addLayout(r)
        lay.addWidget(self.log, 1)

    # ------------------------------ спільне ------------------------------
    def _act(self, icon, text, fn, primary=False):
        b = PrimaryPushButton(icon, text) if primary else PushButton(icon, text)
        b.clicked.connect(fn)
        self.action_buttons.append(b)
        return b

    def busy(self):
        return self.job is not None

    def _run(self, title, fn, port=None, on_ok=None):
        if self.job:
            return
        if port:
            self._lease = PortLease(port).__enter__()
            if self._lease.owner:
                self.log.log(_TF('Порт {0} звільнено ({1}) — поверну після операції', port, self._lease.owner), "warn")
        self.job = FirmwareJob(fn, title)
        self.job.line.connect(self.log.log)
        self.job.progress_changed.connect(self._progress)
        self.job.finished_ok.connect(lambda res: self._done(True, res, on_ok))
        self.job.failed.connect(lambda msg: self._done(False, msg, None))
        for b in self.action_buttons:
            b.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.job_state.set(title + "…", "accent")
        self.log.log(f"▶ {title}", "sys")
        self._t0 = time.time()
        self.job.start()

    def _progress(self, pct, label):
        if pct < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)
        self.progress.setFormat(f"%p%  {label}" if label else "%p%")

    def _done(self, ok, res, on_ok):
        if self.job:
            self.job.wait(2000)
        self.job = None
        for b in self.action_buttons:
            b.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.progress.setRange(0, 100)
        if ok:
            self.progress.setValue(100)
            self.progress.setFormat(_T("готово"))
            self.job_state.set(_T("Готово"), "success")
            self.log.log(_TF('✔ Готово за {0:.1f} с', time.time() - self._t0), "ok")
            if on_ok:
                on_ok(res)
        else:
            self.progress.setFormat(_T("помилка"))
            self.job_state.set(_T("Помилка"), "danger")
            self.log.log(f"✖ {res}", "err")
        if self._lease:
            lease, self._lease = self._lease, None
            lease.__exit__(None, None, None)

    @staticmethod
    def _proc(job, cmd, parse_progress=None):
        """Запустити зовнішню утиліту, транслювати вивід у лог. → (код, повний вивід)."""
        job.log(" ".join(cmd), "dim")
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        out = []
        buf = ""
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in "\r\n":
                line, buf = buf, ""
                if not line.strip():
                    continue
                out.append(line)
                pr = parse_progress(line) if parse_progress else None
                if pr:
                    job.progress(pr[1], pr[0])
                else:
                    job.log(line, "err" if "error" in line.lower() else "rx")
                if job.cancelled:
                    p.terminate()
                    raise Cancelled()
            else:
                buf += ch
        p.wait()
        return p.returncode, "\n".join(out)

    # ============================== RP2040 / UF2 ==============================
    def _build_rp(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("UF2: перетягнути на диск"), _T("Плата в режимі BOOTSEL з'являється як USB-диск (RPI-RP2 / RP2350). "
                                               "Також працює з nRF52840, SAMD, ESP32-S2/S3 з TinyUF2"))
        row, self.uf2_file = _file_row("uf2_file", _T("Файл .uf2 або .bin"), _T("Прошивка (*.uf2 *.bin);;Усі (*)"))
        c.body.addLayout(field(_T("Прошивка"), row))
        r = QHBoxLayout()
        self.uf2_family = ComboBox()
        for k, (_fid, name, _base) in uf2.FAMILIES.items():
            self.uf2_family.addItem(name, userData=k)
        r.addLayout(field(_T("Для .bin: чип"), self.uf2_family))
        self.uf2_base = LineEdit()
        self.uf2_base.setText("0x10000000")
        self.uf2_base.setFixedWidth(130)
        self.uf2_family.currentIndexChanged.connect(
            lambda *_: self.uf2_base.setText(hex(uf2.FAMILIES[self.uf2_family.currentData()][2])))
        r.addLayout(field(_T("Адреса .bin"), self.uf2_base))
        self.uf2_drive = ComboBox()
        self.uf2_drive.setMinimumWidth(260)
        r.addLayout(field(_T("Диск завантажувача"), self.uf2_drive), 1)
        b = ToolButton(FIF.SYNC)
        b.setToolTip(_T("Шукати диски"))
        b.clicked.connect(self._uf2_scan)
        r.addLayout(field(" ", b))
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.uf2_port = PortPicker("rp2040")
        r.addLayout(field(_T("Порт плати (для перезапуску в BOOTSEL)"), self.uf2_port), 1)
        r.addLayout(field(" ", self._act(FIF.UPDATE, _T("У BOOTSEL (1200 бод)"), self._uf2_touch)))
        c.body.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(self._act(FIF.SEND, _T("Прошити (копіювати на диск)"), self.uf2_flash, True))
        r.addWidget(self._act(FIF.INFO, _T("Що в UF2"), self.uf2_info))
        r.addWidget(self._act(FIF.SAVE, ".bin → .uf2…", self.uf2_convert))
        r.addStretch(1)
        c.body.addLayout(r)
        lay.addWidget(c)
        c = Card("picotool", _T("Інформація про прошивку, завантаження без диска, перезапуск"))
        r = QHBoxLayout()
        self.pico_chip = StatusBadge("", "neutral")
        r.addWidget(self.pico_chip)
        for ic, t, args in ((FIF.INFO, "info -a", ["info", "-a"]), (FIF.SEND, _T("load -x (файл вище)"), None),
                            (FIF.UPDATE, "reboot", ["reboot"]), (FIF.UPDATE, _T("reboot у BOOTSEL"), ["reboot", "-u", "-f"])):
            r.addWidget(self._act(ic, t, lambda *_, a=args: self.pico(a)))
        r.addStretch(1)
        c.body.addLayout(r)
        lay.addWidget(c)
        lay.addStretch(1)
        self._uf2_timer = QTimer(self)
        self._uf2_timer.setInterval(2000)
        self._uf2_timer.timeout.connect(self._uf2_scan)
        self._uf2_timer.start()
        self._uf2_scan()
        p = uf2.picotool()
        self.pico_chip.set(p if p else _T("не встановлено: sudo apt install picotool"), "ok" if p else "warn")
        return w

    def _uf2_scan(self):
        drives = uf2.find_drives()
        cur = self.uf2_drive.currentData()
        keys = [d for d, _ in drives]
        if keys == [self.uf2_drive.itemData(i) for i in range(self.uf2_drive.count())]:
            return
        self.uf2_drive.clear()
        for d, name in drives:
            self.uf2_drive.addItem(name, userData=d)
        if not drives:
            self.uf2_drive.addItem(_T("— диск не знайдено (затисніть BOOTSEL і підключіть) —"), userData=None)
        elif cur in keys:
            self.uf2_drive.setCurrentIndex(keys.index(cur))
        elif drives:
            self.log.log(_TF("З'явився диск завантажувача: {0}", drives[0][1]), "ok")

    def _uf2_data(self):
        path = self.uf2_file.text().strip()
        if not os.path.isfile(path):
            raise RuntimeError(_T("Оберіть файл прошивки"))
        with open(path, "rb") as f:
            data = f.read()
        if path.lower().endswith(".uf2"):
            uf2.parse_uf2(data)
            return path, data
        fam = self.uf2_family.currentData()
        base = int(self.uf2_base.text(), 0)
        return path, uf2.bin_to_uf2(data, base, uf2.FAMILIES[fam][0])

    def uf2_flash(self):
        drive = self.uf2_drive.currentData()
        if not drive:
            QMessageBox.information(self, "UF2", _T("Диск завантажувача не знайдено. Затисніть BOOTSEL, підключіть "
                                                 "плату (або «У BOOTSEL (1200 бод)») і дочекайтесь диска."))
            return

        def work(job):
            path, data = self._uf2_data()
            src = path
            if not path.lower().endswith(".uf2"):
                src = os.path.join(os.path.dirname(path), os.path.splitext(os.path.basename(path))[0] + ".uf2")
                with open(src, "wb") as f:
                    f.write(data)
                job.log(_TF('Сконвертовано в {0}', src), "info")
            info = uf2.parse_uf2(data)
            job.log(_TF('{0}, {1} блоків, 0x{2:08X}…0x{3:08X}', info['family_name'], info['blocks'], info['start'], info['end']))
            uf2.copy_to_drive(src, drive, lambda a, b: job.progress(int(a * 100 / b), human_size(a)))
            job.log(_T("Скопійовано — плата перезапуститься з новою прошивкою"), "ok")
        self._run(_T("Прошивка UF2"), work)

    def uf2_info(self):
        try:
            path, data = self._uf2_data()
            i = uf2.parse_uf2(data)
        except (RuntimeError, ValueError, OSError) as e:
            self.log.log(str(e), "err")
            return
        self.log.log(_TF('{0}: {1}, {2} блоків, 0x{3:08X}…0x{4:08X} ({5})', os.path.basename(path), i['family_name'], i['blocks'], i['start'], i['end'], human_size(i['size'])), "info")

    def uf2_convert(self):
        try:
            path, data = self._uf2_data()
        except (RuntimeError, ValueError, OSError) as e:
            self.log.log(str(e), "err")
            return
        dst, _ = QFileDialog.getSaveFileName(self, _T("Зберегти UF2"), os.path.splitext(path)[0] + ".uf2", "UF2 (*.uf2)")
        if dst:
            with open(dst, "wb") as f:
                f.write(data)
            self.log.log(_TF('Збережено {0}', dst), "ok")

    def _uf2_touch(self):
        port = self.uf2_port.port()
        if not port:
            return
        try:
            with PortLease(port):
                uf2.touch_1200(port)
            self.log.log(_TF("{0}: 1200-бод дотик — плата має з'явитися як диск через 1–3 с", port), "ok")
        except Exception as e:
            self.log.log(_TF('Не вдалося: {0}', e), "err")

    def pico(self, args):
        exe = uf2.picotool()
        if not exe:
            self.log.log(_T("picotool не встановлено: sudo apt install picotool (або зберіть з github.com/raspberrypi/"
                         "picotool)"), "err")
            return
        if args is None:
            path = self.uf2_file.text().strip()
            if not os.path.isfile(path):
                self.log.log(_T("Оберіть файл прошивки (.uf2/.elf/.bin)"), "err")
                return
            args = ["load", "-x", path] + (["-o", self.uf2_base.text()] if path.lower().endswith(".bin") else [])

        def work(job):
            code, out = self._proc(job, [exe] + args)
            if code:
                raise RuntimeError(_T("picotool: код ") + str(code) + (_T(" — немає прав на USB: див. «USB і доступ»")
                                                                     if "permission" in out.lower() else ""))
        self._run(f"picotool {args[0]}", work)

    # ============================== AVR ==============================
    def _build_avr(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card("avrdude")
        r = QHBoxLayout()
        self.avr_board = ComboBox()
        for k, (name, *_rest) in avr.BOARDS.items():
            self.avr_board.addItem(name, userData=k)
        i = self.avr_board.findData(settings.get("avr_board") or "uno")
        self.avr_board.setCurrentIndex(max(0, i))
        self.avr_board.currentIndexChanged.connect(lambda *_: settings.put(avr_board=self.avr_board.currentData()))
        r.addLayout(field(_T("Плата / програматор"), self.avr_board), 2)
        self.avr_port = PortPicker("arduino")
        r.addLayout(field(_T("Порт"), self.avr_port), 3)
        self.avr_chip = StatusBadge("", "neutral")
        r.addLayout(field(" ", self.avr_chip))
        c.body.addLayout(r)
        row, self.avr_hex = _file_row("avr_hex", _T("Файл .hex (Arduino: Скетч → Експорт скомпільованого)"),
                                      _T("Intel HEX (*.hex);;Усі (*)"))
        c.body.addLayout(field(_T("Прошивка"), row))
        r = QHBoxLayout()
        self.avr_verify = CheckBox(_T("Перевірити після запису"))
        self.avr_verify.setChecked(True)
        r.addWidget(self.avr_verify)
        self.avr_erase = CheckBox(_T("Стерти чип (-e)"))
        r.addWidget(self.avr_erase)
        r.addStretch(1)
        r.addWidget(self._act(FIF.SEND, _T("Прошити"), self.avr_flash, True))
        r.addWidget(self._act(FIF.SEARCH, _T("Перевірити зв'язок"), self.avr_probe))
        r.addWidget(self._act(FIF.CODE, _T("Прочитати фьюзи"), self.avr_fuses))
        c.body.addLayout(r)
        self.avr_fuse_lbl = QLabel("")
        self.avr_fuse_lbl.setFont(mono_font(11))
        self.avr_fuse_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.body.addWidget(self.avr_fuse_lbl)
        lay.addWidget(c)
        lay.addStretch(1)
        p = avr.avrdude()
        self.avr_chip.set("avrdude" if p else "sudo apt install avrdude", "ok" if p else "warn")
        return w

    def _avr_common(self):
        exe = avr.avrdude()
        if not exe:
            raise RuntimeError(_T("avrdude не встановлено: sudo apt install avrdude"))
        board = self.avr_board.currentData()
        return exe, board, self.avr_port.port()

    def _avr_touch_if_needed(self, job, board, port):
        """Leonardo/Micro: 1200 бод → загрузчик на ~8 с, порт часто змінює ім'я."""
        if not avr.BOARDS[board][4]:
            return port
        from serial_tools.ports import list_serial_ports
        before = {p.device for p in list_serial_ports(False)}
        uf2.touch_1200(port)
        job.log(_T("1200-бод дотик — чекаю порт загрузчика…"), "info")
        for _ in range(40):
            time.sleep(0.2)
            now = {p.device for p in list_serial_ports(False)}
            new = now - before
            if new:
                return sorted(new)[0]
        return port

    def avr_flash(self):
        try:
            exe, board, port = self._avr_common()
        except RuntimeError as e:
            self.log.log(str(e), "err")
            return
        hexfile = self.avr_hex.text().strip()
        if not os.path.isfile(hexfile):
            self.log.log(_T("Оберіть .hex-файл"), "err")
            return

        def work(job):
            p = self._avr_touch_if_needed(job, board, port)
            args = avr.flash_args(board, p, hexfile, self.avr_verify.isChecked(), self.avr_erase.isChecked())
            code, out = self._proc(job, [exe] + args, avr.parse_progress)
            if code:
                raise RuntimeError(avr.explain(out) or _TF('avrdude завершився з кодом {0}', code))
        self._run(_T("Прошивка AVR"), work, port if avr.BOARDS[board][2] not in ("usbasp",) else None)

    def avr_probe(self):
        try:
            exe, board, port = self._avr_common()
        except RuntimeError as e:
            self.log.log(str(e), "err")
            return

        def work(job):
            p = self._avr_touch_if_needed(job, board, port)
            code, out = self._proc(job, [exe] + avr.base_args(board, p))
            if code:
                raise RuntimeError(avr.explain(out) or _TF('avrdude: код {0}', code))
        self._run(_T("Перевірка зв'язку з AVR"), work, port if avr.BOARDS[board][2] != "usbasp" else None)

    def avr_fuses(self):
        try:
            exe, board, port = self._avr_common()
        except RuntimeError as e:
            self.log.log(str(e), "err")
            return

        def work(job):
            p = self._avr_touch_if_needed(job, board, port)
            code, out = self._proc(job, [exe] + avr.fuses_read_args(board, p))
            if code:
                raise RuntimeError(avr.explain(out) or _TF('avrdude: код {0}', code))
            return avr.parse_fuses(out)
        self._run(_T("Читання фьюзів"), work, port if avr.BOARDS[board][2] != "usbasp" else None,
                  on_ok=lambda f: self.avr_fuse_lbl.setText("   ".join(f"{k} = {v}" for k, v in f.items())
                                                            or _T("Фьюзи не розпізнано у виводі")))

    # ============================== MCUmgr ==============================
    def _build_smp(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("MCUmgr (SMP) через UART"), _T("Zephyr / nRF Connect SDK з MCUboot: "
                                              "CONFIG_MCUMGR=y, CONFIG_MCUMGR_TRANSPORT_UART=y, CONFIG_MCUMGR_GRP_IMG=y"))
        r = QHBoxLayout()
        self.smp_port = PortPicker()
        r.addLayout(field(_T("Порт"), self.smp_port), 3)
        self.smp_baud = EditableComboBox()
        self.smp_baud.addItems(["115200", "1000000", "460800", "230400"])
        self.smp_baud.setText(str(settings.get("smp_baud") or 115200))
        r.addLayout(field(_T("Швидкість"), self.smp_baud))
        self.smp_mtu = ComboBox()
        for v in (128, 256, 512, 1024, 2048):
            self.smp_mtu.addItem(str(v), userData=v)
        self.smp_mtu.setCurrentIndex(1)
        self.smp_mtu.setToolTip(_T("Розмір буфера SMP у прошивці (CONFIG_UART_MCUMGR_RX_BUF_SIZE). Більше — швидше"))
        r.addLayout(field("MTU", self.smp_mtu))
        c.body.addLayout(r)
        row, self.smp_file = _file_row("smp_file", _T("Підписаний образ (build/zephyr/zephyr.signed.bin)"),
                                       _T("Образ MCUboot (*.bin);;Усі (*)"))
        c.body.addLayout(field(_T("Образ"), row))
        r = QHBoxLayout()
        r.addWidget(self._act(FIF.DOCUMENT, _T("Образи на пристрої"), self.smp_list, True))
        r.addWidget(self._act(FIF.SHARE, _T("Завантажити"), self.smp_upload))
        r.addWidget(self._act(FIF.FLAG, _T("Позначити test"), lambda: self.smp_mark(False)))
        r.addWidget(self._act(FIF.COMPLETED, _T("Підтвердити (confirm)"), lambda: self.smp_mark(True)))
        r.addWidget(self._act(FIF.UPDATE, "Reset", self.smp_reset))
        r.addWidget(self._act(FIF.MEGAPHONE, "Echo", self.smp_echo))
        r.addStretch(1)
        c.body.addLayout(r)
        self.smp_tbl = QTableWidget(0, 7)
        self.smp_tbl.setHorizontalHeaderLabels([_T("Слот"), _T("Версія"), _T("Активний"), _T("Підтверджено"), _T("Очікує"), _T("Завант."),
                                                "SHA-256"])
        h = self.smp_tbl.horizontalHeader()
        for i in range(6):
            h.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.smp_tbl.verticalHeader().setVisible(False)
        self.smp_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.smp_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.smp_tbl.setFont(mono_font(10))
        self.smp_tbl.setMaximumHeight(150)
        c.body.addWidget(self.smp_tbl)
        hint = CaptionLabel(_T("Порядок оновлення: Завантажити → Позначити test → Reset (MCUboot переставить образ) → перевірити "
                      "роботу → Підтвердити. Без підтвердження після наступного reset повернеться стара прошивка."))
        hint.setWordWrap(True)
        set_secondary(hint)
        c.body.addWidget(hint)
        lay.addWidget(c)
        lay.addStretch(1)
        self.smp_images = []
        return w

    def _smp_session(self, job, fn):
        import serial
        port = self.smp_port.port()
        baud = int(self.smp_baud.text() or 115200)
        settings.put(smp_baud=baud)
        with serial.Serial(port, baud, timeout=0.05) as ser:
            cl = smp.SmpClient(ser, mtu=self.smp_mtu.currentData(), log=lambda t: job.log(f"⟵ {t}", "dim"))
            return fn(cl)

    def _smp_run(self, title, fn, on_ok=None):
        port = self.smp_port.port()
        if not port:
            self.log.log(_T("Оберіть порт"), "err")
            return
        self._run(title, lambda job: self._smp_session(job, lambda cl: fn(job, cl)), port, on_ok)

    def smp_list(self):
        self._smp_run(_T("MCUmgr: стан образів"), lambda job, cl: cl.image_state(), self._smp_show)

    def _smp_show(self, images):
        self.smp_images = images or []
        self.smp_tbl.setRowCount(len(self.smp_images))
        for r, im in enumerate(self.smp_images):
            yn = lambda k: "✔" if im.get(k) else ""   # noqa: E731
            vals = (f"{im.get('image', 0)}/{im.get('slot', '?')}", im.get("version", ""), yn("active"),
                    yn("confirmed"), yn("pending"), yn("bootable"), bytes(im.get("hash", b"")).hex())
            for c, v in enumerate(vals):
                self.smp_tbl.setItem(r, c, QTableWidgetItem(str(v)))
        if not self.smp_images:
            self.log.log(_T("Пристрій не повідомив жодного образу"), "warn")

    def smp_upload(self):
        path = self.smp_file.text().strip()
        if not os.path.isfile(path):
            self.log.log(_T("Оберіть файл образу"), "err")
            return
        with open(path, "rb") as f:
            data = f.read()
        hdr = smp.image_header_info(data)
        if not hdr and QMessageBox.question(
                self, "MCUmgr", _T("У файлі немає заголовка MCUboot (непідписаний образ?). MCUboot його не завантажить. "
                                "Все одно надіслати?")) != QMessageBox.StandardButton.Yes:
            return
        if hdr:
            self.log.log(_TF('Образ MCUboot версії {0}, {1}', hdr['version'], human_size(len(data))), "info")
        t0 = time.time()

        def work(job, cl):
            def prog(a, b):
                speed = a / max(0.1, time.time() - t0)
                job.progress(int(a * 100 / b), _TF('{0} / {1} · {2}/с', human_size(a), human_size(b), human_size(speed)))
            sha = cl.upload(data, progress=prog, cancelled=lambda: job.cancelled)
            job.log(_TF('Завантажено, SHA-256 {0}', sha.hex()), "ok")
            return cl.image_state()
        self._smp_run(_T("MCUmgr: завантаження образу"), work, self._smp_show)

    def smp_mark(self, confirm):
        r = self.smp_tbl.currentRow()
        if r < 0 or r >= len(self.smp_images):
            self.log.log(_T("Оберіть образ у таблиці (спершу «Образи на пристрої»)"), "err")
            return
        h = bytes(self.smp_images[r].get("hash", b""))

        def work(job, cl):
            cl.set_state(h, confirm)
            return cl.image_state()
        self._smp_run("MCUmgr: " + ("confirm" if confirm else "test"), work, self._smp_show)

    def smp_reset(self):
        self._smp_run("MCUmgr: reset", lambda job, cl: cl.reset())

    def smp_echo(self):
        self._smp_run("MCUmgr: echo", lambda job, cl: job.log(_TF('Відповідь: {0}', cl.echo('edt-ping')), "ok"))

    # ============================== ESP OTA ==============================
    def _build_ota(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card("ArduinoOTA / espota", _T("Прошивка ESP32/ESP8266 по Wi-Fi. У скетчі: ArduinoOTA.begin() і "
                                         "ArduinoOTA.handle() у loop(). Адресу можна знайти на вкладці IoT → Мережа"))
        r = QHBoxLayout()
        self.ota_host = EditableComboBox()
        self.ota_host.addItems(settings.get("ota_hosts") or [])
        self.ota_host.setPlaceholderText(_T("IP або esp32-xxxx.local"))
        r.addLayout(field(_T("Пристрій"), self.ota_host), 3)
        self.ota_port = SpinBox()
        self.ota_port.setRange(1, 65535)
        self.ota_port.setValue(3232)
        r.addLayout(field(_T("Порт (ESP32 3232 / ESP8266 8266)"), self.ota_port))
        self.ota_pass = PasswordLineEdit()
        self.ota_pass.setPlaceholderText(_T("якщо задано в скетчі"))
        r.addLayout(field(_T("Пароль OTA"), self.ota_pass), 2)
        c.body.addLayout(r)
        row, self.ota_file = _file_row("ota_file", _T("app .bin (не merged): build/<app>.bin або .pio/build/<env>/"
                                                   "firmware.bin"), _T("Прошивка (*.bin);;Усі (*)"))
        c.body.addLayout(field(_T("Образ"), row))
        r = QHBoxLayout()
        self.ota_fs = CheckBox(_T("Це образ файлової системи (SPIFFS/LittleFS)"))
        r.addWidget(self.ota_fs)
        r.addStretch(1)
        r.addWidget(self._act(FIF.WIFI, _T("Оновити по Wi-Fi"), self.ota_upload, True))
        c.body.addLayout(r)
        lay.addWidget(c)
        lay.addStretch(1)
        return w

    def ota_upload(self):
        host = self.ota_host.text().strip()
        path = self.ota_file.text().strip()
        if not host or not os.path.isfile(path):
            self.log.log(_T("Вкажіть адресу пристрою і файл"), "err")
            return
        try:
            data = espota.read_file(path) if not self.ota_fs.isChecked() else open(path, "rb").read()
        except (espota.OtaError, OSError) as e:
            self.log.log(str(e), "err")
            return
        hosts = [host] + [h for h in (settings.get("ota_hosts") or []) if h != host]
        settings.put(ota_hosts=hosts[:10])
        port, pw, cmd = self.ota_port.value(), self.ota_pass.text(), espota.SPIFFS if self.ota_fs.isChecked() \
            else espota.FLASH
        t0 = time.time()

        def work(job):
            def prog(a, b):
                job.progress(int(a * 100 / b), _TF('{0} · {1}/с', human_size(a), human_size(a / max(0.1, time.time() - t0))))
            try:
                espota.upload(host, data, port, pw, cmd, log=lambda m, k="rx": job.log(m, k), progress=prog,
                              cancelled=lambda: job.cancelled)
            except espota.OtaError as e:
                raise RuntimeError(str(e)) from None
        self._run(f"OTA → {host}", work)

    def shutdown(self):
        if self.job:
            self.job.cancel()
            self.job.wait(3000)
