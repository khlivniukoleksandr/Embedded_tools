"""Плитка перегляду камери: картинка з накладками (назва, час, FPS, роздільність), запуск/зупинка, знімок, запис."""
from core.i18n import _T, _TF
import os
import re
import time

from PyQt6.QtCore import QBuffer, QByteArray, QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ToolButton, FluentIcon as FIF

from core.app_settings import settings
from core.theme import RADIUS, color
from core.ui import StatusBadge, kind_color, set_secondary, theme_changed
from .avi import AviWriter
from .streams import (MjpegHttpSource, QtCameraSource, QtPlayerSource, SshMjpegSource, StreamStats)

KINDS = {
    "esp32": "ESP32-CAM",
    "mjpeg": _T("MJPEG / знімки (HTTP)"),
    "rtsp": _T("RTSP / IP-камера"),
    "usb": _T("USB-камера (цей ПК)"),
    "rpi": _T("Raspberry Pi (SSH)"),
}
KIND_ICON = {"esp32": "⚡", "mjpeg": "🌐", "rtsp": "📡", "usb": "🔌", "rpi": "🍓"}
# векторні іконки типів камер для списку й меню (KIND_ICON лишається для підписів на самому відео)
KIND_FIF = {"esp32": FIF.WIFI, "mjpeg": FIF.GLOBE, "rtsp": FIF.VIDEO, "usb": FIF.CONNECT, "rpi": FIF.ROBOT}


class Job(QThread):
    """Фонова функція з результатом у головному потоці."""
    ok = pyqtSignal(object)
    fail = pyqtSignal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args

    def run(self):
        try:
            self.ok.emit(self.fn(*self.args))
        except Exception as e:
            self.fail.emit(str(e) or type(e).__name__)


class Jobs:
    """Тримає посилання на запущені Job, поки ті не завершаться."""

    def __init__(self):
        self.items = set()

    def run(self, fn, *args, ok=None, fail=None):
        j = Job(fn, *args)
        if ok:
            j.ok.connect(ok)
        if fail:
            j.fail.connect(fail)
        self.items.add(j)
        j.finished.connect(lambda j=j: self.items.discard(j))
        j.start()
        return j

    def wait_all(self, ms=3000):
        for j in list(self.items):
            j.wait(ms)


_ZOMBIES = set()


def _retire(src):
    """Зупинене джерело живе, доки не завершиться потік і не обробляться його сигнали в черзі:
    знищення QThread, що працює або має події в черзі, аварійно завершує програму."""
    _ZOMBIES.add(src)

    def release(s=src):
        QTimer.singleShot(1500, lambda: _ZOMBIES.discard(s))
    if isinstance(src, QThread) and src.isRunning():
        src.finished.connect(release)
    else:
        release()


def camera_password(cfg):
    if cfg.get("password"):
        return cfg["password"]
    if not cfg.get("user"):
        return ""
    try:
        from ssh import secrets_store
        return secrets_store.get_password("camera:" + cfg["id"]) or ""
    except Exception:
        return ""


def make_source(cfg):
    """Конфіг камери (settings["cameras"]) → джерело відео."""
    from . import esp32cam, rpi
    from .onvif import with_credentials
    k = cfg.get("kind")
    if k == "esp32":
        return MjpegHttpSource(esp32cam.stream_url(cfg["host"], int(cfg.get("stream_port") or 81)))
    if k == "mjpeg":
        return MjpegHttpSource(cfg["url"], cfg.get("user", ""), camera_password(cfg),
                               poll_fps=float(cfg.get("poll_fps") or 5))
    if k == "rtsp":
        return QtPlayerSource(with_credentials(cfg["url"], cfg.get("user", ""), camera_password(cfg)),
                              label=cfg.get("name", ""))
    if k == "usb":
        size = tuple(cfg["size"]) if cfg.get("size") else None
        return QtCameraSource(bytes.fromhex(cfg["device_hex"]), size, cfg.get("fps"))
    if k == "rpi":
        w, h = cfg.get("size") or (1280, 720)
        fps = int(cfg.get("fps") or 30)
        if cfg.get("source") == "usb":
            cmd = rpi.usb_stream_command(cfg.get("device") or "/dev/video0", w, h, fps, cfg.get("fmt") or "mjpeg")
        else:
            cmd = rpi.csi_stream_command(int(cfg.get("index") or 0), w, h, fps, int(cfg.get("quality") or 80),
                                         cfg.get("hflip"), cfg.get("vflip"), cfg.get("rot180"))
        return SshMjpegSource(cfg["profile"], cmd, rpi.stream_hint, transport=cfg.get("transport", "ssh"),
                              label=cfg.get("name", ""))
    raise ValueError(_TF('Невідомий тип камери: {0}', k))


def encode_jpeg(img, quality=88):
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG", quality)
    return bytes(ba)


def media_dir():
    d = settings.get("cam_dir") or ""
    if not d:
        from PyQt6.QtCore import QStandardPaths
        pics = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation) or \
            os.path.expanduser("~")
        d = os.path.join(pics, "Dev Toolkit")
    os.makedirs(d, exist_ok=True)
    return d


def safe_name(s):
    return re.sub(r"[^\w.-]+", "_", s, flags=re.UNICODE).strip("_") or "camera"


def draw_overlay(img, name, fps=None):
    """Час (і FPS) на кадрі — для знімків і записів, якщо ввімкнено «Час і FPS у записі»."""
    out = img.convertToFormat(QImage.Format.Format_RGB32)
    p = QPainter(out)
    f = QFont()
    f.setPixelSize(max(12, out.height() // 30))
    f.setBold(True)
    p.setFont(f)
    text = time.strftime("%Y-%m-%d %H:%M:%S") + (f"  {fps:.1f} fps" if fps else "") + (f"  {name}" if name else "")
    r = p.fontMetrics().boundingRect(text)
    box = QRectF(6, out.height() - r.height() - 12, r.width() + 12, r.height() + 6)
    p.fillRect(box, QColor(0, 0, 0, 150))
    p.setPen(QColor("white"))
    p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return out


class CameraView(QWidget):
    double_clicked = pyqtSignal()
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.img = None
        self.title = ""
        self.info = ""
        self.message = _T("Немає сигналу")
        self.rec = False
        self.setMinimumSize(240, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_image(self, img):
        self.img = img
        self.update()

    def clear(self, message=None):
        self.img = None
        if message is not None:
            self.message = message
        self.update()

    def image_rect(self):
        if self.img is None or self.img.isNull():
            return QRectF()
        w, h = self.width(), self.height()
        iw, ih = self.img.width(), self.img.height()
        s = min(w / iw, h / ih)
        return QRectF((w - iw * s) / 2, (h - ih * s) / 2, iw * s, ih * s)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0b0b"))
        if self.img is not None and not self.img.isNull():
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(self.image_rect(), self.img)
        else:
            p.setPen(QColor("#777"))
            p.drawText(self.rect().adjusted(10, 10, -10, -10), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       self.message)
        f = p.font()
        f.setPixelSize(12)
        p.setFont(f)
        fm = p.fontMetrics()
        for text, right in ((self.title, False), (self.info, True)):
            if not text:
                continue
            tw = fm.horizontalAdvance(text) + 12
            x = self.width() - tw - 6 if right else 6
            p.fillRect(QRectF(x, 6, tw, fm.height() + 4), QColor(0, 0, 0, 150))
            p.setPen(QColor("#e5e5e5"))
            p.drawText(QRectF(x, 6, tw, fm.height() + 4), Qt.AlignmentFlag.AlignCenter, text)
        if self.img is not None:
            ts = time.strftime("%H:%M:%S")
            tw = fm.horizontalAdvance(ts) + 12
            p.fillRect(QRectF(6, self.height() - fm.height() - 10, tw, fm.height() + 4), QColor(0, 0, 0, 150))
            p.setPen(QColor("#e5e5e5"))
            p.drawText(QRectF(6, self.height() - fm.height() - 10, tw, fm.height() + 4), Qt.AlignmentFlag.AlignCenter,
                       ts)
        if self.rec:
            p.setBrush(QColor("#ef4444"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(self.width() - 22, self.height() - 22, 12, 12))
        p.end()

    def mouseDoubleClickEvent(self, _e):
        self.double_clicked.emit()

    def mousePressEvent(self, _e):
        self.clicked.emit()


class CameraTile(QFrame):
    """Одна плитка сітки. Камера призначається через assign(cfg); запуск — start()."""
    activated = pyqtSignal(object)          # self — плитка стала активною (для панелі налаштувань)
    notify = pyqtSignal(str, str, str)
    maximize = pyqtSignal(object)
    meta = pyqtSignal(object, dict)         # плитка, службові дані джерела (reboot, reconnects…)

    def __init__(self, index, parent=None):
        super().__init__(parent)
        self.index = index
        self.cfg = None
        self.src = None
        self.stats = StreamStats()
        self.rec = None
        self.last_img = None
        self.last_jpeg = None
        self.last_error = ""
        self.reboots = 0
        self.reconnects = 0
        self._active = False
        self.setObjectName("camtile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        self.view = CameraView()
        self.view.clicked.connect(lambda: self.activated.emit(self))
        self.view.double_clicked.connect(lambda: self.maximize.emit(self))
        lay.addWidget(self.view, 1)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.btn_play = ToolButton(FIF.PLAY)
        self.btn_play.setToolTip(_T("Запустити / зупинити"))
        self.btn_play.clicked.connect(self.toggle)
        self.btn_snap = ToolButton(FIF.CAMERA)
        self.btn_snap.setToolTip(_T("Знімок (поточний кадр)"))
        self.btn_snap.clicked.connect(self.snapshot)
        self.btn_rec = ToolButton(FIF.VIDEO)
        self.btn_rec.setCheckable(True)
        self.btn_rec.setToolTip(_T("Запис у файл MJPEG-AVI"))
        self.btn_rec.clicked.connect(self.toggle_record)
        self.btn_max = ToolButton(FIF.FULL_SCREEN)
        self.btn_max.setToolTip(_T("На всю сітку (подвійний клік по відео)"))
        self.btn_max.clicked.connect(lambda: self.maximize.emit(self))
        for b in (self.btn_play, self.btn_snap, self.btn_rec):
            bar.addWidget(b)
        self.chip = StatusBadge(_T("порожньо"), "neutral")
        self.chip.setMaximumWidth(220)
        bar.addWidget(self.chip)
        self.lbl = set_secondary(CaptionLabel(""))
        self.lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)   # не розпирає сітку
        bar.addWidget(self.lbl, 1)
        bar.addWidget(self.btn_max)
        lay.addLayout(bar)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._restyle()
        settings.changed.connect(self._theme_restyle)
        self._update_buttons()

    # ------------------------------ стан
    def set_active(self, on):
        self._active = on
        self._restyle()

    def _restyle(self):
        acc = color("accent") if self._active else color("border")
        self.setStyleSheet(f"QFrame#camtile {{ border: 2px solid {acc}; border-radius: {RADIUS['lg']}px; }}")

    def _theme_restyle(self):
        if theme_changed(self):
            self._restyle()

    def running(self):
        return self.src is not None

    def _update_buttons(self):
        self.btn_play.setIcon(FIF.PAUSE if self.src else FIF.PLAY)
        has = self.cfg is not None
        self.btn_play.setEnabled(has)
        self.btn_snap.setEnabled(self.last_img is not None)
        self.btn_rec.setEnabled(self.src is not None)
        self.view.title = (f"{KIND_ICON.get(self.cfg.get('kind'), '')} {self.cfg.get('name', '')}" if has else "")
        self.view.update()

    def assign(self, cfg, start=False):
        self.stop()
        self.cfg = cfg
        self.last_img = self.last_jpeg = None
        self.reboots = self.reconnects = 0
        self.view.clear(_T("Натисніть ▶, щоб запустити") if cfg else _T("Двічі клацніть камеру в списку, щоб показати "
                                                                          "її тут"))
        self.chip.set(_T("зупинено") if cfg else _T("порожньо"), "dim")
        self._update_buttons()
        if cfg and start:
            self.start()

    # ------------------------------ керування
    def toggle(self):
        if self.src:
            self.stop()
        else:
            self.start()

    def start(self):
        if not self.cfg or self.src:
            return
        try:
            self.src = make_source(self.cfg)
        except Exception as e:
            self.chip.set(_T("помилка"), "err")
            self.view.clear(str(e))
            return
        self.stats.reset()
        self.last_error = ""
        s = self.src
        s.frame.connect(self._on_frame)
        s.jpeg.connect(self._on_jpeg)
        s.state.connect(self._on_state)
        s.error.connect(self._on_error)
        s.meta.connect(self._on_meta)
        s.stopped.connect(lambda s=s: self._on_stopped(s))
        self.view.clear(_T("Підключення…"))
        s.start()
        self._update_buttons()
        self.activated.emit(self)

    def stop(self):
        if self.rec:
            self.toggle_record(False)
        s = self.src
        self.src = None
        if s is not None:
            for sig in (s.frame, s.jpeg, s.state, s.error, s.meta):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            s.stop()
            if isinstance(s, QThread):
                s.wait(3000)                # мережа зависла — потік завершиться сам після тайм-ауту читання
            _retire(s)
            self.chip.set(_T("зупинено"), "dim")
        self.view.info = ""
        self._update_buttons()

    def _on_stopped(self, s):
        if s is self.src:              # джерело завершилось саме (помилка) — не користувачем
            self.src = None
            _retire(s)
            if self.rec:
                self.toggle_record(False)
            self.chip.set(_T("зупинено"), "err" if self.last_error else "dim")
            if self.last_error:
                self.view.clear(self.last_error)
            self._update_buttons()

    # ------------------------------ дані
    def _on_frame(self, img, ts):
        first = self.last_img is None
        self.last_img = img
        self.stats.add(ts, len(self.last_jpeg) if self.last_jpeg else 0, (img.width(), img.height()))
        self.view.set_image(img)
        if self.rec and (not self.last_jpeg or settings.get("cam_burn_overlay")):
            frame = draw_overlay(img, self.cfg.get("name"), self.stats.fps()) if settings.get("cam_burn_overlay") \
                else img
            self.rec.add(encode_jpeg(frame), ts)
        if first:
            self._update_buttons()

    def _on_jpeg(self, data, ts):
        self.last_jpeg = data
        if self.rec and not settings.get("cam_burn_overlay"):
            self.rec.add(data, ts)

    def _on_state(self, text, kind):
        self.chip.set(text, kind)

    def _on_error(self, text):
        self.last_error = text
        if self.last_img is None:
            self.view.clear(text)
        self.notify.emit(self.cfg.get("name", _T("Камера")) if self.cfg else _T("Камера"), text, "alert")

    def _on_meta(self, m):
        if m.get("reboot"):
            self.reboots += 1
            self.notify.emit(self.cfg.get("name", ""), _T("Камера перезавантажилась (лічильник часу скинувся) — "
                                                            "можливий brownout живлення"), "alert")
        if "reconnects" in m:
            self.reconnects = m["reconnects"]
        self.meta.emit(self, m)

    def _tick(self):
        if not self.src:
            self.lbl.setText("")
            return
        fps = self.stats.fps()
        w, h = self.stats.size
        bits = [f"{fps:.1f} fps"] if fps else []
        if w:
            bits.append(f"{w}×{h}")
        kb = self.stats.avg_kb()
        if kb:
            bits.append(f"{kb:.0f} KB · {self.stats.kbps() / 1000:.1f} Mbit/s")
        if self.rec:
            bits.append(_TF('⏺ {0:.0f} с · {1:.1f} MB', self.rec.duration(), self.rec.bytes / 1e6))
        self.lbl.setText("  ·  ".join(bits))
        self.view.info = f"{fps:.0f} fps · {w}×{h}" if w else ""
        if self.stats.stale() and self.last_img is not None:
            self.chip.set(_T("немає кадрів"), "warn")
        self.view.update()

    # ------------------------------ знімок / запис
    def _base_name(self):
        return os.path.join(media_dir(), f"{safe_name(self.cfg.get('name', 'camera'))}_{time.strftime('%Y%m%d_%H%M%S')}")

    def snapshot(self):
        if self.last_img is None:
            return None
        path = self._base_name() + ".jpg"
        if self.last_jpeg and not settings.get("cam_burn_overlay"):
            with open(path, "wb") as f:
                f.write(self.last_jpeg)
        else:
            img = draw_overlay(self.last_img, self.cfg.get("name"), self.stats.fps()) \
                if settings.get("cam_burn_overlay") else self.last_img
            img.save(path, "JPG", 92)
        self.notify.emit(_T("Знімок збережено"), path, "info")
        return path

    def toggle_record(self, on=None):
        on = (self.rec is None) if on is None or not isinstance(on, bool) else on
        if on and self.rec is None:
            if self.last_img is None:
                self.btn_rec.setChecked(False)
                return
            fps = self.stats.fps() or 15.0
            self.rec = AviWriter(self._base_name() + ".avi", self.last_img.width(), self.last_img.height(), fps)
            self.view.rec = True
        elif not on and self.rec is not None:
            files = self.rec.close()
            frames = self.rec.frames
            self.rec = None
            self.view.rec = False
            self.notify.emit(_T("Запис збережено"), _TF('{0} ({1} кадрів)', ", ".join(files), frames), "info")
        self.btn_rec.setChecked(self.rec is not None)
        self.view.update()

    def shutdown(self):
        self.stop()
        self._timer.stop()


def status_color(kind):
    return kind_color(kind)
