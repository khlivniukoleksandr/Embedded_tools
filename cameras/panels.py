"""Панелі налаштувань активної камери: ESP32-CAM (сенсор + діагностика), Raspberry Pi, USB (v4l2), інші."""
from core.i18n import _T, _TF
import os
import time

from PyQt6.QtCore import QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF, BodyLabel, CheckBox, ComboBox, PushButton

from core.ui import kind_color, set_secondary
from . import esp32cam, rpi, v4l2
from .dialogs import tips_html
from .streams import ssh_run
from .view import Jobs, media_dir, safe_name


def _label(text="", gray=False):
    l = BodyLabel(text)
    l.setWordWrap(True)
    l.setTextFormat(Qt.TextFormat.RichText)
    l.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    l.setOpenExternalLinks(True)
    if gray:
        set_secondary(l)
    return l


class _Base(QWidget):
    notify = pyqtSignal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tile = None
        self.jobs = Jobs()
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)

    @property
    def cfg(self):
        return self.tile.cfg if self.tile and self.tile.cfg else {}

    def set_tile(self, tile):
        self.tile = tile

    def shutdown(self):
        self.jobs.wait_all(2000)


# ------------------------------------------------------------------ USB / v4l2
class V4l2Panel(_Base):
    """Повзунки параметрів UVC-камери. runner(cmd) → stdout: локально або на платі по SSH."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self.device = ""
        self.ctrls = {}
        row = QHBoxLayout()
        self.btn_reload = PushButton(FIF.SYNC, _T("Параметри камери"))
        self.btn_reload.clicked.connect(self.reload)
        self.btn_defaults = PushButton(FIF.CANCEL, _T("Типові"))
        self.btn_defaults.setToolTip(_T("Повернути всі параметри до заводських значень"))
        self.btn_defaults.clicked.connect(self.defaults)
        row.addWidget(self.btn_reload)
        row.addWidget(self.btn_defaults)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.msg = _label("", gray=True)
        self.lay.addWidget(self.msg)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.lay.addWidget(self.form_host)
        self._pending = {}
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self._flush)

    def bind(self, device, runner):
        self.device, self.runner = device, runner
        self._clear()
        if device:
            self.reload()
        else:
            self.msg.setText(_T("Параметри доступні для камер /dev/videoN (Linux, v4l2-ctl)."))

    def _clear(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.ctrls = {}

    def reload(self):
        if not self.runner or not self.device:
            return
        self.msg.setText(_T("⏳ Читаю параметри…"))
        self.jobs.run(self.runner, v4l2.list_cmd(self.device), ok=self._loaded, fail=self._failed)

    def _failed(self, text):
        if "not found" in text.lower() or "127" in text:
            text = _T("Немає v4l2-ctl: sudo apt install v4l-utils")
        self.msg.setText(f"<span style='color:{kind_color('err')}'>{text}</span>")

    def _loaded(self, out):
        self._clear()
        items = v4l2.parse_ctrls(out)
        self.msg.setText(_TF('{0}: параметрів {1}. Сірі — неактивні (спершу вимкніть «авто»).', self.device, len(items))
                         if items else _T("Камера не має параметрів, які можна змінити."))
        for c in items:
            w = self._widget(c)
            if w is None:
                continue
            ro = "read-only" in c["flags"]
            w.setEnabled("inactive" not in c["flags"] and not ro)
            self.form.addRow(c["name"].replace("_", " "), w)
            self.ctrls[c["name"]] = (c, w)

    def _widget(self, c):
        name = c["name"]
        if c["type"] == "bool":
            w = CheckBox()
            w.setChecked(bool(c.get("value")))
            w.toggled.connect(lambda v, n=name: self._set(n, int(v), now=True))
            return w
        if c["type"] in ("menu", "intmenu"):
            w = ComboBox()
            for v, label in c["menu"]:
                w.addItem(label, userData=v)
            w.setCurrentIndex(max(0, w.findData(c.get("value"))))
            w.currentIndexChanged.connect(lambda _i, n=name, w=w: self._set(n, w.currentData(), now=True))
            return w
        if "min" not in c or "max" not in c:
            return None
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(c["min"], c["max"])
        s.setSingleStep(max(1, c.get("step", 1)))
        s.setValue(c.get("value", c["min"]))
        val = QLabel(str(c.get("value", "")))
        val.setMinimumWidth(44)
        s.valueChanged.connect(lambda v, n=name, l=val: (l.setText(str(v)), self._set(n, v)))
        h.addWidget(s, 1)
        h.addWidget(val)
        box.slider = s
        return box

    def _set(self, name, value, now=False):
        self._pending[name] = value
        if now:
            self._flush()
        else:
            self._debounce.start()

    def _flush(self):
        if not self._pending or not self.runner:
            return
        items, self._pending = dict(self._pending), {}
        cmd = " && ".join(v4l2.set_cmd(self.device, n, v) for n, v in items.items())
        auto = any(k in n for n in items for k in ("auto", "automatic"))
        self.jobs.run(self.runner, cmd, ok=lambda _o: self.reload() if auto else None, fail=self._failed)

    def defaults(self):
        for name, (c, _w) in self.ctrls.items():
            if "default" in c and "read-only" not in c["flags"]:
                self._pending[name] = c["default"]
        self._flush()
        QTimer.singleShot(600, self.reload)


def local_runner(cmd):
    return v4l2.run_local(cmd)


def ssh_runner(profile, transport="ssh"):
    def run(cmd):
        out, err, code = ssh_run(profile, cmd, timeout=10, transport=transport)
        if code not in (0, None):
            raise RuntimeError(err.strip() or _TF('код {0}', code))
        return out.decode(errors="replace")
    return run


class UsbPanel(_Base):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.info = _label(gray=True)
        self.lay.addWidget(self.info)
        self.v4l = V4l2Panel()
        self.v4l.notify.connect(self.notify.emit)
        self.lay.addWidget(self.v4l)
        self.lay.addStretch(1)

    def set_tile(self, tile):
        super().set_tile(tile)
        c = self.cfg
        dev = ""
        try:
            raw = bytes.fromhex(c.get("device_hex", "")).decode(errors="replace")
            dev = raw if raw.startswith("/dev/") else ""
        except ValueError:
            pass
        size = c.get("size")
        self.info.setText(_TF('{0}<br>Пристрій: {1} · роздільність: {2}', c.get("device_name", ""), dev or "—",
                              f"{size[0]}×{size[1]}" if size else _T("авто")))
        if dev and v4l2.available():
            self.v4l.bind(dev, local_runner)
        else:
            self.v4l.bind("", None)
            if dev:
                self.v4l.msg.setText(_T("Для параметрів камери встановіть v4l-utils: sudo apt install v4l-utils"))
            else:
                self.v4l.msg.setText(_T("Параметри експозиції/фокусу тут доступні лише на Linux (v4l2). На Windows/macOS "
                                        "їх змінює драйвер камери."))


# ------------------------------------------------------------------ Raspberry Pi
class RpiPanel(_Base):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.info = _label(gray=True)
        self.lay.addWidget(self.info)
        self.btn_probe = PushButton(FIF.SEARCH, _T("Діагностика камери"))
        self.btn_probe.clicked.connect(self.probe)
        self.btn_still = PushButton(FIF.CAMERA, _T("Знімок у повній роздільності"))
        self.btn_still.setToolTip(_T("rpicam-still на платі. Якщо йде потік з цієї камери — він на мить зупиняється"))
        self.btn_still.clicked.connect(self.still)
        self.lay.addWidget(self.btn_probe)
        self.lay.addWidget(self.btn_still)
        self.diag = _label()
        self.lay.addWidget(self.diag)
        self.v4l = V4l2Panel()
        self.lay.addWidget(self.v4l)
        self.lay.addStretch(1)
        self._resume = False

    def set_tile(self, tile):
        super().set_tile(tile)
        c = self.cfg
        csi = c.get("source") != "usb"
        w, h = c.get("size") or (1280, 720)
        what = f"CSI #{c.get('index', 0)}" if csi else f"USB {c.get('device')}"
        self.info.setText(_TF('Плата: <b>{0}</b> · {1} · {2}×{3} @ {4} fps', c.get("profile"), what, w, h,
                              c.get("fps", 30)))
        self.btn_still.setVisible(csi)
        self.diag.setText("")
        self.v4l.setVisible(not csi)
        if not csi:
            self.v4l.bind(c.get("device") or "/dev/video0", ssh_runner(c["profile"], c.get("transport", "ssh")))

    def probe(self):
        c = self.cfg
        if not c:
            return
        self.btn_probe.setEnabled(False)
        self.diag.setText(_TF('⏳ Опитую {0}…', c["profile"]))
        self.jobs.run(lambda: ssh_run(c["profile"], rpi.PROBE, transport=c.get("transport", "ssh")),
                      ok=self._probed, fail=self._fail)

    def _probed(self, res):
        self.btn_probe.setEnabled(True)
        info = rpi.parse_probe(res[0].decode(errors="replace"))
        lines = [f"<b>{info['model'] or self.cfg.get('profile')}</b>"]
        for cam in info["csi"]:
            modes = ", ".join(f"{w}×{h}@{fps:.0f}" for w, h, fps in cam["modes"][:4])
            lines.append(f"📷 CSI #{cam['index']}: {cam['sensor']} {cam['w']}×{cam['h']}" + (f" — {modes}" if modes
                                                                                           else ""))
        for u in info["usb"]:
            lines.append(f"🔌 USB: {u['name']} ({u['device']})")
        tips = rpi.probe_hints(info)
        if not tips:
            tips = [("ok", _T("Проблем не видно."))]
        self.diag.setText("<br>".join(lines) + "<br>" + tips_html(tips))

    def _fail(self, text):
        self.btn_probe.setEnabled(True)
        self.btn_still.setEnabled(True)
        self.diag.setText(f"<span style='color:{kind_color('err')}'>{text}</span>")

    def still(self):
        c = self.cfg
        if not c:
            return
        self._resume = bool(self.tile and self.tile.running())
        if self._resume:
            self.tile.stop()
        self.btn_still.setEnabled(False)
        self.diag.setText(_T("⏳ Знімаю…"))
        w, h = c.get("still_size") or (0, 0)
        self.jobs.run(lambda: ssh_run(c["profile"], rpi.still_command(c.get("index", 0), w, h), timeout=30,
                                      transport=c.get("transport", "ssh")), ok=self._got_still, fail=self._fail)

    def _got_still(self, res):
        self.btn_still.setEnabled(True)
        out, err, code = res
        if self._resume and self.tile:
            QTimer.singleShot(300, self.tile.start)
        if not out.startswith(b"\xff\xd8"):
            self.diag.setText(f"<span style='color:{kind_color('err')}'>{rpi.stream_hint(err, code)}</span>")
            return
        path = os.path.join(media_dir(), f"{safe_name(self.cfg.get('name', 'rpi'))}_{time.strftime('%Y%m%d_%H%M%S')}"
                                         "_full.jpg")
        with open(path, "wb") as f:
            f.write(out)
        from .streams import decode
        img = decode(out)
        self.diag.setText(_TF('Збережено: {0} ({1}×{2}, {3:.0f} KB)', path, img.width(), img.height(), len(out) / 1024))
        self.notify.emit(_T("Знімок збережено"), path, "info")


# ------------------------------------------------------------------ ESP32-CAM
class Esp32Panel(_Base):
    firmware_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.status = {}
        self.rtt = None
        self._loading = False
        self.info = _label()
        self.lay.addWidget(self.info)
        row = QHBoxLayout()
        self.btn_capture = PushButton(FIF.CAMERA, _T("/capture"))
        self.btn_capture.setToolTip(_T("Окремий кадр з камери (без потоку) у папку знімків"))
        self.btn_capture.clicked.connect(self.capture)
        self.btn_web = PushButton(FIF.GLOBE, _T("У браузері"))
        self.btn_web.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(esp32cam.base_url(self.cfg.get("host", "")))))
        self.btn_fw = PushButton(FIF.DEVELOPER_TOOLS, _T("Прошивка…"))
        self.btn_fw.setToolTip(_T("Згенерувати проєкт прошивки камери (CameraWebServer + діагностика)"))
        self.btn_fw.clicked.connect(self.firmware_requested.emit)
        for b in (self.btn_capture, self.btn_web):
            row.addWidget(b)
        self.lay.addLayout(row)
        self.lay.addWidget(self.btn_fw)
        self.diag = _label()
        self.lay.addWidget(self.diag)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.lay.addWidget(self.form_host)
        self.lay.addStretch(1)
        self.widgets = {}
        self.framesizes = []
        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self.refresh)
        self._diag_timer = QTimer(self)
        self._diag_timer.setInterval(1500)
        self._diag_timer.timeout.connect(self._update_diag)

    def set_tile(self, tile):
        super().set_tile(tile)
        self.status = {}
        self.rtt = None
        self.framesizes = []
        self._build_controls({})
        self.info.setText(_TF('⏳ Читаю {0}/status…', esp32cam.base_url(self.cfg.get("host", ""))))
        self.diag.setText("")
        host = self.cfg.get("host", "")
        self.jobs.run(esp32cam.framesizes_from_index, host, ok=self._got_sizes)
        self.refresh()
        self._timer.start()
        self._diag_timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()
        self._diag_timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        if self.tile:
            self._timer.start()
            self._diag_timer.start()

    def _got_sizes(self, sizes):
        if sizes:
            self.framesizes = sizes
            if self.status:
                self._build_controls(self.status)

    def refresh(self):
        if self._loading or not self.cfg.get("host"):
            return
        self._loading = True
        host = self.cfg["host"]

        def job():
            t0 = time.time()
            st = esp32cam.get_status(host, timeout=4)
            return st, (time.time() - t0) * 1000
        self.jobs.run(job, ok=self._got_status, fail=self._status_fail)

    def _status_fail(self, text):
        self._loading = False
        self.info.setText(f"<span style='color:{kind_color('err')}'>{_TF('Немає відповіді від {0}: {1}', self.cfg.get('host'), text)}</span>")

    def _got_status(self, res):
        self._loading = False
        st, self.rtt = res
        first = not self.status
        self.status = st
        present = {k for k, *_ in esp32cam.CONTROLS if k in st}
        if first or present != set(self.widgets) - {"framesize"}:
            self._build_controls(st)
        self._sync_values(st)
        bits = [f"<b>{st.get('board') or 'ESP32-CAM'}</b>", f"{_T('відповідь')} {self.rtt:.0f} ms"]
        if st.get("rssi"):
            bits.append(f"Wi-Fi {st['rssi']} dBm")
        if st.get("uptime_ms") is not None:
            up = int(st["uptime_ms"] / 1000)
            bits.append(_TF('працює {0}', f"{up // 3600}:{up // 60 % 60:02d}:{up % 60:02d}"))
        if st.get("reset_reason"):
            rr = str(st["reset_reason"]).upper()
            bits.append(_TF('старт: {0}', esp32cam.RESET_REASONS.get(rr, rr)))
        if st.get("heap"):
            bits.append(f"heap {st['heap'] // 1024} KB" + (f" · PSRAM {st['psram'] // 1024} KB" if st.get("psram")
                                                            else ""))
        if not st.get("edt"):
            bits.append(_T("<span style='color:gray'>RSSI і причина перезавантаження — з нашою прошивкою (🛠)</span>"))
        self.info.setText(" · ".join(bits))
        self._update_diag()

    def _update_diag(self):
        if not self.tile:
            return
        tips = esp32cam.diagnose(self.tile.stats if self.tile.running() else None, self.status, self.rtt,
                                 self.tile.reboots, self.tile.reconnects)
        self.diag.setText(tips_html(tips))

    def _build_controls(self, st):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.widgets = {}
        if not st:
            return
        fs = ComboBox()
        for v, label in (self.framesizes or esp32cam.FRAMESIZES):
            fs.addItem(label, userData=v)
        fs.currentIndexChanged.connect(lambda _i, w=fs: self._set("framesize", w.currentData()))
        self.form.addRow(_T("Роздільність"), fs)
        self.widgets["framesize"] = fs
        for key, title, typ, rng in esp32cam.CONTROLS:
            if key not in st or (key == "led_intensity" and int(st.get(key, -1)) < 0):
                continue
            if typ == "bool":
                w = CheckBox()
                w.toggled.connect(lambda v, k=key: self._set(k, int(v)))
            elif typ == "menu":
                w = ComboBox()
                for i, label in enumerate(rng):
                    w.addItem(label, userData=i)
                w.currentIndexChanged.connect(lambda _i, k=key, w=w: self._set(k, w.currentData()))
            else:
                w = QSlider(Qt.Orientation.Horizontal)
                w.setRange(*rng)
                w.setToolTip(f"{rng[0]} … {rng[1]}")
                w.sliderReleased.connect(lambda k=key, w=w: self._set(k, w.value()))
                w.valueChanged.connect(lambda v, k=key, w=w: None if w.isSliderDown() else self._set(k, v))
            self.form.addRow(title, w)
            self.widgets[key] = w
        self._sync_values(st)

    def _sync_values(self, st):
        for key, w in self.widgets.items():
            if key not in st:
                continue
            v = int(st[key])
            w.blockSignals(True)
            if isinstance(w, CheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, ComboBox):
                w.setCurrentIndex(max(0, w.findData(v)))
            elif not w.isSliderDown():
                w.setValue(v)
            w.blockSignals(False)
        for k in ("aec_value",):
            if k in self.widgets and "aec" in st:
                self.widgets[k].setEnabled(not st["aec"])
        if "agc_gain" in self.widgets and "agc" in st:
            self.widgets["agc_gain"].setEnabled(not st["agc"])
        if "gainceiling" in self.widgets and "agc" in st:
            self.widgets["gainceiling"].setEnabled(bool(st["agc"]))
        if "wb_mode" in self.widgets and "awb" in st:
            self.widgets["wb_mode"].setEnabled(bool(st["awb"]))

    def _set(self, key, val):
        host = self.cfg.get("host")
        if not host or val is None:
            return
        self.status[key] = val
        self._sync_values(self.status)
        if key == "framesize" and self.tile:
            self.tile.stats.reset()
        self.jobs.run(esp32cam.set_control, host, key, val,
                      fail=lambda t, k=key: self.notify.emit("ESP32-CAM", _TF('Не вдалося змінити {0}: {1}', k, t),
                                                             "alert"))

    def capture(self):
        host = self.cfg.get("host")
        if not host:
            return
        self.btn_capture.setEnabled(False)
        self.jobs.run(esp32cam.capture, host, ok=self._captured, fail=self._cap_fail)

    def _captured(self, data):
        self.btn_capture.setEnabled(True)
        path = os.path.join(media_dir(), f"{safe_name(self.cfg.get('name', 'esp32cam'))}_"
                                         f"{time.strftime('%Y%m%d_%H%M%S')}_capture.jpg")
        with open(path, "wb") as f:
            f.write(data)
        self.notify.emit(_T("Знімок збережено"), path, "info")

    def _cap_fail(self, text):
        self.btn_capture.setEnabled(True)
        self.notify.emit("ESP32-CAM", text, "alert")

    def shutdown(self):
        self._timer.stop()
        self._diag_timer.stop()
        super().shutdown()


# ------------------------------------------------------------------ RTSP / MJPEG
RTSP_HINTS = _T("Типові адреси: Hikvision — rtsp://IP:554/Streaming/Channels/101 (102 — менший потік); "
                "Dahua / Amcrest — rtsp://IP:554/cam/realmonitor?channel=1&subtype=0; Reolink — "
                "rtsp://IP:554/h264Preview_01_main; TP-Link Tapo — rtsp://IP:554/stream1 (обліковий запис камери "
                "з додатку Tapo). Якщо картинка з затримкою кілька секунд — це буфер RTSP; для налагодження "
                "оберіть другий (менший) потік.")


class InfoPanel(_Base):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.info = _label()
        self.lay.addWidget(self.info)
        self.hint = _label(gray=True)
        self.lay.addWidget(self.hint)
        self.lay.addStretch(1)

    def set_tile(self, tile):
        super().set_tile(tile)
        c = self.cfg
        url = c.get("url", "")
        self.info.setText(f"<b>{c.get('name', '')}</b><br>{url}" + (f"<br>{_T('Користувач')}: {c['user']}"
                                                                     if c.get("user") else ""))
        self.hint.setText(RTSP_HINTS if c.get("kind") == "rtsp" else
                          _T("MJPEG по HTTP: IP Webcam (Android) — http://IP:8080/video; motion — http://IP:8081; "
                             "mjpg-streamer — http://IP:8080/?action=stream; OctoPrint — http://IP/webcam/?action=stream."))
