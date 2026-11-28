"""ESP32/ESP8266 OTA по Wi-Fi (протокол ArduinoOTA / espota.py): запрошення по UDP, завантаження по TCP.

1. UDP → пристрій:порт (3232 ESP32, 8266 ESP8266): "<cmd> <наш_порт> <розмір> <md5>\\n" (cmd 0 = прошивка, 100 = FS).
2. Відповідь "OK" або "AUTH <nonce>" → "200 <cnonce> <md5(md5(пароль):nonce:cnonce)>\\n" → "OK".
3. Пристрій сам підключається до нас по TCP; шлемо файл, він підтверджує записані байти, у кінці — "OK"."""
import hashlib
import os
import socket
import time

FLASH, SPIFFS = 0, 100
CHUNK = 1460


class OtaError(Exception):
    pass


def _local_ip_for(host):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 1))
        return s.getsockname()[0]
    finally:
        s.close()


def upload(host, data, port=3232, password="", command=FLASH, log=lambda *_: None, progress=None,
           cancelled=lambda: False, timeout=10.0):
    md5 = hashlib.md5(data).hexdigest()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 0))
    srv.listen(1)
    local_port = srv.getsockname()[1]
    try:
        ip = socket.gethostbyname(host)
    except OSError as e:
        raise OtaError(f"Не вдалося знайти {host}: {e}") from None
    log(f"Пристрій {host} ({ip}):{port}, наш порт {local_port} ({_local_ip_for(ip)}), {len(data)} Б, md5 {md5}")
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(2)
    try:
        reply = ""
        for attempt in range(5):
            udp.sendto(f"{command} {local_port} {len(data)} {md5}\n".encode(), (ip, port))
            try:
                reply = udp.recv(128).decode(errors="replace").strip()
                break
            except socket.timeout:
                log(f"Немає відповіді на запрошення (спроба {attempt + 1}/5)")
        if not reply:
            raise OtaError("Пристрій не відповідає. У прошивці викликається ArduinoOTA.handle()? Порт правильний "
                           "(ESP32 — 3232, ESP8266 — 8266)? Брандмауер дозволяє UDP?")
        if reply.startswith("AUTH"):
            if not password:
                raise OtaError("Пристрій вимагає пароль OTA")
            nonce = reply.split()[1]
            cnonce = hashlib.md5(f"{len(data)}{md5}{time.time()}".encode()).hexdigest()
            pmd5 = hashlib.md5(password.encode()).hexdigest()
            result = hashlib.md5(f"{pmd5}:{nonce}:{cnonce}".encode()).hexdigest()
            udp.sendto(f"200 {cnonce} {result}\n".encode(), (ip, port))
            try:
                reply = udp.recv(128).decode(errors="replace").strip()
            except socket.timeout:
                raise OtaError("Немає відповіді на автентифікацію") from None
            if reply != "OK":
                raise OtaError("Неправильний пароль OTA")
        elif reply != "OK":
            raise OtaError(f"Пристрій відмовив: {reply}")
        log("Запрошення прийнято, чекаю з'єднання від пристрою…")
        srv.settimeout(timeout)
        try:
            conn, addr = srv.accept()
        except socket.timeout:
            raise OtaError("Пристрій не підключився по TCP (брандмауер блокує вхідні з'єднання?)") from None
        log(f"Підключився {addr[0]}, надсилаю…")
        conn.settimeout(timeout)
        sent = 0
        try:
            while sent < len(data):
                if cancelled():
                    raise OtaError("Скасовано")
                chunk = data[sent:sent + CHUNK]
                conn.sendall(chunk)
                sent += len(chunk)
                try:
                    conn.recv(32)          # підтвердження записаних байтів
                except socket.timeout:
                    raise OtaError("Пристрій перестав підтверджувати дані") from None
                if progress:
                    progress(sent, len(data))
            log("Дані надіслано, чекаю перевірку на пристрої…")
            end = time.time() + 15
            tail = b""
            while time.time() < end:
                try:
                    r = conn.recv(64)
                except socket.timeout:
                    break
                if not r:
                    break
                tail += r
                if b"OK" in tail:
                    log("Пристрій підтвердив оновлення і перезавантажується", "ok")
                    return True
                if b"ERR" in tail.upper():
                    raise OtaError(f"Пристрій повідомив про помилку: {tail.decode(errors='replace')}")
            raise OtaError("Немає підсумкового OK від пристрою (образ міг не пройти перевірку)")
        finally:
            conn.close()
    finally:
        udp.close()
        srv.close()


def read_file(path):
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise OtaError("Порожній файл")
    if data[0] != 0xE9 and not path.lower().endswith((".spiffs", ".littlefs", ".fs")):
        raise OtaError(f"{os.path.basename(path)} не схожий на образ застосунку ESP (немає магії 0xE9). "
                       "Потрібен app .bin, не merged/factory")
    return data
