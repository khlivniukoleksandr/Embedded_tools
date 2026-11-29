"""ESP32-CAM / ESP-EYE / XIAO ESP32S3 Sense: HTTP-API прикладу CameraWebServer (Arduino / ESP-IDF).

    http://IP/status            — JSON з усіма налаштуваннями сенсора
    http://IP/control?var=…&val=… — змінити налаштування
    http://IP/capture           — один кадр JPEG
    http://IP:81/stream         — MJPEG-потік (multipart, кожен кадр з X-Timestamp)

Тут: клієнт API, пошук камер у мережі (mDNS + перебір /24), діагностика (Wi-Fi чи живлення) і генератор
PlatformIO-проєкту прошивки, сумісної з CameraWebServer, яка додатково віддає RSSI, uptime і причину
останнього перезавантаження (brownout видно явно)."""
from core.i18n import _T, _TF
import gzip
import html
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

# esp32-camera ≥ 2.0 (з 128x128 і 320x320). Старі прошивки мають інші номери — тоді беремо список зі сторінки «/».
FRAMESIZES = [(0, "96x96"), (1, "QQVGA 160x120"), (2, "128x128"), (3, "QCIF 176x144"), (4, "HQVGA 240x176"),
              (5, "240x240"), (6, "QVGA 320x240"), (7, "320x320"), (8, "CIF 400x296"), (9, "HVGA 480x320"),
              (10, "VGA 640x480"), (11, "SVGA 800x600"), (12, "XGA 1024x768"), (13, "HD 1280x720"),
              (14, "SXGA 1280x1024"), (15, "UXGA 1600x1200")]

# (ключ, назва, тип, діапазон/варіанти) — як у CameraWebServer
CONTROLS = [
    ("quality", _T("Якість JPEG (менше — краще)"), "int", (4, 63)),
    ("brightness", _T("Яскравість"), "int", (-2, 2)),
    ("contrast", _T("Контраст"), "int", (-2, 2)),
    ("saturation", _T("Насиченість"), "int", (-2, 2)),
    ("special_effect", _T("Ефект"), "menu", [_T("Немає"), _T("Негатив"), _T("Ч/Б"), _T("Червоний"), _T("Зелений"),
                                              _T("Синій"), _T("Сепія")]),
    ("awb", _T("Баланс білого (авто)"), "bool", None),
    ("awb_gain", _T("Підсилення AWB"), "bool", None),
    ("wb_mode", _T("Режим балансу білого"), "menu", [_T("Авто"), _T("Сонячно"), _T("Хмарно"), _T("Офіс"),
                                                      _T("Дім")]),
    ("aec", _T("Експозиція (авто)"), "bool", None),
    ("aec2", _T("AEC DSP"), "bool", None),
    ("ae_level", _T("Корекція експозиції"), "int", (-2, 2)),
    ("aec_value", _T("Експозиція (вручну)"), "int", (0, 1200)),
    ("agc", _T("Підсилення (авто)"), "bool", None),
    ("agc_gain", _T("Підсилення (вручну)"), "int", (0, 30)),
    ("gainceiling", _T("Межа підсилення"), "menu", ["2x", "4x", "8x", "16x", "32x", "64x", "128x"]),
    ("bpc", "BPC", "bool", None),
    ("wpc", "WPC", "bool", None),
    ("raw_gma", "Raw GMA", "bool", None),
    ("lenc", _T("Корекція лінзи"), "bool", None),
    ("hmirror", _T("Дзеркально по горизонталі"), "bool", None),
    ("vflip", _T("Перевернути по вертикалі"), "bool", None),
    ("dcw", "DCW (downsize)", "bool", None),
    ("colorbar", _T("Тестові смуги"), "bool", None),
    ("led_intensity", _T("Спалах / LED"), "int", (0, 255)),
]

RESET_REASONS = {
    "POWERON": _T("увімкнення живлення"), "BROWNOUT": _T("BROWNOUT — просіла напруга живлення"),
    "PANIC": _T("збій прошивки (panic)"), "INT_WDT": _T("watchdog переривань"), "TASK_WDT": _T("watchdog задачі"),
    "WDT": _T("watchdog"), "SW": _T("програмний перезапуск"), "DEEPSLEEP": _T("вихід з deep sleep"),
    "EXT": _T("кнопка RESET / пін EN"), "SDIO": "SDIO", "UNKNOWN": _T("невідомо"),
}


def base_url(host):
    host = host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    u = urllib.parse.urlsplit(host)
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port and u.port != 80 else "")


def stream_url(host, port=81):
    u = urllib.parse.urlsplit(base_url(host))
    return f"{u.scheme}://{u.hostname}:{port}/stream"


def _get(url, timeout=4.0):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        if r.headers.get("Content-Encoding", "").lower() == "gzip" or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data, r.headers.get("Content-Type", "")


def get_status(host, timeout=4.0):
    data, _ = _get(base_url(host) + "/status", timeout)
    return json.loads(data.decode(errors="replace"))


def set_control(host, var, val, timeout=4.0):
    q = urllib.parse.urlencode({"var": var, "val": int(val)})
    _get(f"{base_url(host)}/control?{q}", timeout)


def capture(host, timeout=8.0):
    data, ctype = _get(base_url(host) + "/capture?_=" + str(int(time.time() * 1000)), timeout)
    if not data.startswith(b"\xff\xd8"):
        raise ValueError(_TF('/capture повернув не JPEG ({0})', ctype))
    return data


def framesizes_from_index(host, timeout=4.0):
    """Список роздільностей з самої сторінки камери (у різних версіях esp32-camera номери різні)."""
    try:
        page, _ = _get(base_url(host) + "/", timeout)
    except Exception:
        return []
    text = page.decode(errors="replace")
    m = re.search(r'<select[^>]+id="framesize"[^>]*>(.*?)</select>', text, re.S | re.I)
    if not m:
        return []
    return [(int(v), html.unescape(re.sub(r"<[^>]+>", "", t)).strip())
            for v, t in re.findall(r'<option[^>]*value="(\d+)"[^>]*>(.*?)</option>', m.group(1), re.S | re.I)]


def is_camera_status(d):
    return isinstance(d, dict) and "framesize" in d and "quality" in d


# ------------------------------------------------------------------ пошук у мережі
def local_networks():
    """IPv4-мережі /24 цього ПК (за адресою, через яку йде маршрут назовні, і всіма адресами хоста)."""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    nets = []
    for ip in sorted(ips):
        a = ipaddress.ip_address(ip)
        if a.is_loopback or a.is_link_local:
            continue
        n = ipaddress.ip_network(f"{ip}/24", strict=False)
        if n not in nets:
            nets.append(n)
    return nets


def probe(host, timeout=0.8):
    try:
        st = get_status(host, timeout)
    except Exception:
        return None
    return st if is_camera_status(st) else None


def mdns_hosts(seconds=2.5):
    """Адреси пристроїв з _http._tcp / _esp32cam._tcp у mDNS (камери з нашою прошивкою або з mDNS)."""
    found = {}
    try:
        from zeroconf import ServiceBrowser, Zeroconf
    except Exception:
        return found
    try:
        zc = Zeroconf()
    except OSError:
        return found
    names = []

    class H:
        def add_service(self, z, t, n):
            names.append((t, n))

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass
    try:
        ServiceBrowser(zc, ["_esp32cam._tcp.local.", "_http._tcp.local."], H())
        time.sleep(seconds)
        for t, n in names:
            info = zc.get_service_info(t, n, timeout=1500)
            if info:
                for a in info.parsed_addresses():
                    if ":" not in a:
                        found[a] = n.split(".")[0]
    finally:
        zc.close()
    return found


def scan(progress=None, stop=lambda: False, networks=None, extra_hosts=None, timeout=0.8):
    """→ [(ip, назва, status)] знайдених камер. progress(done, total)."""
    hosts = dict(extra_hosts or {})
    if networks is None:
        hosts.update(mdns_hosts())
        networks = local_networks()
    for n in networks:
        for h in n.hosts():
            hosts.setdefault(str(h), "")
    items = list(hosts.items())
    found = []
    done = 0
    with ThreadPoolExecutor(64) as ex:
        futs = {ex.submit(probe, ip, timeout): (ip, name) for ip, name in items}
        for f in futs:
            if stop():
                break
            ip, name = futs[f]
            st = f.result()
            done += 1
            if progress and done % 8 == 0:
                progress(done, len(items))
            if st:
                found.append((ip, name or st.get("hostname") or st.get("board") or "ESP32-CAM", st))
    if progress:
        progress(len(items), len(items))
    return found


# ------------------------------------------------------------------ діагностика
def diagnose(stats, status=None, rtt_ms=None, reboots=0, reconnects=0):
    """Пояснення стану потоку простими словами: що схоже на проблему Wi-Fi, а що — на живлення.
    stats: cameras.streams.StreamStats. → [(kind, текст)]"""
    tips = []
    st = status or {}
    rr = str(st.get("reset_reason", "")).upper()
    if "BROWNOUT" in rr or reboots:
        tips.append(("err", _T("Плата перезавантажувалась (brownout / просідання живлення). ESP32-CAM споживає до "
                               "300–500 мА на старті камери й Wi-Fi: живіть від 5 В ≥ 1 А, коротким товстим кабелем; "
                               "не від 3.3 В USB-UART адаптера. Допомагає конденсатор 470–1000 мкФ між 5V і GND.")))
    rssi = st.get("rssi")
    if isinstance(rssi, (int, float)) and rssi:
        if rssi < -80:
            tips.append(("err", _TF('Дуже слабкий Wi-Fi: {0} дБм. Наблизьте камеру до роутера або поставте зовнішню '
                                    'антену (на AI-Thinker перепаяйте перемичку антени).', rssi)))
        elif rssi < -70:
            tips.append(("warn", _TF('Слабкий Wi-Fi: {0} дБм — можливі ривки й падіння FPS.', rssi)))
    if rtt_ms is not None:
        if rtt_ms > 300:
            tips.append(("warn", _TF('Затримка відповіді {0:.0f} мс — мережа перевантажена або слабкий сигнал.', rtt_ms)))
    if stats is not None and stats.total > 20:
        fps = stats.fps()
        if stats.max_gap > 1.5 and not reboots:
            tips.append(("warn", _TF('Паузи в потоці до {0:.1f} с без перезавантаження — типово для Wi-Fi '
                                     '(перешкоди, далеко від роутера, канал 2.4 ГГц перевантажений).', stats.max_gap)))
        fs = st.get("framesize")
        if fps and fps < 5 and isinstance(fs, int) and fs >= 11:
            tips.append(("info", _T("Низький FPS на великій роздільності — це нормально для ESP32. Для плавного "
                                    "відео поставте VGA/SVGA або збільште «Якість» (число) до 12–20.")))
    if reconnects and not reboots and not tips:
        tips.append(("warn", _T("Потік обривався, але плата не перезавантажувалась — схоже на Wi-Fi. Також "
                                "CameraWebServer віддає потік лише ОДНОМУ клієнту: закрийте вкладку браузера.")))
    if not tips and stats is not None and stats.total > 20:
        tips.append(("ok", _T("Потік стабільний.")))
    return tips


# ------------------------------------------------------------------ прошивка
BOARDS = {
    "ai_thinker": {
        "title": "AI-Thinker ESP32-CAM", "pio_board": "esp32cam", "psram": "esp32",
        "pins": dict(PWDN=32, RESET=-1, XCLK=0, SIOD=26, SIOC=27, Y9=35, Y8=34, Y7=39, Y6=36, Y5=21, Y4=19, Y3=18,
                     Y2=5, VSYNC=25, HREF=23, PCLK=22), "led": 4},
    "esp_eye": {
        "title": "Espressif ESP-EYE", "pio_board": "esp-wrover-kit", "psram": "esp32",
        "pins": dict(PWDN=-1, RESET=-1, XCLK=4, SIOD=18, SIOC=23, Y9=36, Y8=37, Y7=38, Y6=39, Y5=35, Y4=14, Y3=13,
                     Y2=34, VSYNC=5, HREF=27, PCLK=25), "led": -1},
    "xiao_s3": {
        "title": "Seeed XIAO ESP32S3 Sense", "pio_board": "seeed_xiao_esp32s3", "psram": "opi",
        "pins": dict(PWDN=-1, RESET=-1, XCLK=10, SIOD=40, SIOC=39, Y9=48, Y8=11, Y7=12, Y6=14, Y5=16, Y4=18, Y3=17,
                     Y2=15, VSYNC=38, HREF=47, PCLK=13), "led": -1},
    "wrover_kit": {
        "title": "Freenove ESP32-WROVER CAM / ESP-WROVER-KIT", "pio_board": "esp-wrover-kit", "psram": "esp32",
        "pins": dict(PWDN=-1, RESET=-1, XCLK=21, SIOD=26, SIOC=27, Y9=35, Y8=34, Y7=39, Y6=36, Y5=19, Y4=18, Y3=5,
                     Y2=4, VSYNC=25, HREF=23, PCLK=22), "led": -1},
    "s3_eye": {
        "title": "Freenove ESP32-S3-WROOM CAM / ESP32-S3-EYE", "pio_board": "esp32-s3-devkitc-1", "psram": "opi",
        "pins": dict(PWDN=-1, RESET=-1, XCLK=15, SIOD=4, SIOC=5, Y9=16, Y8=17, Y7=18, Y6=12, Y5=10, Y4=8, Y3=9,
                     Y2=11, VSYNC=6, HREF=7, PCLK=13), "led": -1},
    "m5_psram": {
        "title": "M5Stack Camera (PSRAM)", "pio_board": "esp-wrover-kit", "psram": "esp32",
        "pins": dict(PWDN=-1, RESET=15, XCLK=27, SIOD=25, SIOC=23, Y9=19, Y8=36, Y7=18, Y6=39, Y5=5, Y4=34, Y3=35,
                     Y2=32, VSYNC=22, HREF=26, PCLK=21), "led": -1},
}


def _c_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def platformio_ini(board_key):
    b = BOARDS[board_key]
    lines = ["; Згенеровано Embedded Dev Toolkit — камера, сумісна з CameraWebServer", "",
             "[env:camera]", "platform = espressif32", f"board = {b['pio_board']}", "framework = arduino",
             "monitor_speed = 115200", "board_build.partitions = huge_app.csv"]
    if b["psram"] == "opi":
        lines += ["board_build.arduino.memory_type = qio_opi", "build_flags = -DBOARD_HAS_PSRAM"]
    else:
        lines += ["build_flags = -DBOARD_HAS_PSRAM -mfix-esp32-psram-cache-issue"]
    return "\n".join(lines) + "\n"


MAIN_CPP = r'''// Згенеровано Embedded Dev Toolkit. Плата: @@TITLE@@
// HTTP-API сумісний з прикладом CameraWebServer:
//   /            — сторінка з потоком        /status  — JSON налаштувань (+ rssi, uptime, reset_reason)
//   /control?var=&val=  — змінити параметр    /capture — один кадр JPEG
//   :81/stream   — MJPEG-потік (multipart, X-Timestamp)
#include <Arduino.h>
#include <WiFi.h>
#include <ESPmDNS.h>
#include "esp_camera.h"
#include "esp_http_server.h"
#include "esp_timer.h"
#include "esp_system.h"

static const char *WIFI_SSID = @@SSID@@;
static const char *WIFI_PASS = @@PASS@@;
static const char *HOSTNAME  = @@HOST@@;
static const char *BOARD     = @@TITLE_STR@@;
#define LED_GPIO @@LED@@

#define PWDN_GPIO_NUM  @@PWDN@@
#define RESET_GPIO_NUM @@RESET@@
#define XCLK_GPIO_NUM  @@XCLK@@
#define SIOD_GPIO_NUM  @@SIOD@@
#define SIOC_GPIO_NUM  @@SIOC@@
#define Y9_GPIO_NUM    @@Y9@@
#define Y8_GPIO_NUM    @@Y8@@
#define Y7_GPIO_NUM    @@Y7@@
#define Y6_GPIO_NUM    @@Y6@@
#define Y5_GPIO_NUM    @@Y5@@
#define Y4_GPIO_NUM    @@Y4@@
#define Y3_GPIO_NUM    @@Y3@@
#define Y2_GPIO_NUM    @@Y2@@
#define VSYNC_GPIO_NUM @@VSYNC@@
#define HREF_GPIO_NUM  @@HREF@@
#define PCLK_GPIO_NUM  @@PCLK@@

static httpd_handle_t web_httpd = NULL;
static httpd_handle_t stream_httpd = NULL;
static int led_duty = 0;

#define PART_BOUNDARY "123456789000000000000987654321"
static const char *STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char *STREAM_BOUNDARY = "\r\n--" PART_BOUNDARY "\r\n";
static const char *STREAM_PART = "Content-Type: image/jpeg\r\nContent-Length: %u\r\nX-Timestamp: %d.%06d\r\n\r\n";

static const char *reset_reason_str() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "POWERON";
    case ESP_RST_EXT: return "EXT";
    case ESP_RST_SW: return "SW";
    case ESP_RST_PANIC: return "PANIC";
    case ESP_RST_INT_WDT: return "INT_WDT";
    case ESP_RST_TASK_WDT: return "TASK_WDT";
    case ESP_RST_WDT: return "WDT";
    case ESP_RST_DEEPSLEEP: return "DEEPSLEEP";
    case ESP_RST_BROWNOUT: return "BROWNOUT";
    case ESP_RST_SDIO: return "SDIO";
    default: return "UNKNOWN";
  }
}

static void set_led(int duty) {
#if LED_GPIO >= 0
  led_duty = duty < 0 ? 0 : (duty > 255 ? 255 : duty);
  analogWrite(LED_GPIO, led_duty);
#endif
}

static esp_err_t capture_handler(httpd_req_t *req) {
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) { httpd_resp_send_500(req); return ESP_FAIL; }
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Content-Disposition", "inline; filename=capture.jpg");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  esp_err_t res = httpd_resp_send(req, (const char *)fb->buf, fb->len);
  esp_camera_fb_return(fb);
  return res;
}

static esp_err_t stream_handler(httpd_req_t *req) {
  char part[128];
  esp_err_t res = httpd_resp_set_type(req, STREAM_CONTENT_TYPE);
  if (res != ESP_OK) return res;
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  while (true) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) { res = ESP_FAIL; break; }
    size_t hlen = snprintf(part, sizeof(part), STREAM_PART, fb->len, (int)fb->timestamp.tv_sec,
                           (int)fb->timestamp.tv_usec);
    res = httpd_resp_send_chunk(req, STREAM_BOUNDARY, strlen(STREAM_BOUNDARY));
    if (res == ESP_OK) res = httpd_resp_send_chunk(req, part, hlen);
    if (res == ESP_OK) res = httpd_resp_send_chunk(req, (const char *)fb->buf, fb->len);
    esp_camera_fb_return(fb);
    if (res != ESP_OK) break;
  }
  return res;
}

static esp_err_t status_handler(httpd_req_t *req) {
  static char json[1400];
  sensor_t *s = esp_camera_sensor_get();
  int n = snprintf(json, sizeof(json),
    "{\"edt\":1,\"board\":\"%s\",\"hostname\":\"%s\",\"pid\":%u,\"framesize\":%u,\"quality\":%u,"
    "\"brightness\":%d,\"contrast\":%d,\"saturation\":%d,\"special_effect\":%u,\"wb_mode\":%u,"
    "\"awb\":%u,\"awb_gain\":%u,\"aec\":%u,\"aec2\":%u,\"ae_level\":%d,\"aec_value\":%u,\"agc\":%u,"
    "\"agc_gain\":%u,\"gainceiling\":%u,\"bpc\":%u,\"wpc\":%u,\"raw_gma\":%u,\"lenc\":%u,\"hmirror\":%u,"
    "\"vflip\":%u,\"dcw\":%u,\"colorbar\":%u,\"led_intensity\":%d,\"rssi\":%d,\"uptime_ms\":%llu,"
    "\"reset_reason\":\"%s\",\"heap\":%u,\"psram\":%u,\"ip\":\"%s\"}",
    BOARD, HOSTNAME, s->id.PID, s->status.framesize, s->status.quality, s->status.brightness,
    s->status.contrast, s->status.saturation, s->status.special_effect, s->status.wb_mode, s->status.awb,
    s->status.awb_gain, s->status.aec, s->status.aec2, s->status.ae_level, s->status.aec_value, s->status.agc,
    s->status.agc_gain, s->status.gainceiling, s->status.bpc, s->status.wpc, s->status.raw_gma, s->status.lenc,
    s->status.hmirror, s->status.vflip, s->status.dcw, s->status.colorbar, LED_GPIO >= 0 ? led_duty : -1,
    (int)WiFi.RSSI(), (unsigned long long)(esp_timer_get_time() / 1000), reset_reason_str(),
    (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram(), WiFi.localIP().toString().c_str());
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, json, n);
}

static esp_err_t control_handler(httpd_req_t *req) {
  char query[96], var[32], val[16];
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
      httpd_query_key_value(query, "var", var, sizeof(var)) != ESP_OK ||
      httpd_query_key_value(query, "val", val, sizeof(val)) != ESP_OK) {
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }
  int v = atoi(val);
  sensor_t *s = esp_camera_sensor_get();
  int res = 0;
  if (!strcmp(var, "framesize")) { if (s->pixformat == PIXFORMAT_JPEG) res = s->set_framesize(s, (framesize_t)v); }
  else if (!strcmp(var, "quality")) res = s->set_quality(s, v);
  else if (!strcmp(var, "brightness")) res = s->set_brightness(s, v);
  else if (!strcmp(var, "contrast")) res = s->set_contrast(s, v);
  else if (!strcmp(var, "saturation")) res = s->set_saturation(s, v);
  else if (!strcmp(var, "special_effect")) res = s->set_special_effect(s, v);
  else if (!strcmp(var, "wb_mode")) res = s->set_wb_mode(s, v);
  else if (!strcmp(var, "awb")) res = s->set_whitebal(s, v);
  else if (!strcmp(var, "awb_gain")) res = s->set_awb_gain(s, v);
  else if (!strcmp(var, "aec")) res = s->set_exposure_ctrl(s, v);
  else if (!strcmp(var, "aec2")) res = s->set_aec2(s, v);
  else if (!strcmp(var, "ae_level")) res = s->set_ae_level(s, v);
  else if (!strcmp(var, "aec_value")) res = s->set_aec_value(s, v);
  else if (!strcmp(var, "agc")) res = s->set_gain_ctrl(s, v);
  else if (!strcmp(var, "agc_gain")) res = s->set_agc_gain(s, v);
  else if (!strcmp(var, "gainceiling")) res = s->set_gainceiling(s, (gainceiling_t)v);
  else if (!strcmp(var, "bpc")) res = s->set_bpc(s, v);
  else if (!strcmp(var, "wpc")) res = s->set_wpc(s, v);
  else if (!strcmp(var, "raw_gma")) res = s->set_raw_gma(s, v);
  else if (!strcmp(var, "lenc")) res = s->set_lenc(s, v);
  else if (!strcmp(var, "hmirror")) res = s->set_hmirror(s, v);
  else if (!strcmp(var, "vflip")) res = s->set_vflip(s, v);
  else if (!strcmp(var, "dcw")) res = s->set_dcw(s, v);
  else if (!strcmp(var, "colorbar")) res = s->set_colorbar(s, v);
  else if (!strcmp(var, "led_intensity")) set_led(v);
  else res = -1;
  if (res < 0) return httpd_resp_send_500(req);
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, NULL, 0);
}

static esp_err_t index_handler(httpd_req_t *req) {
  static const char page[] =
    "<!doctype html><meta name=viewport content='width=device-width'><title>ESP32 camera</title>"
    "<body style='margin:0;background:#111;color:#ccc;font-family:sans-serif'>"
    "<p style='padding:8px'>Embedded Dev Toolkit camera &middot; <a style='color:#8cf' href='/status'>status</a>"
    " &middot; <a style='color:#8cf' href='/capture'>capture</a></p>"
    "<img id=s style='max-width:100%'><script>s.src=location.protocol+'//'+location.hostname+':81/stream'</script>";
  httpd_resp_set_type(req, "text/html");
  return httpd_resp_send(req, page, sizeof(page) - 1);
}

static void start_servers() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.max_uri_handlers = 8;
  httpd_uri_t index_uri = {"/", HTTP_GET, index_handler, NULL};
  httpd_uri_t status_uri = {"/status", HTTP_GET, status_handler, NULL};
  httpd_uri_t control_uri = {"/control", HTTP_GET, control_handler, NULL};
  httpd_uri_t capture_uri = {"/capture", HTTP_GET, capture_handler, NULL};
  httpd_uri_t stream_uri = {"/stream", HTTP_GET, stream_handler, NULL};
  if (httpd_start(&web_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(web_httpd, &index_uri);
    httpd_register_uri_handler(web_httpd, &status_uri);
    httpd_register_uri_handler(web_httpd, &control_uri);
    httpd_register_uri_handler(web_httpd, &capture_uri);
  }
  config.server_port += 1;      // 81
  config.ctrl_port += 1;
  if (httpd_start(&stream_httpd, &config) == ESP_OK) {
    httpd_register_uri_handler(stream_httpd, &stream_uri);
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println();
  Serial.printf("[cam] %s, reset reason: %s\n", BOARD, reset_reason_str());
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM; c.pin_d1 = Y3_GPIO_NUM; c.pin_d2 = Y4_GPIO_NUM; c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM; c.pin_d5 = Y7_GPIO_NUM; c.pin_d6 = Y8_GPIO_NUM; c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM; c.pin_pclk = PCLK_GPIO_NUM; c.pin_vsync = VSYNC_GPIO_NUM; c.pin_href = HREF_GPIO_NUM;
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM;
  c.pin_pwdn = PWDN_GPIO_NUM; c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;
  c.grab_mode = CAMERA_GRAB_LATEST;
  if (psramFound()) {
    c.frame_size = FRAMESIZE_SVGA; c.jpeg_quality = 12; c.fb_count = 2; c.fb_location = CAMERA_FB_IN_PSRAM;
  } else {
    c.frame_size = FRAMESIZE_VGA; c.jpeg_quality = 14; c.fb_count = 1; c.fb_location = CAMERA_FB_IN_DRAM;
    Serial.println("[cam] PSRAM not found - VGA only");
  }
  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    Serial.printf("[cam] camera init failed 0x%x: check the board type, ribbon cable and 5V power\n", err);
    delay(3000);
    ESP.restart();
  }
  sensor_t *s = esp_camera_sensor_get();
  if (s->id.PID == OV3660_PID) { s->set_vflip(s, 1); s->set_brightness(s, 1); s->set_saturation(s, -2); }
#if LED_GPIO >= 0
  pinMode(LED_GPIO, OUTPUT);
  set_led(0);
#endif
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(HOSTNAME);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[cam] Wi-Fi %s ", WIFI_SSID);
  for (int i = 0; WiFi.status() != WL_CONNECTED; i++) {
    delay(500);
    Serial.print(".");
    if (i == 60) { Serial.println(" timeout, restarting"); ESP.restart(); }
  }
  Serial.printf("\n[cam] ready: http://%s  stream: http://%s:81/stream  RSSI %d dBm\n",
                WiFi.localIP().toString().c_str(), WiFi.localIP().toString().c_str(), (int)WiFi.RSSI());
  if (MDNS.begin(HOSTNAME)) {
    MDNS.addService("http", "tcp", 80);
    MDNS.addService("esp32cam", "tcp", 80);
  }
  start_servers();
}

void loop() {
  static uint32_t last = 0;
  if (millis() - last > 10000) {
    last = millis();
    if (WiFi.status() != WL_CONNECTED) { Serial.println("[cam] Wi-Fi lost, reconnecting"); WiFi.reconnect(); }
  }
  delay(100);
}
'''


def generate_project(folder, board_key, ssid, password, hostname="esp32-cam"):
    """Створити PlatformIO-проєкт прошивки камери. → шлях до папки."""
    b = BOARDS[board_key]
    os.makedirs(os.path.join(folder, "src"), exist_ok=True)
    host = re.sub(r"[^a-z0-9-]", "-", hostname.lower()).strip("-") or "esp32-cam"
    src = MAIN_CPP
    rep = {"@@TITLE@@": b["title"], "@@TITLE_STR@@": _c_str(b["title"]), "@@SSID@@": _c_str(ssid),
           "@@PASS@@": _c_str(password), "@@HOST@@": _c_str(host), "@@LED@@": str(b["led"])}
    rep.update({f"@@{k}@@": str(v) for k, v in b["pins"].items()})
    for k, v in rep.items():
        src = src.replace(k, v)
    with open(os.path.join(folder, "platformio.ini"), "w", encoding="utf-8") as f:
        f.write(platformio_ini(board_key))
    with open(os.path.join(folder, "src", "main.cpp"), "w", encoding="utf-8") as f:
        f.write(src)
    with open(os.path.join(folder, "README.txt"), "w", encoding="utf-8") as f:
        f.write(_TF('Прошивка камери для {0}.\n\nЗібрати і прошити: розділ «Збірка» → «Зібрати → Прошити → Монітор», '
                    'або pio run -t upload.\nAI-Thinker ESP32-CAM: IO0 на GND під час прошивки, потім зняти й '
                    'натиснути RESET.\nПісля старту в Serial-моніторі буде адреса камери; у розділі «Камери» її '
                    'знайде пошук.\n', b["title"]))
    return folder
