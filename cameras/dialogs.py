"""Діалоги розділу «Камери»: додати / змінити камеру, пошук ESP32-CAM і ONVIF у мережі, прошивка для ESP32-CAM."""
from core.i18n import _T, _TF
import os
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                             QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QVBoxLayout)
from qfluentwidgets import (FluentIcon as FIF, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit, PasswordLineEdit, PrimaryPushButton,
                            PushButton, SpinBox)

from core.app_settings import settings
from core.ui import kind_color, set_secondary
from . import esp32cam, onvif, rpi
from .streams import ssh_run, video_inputs
from .view import KINDS, Jobs, camera_password

RES_PRESETS = [(640, 480), (800, 600), (1280, 720), (1640, 1232), (1920, 1080), (2028, 1520), (2304, 1296)]


def _ssh_profiles():
    try:
        from ssh import profiles_io
        return sorted(profiles_io.load_profiles(), key=str.lower)
    except Exception:
        return []


def tips_html(tips):
    return "<br>".join(f"<span style='color:{kind_color(k if k != 'info' else 'dim')}'>●</span> {t}"
                       for k, t in tips)


def save_password(cfg, password):
    """Пароль камери — у системне сховище (як паролі SSH); якщо його немає — у конфіг."""
    cfg.pop("password", None)
    if not password:
        return
    try:
        from ssh import secrets_store
        if secrets_store.set_password("camera:" + cfg["id"], password):
            return
    except Exception:
        pass
    cfg["password"] = password


class CameraDialog(QDialog):
    def __init__(self, kind, cfg=None, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.cfg = dict(cfg or {"id": uuid.uuid4().hex[:10], "kind": kind})
        self.jobs = Jobs()
        self.setWindowTitle(_TF('Камера: {0}', KINDS.get(kind, kind)))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        self.form = QFormLayout()
        lay.addLayout(self.form)
        self.name = LineEdit()
        self.name.setText(self.cfg.get("name", ""))
        self.name.setPlaceholderText(_T("Назва, напр. «Майстерня» або «ESP32-CAM #1»"))
        self.form.addRow(_T("Назва"), self.name)
        self.hint = set_secondary(CaptionLabel(""))
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.RichText)
        getattr(self, f"_build_{kind}")()
        lay.addWidget(self.hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # ------------------------------ типи
    def _build_esp32(self):
        self.host = LineEdit()
        self.host.setText(self.cfg.get("host", ""))
        self.host.setPlaceholderText("192.168.1.50 / esp32-cam.local")
        self.form.addRow(_T("IP-адреса"), self.host)
        self.sport = SpinBox()
        self.sport.setRange(1, 65535)
        self.sport.setValue(int(self.cfg.get("stream_port") or 81))
        self.form.addRow(_T("Порт потоку"), self.sport)
        self.hint.setText(_T("CameraWebServer: сторінка на порту 80, потік — http://IP:81/stream. Пошук у мережі "
                             "знайде камеру сам."))

    def _build_mjpeg(self):
        self.url = LineEdit()
        self.url.setText(self.cfg.get("url", ""))
        self.url.setPlaceholderText("http://192.168.1.20:8080/video  ·  http://cam/snapshot.jpg")
        self.form.addRow("URL", self.url)
        self._auth_rows()
        self.poll = SpinBox()
        self.poll.setRange(1, 30)
        self.poll.setValue(int(self.cfg.get("poll_fps") or 5))
        self.form.addRow(_T("Знімків/с (якщо не потік)"), self.poll)
        self.hint.setText(_T("MJPEG-потік (multipart) або адреса одного знімка JPEG — тоді знімки беруться по колу. "
                             "Підходить для IP Webcam (Android), motion, mjpg-streamer, OctoPrint."))

    def _build_rtsp(self):
        self.url = LineEdit()
        self.url.setText(self.cfg.get("url", ""))
        self.url.setPlaceholderText("rtsp://192.168.1.64:554/Streaming/Channels/101")
        self.form.addRow("URL", self.url)
        self._auth_rows()
        self.hint.setText(_T("RTSP, RTMP, HLS (.m3u8), HTTP-відео — відкривається вбудованим FFmpeg. Логін і пароль "
                             "підставляються в адресу самі. ONVIF-пошук знайде адресу потоку сам."))

    def _auth_rows(self):
        self.user = LineEdit()
        self.user.setText(self.cfg.get("user", ""))
        self.form.addRow(_T("Користувач"), self.user)
        self.pw = PasswordLineEdit()
        self.pw.setText(camera_password(self.cfg) if self.cfg.get("name") else "")
        self.form.addRow(_T("Пароль"), self.pw)

    def _build_usb(self):
        self.dev = ComboBox()
        self.inputs = video_inputs()
        for did, name, fmts in self.inputs:
            self.dev.addItem(name, userData=did.hex())
        if not self.inputs:
            self.dev.addItem(_T("(камер не знайдено)"), userData=None)
        self.dev.setCurrentIndex(max(0, self.dev.findData(self.cfg.get("device_hex"))))
        self.form.addRow(_T("Камера"), self.dev)
        self.res = ComboBox()
        self.form.addRow(_T("Роздільність"), self.res)
        self.dev.currentIndexChanged.connect(self._fill_usb_res)
        self._fill_usb_res()
        self.hint.setText(_T("Вебкамери, USB-мікроскопи, ендоскопи, карти захоплення (UVC). На Linux у панелі "
                             "праворуч будуть повзунки експозиції, фокусу, балансу білого."))

    def _fill_usb_res(self, *_):
        self.res.clear()
        did = self.dev.currentData()
        fmts = next((f for d, _n, f in self.inputs if d.hex() == did), [])
        seen = {}
        for w, h, fps, fmt in fmts:
            if (w, h) not in seen or fps > seen[(w, h)][0]:
                seen[(w, h)] = (fps, fmt)
        self.res.addItem(_T("Авто"), userData=None)
        for (w, h), (fps, fmt) in sorted(seen.items(), key=lambda x: -x[0][0] * x[0][1]):
            self.res.addItem(f"{w}×{h}  ·  {fps:.0f} fps  ·  {fmt}", userData=[w, h])
        cur = self.cfg.get("size")
        self.res.setCurrentIndex(max(0, next((i for i in range(self.res.count()) if self.res.itemData(i) == cur), 0)))

    def _build_rpi(self):
        self.profile = ComboBox()
        for n in _ssh_profiles():
            self.profile.addItem(n, userData=n)
        if self.profile.count() == 0:
            self.profile.addItem(_T("(немає профілів — створіть у SSH & SFTP)"), userData=None)
        self.profile.setCurrentIndex(max(0, self.profile.findData(self.cfg.get("profile"))))
        row = QHBoxLayout()
        row.addWidget(self.profile, 1)
        self.btn_probe = PushButton(FIF.SEARCH, _T("Знайти камери"))
        self.btn_probe.clicked.connect(self._probe)
        row.addWidget(self.btn_probe)
        self.form.addRow(_T("Плата (SSH)"), row)
        self.cam = ComboBox()
        self._set_cam_items([])
        self.form.addRow(_T("Камера"), self.cam)
        self.res = EditableComboBox()
        for w, h in RES_PRESETS:
            self.res.addItem(f"{w}x{h}")
        w, h = self.cfg.get("size") or (1280, 720)
        self.res.setText(f"{w}x{h}")
        self.form.addRow(_T("Роздільність"), self.res)
        self.fps = SpinBox()
        self.fps.setRange(1, 120)
        self.fps.setValue(int(self.cfg.get("fps") or 30))
        self.form.addRow("FPS", self.fps)
        self.quality = SpinBox()
        self.quality.setRange(10, 100)
        self.quality.setValue(int(self.cfg.get("quality") or 80))
        self.form.addRow(_T("Якість JPEG"), self.quality)
        flips = QHBoxLayout()
        self.hflip = CheckBox(_T("Дзеркально"))
        self.vflip = CheckBox(_T("Перевернути"))
        self.rot = CheckBox(_T("Поворот 180°"))
        for c, k in ((self.hflip, "hflip"), (self.vflip, "vflip"), (self.rot, "rot180")):
            c.setChecked(bool(self.cfg.get(k)))
            flips.addWidget(c)
        flips.addStretch(1)
        self.form.addRow(_T("Орієнтація"), flips)
        self.usb_fmt = ComboBox()
        self.usb_fmt.addItem(_T("MJPEG (без перекодування)"), userData="mjpeg")
        self.usb_fmt.addItem(_T("YUYV → MJPEG (ffmpeg на платі)"), userData="yuyv")
        self.usb_fmt.setCurrentIndex(max(0, self.usb_fmt.findData(self.cfg.get("fmt") or "mjpeg")))
        self.form.addRow(_T("Формат USB-камери"), self.usb_fmt)
        self.hint.setText(_T("Відео йде MJPEG-кадрами через SSH — порти й брандмауер не потрібні. CSI-модулі — через "
                             "rpicam-vid, USB-камери на платі — через ffmpeg або v4l2-ctl. Натисніть «Знайти камери»."))
        if self.cfg.get("profile"):
            self._set_cam_items([], keep=True)

    def _set_cam_items(self, items, keep=False):
        self.cam.clear()
        cur = (self.cfg.get("source") or "csi", self.cfg.get("index") or 0, self.cfg.get("device") or "")
        if keep or not items:
            src, idx, dev = cur
            label = f"CSI #{idx}" if src == "csi" else f"USB {dev}"
            items = [(label, {"source": src, "index": idx, "device": dev})] + [i for i in items]
        for label, data in items:
            self.cam.addItem(label, userData=data)

    def _probe(self):
        prof = self.profile.currentData()
        if not prof:
            return
        self.btn_probe.setEnabled(False)
        self.hint.setText(_TF('⏳ Опитую {0}…', prof))
        self.jobs.run(lambda: ssh_run(prof, rpi.PROBE, transport=self.cfg.get("transport", "ssh")),
                      ok=self._on_probe, fail=self._on_probe_fail)

    def _on_probe(self, res):
        self.btn_probe.setEnabled(True)
        out, err, _code = res
        info = rpi.parse_probe(out.decode(errors="replace"))
        items = []
        for c in info["csi"]:
            items.append((f"CSI #{c['index']} — {c['sensor']} ({c['w']}×{c['h']})",
                          {"source": "csi", "index": c["index"], "device": "", "modes": c["modes"]}))
        for u in info["usb"]:
            items.append((f"USB — {u['name']} ({u['device']})", {"source": "usb", "index": 0, "device": u["device"]}))
        self.cam.clear()
        for label, data in items:
            self.cam.addItem(label, userData=data)
        if not items:
            self._set_cam_items([], keep=True)
        if info["csi"] and info["csi"][0]["modes"]:
            self.res.clear()
            for w, h, fps in info["csi"][0]["modes"]:
                self.res.addItem(f"{w}x{h}")
            self.res.setText("1280x720")
        head = info["model"] or self.profile.currentData()
        tips = rpi.probe_hints(info)
        found = _TF('{0}: CSI-камер {1}, USB-камер {2}', head, len(info["csi"]), len(info["usb"]))
        self.hint.setText(found + ("<br>" + tips_html(tips) if tips else ""))

    def _on_probe_fail(self, text):
        self.btn_probe.setEnabled(True)
        self.hint.setText(f"<span style='color:{kind_color('err')}'>{text}</span>")

    # ------------------------------ збереження
    def _accept(self):
        c = self.cfg
        k = self.kind
        try:
            if k == "esp32":
                host = self.host.text().strip()
                if not host:
                    raise ValueError(_T("Вкажіть IP-адресу камери"))
                c.update(host=host, stream_port=self.sport.value())
            elif k in ("mjpeg", "rtsp"):
                url = self.url.text().strip()
                if not url or "://" not in url:
                    raise ValueError(_T("Вкажіть повну адресу з протоколом (http://, rtsp://)"))
                c.update(url=onvif.strip_credentials(url), user=self.user.text().strip())
                pw = self.pw.text()
                from urllib.parse import unquote, urlsplit
                u = urlsplit(url)
                if u.username and not c["user"]:
                    c["user"], pw = unquote(u.username), unquote(u.password or "")
                save_password(c, pw)
                if k == "mjpeg":
                    c["poll_fps"] = self.poll.value()
            elif k == "usb":
                if not self.dev.currentData():
                    raise ValueError(_T("Камеру не вибрано"))
                c.update(device_hex=self.dev.currentData(), size=self.res.currentData(), device_name=self.dev.currentText())
            elif k == "rpi":
                if not self.profile.currentData():
                    raise ValueError(_T("Спочатку створіть SSH-профіль плати в розділі SSH & SFTP."))
                try:
                    w, h = (int(x) for x in self.res.text().lower().replace("×", "x").split("x"))
                except ValueError:
                    raise ValueError(_T("Роздільність у форматі 1280x720")) from None
                cam = self.cam.currentData() or {"source": "csi", "index": 0, "device": ""}
                c.update(profile=self.profile.currentData(), source=cam["source"], index=cam.get("index", 0),
                         device=cam.get("device", ""), size=[w, h], fps=self.fps.value(),
                         quality=self.quality.value(), hflip=self.hflip.isChecked(), vflip=self.vflip.isChecked(),
                         rot180=self.rot.isChecked(), fmt=self.usb_fmt.currentData())
        except ValueError as e:
            QMessageBox.warning(self, _T("Камера"), str(e))
            return
        c["name"] = self.name.text().strip() or self._default_name()
        self.jobs.wait_all(500)
        self.accept()

    def _default_name(self):
        c = self.cfg
        return {"esp32": f"ESP32-CAM {c.get('host', '')}", "usb": c.get("device_name", "USB"),
                "rpi": f"{c.get('profile', 'Pi')} {'CSI' if c.get('source') == 'csi' else 'USB'}"}.get(
            self.kind, c.get("url", _T("Камера"))[:40])


class ScanDialog(QDialog):
    """Пошук ESP32-CAM у мережі: mDNS + перебір /24 (GET /status з JSON сенсора)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Пошук ESP32-CAM у мережі"))
        self.setMinimumSize(520, 360)
        self.jobs = Jobs()
        self._stop = False
        lay = QVBoxLayout(self)
        nets = ", ".join(str(n) for n in esp32cam.local_networks()) or "—"
        self.lbl = QLabel(_TF('Мережі: {0}. Шукаю камери з CameraWebServer (/status)…', nets))
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list, 1)
        bb = QDialogButtonBox()
        self.btn_add = bb.addButton(_T("Додати вибрані"), QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton(QDialogButtonBox.StandardButton.Close)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        from PyQt6.QtCore import QTimer
        self._progress = (0, 1)
        self._timer = QTimer(self)
        self._timer.timeout.connect(lambda: (self.bar.setMaximum(self._progress[1]),
                                             self.bar.setValue(self._progress[0])))
        self._timer.start(200)
        self.jobs.run(lambda: esp32cam.scan(lambda d, t: setattr(self, "_progress", (d, t)), lambda: self._stop),
                      ok=self._done, fail=lambda e: self.lbl.setText(e))

    def _done(self, found):
        self._timer.stop()
        self.bar.setValue(self.bar.maximum())
        for ip, name, st in found:
            extra = []
            if st.get("board"):
                extra.append(st["board"])
            if st.get("rssi"):
                extra.append(f"{st['rssi']} dBm")
            it = QListWidgetItem(f"⚡ {ip} — {name}" + (f"  ({', '.join(extra)})" if extra else ""))
            it.setData(Qt.ItemDataRole.UserRole, (ip, name))
            it.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(it)
        self.lbl.setText(_TF('Знайдено камер: {0}', len(found)) if found else
                         _T("Камер не знайдено. Перевірте, що ESP32-CAM і цей ПК в одній мережі (не гостьовій), а в "
                            "Serial-моніторі плата пише IP-адресу після старту."))

    def selected(self):
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked]

    def done(self, r):
        self._stop = True
        self.jobs.wait_all(3000)
        super().done(r)


class OnvifDialog(QDialog):
    """WS-Discovery → вибір камери → логін → профілі потоків → RTSP-адреса."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("ONVIF: пошук IP-камер"))
        self.setMinimumSize(600, 440)
        self.jobs = Jobs()
        self.camera = None
        lay = QVBoxLayout(self)
        self.lbl = QLabel(_T("⏳ Шукаю камери (WS-Discovery)…"))
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.cams = QListWidget()
        self.cams.currentRowChanged.connect(lambda *_: self.btn_get.setEnabled(self.cams.currentItem() is not None))
        lay.addWidget(self.cams, 1)
        form = QFormLayout()
        self.dev_url = LineEdit()
        self.dev_url.setPlaceholderText("http://192.168.1.64/onvif/device_service")
        form.addRow(_T("Адреса ONVIF"), self.dev_url)
        self.user = LineEdit()
        self.user.setText("admin")
        form.addRow(_T("Користувач"), self.user)
        self.pw = PasswordLineEdit()
        form.addRow(_T("Пароль"), self.pw)
        lay.addLayout(form)
        row = QHBoxLayout()
        self.btn_again = PushButton(FIF.SEARCH, _T("Шукати знову"))
        self.btn_again.clicked.connect(self._discover)
        self.btn_get = PrimaryPushButton(_T("Отримати потоки"))
        self.btn_get.clicked.connect(self._resolve)
        row.addWidget(self.btn_again)
        row.addStretch(1)
        row.addWidget(self.btn_get)
        lay.addLayout(row)
        self.streams = QListWidget()
        self.streams.itemDoubleClicked.connect(lambda *_: self._accept())
        lay.addWidget(self.streams, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.cams.currentItemChanged.connect(self._pick)
        self._discover()

    def _discover(self):
        self.cams.clear()
        self.lbl.setText(_T("⏳ Шукаю камери (WS-Discovery)…"))
        self.jobs.run(onvif.discover, ok=self._found, fail=lambda e: self.lbl.setText(e))

    def _found(self, cams):
        for c in cams:
            label = f"📡 {c['ip']} — {c['name'] or _T('камера')}" + (f" ({c['hardware']})" if c["hardware"] else "")
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, c)
            self.cams.addItem(it)
        self.lbl.setText(_TF('Знайдено: {0}. Виберіть камеру, введіть логін ONVIF і натисніть «Отримати потоки».',
                             len(cams)) if cams else
                         _T("Камер не знайдено. Деякі камери відповідають на пошук лише з увімкненим ONVIF у "
                            "вебінтерфейсі; адресу можна ввести вручну."))
        if cams:
            self.cams.setCurrentRow(0)

    def _pick(self, it, _prev=None):
        if it:
            c = it.data(Qt.ItemDataRole.UserRole)
            self.dev_url.setText(c["xaddrs"][0] if c["xaddrs"] else f"http://{c['ip']}/onvif/device_service")
            self._cam = c

    def _resolve(self):
        url = self.dev_url.text().strip()
        if not url:
            return
        self.btn_get.setEnabled(False)
        self.streams.clear()
        self.lbl.setText(_T("⏳ Запитую профілі потоків…"))
        self.jobs.run(onvif.resolve_streams, url, self.user.text().strip(), self.pw.text(),
                      ok=self._streams, fail=self._fail)

    def _streams(self, items):
        self.btn_get.setEnabled(True)
        for name, res, codec, uri in items:
            it = QListWidgetItem(f"{name}  ·  {res}  ·  {codec}\n{uri}")
            it.setData(Qt.ItemDataRole.UserRole, (name, uri))
            self.streams.addItem(it)
        self.streams.setCurrentRow(0)
        self.lbl.setText(_T("Виберіть потік (перший зазвичай основний, другий — менший для попереднього перегляду)."))

    def _fail(self, text):
        self.btn_get.setEnabled(True)
        self.lbl.setText(f"<span style='color:{kind_color('err')}'>{text}</span>")

    def _accept(self):
        it = self.streams.currentItem()
        if not it:
            QMessageBox.information(self, "ONVIF", _T("Спочатку отримайте потоки й виберіть один."))
            return
        name, uri = it.data(Qt.ItemDataRole.UserRole)
        cam = getattr(self, "_cam", None) or {}
        self.camera = {"id": uuid.uuid4().hex[:10], "kind": "rtsp", "url": uri, "user": self.user.text().strip(),
                       "name": f"{cam.get('name') or cam.get('ip') or 'ONVIF'} — {name}"}
        save_password(self.camera, self.pw.text())
        self.accept()

    def done(self, r):
        self.jobs.wait_all(4000)
        super().done(r)


class FirmwareDialog(QDialog):
    """Згенерувати PlatformIO-проєкт прошивки камери (сумісна з CameraWebServer + RSSI / uptime / reset reason)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Прошивка для ESP32-CAM"))
        self.setMinimumWidth(560)
        self.folder = None
        lay = QVBoxLayout(self)
        info = CaptionLabel(_T("Створює проєкт PlatformIO з веб-сервером камери, сумісним з прикладом CameraWebServer, і "
                         "додатково показує в /status силу Wi-Fi (RSSI), час роботи й причину останнього "
                         "перезавантаження — тож brownout видно одразу. Проєкт відкриється в розділі «Збірка»: "
                         "«Зібрати → Прошити → Монітор»."))
        info.setWordWrap(True)
        set_secondary(info)
        lay.addWidget(info)
        form = QFormLayout()
        self.board = ComboBox()
        for k, b in esp32cam.BOARDS.items():
            self.board.addItem(b["title"], userData=k)
        form.addRow(_T("Плата"), self.board)
        self.ssid = LineEdit()
        form.addRow("Wi-Fi SSID", self.ssid)
        self.pw = PasswordLineEdit()
        form.addRow(_T("Пароль Wi-Fi"), self.pw)
        self.host = LineEdit()
        self.host.setText("esp32-cam")
        form.addRow(_T("Ім'я в мережі (mDNS)"), self.host)
        row = QHBoxLayout()
        self.path = LineEdit()
        base = settings.get("cam_fw_dir") or os.path.join(os.path.expanduser("~"), "esp32-camera")
        self.path.setText(base)
        b = PushButton("…")
        b.clicked.connect(self._pick)
        row.addWidget(self.path, 1)
        row.addWidget(b)
        form.addRow(_T("Папка проєкту"), row)
        lay.addLayout(form)
        warn = QLabel(_T("⚠ Пароль Wi-Fi записується у src/main.cpp відкритим текстом — не публікуйте цей проєкт."))
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {kind_color('warn')};")
        lay.addWidget(warn)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(_T("Створити проєкт"))
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, _T("Папка проєкту"), os.path.dirname(self.path.text()))
        if d:
            self.path.setText(d)

    def _accept(self):
        if not self.ssid.text().strip():
            QMessageBox.warning(self, _T("Прошивка"), _T("Вкажіть назву Wi-Fi мережі."))
            return
        folder = self.path.text().strip()
        if os.path.isdir(folder) and os.listdir(folder) and not os.path.isfile(os.path.join(folder, "platformio.ini")):
            QMessageBox.warning(self, _T("Прошивка"), _T("Папка не порожня — виберіть нову або порожню."))
            return
        try:
            esp32cam.generate_project(folder, self.board.currentData(), self.ssid.text().strip(), self.pw.text(),
                                      self.host.text().strip())
        except OSError as e:
            QMessageBox.warning(self, _T("Прошивка"), str(e))
            return
        settings.put(cam_fw_dir=folder)
        self.folder = folder
        self.accept()
