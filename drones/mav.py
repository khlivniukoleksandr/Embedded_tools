"""MAVLink-сесія наземної станції: серцебиття GCS, стан апарата, параметри (повне завантаження з дозапитом
пропущених), команди (arm/disarm, режим, перезавантаження, калібрування), місія, частоти повідомлень.

Розбір кадрів — serial_tools.protocols.mavlink (без pymavlink). Сесія не знає про транспорт: вхід — feed(bytes),
вихід — сигнал send(bytes)."""
from core.i18n import _T, _TF
import math
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from serial_tools.protocols.mavlink import MavlinkDecoder, defs, enum_name, mav_pack

GCS_SYS, GCS_COMP = 255, 190
PX4_MODES = [("MANUAL", 1, 0), ("STABILIZED", 7, 0), ("ACRO", 5, 0), ("ALTCTL", 2, 0), ("POSCTL", 3, 0),
             ("OFFBOARD", 6, 0), ("AUTO.TAKEOFF", 4, 2), ("AUTO.LOITER", 4, 3), ("AUTO.MISSION", 4, 4),
             ("AUTO.RTL", 4, 5), ("AUTO.LAND", 4, 6)]
CAL = {"gyro": {"param1": 1}, "mag": {"param2": 1}, "baro": {"param3": 1}, "accel": {"param5": 1},
       "level": {"param5": 2}, "esc": {"param7": 1}}
MAV_CMD = {"arm": 400, "mode": 176, "reboot": 246, "calibration": 241, "interval": 511, "takeoff": 22, "land": 21,
           "rtl": 20, "request_message": 512}
# ArduPilot: які потоки даних просити (REQUEST_DATA_STREAM, стара, але найсумісніша схема)
STREAM_IDS = (0,)


def _sv(x):
    """Значення параметра для показу: цілі — без «.0»."""
    if isinstance(x, float) and x.is_integer() and abs(x) < 1e9:
        return str(int(x))
    return f"{x:.6g}" if isinstance(x, float) else str(x)


def parse_param_file(text):
    """Файл параметрів Mission Planner (NAME,VALUE) / QGroundControl (sys comp NAME VALUE type) → {name: value}."""
    out = {}
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip()
        if not ln:
            continue
        parts = [p for p in ln.replace(",", " ").replace("\t", " ").split(" ") if p]
        if len(parts) >= 4 and parts[0].isdigit() and parts[1].isdigit():
            name, val = parts[2], parts[3]
        elif len(parts) >= 2:
            name, val = parts[0], parts[1]
        else:
            continue
        try:
            out[name] = float(val)
        except ValueError:
            continue
    return out


def format_param_file(params):
    return "".join(f"{k},{_sv(v)}\n" for k, v in sorted(params.items()))


def diff_params(a, b, eps=1e-6):
    """→ [(name, a_value|None, b_value|None)] — лише відмінні."""
    out = []
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if va is None or vb is None or abs(float(va) - float(vb)) > eps * max(1.0, abs(float(va))):
            out.append((k, va, vb))
    return out


def mode_list(vehicle):
    """[(назва, args для set_mode)] для апарата з HEARTBEAT."""
    if not vehicle:
        return []
    if vehicle.get("autopilot") == 12:
        return [(n, (m, s)) for n, m, s in PX4_MODES]
    from serial_tools.protocols.mavlink import APM_MODE_ENUM
    e = APM_MODE_ENUM.get(vehicle.get("type"))
    items = defs()["enums"].get(e) or {}
    return [(name, (num,)) for num, name in sorted(items.items())]


class MavSession(QObject):
    send = pyqtSignal(bytes)
    message = pyqtSignal(object)                # Msg
    vehicle_changed = pyqtSignal()
    statustext = pyqtSignal(float, int, str)    # ts, severity, text
    params_progress = pyqtSignal(int, int)      # отримано, усього
    params_done = pyqtSignal(int)               # кількість
    param_changed = pyqtSignal(str, float)      # підтверджено апаратом
    ack = pyqtSignal(str, str)                  # команда, результат
    mission_loaded = pyqtSignal(list)            # місія (mission_type 0)
    plan_loaded = pyqtSignal(int, list)          # будь-який план: тип (0 місія, 1 геозона, 2 точки збору), елементи
    mission_progress = pyqtSignal(int, int)
    plan_uploaded = pyqtSignal(int, bool, str)   # тип, успіх, результат
    lost = pyqtSignal()                          # немає HEARTBEAT > 3 с
    log_list = pyqtSignal(list)                  # [{"id", "size", "time_utc"}]
    log_progress = pyqtSignal(int, int)          # отримано байт, усього
    log_done = pyqtSignal(int, bytes)            # id, вміст
    log_failed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.dec = MavlinkDecoder()
        self.seq = 0
        self.active = False
        self.target = None          # (sysid, compid) основного апарата
        self.params = {}
        self.param_index = {}       # index → name
        self.param_total = 0
        self._param_dl = False
        self._param_last = 0.0
        self._param_retries = 0
        self.mission = []
        self.plans = {0: [], 1: [], 2: []}
        self._mis = None            # стан завантаження плану з апарата
        self._up = None             # стан запису плану в апарат
        self._logs = None           # отримання списку логів
        self._dl = None             # завантаження логу
        self._log_timer = QTimer(self, interval=200, timeout=self._log_tick)
        self.home = None
        self.track = []
        self.texts = []
        self._streams_requested = set()
        self._hb = QTimer(self, interval=1000, timeout=self._tick)

    # ------------------------------ життєвий цикл ------------------------------
    def start(self):
        self.active = True
        self._hb.start()
        self._tick()

    def stop(self):
        self.active = False
        self._hb.stop()
        self._param_dl = False
        self._log_timer.stop()
        self._logs = self._dl = self._up = self._mis = None

    def reset(self):
        self.dec.reset()
        self.target = None
        self.params.clear()
        self.param_index.clear()
        self.param_total = 0
        self.mission = []
        self.home = None
        self.track = []
        self.texts = []
        self._streams_requested.clear()

    # ------------------------------ вхід ------------------------------
    def feed(self, data, ts=None):
        msgs = self.dec.feed(data, ts)
        changed = False
        for m in msgs:
            changed |= self._handle(m)
            self.message.emit(m)
        if changed:
            self.vehicle_changed.emit()
        return msgs

    def vehicle(self):
        vs = self.dec.state.get("vehicles") or {}
        if self.target in vs:
            return vs[self.target]
        return None

    def vehicles(self):
        return self.dec.state.get("vehicles") or {}

    def _handle(self, m):
        name, f = m.type, m.fields
        src = m.src.split(":")
        try:
            key = (int(src[0]), int(src[1]))
        except (ValueError, IndexError):
            key = None
        if name == "HEARTBEAT":
            # GCS-и та інші наземні компоненти (type 6) — не апарат
            if f.get("type") in (6, 18, 26, 27, 30) or f.get("autopilot") == 8:
                return False
            if self.target is None or (self.target not in self.vehicles()):
                self.target = key
            if key == self.target and key not in self._streams_requested and self.active:
                self._streams_requested.add(key)
                self._request_streams()
            return True
        if key != self.target and name not in ("PARAM_VALUE", "COMMAND_ACK", "STATUSTEXT"):
            return False
        if name == "GLOBAL_POSITION_INT":
            lat, lon = f.get("lat", 0) / 1e7, f.get("lon", 0) / 1e7
            if lat or lon:
                if not self.track or _dist_m(self.track[-1][1:3], (lat, lon)) > 0.5:
                    self.track.append((m.ts, lat, lon, f.get("relative_alt", 0) / 1000))
                    del self.track[:-5000]
            return True
        if name == "HOME_POSITION":
            self.home = (f.get("latitude", 0) / 1e7, f.get("longitude", 0) / 1e7, f.get("altitude", 0) / 1000)
            return True
        if name == "STATUSTEXT":
            sev = int(f.get("severity", 6))
            txt = f.get("text", "")
            self.texts.append((m.ts, sev, txt))
            del self.texts[:-500]
            self.statustext.emit(m.ts, sev, txt)
            return False
        if name == "PARAM_VALUE":
            pid = f.get("param_id", "")
            val = float(f.get("param_value", 0.0))
            idx, cnt = f.get("param_index", 65535), f.get("param_count", 0)
            old = self.params.get(pid)
            self.params[pid] = val
            if idx != 65535 and idx >= 0:
                self.param_index[idx] = pid
            if cnt:
                self.param_total = max(self.param_total, cnt)
            self._param_last = time.time()
            if self._param_dl:
                self.params_progress.emit(len(self.param_index), self.param_total)
                if self.param_total and len(self.param_index) >= self.param_total:
                    self._param_dl = False
                    self.params_done.emit(len(self.params))
            if getattr(self, "_pending_set", {}).get(pid) is not None:
                want = self._pending_set.pop(pid)
                if abs(val - want) <= 1e-4 * max(1.0, abs(want)):
                    self.param_changed.emit(pid, val)
                else:
                    self.ack.emit(pid, _TF("відхилено: апарат залишив {0}", _sv(val)))
            elif old is not None and old != val and not self._param_dl:
                self.param_changed.emit(pid, val)
            return False
        if name == "COMMAND_ACK":
            c = enum_name("MAV_CMD", f.get("command")) or str(f.get("command"))
            r = enum_name("MAV_RESULT", f.get("result")) or str(f.get("result"))
            self.ack.emit(c, r)
            return False
        if name in ("MISSION_REQUEST_INT", "MISSION_REQUEST") or (name == "MISSION_ACK" and self._up):
            self._upload_rx(name, f)
            return False
        if name in ("MISSION_COUNT", "MISSION_ITEM_INT", "MISSION_ITEM", "MISSION_ACK"):
            self._mission_rx(name, f)
            return False
        if name == "LOG_ENTRY":
            self._log_entry(f)
            return False
        if name == "LOG_DATA":
            self._log_data(f)
            return False
        return name in ("SYS_STATUS", "GPS_RAW_INT", "VFR_HUD", "ATTITUDE", "BATTERY_STATUS", "EXTENDED_SYS_STATE")

    # ------------------------------ вихід ------------------------------
    def pack(self, name, **vals):
        self.seq = (self.seq + 1) & 0xFF
        return mav_pack(defs()["by_name"][name], vals, self.seq, GCS_SYS, GCS_COMP, v2=self._v2())

    def _v2(self):
        v = self.vehicle()
        return not v or v.get("ver", 2) == 2

    def _tx(self, name, **vals):
        b = self.pack(name, **vals)
        self.send.emit(b)
        return b

    def _tgt(self):
        return self.target or (1, 1)

    def _tick(self):
        if not self.active:
            return
        self._tx("HEARTBEAT", type=6, autopilot=8, base_mode=0, custom_mode=0, system_status=4, mavlink_version=3)
        v = self.vehicle()
        if v and time.time() - v.get("hb_ts", v.get("last", 0)) > 3.5 and not v.get("_lost"):
            v["_lost"] = True
            self.lost.emit()
        elif v and v.get("_lost") and time.time() - v.get("hb_ts", 0) < 2:
            v["_lost"] = False
        # дозапит пропущених параметрів
        if self._param_dl and time.time() - self._param_last > 1.5:
            missing = [i for i in range(self.param_total) if i not in self.param_index]
            if not self.param_total:
                if self._param_retries < 3:
                    self._param_retries += 1
                    self.request_params()
                return
            if not missing:
                self._param_dl = False
                self.params_done.emit(len(self.params))
                return
            self._param_retries += 1
            if self._param_retries > 20:
                self._param_dl = False
                self.params_done.emit(len(self.params))
                return
            s, c = self._tgt()
            for i in missing[:20]:
                self._tx("PARAM_REQUEST_READ", target_system=s, target_component=c, param_id="", param_index=i)
            self._param_last = time.time()
        # місія: таймаут → повторити запит поточного елемента
        if self._mis and time.time() - self._mis["t"] > 1.5:
            self._mis["tries"] += 1
            if self._mis["tries"] > 5:
                self._mis = None
                self.ack.emit("MISSION", _T("таймаут завантаження місії"))
            else:
                self._mission_next()
        # запис плану: апарат мовчить → повторити MISSION_COUNT (він сам попросить елементи з початку)
        if self._up and time.time() - self._up["t"] > 2.0:
            self._up["tries"] += 1
            if self._up["tries"] > 4:
                up, self._up = self._up, None
                self.plan_uploaded.emit(up["type"], False, _T("апарат не відповідає"))
            else:
                self._send_count()

    def _request_streams(self, rate=4):
        s, c = self._tgt()
        v = self.vehicle() or {}
        if v.get("autopilot") == 3:            # ArduPilot: усе за замовчуванням тихо, поки GCS не попросить
            for sid in STREAM_IDS:
                self._tx("REQUEST_DATA_STREAM", target_system=s, target_component=c, req_stream_id=sid,
                         req_message_rate=rate, start_stop=1)
        self.request_message(242)              # HOME_POSITION

    def request_message(self, msg_id):
        return self.command("request_message", param1=float(msg_id))

    def set_message_rate(self, msg_name, hz):
        mid = defs()["by_name"].get(msg_name)
        if mid is None:
            return None
        interval = -1.0 if hz <= 0 else 1e6 / hz
        return self.command("interval", param1=float(mid), param2=interval)

    def command(self, what, **params):
        s, c = self._tgt()
        cmd = MAV_CMD.get(what, what)
        vals = {f"param{i}": float(params.get(f"param{i}", 0.0)) for i in range(1, 8)}
        return self._tx("COMMAND_LONG", target_system=s, target_component=c, command=int(cmd), confirmation=0, **vals)

    def arm(self, on=True, force=False):
        return self.command("arm", param1=1.0 if on else 0.0, param2=21196.0 if force else 0.0)

    def set_mode(self, args):
        """args з mode_list(): ArduPilot (custom_mode,), PX4 (main, sub)."""
        v = self.vehicle() or {}
        if v.get("autopilot") == 12:
            main, sub = args
            return self.command("mode", param1=1.0, param2=float(main), param3=float(sub))
        return self.command("mode", param1=1.0, param2=float(args[0]))

    def reboot(self):
        return self.command("reboot", param1=1.0)

    def calibrate(self, what):
        return self.command("calibration", **CAL[what])

    # ------------------------------ параметри ------------------------------
    def request_params(self):
        s, c = self._tgt()
        self._param_dl = True
        self._param_last = time.time()
        if not self._param_retries:
            self.param_index.clear()
        self._tx("PARAM_REQUEST_LIST", target_system=s, target_component=c)

    def download_params(self):
        self._param_retries = 0
        self.param_total = 0
        self.request_params()

    def set_param(self, name, value):
        s, c = self._tgt()
        meta = self.dec.state.get("param_meta", {}).get(name, {})
        ptype = meta.get("type") or 9
        self._pending_set = getattr(self, "_pending_set", {})
        self._pending_set[name] = float(value)
        return self._tx("PARAM_SET", target_system=s, target_component=c, param_id=name[:16], param_value=float(value),
                        param_type=ptype)

    def read_param(self, name):
        s, c = self._tgt()
        return self._tx("PARAM_REQUEST_READ", target_system=s, target_component=c, param_id=name[:16], param_index=-1)

    def params_loading(self):
        return self._param_dl

    # ------------------------------ місія ------------------------------
    def download_mission(self, mission_type=0):
        s, c = self._tgt()
        self._mis = {"count": None, "items": {}, "next": 0, "t": time.time(), "tries": 0, "type": mission_type}
        self._tx("MISSION_REQUEST_LIST", target_system=s, target_component=c, mission_type=mission_type)

    def _mission_next(self):
        m = self._mis
        s, c = self._tgt()
        m["t"] = time.time()
        if m["count"] is None:
            self._tx("MISSION_REQUEST_LIST", target_system=s, target_component=c, mission_type=m["type"])
        else:
            self._tx("MISSION_REQUEST_INT", target_system=s, target_component=c, seq=m["next"], mission_type=m["type"])

    def _plan_done(self, mt, items):
        if mt == 0 and items and (self.vehicle() or {}).get("autopilot") == 3:
            items[0]["home"] = True          # ArduPilot: елемент 0 місії — точка дому
        self.plans[mt] = items
        if mt == 0:
            self.mission = items
            self.mission_loaded.emit(items)
        self.plan_loaded.emit(mt, items)

    # ------------------------------ запис плану в апарат ------------------------------
    def upload_plan(self, items, mission_type=0):
        """Записати план: MISSION_COUNT → апарат просить кожен елемент (MISSION_REQUEST_INT) → MISSION_ACK.
        items — словники як у self.plans (command, frame, lat, lon, alt, p[4]). Для ArduPilot до місії
        додається точка дому як елемент 0, якщо її немає."""
        items = [dict(x) for x in items]
        if mission_type == 0 and (self.vehicle() or {}).get("autopilot") == 3 and not (items and items[0].get("home")):
            h = self.home or (0.0, 0.0, 0.0)
            items.insert(0, {"command": 16, "frame": 0, "lat": h[0], "lon": h[1], "alt": 0.0, "p": [0, 0, 0, 0],
                             "home": True})
        for k, it in enumerate(items):
            it["seq"] = k
        self._up = {"type": mission_type, "items": items, "t": time.time(), "tries": 0, "sent": 0}
        if not items:
            s, c = self._tgt()
            self._tx("MISSION_CLEAR_ALL", target_system=s, target_component=c, mission_type=mission_type)
            return
        self._send_count()

    def _send_count(self):
        up = self._up
        s, c = self._tgt()
        up["t"] = time.time()
        self._tx("MISSION_COUNT", target_system=s, target_component=c, count=len(up["items"]), mission_type=up["type"])

    def _upload_rx(self, name, f):
        up = self._up
        if up is None or int(f.get("mission_type", 0)) != up["type"]:
            return
        s, c = self._tgt()
        if name == "MISSION_ACK":
            res = int(f.get("type", 0))
            self._up = None
            ok = res == 0
            if ok:
                self.plans[up["type"]] = up["items"]
                if up["type"] == 0:
                    self.mission = up["items"]
            self.plan_uploaded.emit(up["type"], ok, enum_name("MAV_MISSION_RESULT", res) or str(res))
            return
        seq = int(f.get("seq", -1))
        if not 0 <= seq < len(up["items"]):
            return
        it = up["items"][seq]
        int_frame = name == "MISSION_REQUEST_INT"
        sc = 1e7 if int_frame else 1.0
        p = (list(it.get("p", [])) + [0, 0, 0, 0])[:4]
        vals = dict(target_system=s, target_component=c, seq=seq, frame=int(it.get("frame", 3)),
                    command=int(it["command"]), current=1 if seq == 0 and up["type"] == 0 else 0, autocontinue=1,
                    param1=float(p[0]), param2=float(p[1]), param3=float(p[2]), param4=float(p[3]),
                    x=int(round(it.get("lat", 0) * sc)) if int_frame else float(it.get("lat", 0)),
                    y=int(round(it.get("lon", 0) * sc)) if int_frame else float(it.get("lon", 0)),
                    z=float(it.get("alt", 0)), mission_type=up["type"])
        self._tx("MISSION_ITEM_INT" if int_frame else "MISSION_ITEM", **vals)
        up["t"] = time.time()
        up["tries"] = 0
        up["sent"] = max(up["sent"], seq + 1)
        self.mission_progress.emit(up["sent"], len(up["items"]))

    # ------------------------------ логи на SD-картці ------------------------------
    def list_logs(self):
        s, c = self._tgt()
        self._logs = {"entries": {}, "num": None, "t": time.time(), "tries": 0}
        self._tx("LOG_REQUEST_LIST", target_system=s, target_component=c, start=0, end=0xFFFF)
        self._log_timer.start()

    def download_log(self, log_id, size):
        s, c = self._tgt()
        n = (size + 89) // 90
        self._dl = {"id": log_id, "size": size, "buf": bytearray(size), "have": bytearray(n), "got": 0,
                    "t": time.time(), "tries": 0, "last_emit": 0}
        self._tx("LOG_REQUEST_DATA", target_system=s, target_component=c, id=log_id, ofs=0, count=0xFFFFFFFF)
        self._log_timer.start()

    def cancel_log(self):
        if self._dl:
            s, c = self._tgt()
            self._dl = None
            self._tx("LOG_REQUEST_END", target_system=s, target_component=c)

    def erase_logs(self):
        s, c = self._tgt()
        self._tx("LOG_ERASE", target_system=s, target_component=c)

    def _log_entry(self, f):
        lg = self._logs
        if lg is None:
            return
        lg["num"] = int(f.get("num_logs", 0))
        lg["t"] = time.time()
        if lg["num"] and f.get("size", 0) is not None and int(f.get("id", 0)):
            lg["entries"][int(f["id"])] = {"id": int(f["id"]), "size": int(f.get("size", 0)),
                                           "time_utc": int(f.get("time_utc", 0))}
        if len(lg["entries"]) >= lg["num"]:
            self._logs = None
            self.log_list.emit([lg["entries"][k] for k in sorted(lg["entries"])])

    def _log_data(self, f):
        dl = self._dl
        if dl is None or int(f.get("id", -1)) != dl["id"]:
            return
        ofs, cnt = int(f.get("ofs", 0)), int(f.get("count", 0))
        data = f.get("data") or b""
        data = bytes(data)[:cnt] if not isinstance(data, (bytes, bytearray)) else bytes(data[:cnt])
        if ofs >= dl["size"] or ofs % 90:
            return
        k = ofs // 90
        dl["buf"][ofs:ofs + len(data)] = data[:dl["size"] - ofs]
        if not dl["have"][k]:
            dl["have"][k] = 1
            dl["got"] += 1
        dl["t"] = time.time()
        dl["tries"] = 0
        if dl["got"] >= len(dl["have"]):
            self._finish_log()
        elif time.time() - dl["last_emit"] > 0.1:
            dl["last_emit"] = time.time()
            self.log_progress.emit(min(dl["size"], dl["got"] * 90), dl["size"])

    def _finish_log(self):
        dl, self._dl = self._dl, None
        s, c = self._tgt()
        self._tx("LOG_REQUEST_END", target_system=s, target_component=c)
        self.log_progress.emit(dl["size"], dl["size"])
        self.log_done.emit(dl["id"], bytes(dl["buf"]))

    def _log_tick(self):
        now = time.time()
        lg = self._logs
        if lg and now - lg["t"] > 1.5:
            lg["tries"] += 1
            if lg["tries"] > 3:
                self._logs = None
                if lg["entries"] or lg["num"] == 0:
                    self.log_list.emit([lg["entries"][k] for k in sorted(lg["entries"])])
                else:
                    self.log_failed.emit(_T("апарат не надіслав список логів"))
            else:
                s, c = self._tgt()
                lg["t"] = now
                self._tx("LOG_REQUEST_LIST", target_system=s, target_component=c, start=0, end=0xFFFF)
        dl = self._dl
        if dl and now - dl["t"] > 0.6:
            # потік зупинився, а не все отримано: дозапитати перший пропущений відрізок
            dl["tries"] += 1
            if dl["tries"] > 25:
                self._dl = None
                self.log_failed.emit(_TF("лог {0}: передачу перервано ({1} з {2} байт)", dl["id"],
                                         dl["got"] * 90, dl["size"]))
                return
            have = dl["have"]
            first = have.find(0)
            if first < 0:
                self._finish_log()
                return
            last = first
            while last + 1 < len(have) and not have[last + 1] and last - first < 4000:
                last += 1
            s, c = self._tgt()
            ofs = first * 90
            self._tx("LOG_REQUEST_DATA", target_system=s, target_component=c, id=dl["id"], ofs=ofs,
                     count=min(dl["size"], (last + 1) * 90) - ofs)
            dl["t"] = now
        if not self._logs and not self._dl:
            self._log_timer.stop()

    def plan_busy(self):
        return self._up is not None or self._mis is not None

    def logs_busy(self):
        return self._dl is not None or self._logs is not None

    def _mission_rx(self, name, f):
        m = self._mis
        if m is None:
            return
        s, c = self._tgt()
        if int(f.get("mission_type", m["type"]) or 0) != m["type"]:
            return
        if name == "MISSION_COUNT":
            m["count"] = int(f.get("count", 0))
            m["tries"] = 0
            if m["count"] == 0:
                self._mis = None
                self._tx("MISSION_ACK", target_system=s, target_component=c, type=0, mission_type=m["type"])
                self._plan_done(m["type"], [])
                return
            m["next"] = 0
            self._mission_next()
        elif name in ("MISSION_ITEM_INT", "MISSION_ITEM") and m["count"] is not None:
            seq = int(f.get("seq", -1))
            if seq != m["next"]:
                return
            scale = 1e7 if name == "MISSION_ITEM_INT" else 1.0
            m["items"][seq] = {"seq": seq, "command": int(f.get("command", 0)),
                               "cmd": enum_name("MAV_CMD", f.get("command")) or str(f.get("command")),
                               "frame": int(f.get("frame", 0)), "lat": f.get("x", 0) / scale, "lon": f.get("y", 0) / scale,
                               "alt": float(f.get("z", 0)), "p": [f.get(f"param{i}", 0) for i in range(1, 5)]}
            m["tries"] = 0
            self.mission_progress.emit(seq + 1, m["count"])
            m["next"] += 1
            if m["next"] >= m["count"]:
                items = [m["items"][i] for i in range(m["count"])]
                self._mis = None
                self._tx("MISSION_ACK", target_system=s, target_component=c, type=0, mission_type=m["type"])
                self._plan_done(m["type"], items)
            else:
                self._mission_next()

    # ------------------------------ зведення ------------------------------
    def summary(self):
        """Стан для панелі «Політ»: усе, що потрібно показати, в одному словнику."""
        v = self.vehicle() or {}
        msgs = v.get("msgs", {})
        out = {"connected": bool(v), "sys": v.get("sys"), "comp": v.get("comp"), "ver": v.get("ver"),
               "type": enum_name("MAV_TYPE", v.get("type")) if v else None,
               "autopilot": {3: "ArduPilot", 12: "PX4"}.get(v.get("autopilot"),
                                                          enum_name("MAV_AUTOPILOT", v.get("autopilot")) if v else None),
               "mode": v.get("mode"), "armed": v.get("armed"), "status": v.get("status"),
               "hb_age": time.time() - v["hb_ts"] if v.get("hb_ts") else None, "lost_pkts": self.dec.state.get("lost", 0)}
        att = msgs.get("ATTITUDE")
        if att:
            out.update(roll=math.degrees(att["roll"]), pitch=math.degrees(att["pitch"]), yaw=math.degrees(att["yaw"]))
        hud = msgs.get("VFR_HUD")
        if hud:
            out.update(alt=hud.get("alt"), climb=hud.get("climb"), gs=hud.get("groundspeed"), aspd=hud.get("airspeed"),
                       heading=hud.get("heading"), throttle=hud.get("throttle"))
        gp = msgs.get("GLOBAL_POSITION_INT")
        if gp:
            out.update(lat=gp["lat"] / 1e7, lon=gp["lon"] / 1e7, rel_alt=gp["relative_alt"] / 1000)
            if "heading" not in out:
                out["heading"] = gp["hdg"] / 100
        gps = msgs.get("GPS_RAW_INT")
        if gps:
            out.update(fix=enum_name("GPS_FIX_TYPE", gps.get("fix_type")) or gps.get("fix_type"),
                       fix_type=gps.get("fix_type"), sats=gps.get("satellites_visible"),
                       hdop=gps.get("eph", 65535) / 100 if gps.get("eph", 65535) != 65535 else None)
        ss = msgs.get("SYS_STATUS")
        if ss:
            out.update(vbat=ss["voltage_battery"] / 1000 if ss["voltage_battery"] != 65535 else None,
                       ibat=ss["current_battery"] / 100 if ss["current_battery"] >= 0 else None,
                       bat_pct=ss["battery_remaining"] if ss["battery_remaining"] >= 0 else None,
                       load=ss["load"] / 10, sensors_bad=_bad_sensors(ss))
        bs = msgs.get("BATTERY_STATUS")
        if bs:
            cells = [c / 1000 for c in (bs.get("voltages") or []) if c not in (65535, 0)]
            if cells:
                out["cells"] = cells
            if bs.get("current_consumed", -1) >= 0:
                out["mah"] = bs["current_consumed"]
        es = msgs.get("EXTENDED_SYS_STATE")
        if es:
            out["landed"] = enum_name("MAV_LANDED_STATE", es.get("landed_state"))
        rc = msgs.get("RC_CHANNELS")
        if rc:
            out["rssi"] = rc.get("rssi")
        if self.home:
            out["home"] = self.home
            if gp:
                out["home_dist"] = _dist_m(self.home[:2], (out["lat"], out["lon"]))
        return out


SENSOR_BITS = {1: "gyro", 2: "accel", 4: "mag", 8: "baro", 32: "GPS", 0x8000: "motors", 0x10000: "RC",
               0x200000: "AHRS", 0x2000000: "battery", 0x400000: "terrain", 0x4000000: "proximity", 0x1000000: "logging",
               0x10000000: "prearm"}


def _bad_sensors(ss):
    pres, en, health = (ss.get("onboard_control_sensors_present", 0), ss.get("onboard_control_sensors_enabled", 0),
                        ss.get("onboard_control_sensors_health", 0))
    return [n for b, n in SENSOR_BITS.items() if pres & b and en & b and not health & b]


def _dist_m(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(h)))
