"""Розділ «Камери»: розбір MJPEG, запис AVI, фейкова ESP32-CAM (HTTP), ONVIF, Raspberry Pi (команди, розбір),
v4l2, потік по SSH-транспорту, сторінка з плиткою."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import pump


def _jpeg(color="red", w=64, h=48):
    from PyQt6.QtGui import QColor, QImage
    from cameras.view import encode_jpeg
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(color))
    return encode_jpeg(img)


# ------------------------------------------------------------------ фейкова ESP32-CAM
class FakeCam:
    def __init__(self, qapp, frames=None, ts_reset_after=None):
        self.frames = frames or [_jpeg(c) for c in ("red", "green", "blue")]
        self.status = {"framesize": 10, "quality": 12, "brightness": 0, "awb": 1, "aec": 1, "aec_value": 300,
                       "hmirror": 0, "vflip": 0, "led_intensity": -1}
        self.controls = []
        self.ts_reset_after = ts_reset_after
        cam = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/status"):
                    body = json.dumps(cam.status).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/control"):
                    from urllib.parse import parse_qs, urlsplit
                    q = parse_qs(urlsplit(self.path).query)
                    cam.controls.append((q["var"][0], int(q["val"][0])))
                    cam.status[q["var"][0]] = int(q["val"][0])
                    self.send_response(200)
                    self.end_headers()
                elif self.path.startswith("/capture"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.end_headers()
                    self.wfile.write(cam.frames[0])
                elif self.path == "/":
                    page = (b'<select id="framesize"><option value="13">UXGA(1600x1200)</option>'
                            b'<option value="8" selected="selected">VGA(640x480)</option></select>')
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(page)
                elif self.path.startswith("/stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace;boundary=123456789000000000000987654321")
                    self.end_headers()
                    i = 0
                    try:
                        while i < 200:
                            f = cam.frames[i % len(cam.frames)]
                            t = i if cam.ts_reset_after is None or i < cam.ts_reset_after else i - cam.ts_reset_after
                            self.wfile.write(b"\r\n--123456789000000000000987654321\r\nContent-Type: image/jpeg\r\n"
                                             b"Content-Length: %d\r\nX-Timestamp: %d.000000\r\n\r\n" % (len(f), 100 + t))
                            self.wfile.write(f)
                            self.wfile.flush()
                            i += 1
                            time.sleep(0.02)
                    except OSError:
                        pass
                else:
                    self.send_response(404)
                    self.end_headers()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def host(self):
        return f"127.0.0.1:{self.port}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fakecam(qapp):
    c = FakeCam(qapp)
    yield c
    c.close()


@pytest.fixture
def media(tmp_path):
    from core.app_settings import settings
    prev = settings.get("cam_dir")
    settings.put(cam_dir=str(tmp_path))
    yield tmp_path
    settings.put(cam_dir=prev)


def _wait(cond, sec=5):
    end = time.time() + sec
    while time.time() < end:
        pump(0.05)
        if cond():
            return True
    return False


# ------------------------------------------------------------------ базові частини
def test_jpeg_scanner_any_chunking(qapp):
    from cameras.streams import JpegScanner
    frames = [_jpeg(c) for c in ("red", "green", "blue", "white")]
    blob = b"".join(b"--b\r\nX-Timestamp: %d.5\r\n\r\n" % i + f + b"\r\n" for i, f in enumerate(frames))
    for step in (1, 5, 333, len(blob)):
        sc = JpegScanner()
        out = []
        for i in range(0, len(blob), step):
            out += sc.feed(blob[i:i + step])
        assert [j for j, _ in out] == frames
        assert b"X-Timestamp: 2." in out[2][1]


def test_avi_writer_roundtrip(qapp, tmp_path):
    from cameras.avi import AviWriter, read_avi_frames
    frames = [_jpeg(c) for c in ("red", "green")] * 10
    w = AviWriter(str(tmp_path / "x.avi"), 64, 48, 10)
    for i, f in enumerate(frames):
        w.add(f, 1000 + i * 0.1)
    files = w.close()
    got, width, height, fps = read_avi_frames(files[0])
    assert got == frames and (width, height) == (64, 48)
    assert abs(fps - 10) < 0.5


def test_avi_splits_near_limit(qapp, tmp_path, monkeypatch):
    from cameras import avi
    monkeypatch.setattr(avi, "LIMIT", 20000)
    w = avi.AviWriter(str(tmp_path / "big.avi"), 64, 48)
    f = _jpeg()
    for i in range(30):
        w.add(f, i / 10)
    files = w.close()
    assert len(files) > 1 and files[1].endswith("_002.avi")
    assert sum(len(avi.read_avi_frames(p)[0]) for p in files) == 30


# ------------------------------------------------------------------ ESP32-CAM
def test_esp32_api(fakecam):
    from cameras import esp32cam
    st = esp32cam.get_status(fakecam.host)
    assert esp32cam.is_camera_status(st)
    esp32cam.set_control(fakecam.host, "vflip", 1)
    assert fakecam.controls == [("vflip", 1)]
    assert esp32cam.capture(fakecam.host).startswith(b"\xff\xd8")
    assert esp32cam.framesizes_from_index(fakecam.host) == [(13, "UXGA(1600x1200)"), (8, "VGA(640x480)")]
    assert esp32cam.stream_url("192.168.1.5") == "http://192.168.1.5:81/stream"
    found = esp32cam.scan(networks=[], extra_hosts={fakecam.host: ""})
    assert [f[0] for f in found] == [fakecam.host]


def test_mjpeg_source_and_reboot_detection(qapp):
    from cameras.streams import MjpegHttpSource
    cam = FakeCam(qapp, ts_reset_after=10)
    try:
        src = MjpegHttpSource(f"http://{cam.host}/stream", reconnect=False)
        frames, metas = [], []
        src.frame.connect(lambda img, ts: frames.append(img.size()))
        src.meta.connect(metas.append)
        src.start()
        assert _wait(lambda: len(frames) > 15)
        src.stop()
        src.wait(5000)
        pump(0.3)              # кадри, що ще в черзі, до знищення src
        assert frames[0].width() == 64
        assert any(m.get("reboot") for m in metas)
    finally:
        cam.close()


def test_mjpeg_source_errors(qapp):
    from cameras.streams import MjpegHttpSource
    cam = FakeCam(qapp)
    try:
        errs = []
        src = MjpegHttpSource(f"http://{cam.host}/nope", reconnect=False)
        src.error.connect(errs.append)
        src.start()
        src.wait(5000)
        pump(0.1)
        assert errs and "404" in errs[0]
        errs.clear()
        src2 = MjpegHttpSource(f"http://{cam.host}/status", reconnect=False)   # JSON, не відео
        src2.error.connect(errs.append)
        src2.start()
        src2.wait(5000)
        pump(0.1)
        assert errs and "MJPEG" in errs[0]
    finally:
        cam.close()


def test_snapshot_polling_mode(qapp, fakecam):
    from cameras.streams import MjpegHttpSource
    src = MjpegHttpSource(f"http://{fakecam.host}/capture", poll_fps=20, reconnect=False)
    n = []
    src.frame.connect(lambda *a: n.append(1))
    src.start()
    assert _wait(lambda: len(n) >= 3)
    src.stop()
    src.wait(5000)
    pump(0.3)


def test_diagnose_brownout_and_wifi():
    from cameras import esp32cam
    from cameras.streams import StreamStats
    st = StreamStats()
    for i in range(30):
        st.add(i * 0.1 + (2.0 if i == 20 else 0), 10000)
    tips = esp32cam.diagnose(st, {"rssi": -84, "reset_reason": "BROWNOUT", "framesize": 10})
    text = " ".join(t for _, t in tips)
    assert "brownout" in text.lower() and "-84" in text
    tips = esp32cam.diagnose(st, {"framesize": 10}, reboots=0)
    assert any("Wi-Fi" in t for _, t in tips)


def test_firmware_project(tmp_path):
    from cameras import esp32cam
    from projects import model
    folder = esp32cam.generate_project(str(tmp_path / "cam"), "ai_thinker", 'My "Wi-Fi"', "p@ss\\word", "Cam 1")
    src = open(os.path.join(folder, "src", "main.cpp"), encoding="utf-8").read()
    assert "@@" not in src
    assert '"My \\"Wi-Fi\\""' in src and '"p@ss\\\\word"' in src and '"cam-1"' in src
    assert "#define PWDN_GPIO_NUM  32" in src and "#define LED_GPIO 4" in src
    assert model.detect_system(folder)[0] == "pio"
    ini = open(os.path.join(folder, "platformio.ini")).read()
    assert "board = esp32cam" in ini
    for k in esp32cam.BOARDS:
        esp32cam.generate_project(str(tmp_path / k), k, "s", "p")


# ------------------------------------------------------------------ ONVIF
def test_onvif_probe_match_and_digest():
    from cameras import onvif
    xml = b"""<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
      xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Body><d:ProbeMatches><d:ProbeMatch>
      <d:Scopes>onvif://www.onvif.org/name/IPC_Front onvif://www.onvif.org/hardware/DS-2CD2043</d:Scopes>
      <d:XAddrs>http://192.168.1.64/onvif/device_service http://[fe80::1]/onvif/device_service</d:XAddrs>
      </d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>"""
    m = onvif.parse_probe_match(xml, "192.168.1.64")
    assert m["ip"] == "192.168.1.64" and m["name"] == "IPC Front" and m["hardware"] == "DS-2CD2043"
    h = onvif.security_header("admin", "pass", created="2024-01-01T00:00:00.000Z", nonce=b"\x00" * 16)
    import base64
    import hashlib
    exp = base64.b64encode(hashlib.sha1(b"\x00" * 16 + b"2024-01-01T00:00:00.000Z" + b"pass").digest()).decode()
    assert exp in h
    assert onvif.with_credentials("rtsp://cam:554/s", "a@b", "p:w") == "rtsp://a%40b:p%3Aw@cam:554/s"
    assert onvif.strip_credentials("rtsp://u:p@cam/s") == "rtsp://cam/s"


def test_onvif_resolve_streams_fake_server():
    from cameras import onvif
    calls = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            calls.append(body)
            port = self.server.server_address[1]
            if "GetCapabilities" in body:
                resp = (f"<Media><XAddr>http://127.0.0.1:{port}/onvif/media</XAddr></Media>")
            elif "GetProfiles" in body:
                resp = ('<trt:Profiles token="main"><tt:Name>Main</tt:Name><tt:VideoEncoderConfiguration>'
                        '<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>1920</tt:Width>'
                        '<tt:Height>1080</tt:Height></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>')
            else:
                resp = "<tt:Uri>rtsp://admin:x@10.0.0.5:554/main</tt:Uri>"
            out = (f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                   f'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
                   f'<s:Body>{resp}</s:Body></s:Envelope>').encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/soap+xml")
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        res = onvif.resolve_streams(f"http://127.0.0.1:{srv.server_address[1]}/onvif/device_service", "admin", "x")
    finally:
        srv.shutdown()
        srv.server_close()
    assert res == [("Main", "1920x1080", "H264", "rtsp://10.0.0.5:554/main")]
    assert all("UsernameToken" in c for c in calls)


# ------------------------------------------------------------------ Raspberry Pi
PROBE_OUT = """##RPICAM
Available cameras
-----------------
0 : imx219 [3280x2464 10-bit RGGB] (/base/soc/i2c0mux/i2c@1/imx219@10)
    Modes: 'SRGGB10_CSI2P' : 640x480 [206.65 fps - (1000, 752)/1280x960 crop]
                             1640x1232 [41.85 fps - (0, 0)/3280x2464 crop]
##V4L2
unicam (platform:fe801000.csi):
\t/dev/video0
\t/dev/media3

HD Webcam C270 (usb-0000:01:00.0-1.2):
\t/dev/video1
\t/dev/video2
\t/dev/media4
##VIDEO
/dev/video0
##TOOLS
ffmpeg
rpicam-vid
##MODEL
Raspberry Pi 4 Model B Rev 1.4
##CONFIG
camera_auto_detect=1
##PROCS
##END
"""


def test_rpi_probe_parse_and_hints():
    from cameras import rpi
    info = rpi.parse_probe(PROBE_OUT)
    assert info["csi"][0]["sensor"] == "imx219" and info["csi"][0]["modes"][1] == (1640, 1232, 41.85)
    assert info["usb"] == [{"name": "HD Webcam C270", "device": "/dev/video1"}]
    assert info["model"].startswith("Raspberry Pi 4")
    assert rpi.probe_hints(info) == []
    none = rpi.parse_probe("##RPICAM\nNo cameras available!\n##CONFIG\nstart_x=1\n##END\n")
    text = " ".join(t for _, t in rpi.probe_hints(none))
    assert "шлейф" in text and "start_x" in text
    assert "rpicam-apps" in rpi.stream_hint("EDT_NO_RPICAM", 127)
    assert "зайнята" in rpi.stream_hint("ERROR: Pipeline handler in use by another process", 255)
    cmd = rpi.csi_stream_command(1, 640, 480, 15, 70, hflip=True)
    assert "--codec mjpeg" in cmd and "--camera 1" in cmd and "--hflip" in cmd and cmd.endswith("-o -")
    assert "-c:v copy" in rpi.usb_stream_command("/dev/video1", 640, 480, 30)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="LocalExec — /bin/sh")
def test_ssh_mjpeg_source_local_transport(qapp, tmp_path):
    from cameras.streams import SshMjpegSource
    f = tmp_path / "frames.bin"
    f.write_bytes(b"junk" + _jpeg("red") + _jpeg("blue") + _jpeg("green"))
    src = SshMjpegSource("pi", f"cat {f}; sleep 0.3; echo 'Pipeline handler in use' >&2; exit 1",
                         hint_fn=__import__("cameras.rpi", fromlist=["x"]).stream_hint, transport="local")
    frames, errs = [], []
    src.frame.connect(lambda img, ts: frames.append(img))
    src.error.connect(errs.append)
    src.start()
    assert src.wait(8000)
    pump(0.2)
    assert len(frames) == 3
    assert errs and "зайнята" in errs[0]


def test_v4l2_parse():
    from cameras.v4l2 import parse_ctrls
    text = """
                     brightness 0x00980900 (int)    : min=-64 max=64 step=1 default=0 value=5 flags=0x00001000
        white_balance_automatic 0x0098090c (bool)   : default=1 value=1
           power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=1 value=1 (50 Hz)
				0: Disabled
				1: 50 Hz
      white_balance_temperature 0x0098091a (int)    : min=2800 max=6500 step=1 default=4500 value=4500 flags=inactive
                        privacy 0x009a0910 (bool)   : default=0 value=0 flags=read-only
   region_of_interest_rectangle 0x00981ae1 (unknown): type=107 value=unsupported payload type flags=has-payload
"""
    c = {x["name"]: x for x in parse_ctrls(text)}
    assert c["brightness"]["value"] == 5 and c["brightness"]["min"] == -64
    assert c["power_line_frequency"]["menu"] == [(0, "Disabled"), (1, "50 Hz")]
    assert "inactive" in c["white_balance_temperature"]["flags"] and "read-only" in c["privacy"]["flags"]
    assert "region_of_interest_rectangle" not in c


# ------------------------------------------------------------------ сторінка
def test_cameras_page_esp32_tile(qapp, fakecam, media, monkeypatch):
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(f"{t.__name__}: {e}"))
    from core.app_settings import settings
    from cameras import esp32cam
    monkeypatch.setattr(esp32cam, "stream_url", lambda host, port=81: f"http://{host}/stream")
    from cameras.page import CamerasPage
    page = CamerasPage()
    page.resize(1400, 900)
    page.show()
    page._upsert({"id": "cam1", "kind": "esp32", "host": fakecam.host, "name": "Bench cam"})
    tile = page.tiles[0]
    assert _wait(lambda: tile.last_img is not None, 6)
    assert page.panels.currentWidget() is page.p_esp
    assert _wait(lambda: "framesize" in page.p_esp.widgets, 6)
    page.p_esp.widgets["vflip"].setChecked(True)
    assert _wait(lambda: ("vflip", 1) in fakecam.controls)
    tile.toggle_record(True)
    pump(0.5)
    tile.toggle_record(False)
    snap = tile.snapshot()
    assert snap and os.path.getsize(snap) > 100
    assert any(p.suffix == ".avi" for p in media.iterdir())
    page.set_layout(4)
    page.show_camera("cam1", page.tiles[3])
    assert page.tiles[0].cfg is None and page.tiles[3].cfg["id"] == "cam1"
    page.toggle_maximize(page.tiles[3])
    assert page.visible_count() == 1
    page.set_layout(1)
    assert not page.tiles[3].running()
    page.shutdown()
    pump(0.3)
    assert errors == []


def test_qt_player_source_plays_file(qapp, tmp_path):
    """QtPlayerSource (RTSP / URL через FFmpeg у Qt) — на локальному файлі, згенерованому ffmpeg."""
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("немає ffmpeg")
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15", "-t", "2",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=30)
    from PyQt6.QtCore import QUrl
    from cameras.streams import QtPlayerSource
    src = QtPlayerSource(QUrl.fromLocalFile(str(clip)).toString())
    frames = []
    src.frame.connect(lambda img, ts: frames.append(img.size()))
    src.start()
    assert _wait(lambda: len(frames) >= 5, 8)
    src.stop()
    pump(0.2)
    assert frames[0].width() == 320
