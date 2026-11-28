"""Мінімальний локальний MQTT-брокер (3.1.1) для розробки: ESP/STM32 у вашій мережі підключаються до ноутбука
без встановлення mosquitto.

Підтримка: CONNECT (у т.ч. логін/пароль — не перевіряються, will-повідомлення), PUBLISH QoS 0/1/2 від клієнтів,
SUBSCRIBE/UNSUBSCRIBE з + і #, retained, PING, keep-alive. Доставка підписникам — QoS 0 (для налагодження
цього достатньо). Сесії не зберігаються (clean session)."""
import socket
import struct
import threading
import time


def topic_matches(flt, topic):
    if topic.startswith("$") and flt[:1] in ("+", "#"):
        return False
    f, t = flt.split("/"), topic.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return True
        if i >= len(t):
            return False
        if part != "+" and part != t[i]:
            return False
    return len(f) == len(t)


def _enc_len(n):
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _str(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    return struct.pack(">H", len(b)) + b


def _read_str(buf, i):
    n = struct.unpack_from(">H", buf, i)[0]
    return buf[i + 2:i + 2 + n], i + 2 + n


class _Client:
    def __init__(self, sock, addr, broker):
        self.sock, self.addr, self.broker = sock, addr, broker
        self.id = ""
        self.subs = {}
        self.will = None
        self.keepalive = 0
        self.last = time.time()
        self.lock = threading.Lock()
        self.alive = True

    def send(self, data):
        with self.lock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.alive = False

    def publish(self, topic, payload, retain=False):
        body = _str(topic) + payload
        self.send(bytes([0x30 | (1 if retain else 0)]) + _enc_len(len(body)) + body)

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def _read_packet(self):
        h = self._recv_exact(1)[0]
        mult, length = 1, 0
        for _ in range(4):
            b = self._recv_exact(1)[0]
            length += (b & 0x7F) * mult
            mult *= 128
            if not b & 0x80:
                break
        return h, self._recv_exact(length) if length else b""

    def run(self):
        clean = False
        try:
            self.sock.settimeout(60)
            h, body = self._read_packet()
            if h >> 4 != 1:
                return
            proto, i = _read_str(body, 0)
            level, flags = body[i], body[i + 1]
            self.keepalive = struct.unpack_from(">H", body, i + 2)[0]
            i += 4
            cid, i = _read_str(body, i)
            self.id = cid.decode("utf-8", "replace") or f"anon-{self.addr[1]}"
            if flags & 0x04:
                wt, i = _read_str(body, i)
                wm, i = _read_str(body, i)
                self.will = (wt.decode("utf-8", "replace"), wm, bool(flags & 0x20))
            if level not in (3, 4, 5):
                self.send(b"\x20\x02\x00\x01")
                return
            self.send(b"\x20\x02\x00\x00")
            self.broker._event("connect", self)
            if self.keepalive:
                self.sock.settimeout(self.keepalive * 1.5)
            else:
                self.sock.settimeout(None)
            while self.alive and self.broker.running:
                h, body = self._read_packet()
                self.last = time.time()
                t = h >> 4
                if t == 3:
                    qos = (h >> 1) & 3
                    topic, i = _read_str(body, 0)
                    pid = None
                    if qos:
                        pid = struct.unpack_from(">H", body, i)[0]
                        i += 2
                    self.broker.route(topic.decode("utf-8", "replace"), body[i:], bool(h & 1), self)
                    if qos == 1:
                        self.send(b"\x40\x02" + struct.pack(">H", pid))
                    elif qos == 2:
                        self.send(b"\x50\x02" + struct.pack(">H", pid))
                elif t == 6:                                  # PUBREL → PUBCOMP
                    self.send(b"\x70\x02" + body[:2])
                elif t == 8:
                    pid = body[:2]
                    i, granted = 2, b""
                    new = []
                    while i < len(body):
                        flt, i = _read_str(body, i)
                        q = body[i]
                        i += 1
                        flt = flt.decode("utf-8", "replace")
                        self.subs[flt] = min(q, 1)
                        new.append(flt)
                        granted += bytes([min(q, 1)])
                    self.send(b"\x90" + _enc_len(2 + len(granted)) + pid + granted)
                    self.broker._event("subscribe", self, new)
                    for flt in new:
                        self.broker.send_retained(self, flt)
                elif t == 10:
                    pid = body[:2]
                    i = 2
                    while i < len(body):
                        flt, i = _read_str(body, i)
                        self.subs.pop(flt.decode("utf-8", "replace"), None)
                    self.send(b"\xB0\x02" + pid)
                elif t == 12:
                    self.send(b"\xD0\x00")
                elif t == 14:
                    clean = True
                    break
        except (ConnectionError, OSError, IndexError, struct.error):
            pass
        finally:
            self.alive = False
            try:
                self.sock.close()
            except OSError:
                pass
            if not clean and self.will:
                self.broker.route(self.will[0], self.will[1], self.will[2], None)
            self.broker._drop(self)


class MqttBroker:
    """broker = MqttBroker(1883, on_event=callback); broker.start(); broker.stop().
    on_event(kind, info) викликається з робочих потоків: 'connect', 'disconnect', 'subscribe', 'publish'."""

    def __init__(self, port=1883, host="0.0.0.0", on_event=None):
        self.port, self.host = port, host
        self.on_event = on_event
        self.clients = []
        self.retained = {}
        self.running = False
        self.lock = threading.Lock()
        self.sock = None
        self.n_messages = 0

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.port))
        self.sock.listen(32)
        self.sock.settimeout(0.5)
        self.running = True
        threading.Thread(target=self._accept, daemon=True, name="mqtt-broker").start()

    def stop(self):
        self.running = False
        try:
            self.sock.close()
        except (OSError, AttributeError):
            pass
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _accept(self):
        while self.running:
            try:
                s, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = _Client(s, addr, self)
            with self.lock:
                self.clients.append(c)
            threading.Thread(target=c.run, daemon=True, name=f"mqtt-client-{addr}").start()

    def _drop(self, c):
        with self.lock:
            if c in self.clients:
                self.clients.remove(c)
        self._event("disconnect", c)

    def _event(self, kind, client, extra=None):
        if self.on_event:
            try:
                self.on_event(kind, {"id": client.id if client else "", "addr": client.addr if client else None,
                                     "extra": extra})
            except Exception:
                pass

    def route(self, topic, payload, retain, sender):
        self.n_messages += 1
        if retain:
            if payload:
                self.retained[topic] = payload
            else:
                self.retained.pop(topic, None)
        with self.lock:
            targets = [c for c in self.clients if c.alive and any(topic_matches(f, topic) for f in c.subs)]
        for c in targets:
            c.publish(topic, payload)
        self._event("publish", sender, (topic, len(payload)))

    def send_retained(self, client, flt):
        for topic, payload in list(self.retained.items()):
            if topic_matches(flt, topic):
                client.publish(topic, payload, retain=True)

    def client_list(self):
        with self.lock:
            return [(c.id, f"{c.addr[0]}:{c.addr[1]}", sorted(c.subs)) for c in self.clients if c.id]


def local_ips():
    """IP-адреси цього комп'ютера в локальних мережах — їх вписувати в прошивку як адресу брокера."""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))      # пакет не відправляється — лише вибір інтерфейсу
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))
