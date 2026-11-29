"""Джерела відео для розділу «Камери». Усі мають однаковий інтерфейс:

    сигнали: frame(QImage, ts) · jpeg(bytes, ts) — сирий JPEG, якщо джерело MJPEG (запис без перекодування)
             state(text, kind) · error(text) · meta(dict) · stopped()
    методи:  start() · stop() · running() · describe()

MjpegHttpSource — ESP32-CAM (CameraWebServer :81/stream), IP-камери з MJPEG, знімки /capture «по колу».
SshMjpegSource  — Raspberry Pi: rpicam-vid / ffmpeg / v4l2-ctl на платі пишуть MJPEG у stdout SSH-каналу
                  (жодних відкритих портів і брандмауерів).
QtCameraSource  — локальні USB/UVC-камери (QtMultimedia).
QtPlayerSource  — RTSP / HLS / будь-яка URL, яку відкриває FFmpeg усередині Qt."""
from core.i18n import _T, _TF
import re
import threading
import time
import urllib.error
import urllib.request

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QImage

SOI, EOI = b"\xff\xd8", b"\xff\xd9"
TS_RE = re.compile(rb"X-Timestamp:\s*(\d+)\.(\d+)", re.I)


class JpegScanner:
    """Виділяє JPEG-кадри з потоку байтів (multipart HTTP, stdout rpicam-vid/ffmpeg) за маркерами SOI/EOI.
    Байти між кадрами (заголовки частин multipart) повертаються як preamble — з них беремо X-Timestamp."""

    MAX = 16 * 1024 * 1024

    def __init__(self):
        self.buf = bytearray()
        self.start = -1
        self.scan_from = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            if self.start < 0:
                i = self.buf.find(SOI, self.scan_from)
                if i < 0:
                    if len(self.buf) > 1024:            # хвіст лишаємо — це заголовки наступного кадру
                        del self.buf[:len(self.buf) - 1024]
                    self.scan_from = max(0, len(self.buf) - 1)
                    break
                self.start = i
                self.scan_from = i + 2
            j = self.buf.find(EOI, self.scan_from)
            if j < 0:
                self.scan_from = max(self.start + 2, len(self.buf) - 1)
                if len(self.buf) - self.start > self.MAX:     # битий потік — скидаємо
                    self.buf = bytearray()
                    self.start = -1
                    self.scan_from = 0
                break
            pre = bytes(self.buf[max(0, self.start - 512):self.start])
            out.append((bytes(self.buf[self.start:j + 2]), pre))
            del self.buf[:j + 2]
            self.start = -1
            self.scan_from = 0
        return out


def decode(jpeg):
    img = QImage()
    img.loadFromData(jpeg, "JPG")
    return img


class _ThreadSource(QThread):
    frame = pyqtSignal(QImage, float)
    jpeg = pyqtSignal(bytes, float)
    state = pyqtSignal(str, str)
    error = pyqtSignal(str)
    meta = pyqtSignal(dict)
    stopped = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._stop = False
        self.finished.connect(self.stopped.emit)

    def running(self):
        return self.isRunning()

    def stop(self):
        self._stop = True

    def _sleep(self, sec):
        end = time.time() + sec
        while not self._stop and time.time() < end:
            time.sleep(0.05)

    def _emit_jpeg(self, data, ts):
        img = decode(data)
        if img.isNull():
            return False
        self.jpeg.emit(data, ts)
        self.frame.emit(img, ts)
        return True


# ------------------------------------------------------------------ MJPEG по HTTP
def make_opener(url, user="", password=""):
    handlers = []
    if user:
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, url, user, password)
        handlers += [urllib.request.HTTPBasicAuthHandler(mgr), urllib.request.HTTPDigestAuthHandler(mgr)]
    return urllib.request.build_opener(*handlers)


def http_hint(e, url):
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401:
            return _TF('{0}: потрібні логін і пароль (HTTP 401)', url)
        if e.code == 404:
            return _TF('{0}: адресу не знайдено (HTTP 404). ESP32-CAM: потік на порту 81 — http://IP:81/stream', url)
        return _TF('{0}: HTTP {1} {2}', url, e.code, e.reason)
    reason = getattr(e, "reason", e)
    t = str(reason)
    if isinstance(reason, ConnectionRefusedError) or "refused" in t.lower():
        return _TF('{0}: з\'єднання відхилено — на пристрої не запущено сервер або інший порт', url)
    if isinstance(reason, (TimeoutError, OSError)) and "timed out" in t.lower() or isinstance(reason, TimeoutError):
        return _TF('{0}: немає відповіді — перевірте IP і що ви в одній мережі', url)
    return f"{url}: {t}"


class MjpegHttpSource(_ThreadSource):
    """Потік multipart/x-mixed-replace або (poll=True / відповідь image/jpeg) знімки по колу.
    При обриві перепідключається; якщо X-Timestamp після перепідключення менший — плата перезавантажилась."""

    def __init__(self, url, user="", password="", poll_fps=5.0, reconnect=True):
        super().__init__()
        self.url = url
        self.user, self.password = user, password
        self.poll_interval = 1.0 / max(0.2, poll_fps)
        self.reconnect = reconnect
        self.reconnects = 0
        self._last_dev_ts = None

    def describe(self):
        return self.url

    def run(self):
        opener = make_opener(self.url, self.user, self.password)
        first = True
        while not self._stop:
            try:
                self.state.emit(_T("Підключення…") if first else _TF('Перепідключення ({0})…', self.reconnects),
                                "warn")
                resp = opener.open(self.url, timeout=6)
                ctype = resp.headers.get("Content-Type", "")
                if "multipart" in ctype.lower():
                    self.state.emit(_T("Потік"), "ok")
                    self._read_stream(resp)
                elif ctype.lower().startswith("image/"):
                    self.state.emit(_T("Знімки по колу"), "ok")
                    self._poll(opener, resp)
                else:
                    resp.close()
                    self.error.emit(_TF('{0}: це не відеопотік MJPEG (Content-Type: {1}). ESP32-CAM: '
                                        'http://IP:81/stream', self.url, ctype or "?"))
                    return
            except urllib.error.HTTPError as e:
                self.error.emit(http_hint(e, self.url))
                if e.code in (401, 403, 404):
                    return
            except Exception as e:
                if self._stop:
                    break
                if first:
                    self.error.emit(http_hint(e, self.url))
                    if not self.reconnect:
                        return
                else:
                    self.state.emit(_TF('Обрив: {0}', getattr(e, "reason", e)), "err")
            if self._stop or not self.reconnect:
                break
            first = False
            self.reconnects += 1
            self.meta.emit({"reconnects": self.reconnects})
            self._sleep(2.0)

    def _read_stream(self, resp):
        sc = JpegScanner()
        read = getattr(resp, "read1", resp.read)
        try:
            while not self._stop:
                chunk = read(65536)
                if not chunk:
                    raise ConnectionError(_T("потік закрито пристроєм"))
                for jpeg, pre in sc.feed(chunk):
                    ts = time.time()
                    m = TS_RE.search(pre)
                    if m:
                        dev = int(m.group(1)) + int(m.group(2)) / 1e6
                        if self._last_dev_ts is not None and dev + 1.0 < self._last_dev_ts:
                            self.meta.emit({"reboot": True, "uptime": dev})
                        self._last_dev_ts = dev
                        self.meta.emit({"dev_ts": dev})
                    self._emit_jpeg(jpeg, ts)
        finally:
            resp.close()

    def _poll(self, opener, resp):
        while not self._stop:
            t0 = time.time()
            data = resp.read()
            resp.close()
            self._emit_jpeg(data, time.time())
            self._sleep(max(0.0, self.poll_interval - (time.time() - t0)))
            if self._stop:
                break
            resp = opener.open(self.url, timeout=6)


# ------------------------------------------------------------------ MJPEG зі stdout команди по SSH
class SshMjpegSource(_ThreadSource):
    """Віддалена команда пише MJPEG у stdout; транспорт — той самий, що для Serial по SSH."""

    def __init__(self, profile, command, hint_fn=None, transport="ssh", label=""):
        super().__init__()
        self.profile = profile
        self.command = command
        self.hint_fn = hint_fn
        self.transport = transport
        self.label = label or profile
        self.t = None

    def describe(self):
        return self.label

    def run(self):
        from serial_tools.ssh_serial import TRANSPORTS, connect_hint
        self.state.emit(_TF('SSH: {0}…', self.profile), "warn")
        try:
            self.t = TRANSPORTS[self.transport](self.profile)
            self.t.start(self.command)
        except Exception as e:
            self.error.emit(connect_hint(e))
            return
        sc = JpegScanner()
        got = False
        err_tail = ""
        try:
            while not self._stop:
                chunk = self.t.read(0.2)
                if chunk is None:
                    continue
                if chunk == b"":
                    break
                for jpeg, _pre in sc.feed(chunk):
                    if not got:
                        got = True
                        self.state.emit(_T("Потік"), "ok")
                    self._emit_jpeg(jpeg, time.time())
        except Exception as e:
            if not self._stop:
                self.error.emit(_TF("SSH-з'єднання втрачено: {0}", e))
        if not self._stop:
            time.sleep(0.2)
            err_tail = self.t.stderr()
            code = self.t.exit_status()
            msg = self.hint_fn(err_tail, code) if self.hint_fn else (err_tail.strip() or
                                                                     _TF('Команда завершилась (код {0})', code))
            self.error.emit(msg)
        self.t.close()


def ssh_run(profile, command, timeout=25, transport="ssh"):
    """Виконати команду по SSH і повернути (stdout bytes, stderr str, код)."""
    from serial_tools.ssh_serial import TRANSPORTS
    t = TRANSPORTS[transport](profile)
    t.start(command)
    out = b""
    end = time.time() + timeout
    try:
        while time.time() < end:
            chunk = t.read(0.2)
            if chunk == b"":
                break
            if chunk:
                out += chunk
        time.sleep(0.05)
        return out, t.stderr(), t.exit_status()
    finally:
        t.close()


# ------------------------------------------------------------------ QtMultimedia
class _QtSource(QObject):
    frame = pyqtSignal(QImage, float)
    jpeg = pyqtSignal(bytes, float)
    state = pyqtSignal(str, str)
    error = pyqtSignal(str)
    meta = pyqtSignal(dict)
    stopped = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._running = False
        self.sink = None

    def running(self):
        return self._running

    def wait(self, _ms=0):
        return True

    def _on_video_frame(self, vf):
        if not self._running or not vf.isValid():
            return
        img = vf.toImage()
        if not img.isNull():
            self.frame.emit(img, time.time())


def video_inputs():
    """[(id: bytes, назва, [(w, h, fps, формат)])] локальних камер."""
    try:
        from PyQt6.QtMultimedia import QMediaDevices
    except Exception:
        return []
    out = []
    for d in QMediaDevices.videoInputs():
        fmts = []
        for f in d.videoFormats():
            r = f.resolution()
            fmts.append((r.width(), r.height(), float(f.maxFrameRate()), f.pixelFormat().name.replace("Format_", "")))
        out.append((bytes(d.id()), d.description(), fmts))
    return out


class QtCameraSource(_QtSource):
    def __init__(self, device_id, size=None, fps=None):
        super().__init__()
        self.device_id = device_id
        self.size = size
        self.fps = fps
        self.cam = self.session = None
        self.name = ""

    def describe(self):
        return self.name or str(self.device_id)

    def start(self):
        from PyQt6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink
        dev = next((d for d in QMediaDevices.videoInputs() if bytes(d.id()) == self.device_id), None)
        if dev is None:
            self.error.emit(_T("Камеру не знайдено — відключено або зайнято іншою програмою"))
            self.stopped.emit()
            return
        self.name = dev.description()
        self.cam = QCamera(dev)
        fmts = list(dev.videoFormats())
        if self.size:
            w, h = self.size
            same = [f for f in fmts if f.resolution().width() == w and f.resolution().height() == h]
            if same:
                # MJPEG дає більший FPS на високих роздільностях, ніж YUYV
                same.sort(key=lambda f: (abs(f.maxFrameRate() - (self.fps or 30)) if self.fps else -f.maxFrameRate(),
                                         "Jpeg" not in f.pixelFormat().name))
                self.cam.setCameraFormat(same[0])
        self.sink = QVideoSink()
        self.sink.videoFrameChanged.connect(self._on_video_frame)
        self.session = QMediaCaptureSession()
        self.session.setCamera(self.cam)
        self.session.setVideoSink(self.sink)
        self.cam.errorOccurred.connect(lambda _e, s: self.error.emit(_TF('Камера: {0}', s)))
        self.cam.activeChanged.connect(lambda a: self.state.emit(_T("Потік") if a else _T("Зупинено"),
                                                                 "ok" if a else "dim"))
        self._running = True
        self.state.emit(_T("Запуск камери…"), "warn")
        self.cam.start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        if self.cam:
            self.cam.stop()
        self.session = self.cam = None
        self.sink = None
        QTimer.singleShot(0, self.stopped.emit)


class QtPlayerSource(_QtSource):
    """RTSP / HTTP(S) / HLS через QMediaPlayer (FFmpeg усередині Qt). При обриві перепідключається."""

    def __init__(self, url, label=""):
        super().__init__()
        self.url = url
        self.label = label
        self.player = None
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._open)
        self.reconnects = 0

    def describe(self):
        return self.label or self.url

    def start(self):
        from PyQt6.QtMultimedia import QMediaPlayer, QVideoSink
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self._on_video_frame)
        self.player.setVideoSink(self.sink)
        self.player.errorOccurred.connect(self._on_error)
        self.player.mediaStatusChanged.connect(self._on_status)
        self._running = True
        self._open()

    def _open(self):
        from PyQt6.QtCore import QUrl
        if not self._running:
            return
        self.state.emit(_T("Підключення…") if not self.reconnects else _TF('Перепідключення ({0})…', self.reconnects),
                        "warn")
        self.player.setSource(QUrl(self.url))
        self.player.play()

    def _on_status(self, st):
        from PyQt6.QtMultimedia import QMediaPlayer
        S = QMediaPlayer.MediaStatus
        if st in (S.BufferedMedia, S.LoadedMedia):
            self.state.emit(_T("Потік"), "ok")
        elif st == S.BufferingMedia:
            self.state.emit(_T("Буферизація…"), "warn")
        elif st == S.EndOfMedia and self._running:
            self._schedule_retry(_T("Потік завершився"))
        elif st == S.InvalidMedia and self._running:
            self._schedule_retry(_T("Не вдалося відкрити потік"))

    def _on_error(self, _err, text):
        if self._running:
            self.error.emit(_TF('{0}: {1}', self.describe(), text or _T("помилка відтворення")))
            self._schedule_retry(text)

    def _schedule_retry(self, why):
        if not self._retry.isActive():
            self.reconnects += 1
            self.meta.emit({"reconnects": self.reconnects})
            self.state.emit(_TF('{0} — нова спроба за 3 с', why), "err")
            self._retry.start(3000)

    def stop(self):
        if not self._running:
            return
        self._running = False
        self._retry.stop()
        if self.player:
            self.player.stop()
            self.player.setVideoSink(None)
            self.player.deleteLater()
        self.player = None
        QTimer.singleShot(0, self.stopped.emit)


# ------------------------------------------------------------------ статистика
class StreamStats:
    """FPS, бітрейт, розмір кадру, найбільша пауза між кадрами — за останні кілька секунд."""

    def __init__(self, window=3.0):
        self.window = window
        self.items = []          # (ts, bytes)
        self.total = 0
        self.max_gap = 0.0
        self.last = None
        self.size = (0, 0)
        self._lock = threading.Lock()

    def add(self, ts, nbytes=0, size=None):
        with self._lock:
            if self.last is not None:
                self.max_gap = max(self.max_gap * 0.98, ts - self.last)
            self.last = ts
            self.items.append((ts, nbytes))
            self.total += 1
            cut = ts - self.window
            while self.items and self.items[0][0] < cut:
                self.items.pop(0)
            if size:
                self.size = size

    def fps(self):
        with self._lock:
            if len(self.items) < 2:
                return 0.0
            dt = self.items[-1][0] - self.items[0][0]
            return (len(self.items) - 1) / dt if dt > 0 else 0.0

    def kbps(self):
        with self._lock:
            if len(self.items) < 2:
                return 0.0
            dt = self.items[-1][0] - self.items[0][0]
            return sum(n for _, n in self.items[1:]) * 8 / 1000 / dt if dt > 0 else 0.0

    def avg_kb(self):
        with self._lock:
            n = [b for _, b in self.items if b]
            return sum(n) / len(n) / 1024 if n else 0.0

    def stale(self, now=None):
        return self.last is not None and (now or time.time()) - self.last > 2.0

    def reset(self):
        with self._lock:
            self.items.clear()
            self.max_gap = 0.0
            self.last = None
