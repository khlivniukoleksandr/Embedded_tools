"""Фонові робітники IoT-сторінки: MQTT-клієнт (paho), BLE (bleak, asyncio у власному потоці), mDNS (zeroconf).
Усі події приходять у GUI через Qt-сигнали."""
from core.i18n import _T, _TF
import asyncio
import json
import socket
import threading
import time

from PyQt6.QtCore import QObject, QThread, pyqtSignal

# ------------------------------ MQTT ------------------------------


class MqttClientWorker(QObject):
    state = pyqtSignal(bool, str)                     # підключено?, текст
    message = pyqtSignal(float, str, bytes, int, bool)  # ts, topic, payload, qos, retain

    def __init__(self):
        super().__init__()
        self.client = None
        self.connected = False

    def connect_to(self, host, port, client_id="", user="", password="", tls=False, keepalive=30):
        import paho.mqtt.client as mqtt
        self.disconnect()
        cid = client_id or f"edt-{int(time.time()) % 100000}"
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid, protocol=mqtt.MQTTv311)
        if user:
            c.username_pw_set(user, password or None)
        if tls:
            c.tls_set()
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = lambda _c, _u, m: self.message.emit(time.time(), m.topic, bytes(m.payload), m.qos,
                                                          bool(m.retain))
        c.reconnect_delay_set(1, 10)
        self.client = c
        self.state.emit(False, _TF('Підключення до {0}:{1}…', host, port))
        try:
            c.connect_async(host, int(port), keepalive=keepalive)
            c.loop_start()
        except (OSError, ValueError) as e:
            self.state.emit(False, _TF('Помилка: {0}', e))

    def _on_connect(self, _c, _u, _flags, reason, _props=None):
        ok = not reason.is_failure if hasattr(reason, "is_failure") else reason == 0
        self.connected = ok
        self.state.emit(ok, _T("Підключено") if ok else _TF('Відмова брокера: {0}', reason))
        if ok:
            for flt, qos in list(getattr(self, "_subs", {}).items()):
                self.client.subscribe(flt, qos)

    def _on_disconnect(self, _c, _u, _flags, reason, _props=None):
        self.connected = False
        self.state.emit(False, _T("Відключено") if not reason or str(reason) == "Normal disconnection"
                        else _TF("Зв'язок втрачено ({0}), перепідключення…", reason))

    def subscribe(self, flt, qos=0):
        self._subs = getattr(self, "_subs", {})
        self._subs[flt] = qos
        if self.client and self.connected:
            self.client.subscribe(flt, qos)

    def unsubscribe(self, flt):
        getattr(self, "_subs", {}).pop(flt, None)
        if self.client and self.connected:
            self.client.unsubscribe(flt)

    def publish(self, topic, payload, qos=0, retain=False):
        if not self.client or not self.connected:
            return False
        self.client.publish(topic, payload, qos=qos, retain=retain)
        return True

    def disconnect(self):
        if self.client:
            try:
                self.client.disconnect()
                self.client.loop_stop()
            except Exception:
                pass
        self.client = None
        self.connected = False


def decode_payload(payload):
    """→ (текст для показу, вид: json/text/hex, число або None)."""
    try:
        s = payload.decode("utf-8")
        if s and all(ch.isprintable() or ch in "\r\n\t" for ch in s):
            try:
                obj = json.loads(s)
                if isinstance(obj, (int, float)) and not isinstance(obj, bool):
                    return s, "num", float(obj)
                return s, "json", None
            except ValueError:
                return s, "text", None
    except UnicodeDecodeError:
        pass
    return payload.hex(" "), "hex", None


def json_numbers(obj, prefix=""):
    """Усі числові поля JSON → {'a.b': 1.5}."""
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(json_numbers(v, f"{prefix}{k}."))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:16]):
            out.update(json_numbers(v, f"{prefix}{i}."))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix.rstrip(".")] = float(obj)
    return out


# ------------------------------ BLE ------------------------------
COMPANIES = {0x004C: "Apple", 0x0006: "Microsoft", 0x02E5: "Espressif", 0x0059: "Nordic", 0x0075: "Samsung",
             0x00E0: "Google", 0x038F: "Xiaomi", 0x0157: "Huami", 0x0087: "Garmin", 0x000F: "Broadcom",
             0x0131: "Cypress", 0x0002: "Intel", 0x001D: "Qualcomm", 0x0499: "Ruuvi", 0x0822: "Adafruit",
             0x0171: "Amazon", 0x00D2: "Dialog", 0x000D: "TI", 0x0030: "ST", 0x0310: "SGL Italia"}
SERVICES = {"180f": "Battery", "180a": "Device Information", "1800": "Generic Access", "1801": "Generic Attribute",
            "180d": "Heart Rate", "181a": "Environmental Sensing", "1809": "Health Thermometer",
            "6e400001-b5a3-f393-e0a9-e50e24dcca9e": "Nordic UART (NUS)", "fe59": "Nordic DFU",
            "1812": "HID", "1816": "Cycling Speed", "181c": "User Data", "fd6f": "Exposure Notification",
            "fe9f": "Google", "fd5a": "Samsung"}
CHARS = {"2a19": "Battery Level", "2a29": "Manufacturer Name", "2a24": "Model Number", "2a25": "Serial Number",
         "2a26": "Firmware Revision", "2a27": "Hardware Revision", "2a28": "Software Revision", "2a00": "Device Name",
         "2a01": "Appearance", "2a37": "Heart Rate Measurement", "2a6e": "Temperature", "2a6f": "Humidity",
         "6e400002-b5a3-f393-e0a9-e50e24dcca9e": _T("NUS RX (запис)"), "6e400003-b5a3-f393-e0a9-e50e24dcca9e": "NUS TX (notify)"}


def short_uuid(u):
    u = str(u).lower()
    if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
        return u[4:8]
    return u


def uuid_name(u, table):
    s = short_uuid(u)
    return table.get(s, "")


class BleWorker(QThread):
    found = pyqtSignal(dict)            # address, name, rssi, company, services, tx, seen
    scan_state = pyqtSignal(bool, str)
    conn_state = pyqtSignal(str, bool, str)   # address, connected, текст
    services = pyqtSignal(str, list)          # address, [{uuid, name, chars:[{uuid,name,props,handle}]}]
    value = pyqtSignal(str, bytes, str)       # char uuid, дані, джерело: read/notify
    error = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.loop = None
        self._ready = threading.Event()
        self.scanner = None
        self.client = None

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self.loop.run_forever()

    def _call(self, coro):
        if not self.isRunning():
            self.start()
        self._ready.wait(3)
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        fut.add_done_callback(lambda f: f.exception() and self.error.emit(self._err(f.exception())))
        return fut

    @staticmethod
    def _err(e):
        txt = f"{type(e).__name__}: {e}"
        low = txt.lower()
        if ("bluetoothnotavailable" in low or "no powered bluetooth" in low or "no bluetooth adapters" in low
                or "not powered" in low or "org.bluez.error.notready" in low):
            return _T("Bluetooth-адаптер вимкнений або відсутній. Увімкніть його (кнопка «Увімкнути Bluetooth»).")
        if "org.freedesktop.dbus" in low and "not found" in low:
            return _T("Немає служби BlueZ (bluetoothd). Встановіть/запустіть bluetooth.")
        return txt

    def start_scan(self):
        self._call(self._scan_start())

    def stop_scan(self):
        self._call(self._scan_stop())

    async def _scan_start(self):
        from bleak import BleakScanner
        if self.scanner:
            return
        def cb(dev, adv):
            comp = ""
            for cid in (adv.manufacturer_data or {}):
                comp = COMPANIES.get(cid, f"0x{cid:04X}")
            self.found.emit({"address": dev.address, "name": adv.local_name or dev.name or "", "rssi": adv.rssi,
                             "company": comp, "services": [short_uuid(u) for u in adv.service_uuids or []],
                             "tx": adv.tx_power, "seen": time.time()})
        self.scanner = BleakScanner(detection_callback=cb)
        try:
            await self.scanner.start()
        except Exception:
            self.scanner = None
            self.scan_state.emit(False, "")
            raise
        self.scan_state.emit(True, _T("Сканування…"))

    async def _scan_stop(self):
        if self.scanner:
            try:
                await self.scanner.stop()
            finally:
                self.scanner = None
        self.scan_state.emit(False, _T("Зупинено"))

    def connect_device(self, address):
        self._call(self._connect(address))

    async def _connect(self, address):
        from bleak import BleakClient
        await self._scan_stop()
        await self._disconnect()
        self.conn_state.emit(address, False, _T("Підключення…"))
        client = BleakClient(address, disconnected_callback=lambda c: self.conn_state.emit(address, False,
                                                                                            _T("Відключено")))
        await client.connect(timeout=15)
        self.client = client
        self.conn_state.emit(address, True, _T("Підключено"))
        out = []
        for s in client.services:
            chars = [{"uuid": str(c.uuid), "name": uuid_name(c.uuid, CHARS), "props": list(c.properties),
                      "handle": c.handle} for c in s.characteristics]
            out.append({"uuid": str(s.uuid), "name": uuid_name(s.uuid, SERVICES) or s.description, "chars": chars})
        self.services.emit(address, out)

    def disconnect_device(self):
        self._call(self._disconnect())

    async def _disconnect(self):
        if self.client:
            try:
                await self.client.disconnect()
            finally:
                self.client = None

    def read(self, uuid):
        self._call(self._read(uuid))

    async def _read(self, uuid):
        data = await self.client.read_gatt_char(uuid)
        self.value.emit(uuid, bytes(data), "read")

    def write(self, uuid, data, response=True):
        self._call(self._write(uuid, data, response))

    async def _write(self, uuid, data, response):
        await self.client.write_gatt_char(uuid, data, response=response)
        self.value.emit(uuid, data, "write")

    def notify(self, uuid, on=True):
        self._call(self._notify(uuid, on))

    async def _notify(self, uuid, on):
        if on:
            await self.client.start_notify(uuid, lambda _c, d: self.value.emit(uuid, bytes(d), "notify"))
        else:
            await self.client.stop_notify(uuid)

    def shutdown(self):
        if self.loop and self.isRunning():
            fut = asyncio.run_coroutine_threadsafe(self._shutdown(), self.loop)
            try:
                fut.result(5)
            except Exception:
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.wait(2000)

    async def _shutdown(self):
        await self._scan_stop()
        await self._disconnect()


# ------------------------------ mDNS ------------------------------
COMMON_TYPES = ["_http._tcp.local.", "_arduino._tcp.local.", "_esphomelib._tcp.local.", "_mqtt._tcp.local.",
                "_ssh._tcp.local.", "_sftp-ssh._tcp.local.", "_workstation._tcp.local.", "_ipp._tcp.local.",
                "_printer._tcp.local.", "_googlecast._tcp.local.", "_hap._tcp.local.", "_octoprint._tcp.local.",
                "_wled._tcp.local.", "_shelly._tcp.local.", "_home-assistant._tcp.local.", "_coap._udp.local.",
                "_device-info._tcp.local.", "_smb._tcp.local.", "_spotify-connect._tcp.local.", "_airplay._tcp.local."]
TYPE_HINT = {"_arduino._tcp.local.": "Arduino OTA (ESP32/ESP8266)", "_esphomelib._tcp.local.": "ESPHome",
             "_http._tcp.local.": _T("Веб-інтерфейс"), "_mqtt._tcp.local.": _T("MQTT-брокер"), "_ssh._tcp.local.": "SSH",
             "_workstation._tcp.local.": _T("Комп'ютер"), "_wled._tcp.local.": "WLED", "_shelly._tcp.local.": "Shelly",
             "_octoprint._tcp.local.": "OctoPrint", "_home-assistant._tcp.local.": "Home Assistant",
             "_googlecast._tcp.local.": "Chromecast", "_hap._tcp.local.": "HomeKit", "_ipp._tcp.local.": _T("Принтер"),
             "_printer._tcp.local.": _T("Принтер"), "_coap._udp.local.": "CoAP"}


class MdnsBrowser(QObject):
    added = pyqtSignal(dict)       # key, name, type, host, addresses, port, txt
    removed = pyqtSignal(str)
    state = pyqtSignal(bool, str)

    def __init__(self):
        super().__init__()
        self.zc = None
        self.browsers = []
        self.types = set()

    def start(self):
        from zeroconf import ServiceBrowser, Zeroconf
        self.stop()
        try:
            self.zc = Zeroconf()
        except OSError as e:
            self.state.emit(False, _TF('mDNS недоступний: {0}', e))
            return
        self.types = set(COMMON_TYPES)
        self.browsers = [ServiceBrowser(self.zc, t, handlers=[self._on_change]) for t in COMMON_TYPES]
        self.browsers.append(ServiceBrowser(self.zc, "_services._dns-sd._udp.local.", handlers=[self._on_type]))
        self.state.emit(True, _T("Пошук у локальній мережі…"))

    def _on_type(self, zeroconf, service_type, name, state_change):
        from zeroconf import ServiceBrowser, ServiceStateChange
        if state_change is ServiceStateChange.Added and name not in self.types and self.zc:
            self.types.add(name)
            self.browsers.append(ServiceBrowser(self.zc, name, handlers=[self._on_change]))

    def _on_change(self, zeroconf, service_type, name, state_change):
        from zeroconf import ServiceStateChange
        key = name
        if state_change is ServiceStateChange.Removed:
            self.removed.emit(key)
            return
        threading.Thread(target=self._resolve, args=(zeroconf, service_type, name), daemon=True).start()

    def _resolve(self, zc, stype, name):
        try:
            info = zc.get_service_info(stype, name, timeout=3000)
        except Exception:
            info = None
        if not info:
            return
        addrs = []
        for a in info.addresses:
            try:
                addrs.append(socket.inet_ntop(socket.AF_INET6 if len(a) == 16 else socket.AF_INET, a))
            except (OSError, ValueError):
                pass
        txt = {}
        for k, v in (info.properties or {}).items():
            try:
                txt[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
            except AttributeError:
                pass
        short = name[:-len(stype) - 1] if name.endswith(stype) else name
        self.added.emit({"key": name, "name": short, "type": stype, "hint": TYPE_HINT.get(stype, ""),
                         "host": (info.server or "").rstrip("."), "addresses": addrs, "port": info.port or 0,
                         "txt": txt})

    def stop(self):
        if self.zc:
            zc, self.zc = self.zc, None
            threading.Thread(target=zc.close, daemon=True).start()
        self.browsers = []
        self.state.emit(False, _T("Зупинено"))
