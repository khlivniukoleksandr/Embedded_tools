"""Довідник: вбудовані статті (markdown), шпаргалки команд і власні нотатки користувача; пошук по всьому."""
import json
import os
import re
import sys
import time
import uuid

from core import i18n
from core.i18n import _T
from core.app_paths import data_file


def _base():
    return getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def articles_dir(lang=None):
    lang = lang or i18n.LANG
    d = os.path.join(_base(), "reference", "articles", lang)
    return d if os.path.isdir(d) else os.path.join(_base(), "reference", "articles", "uk")


META_RE = re.compile(r"<!--\s*(category:.*?)-->", re.S)


class Article:
    def __init__(self, aid, title, category, tags, text, summary=""):
        self.id, self.title, self.category, self.tags, self.text = aid, title, category, tags, text
        self.summary = summary
        self.own = False

    @property
    def body(self):
        """Текст без службового коментаря (для показу)."""
        return META_RE.sub("", self.text, count=1)


def parse_article(aid, text):
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else aid
    meta = {}
    m = META_RE.search(text)
    if m:        # <!-- category: …; tags: a b c; summary: … -->
        for part in m.group(1).split(";"):
            k, _, v = part.partition(":")
            meta[k.strip().lower()] = " ".join(v.split())
    return Article(aid, title, meta.get("category", ""), meta.get("tags", "").split(), text, meta.get("summary", ""))


def load_articles(lang=None):
    d = articles_dir(lang)
    out = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if name.endswith(".md"):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                out.append(parse_article(name[:-3], f.read()))
    return out


# ------------------------------------------------------------------ шпаргалки
# (категорія, назва, мова, код, ключові слова). <...> — місця, які треба замінити перед запуском
BUILTIN_SNIPPETS = [
    ("Linux", "Записати образ на SD-карту", "bash",
     "lsblk\nsudo dd if=<image.img> of=/dev/<sdX> bs=4M status=progress conv=fsync", "dd sd card image flash"),
    ("Linux", "Записати стиснутий образ (.xz)", "bash",
     "xz -dc <image.img.xz> | sudo dd of=/dev/<sdX> bs=4M status=progress conv=fsync", "dd xz image"),
    ("Linux", "Резервна копія SD-карти", "bash",
     "sudo dd if=/dev/<sdX> bs=4M status=progress | gzip > backup.img.gz", "dd backup"),
    ("Linux", "Доступ до Serial-портів без sudo", "bash",
     "sudo usermod -aG dialout,plugdev $USER\n# then log out and back in", "dialout permission tty"),
    ("Linux", "Хто тримає порт", "bash", "lsof /dev/<ttyUSB0>\nsudo fuser -k /dev/<ttyUSB0>", "lsof fuser busy"),
    ("Linux", "Лог ядра наживо", "bash", "sudo dmesg -w", "dmesg kernel usb"),
    ("Linux", "Сервіс: статус і лог", "bash",
     "systemctl status <service>\njournalctl -u <service> -f --no-pager", "systemd journalctl"),
    ("Linux", "Створити systemd-сервіс", "bash",
     "sudo tee /etc/systemd/system/<myapp>.service >/dev/null <<'EOF'\n[Unit]\nDescription=<myapp>\n"
     "After=network-online.target\n\n[Service]\nExecStart=/usr/bin/python3 /home/<user>/<app>.py\n"
     "Restart=always\nUser=<user>\n\n[Install]\nWantedBy=multi-user.target\nEOF\n"
     "sudo systemctl daemon-reload && sudo systemctl enable --now <myapp>", "systemd unit service autostart"),
    ("Linux", "Місце, пам'ять, температура", "bash",
     "df -h; free -h; cat /sys/class/thermal/thermal_zone0/temp", "disk memory temperature"),
    ("Мережа", "Wi-Fi поруч і підключення", "bash",
     "nmcli dev wifi list\nnmcli dev wifi connect \"<SSID>\" password \"<password>\"", "nmcli wifi connect"),
    ("Мережа", "Статична адреса (NetworkManager)", "bash",
     "nmcli con mod \"<connection>\" ipv4.method manual ipv4.addresses <192.168.1.50/24> "
     "ipv4.gateway <192.168.1.1> ipv4.dns 1.1.1.1\nnmcli con up \"<connection>\"", "nmcli static ip"),
    ("Мережа", "Хто слухає порти", "bash", "sudo ss -tulpn", "ss netstat ports listen"),
    ("Мережа", "Перевірити порт", "bash", "nc -zv <host> <port>", "nc netcat port check"),
    ("Мережа", "Копіювати ключ SSH на плату", "bash", "ssh-copy-id <user>@<host>", "ssh key copy"),
    ("Мережа", "Синхронізувати теку на плату", "bash",
     "rsync -avz --progress ./<build>/ <user>@<host>:~/<app>/", "rsync deploy"),
    ("Мережа", "Тунель до порту плати", "bash",
     "ssh -L 8080:localhost:80 <user>@<host>\n# then open http://localhost:8080", "ssh tunnel forward"),
    ("ESP32", "Інформація про чип", "bash", "esptool.py chip_id\nesptool.py flash_id", "esptool chip flash"),
    ("ESP32", "Прошити merged-образ", "bash",
     "esptool.py -p <port> -b 921600 write_flash 0x0 <merged.bin>", "esptool write flash"),
    ("ESP32", "Прошити Arduino-збірку (3 файли)", "bash",
     "esptool.py -p <port> -b 921600 write_flash 0x1000 bootloader.bin 0x8000 partitions.bin 0x10000 firmware.bin",
     "esptool arduino offsets"),
    ("ESP32", "Стерти flash", "bash", "esptool.py -p <port> erase_flash", "esptool erase"),
    ("ESP32", "Зчитати всю flash", "bash", "esptool.py -p <port> -b 921600 read_flash 0 ALL backup.bin",
     "esptool read backup"),
    ("ESP32", "ESP-IDF: зібрати, прошити, монітор", "bash", "idf.py set-target <esp32s3>\nidf.py -p <port> build flash monitor",
     "idf build monitor"),
    ("STM32", "ST-Link: прошити .bin", "bash", "st-info --probe\nst-flash write <fw.bin> 0x08000000", "st-flash stlink"),
    ("STM32", "OpenOCD: прошити .elf", "bash",
     "openocd -f interface/stlink.cfg -f target/<stm32f4x>.cfg -c \"program <fw.elf> verify reset exit\"",
     "openocd program"),
    ("STM32", "USB DFU", "bash", "dfu-util -l\ndfu-util -a 0 -s 0x08000000:leave -D <fw.bin>", "dfu"),
    ("Raspberry Pi", "I2C-сканер", "bash", "sudo i2cdetect -y 1", "i2c scan i2cdetect"),
    ("Raspberry Pi", "Живлення в нормі?", "bash", "vcgencmd get_throttled\nvcgencmd measure_temp",
     "throttled undervoltage"),
    ("Raspberry Pi", "Стан пінів", "bash", "pinctrl", "gpio pins"),
    ("Luckfox", "Розпіновка й увімкнені функції", "bash", "luckfox-config show", "luckfox pins"),
    ("Luckfox", "Перейти в режим прошивки", "bash", "reboot loader", "luckfox loader flash"),
    ("Luckfox", "Прошити образ (Linux)", "bash", "sudo upgrade_tool uf <update.img>", "upgrade_tool rockchip"),
    ("CAN", "Підняти CAN-інтерфейс", "bash",
     "sudo ip link set can0 up type can bitrate 500000\ncandump can0", "can socketcan candump"),
    ("Git", "Скасувати останній коміт (зберегти зміни)", "bash", "git reset --soft HEAD~1", "git undo"),
    ("Git", "Тег релізу", "bash", "git tag v<1.0.0> && git push origin v<1.0.0>", "git tag release"),
    ("Docker", "Контейнери й логи", "bash", "docker ps -a\ndocker logs -f --tail 100 <name>", "docker logs"),
    ("Docker", "Перезапустити контейнер", "bash", "docker restart <name>", "docker restart"),
    ("Python", "Читання Serial (pyserial)", "python",
     "import serial\n\nwith serial.Serial(\"<port>\", 115200, timeout=1) as s:\n    while True:\n"
     "        line = s.readline().decode(errors=\"replace\").strip()\n        if line:\n            print(line)",
     "pyserial read"),
    ("Python", "MQTT-публікація (paho)", "python",
     "import paho.mqtt.publish as publish\n\npublish.single(\"<topic>\", \"<payload>\", hostname=\"<broker>\")",
     "mqtt paho publish"),
    ("C", "Кільцевий буфер", "c",
     "#define RB_SIZE 256  /* power of two */\ntypedef struct { volatile uint16_t head, tail; uint8_t buf[RB_SIZE]; } rb_t;\n\n"
     "static inline int rb_put(rb_t *r, uint8_t b) {\n    uint16_t n = (r->head + 1) & (RB_SIZE - 1);\n"
     "    if (n == r->tail) return 0;          /* full */\n    r->buf[r->head] = b; r->head = n; return 1;\n}\n\n"
     "static inline int rb_get(rb_t *r, uint8_t *b) {\n    if (r->head == r->tail) return 0;   /* empty */\n"
     "    *b = r->buf[r->tail]; r->tail = (r->tail + 1) & (RB_SIZE - 1); return 1;\n}",
     "ring buffer fifo uart"),
    ("C", "CRC-16/MODBUS", "c",
     "uint16_t crc16_modbus(const uint8_t *d, size_t n) {\n    uint16_t crc = 0xFFFF;\n"
     "    while (n--) {\n        crc ^= *d++;\n        for (int i = 0; i < 8; i++)\n"
     "            crc = (crc & 1) ? (crc >> 1) ^ 0xA001 : crc >> 1;\n    }\n    return crc;\n}",
     "crc modbus checksum"),
    ("C", "Антидребезг кнопки", "c",
     "bool button_pressed(bool raw) {           /* call every ~5 ms */\n    static uint8_t hist = 0;\n"
     "    hist = (hist << 1) | raw;\n    return hist == 0x7F;                  /* 0111 1111: just became stable 1 */\n}",
     "debounce button"),
    ('Serial', "Термінал до порту (picocom)", 'bash',
     "picocom -b 115200 /dev/<ttyUSB0>\n# exit: Ctrl+A Ctrl+X",
     'picocom serial terminal console'),
    ('Serial', "Термінал до порту (screen)", 'bash',
     "screen /dev/<ttyUSB0> 115200\n# exit: Ctrl+A K",
     'screen serial terminal'),
    ('Serial', "Налаштувати порт і читати", 'bash',
     "stty -F /dev/<ttyUSB0> 115200 raw -echo\ncat /dev/<ttyUSB0>",
     'stty raw baud'),
    ('USB', "Що підключено (VID:PID)", 'bash',
     "lsusb\nls -l /dev/serial/by-id/",
     'lsusb vid pid by-id'),
    ('USB', "CH340 з'являється й зникає", 'bash',
     "sudo apt remove brltty",
     'brltty ch340 ch341 disconnect'),
    ('USB', "Перезавантажити правила udev", 'bash',
     "sudo udevadm control --reload-rules && sudo udevadm trigger",
     'udev rules reload'),
    ('Linux', "Прочитати регістр I2C", 'bash',
     "i2cget -y <bus> <addr> <reg>",
     'i2cget register read'),
    ('Linux', "Записати регістр I2C", 'bash',
     "i2cset -y <bus> <addr> <reg> <value>",
     'i2cset register write'),
    ('Linux', "GPIO через libgpiod", 'bash',
     "gpiodetect\ngpioinfo gpiochip0\ngpioset gpiochip0 <line>=1",
     'gpiod gpioset gpioget libgpiod'),
    ('Linux', "Що займає місце", 'bash',
     "du -sh <dir>/* | sort -h",
     'du disk usage size'),
    ('Linux', "Хто навантажує CPU", 'bash',
     "top -b -n 1 | head -20",
     'top cpu load process'),
    ('RP2040', "Інформація і перезавантаження в BOOTSEL", 'bash',
     "picotool info -a\npicotool reboot -f -u",
     'picotool bootsel pico'),
    ('RP2040', "Прошити UF2 через picotool", 'bash',
     "picotool load -x <firmware.uf2>",
     'picotool uf2 load'),
    ('RP2040', "MicroPython: скопіювати й перезапустити", 'bash',
     "mpremote fs cp <main.py> :main.py\nmpremote reset",
     'mpremote micropython'),
    ('AVR', "Прошити Arduino Uno / Nano", 'bash',
     "avrdude -c arduino -p m328p -P <port> -b 115200 -U flash:w:<firmware.hex>:i",
     'avrdude arduino upload'),
    ('AVR', "Прочитати ф'юзи (USBasp)", 'bash',
     "avrdude -c usbasp -p m328p -U lfuse:r:-:h -U hfuse:r:-:h -U efuse:r:-:h",
     'avrdude fuses usbasp'),
    ('AVR', "Зберегти прошивку з чипа", 'bash',
     "avrdude -c usbasp -p m328p -U flash:r:backup.hex:i",
     'avrdude read backup'),
    ('STM32', "OpenOCD-сервер для GDB", 'bash',
     "openocd -f interface/stlink.cfg -f target/<stm32f1x>.cfg\n# then: arm-none-eabi-gdb fw.elf -ex 'target extended-remote :3333'",
     'openocd gdb server debug'),
    ('STM32', "Адреса → функція й рядок", 'bash',
     "arm-none-eabi-addr2line -f -C -e <fw.elf> <address>",
     'addr2line hardfault pc'),
    ('STM32', "Розмір прошивки за секціями", 'bash',
     "arm-none-eabi-size -A <fw.elf>",
     'size flash ram sections'),
    ('ESP32', "Розшифрувати backtrace", 'bash',
     "xtensa-esp32-elf-addr2line -pfiaC -e <firmware.elf> <addresses>",
     'addr2line backtrace guru meditation'),
    ('ESP32', "Прочитати MAC", 'bash',
     "esptool.py -p <port> read_mac",
     'esptool mac'),
    ('ESP32', "Записати один розділ", 'bash',
     "esptool.py -p <port> -b 921600 write_flash <offset> <spiffs.bin>",
     'esptool partition spiffs littlefs'),
    ('MQTT', "Слухати всі топіки", 'bash',
     "mosquitto_sub -h <broker> -t '#' -v",
     'mosquitto sub subscribe'),
    ('MQTT', "Опублікувати з retain", 'bash',
     "mosquitto_pub -h <broker> -t <topic> -m <payload> -r",
     'mosquitto pub retain'),
    ('MQTT', "Видалити retain-повідомлення", 'bash',
     "mosquitto_pub -h <broker> -t <topic> -n -r",
     'mosquitto retain clear delete'),
    ('Modbus', "Holding-регістри по RTU", 'bash',
     "mbpoll -m rtu -a <slave> -b 9600 -P none -r 1 -c 10 -1 /dev/<ttyUSB0>",
     'mbpoll modbus rtu rs485'),
    ('Modbus', "Регістри по TCP", 'bash',
     "mbpoll -m tcp -a <slave> -r 1 -c 10 -1 <host>",
     'mbpoll modbus tcp 502'),
    ('sigrok', "Знайти логічний аналізатор", 'bash',
     "sigrok-cli --scan",
     'sigrok logic analyzer scan'),
    ('sigrok', "Захопити й декодувати UART", 'bash',
     "sigrok-cli -d fx2lafw --config samplerate=4m --samples 4m -P uart:rx=D0:baudrate=<115200> -A uart=rx-data",
     'sigrok uart decode capture'),
    ('Git', "Компактний лог з гілками", 'bash',
     "git log --oneline --graph --decorate -20",
     'git log graph'),
    ('Docker', "Прибрати невикористане", 'bash',
     "docker system df\ndocker system prune",
     'docker prune cleanup disk'),
    ('Python', "Список Serial-портів", 'python',
     "from serial.tools import list_ports\n\nfor p in list_ports.comports():\n    vidpid = f\"{p.vid:04x}:{p.pid:04x}\" if p.vid else \"\"\n    print(p.device, vidpid, p.description)",
     'pyserial list ports vid pid'),
    ('Python', "Розібрати бінарний пакет (struct)", 'python',
     "import struct\n\n# < little-endian, B uint8, H uint16, f float32\npkt_id, value, temp = struct.unpack(\"<BHf\", data[:7])",
     'struct unpack binary packet'),
    ('Python', "Modbus RTU (pymodbus)", 'python',
     "from pymodbus.client import ModbusSerialClient\n\nc = ModbusSerialClient(port=\"<port>\", baudrate=9600)\nc.connect()\nr = c.read_holding_registers(0, count=2, device_id=1)   # pymodbus < 3.10: slave=1\nprint(r.registers)",
     'pymodbus modbus rtu'),
    ('C', "Бітові макроси", 'c',
     "#define BIT(n)        (1UL << (n))\n#define SET(r, n)     ((r) |= BIT(n))\n#define CLR(r, n)     ((r) &= ~BIT(n))\n#define TST(r, n)     (((r) >> (n)) & 1UL)\n#define MASK(w)       ((1UL << (w)) - 1)\n#define FIELD_SET(r, pos, w, v) ((r) = ((r) & ~(MASK(w) << (pos))) | (((v) & MASK(w)) << (pos)))",
     'bit mask macro register'),
    ('C', "Неблокуюча затримка (millis)", 'c',
     "static uint32_t last;\n\nif (millis() - last >= 1000) {   /* correct across the 49-day wrap */\n    last += 1000;\n    toggle_led();\n}",
     'millis non-blocking timer'),
    ('C', "Експоненційне згладжування", 'c',
     "/* y += (x - y) / 8 — integer low-pass filter, alpha = 1/8 */\nint32_t ema_update(int32_t *y, int32_t x) {\n    *y += (x - *y) / 8;\n    return *y;\n}",
     'ema filter smoothing average'),
    ('C', "CRC-8 Dallas/Maxim (1-Wire)", 'c',
     "uint8_t crc8_maxim(const uint8_t *d, size_t n) {\n    uint8_t crc = 0;\n    while (n--) {\n        crc ^= *d++;\n        for (int i = 0; i < 8; i++)\n            crc = (crc & 1) ? (crc >> 1) ^ 0x8C : crc >> 1;\n    }\n    return crc;\n}",
     'crc8 1-wire ds18b20 maxim'),
    ('C', "Обмеження й перемасштабування", 'c',
     "#define CLAMP(x, lo, hi) ((x) < (lo) ? (lo) : (x) > (hi) ? (hi) : (x))\n\nlong map_range(long x, long in_lo, long in_hi, long out_lo, long out_hi) {\n    return (x - in_lo) * (out_hi - out_lo) / (in_hi - in_lo) + out_lo;\n}",
     'clamp map scale'),
]

SNIPPETS_FILE = "snippets.json"


class Snippet:
    def __init__(self, sid, category, title, lang, code, tags="", builtin=False):
        self.id, self.category, self.title, self.lang, self.code = sid, category, title, lang, code
        self.tags, self.builtin = tags, builtin

    def to_dict(self):
        return {"id": self.id, "category": self.category, "title": self.title, "lang": self.lang,
                "code": self.code, "tags": self.tags}


def builtin_snippets():
    tr = i18n._T
    return [Snippet(f"b{i}", tr(c), tr(t), lang, code, tags, builtin=True)
            for i, (c, t, lang, code, tags) in enumerate(BUILTIN_SNIPPETS)]


def _load_json(name):
    try:
        with open(data_file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save_json(name, data):
    path = data_file(name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def user_snippets():
    return [Snippet(d.get("id") or uuid.uuid4().hex[:8], d.get("category", ""), d.get("title", ""),
                    d.get("lang", "bash"), d.get("code", ""), d.get("tags", "")) for d in _load_json(SNIPPETS_FILE)]


def save_user_snippets(items):
    _save_json(SNIPPETS_FILE, [s.to_dict() for s in items if not s.builtin])


def new_snippet(category="", title="", lang="bash", code=""):
    return Snippet(uuid.uuid4().hex[:8], category, title, lang, code)


def placeholders(code):
    """Місця для заміни: <port>, <host> … (не плутати з <<'EOF' і перенаправленнями)."""
    return list(dict.fromkeys(re.findall(r"(?<![<\w])<([A-Za-z][\w.\-/ ]{0,30})>(?!>)", code)))


def fill(code, values):
    for k, v in values.items():
        if v:
            code = code.replace(f"<{k}>", v)
    return code


# ------------------------------------------------------------------ нотатки
NOTES_FILE = "notes.json"


MY_PREFIX = "my:"          # id власних статей у довіднику: my:<id нотатки>


class Note:
    """Нотатка; з article=True вона ще й стаття в довіднику (категорія, теги, опис — як у вбудованих)."""

    def __init__(self, nid, title, text, updated=0, article=False, category="", tags="", summary=""):
        self.id, self.title, self.text, self.updated = nid, title, text, updated
        self.article, self.category, self.tags, self.summary = article, category, tags, summary

    def to_dict(self):
        d = {"id": self.id, "title": self.title, "text": self.text, "updated": self.updated}
        if self.article or self.category or self.tags or self.summary:
            d.update(article=self.article, category=self.category, tags=self.tags, summary=self.summary)
        return d


def load_notes():
    return [Note(d.get("id") or uuid.uuid4().hex[:8], d.get("title", ""), d.get("text", ""), d.get("updated", 0),
                 bool(d.get("article")), d.get("category", ""), d.get("tags", ""), d.get("summary", ""))
            for d in _load_json(NOTES_FILE)]


def own_category():
    return _T("Мої статті")


def note_articles(notes):
    """Нотатки, позначені як статті → Article (id з префіксом my:)."""
    out = []
    for n in notes:
        if not n.article:
            continue
        a = Article(MY_PREFIX + n.id, n.title.strip() or _T("(без назви)"), n.category.strip() or own_category(),
                    n.tags.replace(",", " ").split(), n.text, n.summary.strip())
        a.own = True
        out.append(a)
    return out


def article_template():
    return _T("""<!-- Підказка: ## розділи, таблиці | A | B |, ```bash код```, > [!TIP] порада, [посилання](article:05-esp32). -->
<!-- Вставки: :::calc div (калькулятор), :::pinout esp32-devkit | pico | bluepill | arduino-nano | rpi-40, :::wizard flash | i2c | serial | ssh -->
Коротко: про що ця стаття і для якої плати.

## Підключення

| Пін плати | Куди |
|---|---|
| 3V3 | VCC модуля |
| GND | GND |

## Команди

```bash
ls /dev/ttyUSB*
```

> [!TIP]
> Що варто пам'ятати наступного разу.
""")


def save_notes(notes):
    _save_json(NOTES_FILE, [n.to_dict() for n in notes])


def new_note(title="", text=""):
    return Note(uuid.uuid4().hex[:8], title, text, time.time())


# ------------------------------------------------------------------ стан читання
STATE_FILE = "reference_state.json"


def load_state():
    """Обране, нещодавно відкриті статті, масштаб шрифту, вигляд панелей і дерева."""
    try:
        with open(data_file(STATE_FILE), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    st = {"favorites": [x for x in d.get("favorites", []) if isinstance(x, str)],
          "recent": [x for x in d.get("recent", []) if isinstance(x, str)][:8],
          "zoom": d.get("zoom", 1) if isinstance(d.get("zoom", 1), int) else 1}
    for key in ("calc_panel", "outline"):            # панелі праворуч від статті: показані чи сховані
        if isinstance(d.get(key), bool):
            st[key] = d[key]
    if isinstance(d.get("open_cats"), list):          # розгорнуті категорії в дереві статей
        st["open_cats"] = [x for x in d["open_cats"] if isinstance(x, str)]
    return st


def save_state(state):
    _save_json(STATE_FILE, state)


# ------------------------------------------------------------------ пошук
def tokens(query):
    return [t for t in re.split(r"\s+", (query or "").lower().strip()) if t]


def score(query, title, text="", extra=""):
    """0 — не підходить; більше — краще. Усі слова запиту мають знайтися (у назві важать більше)."""
    toks = tokens(query)
    if not toks:
        return 1
    title, text, extra = title.lower(), text.lower(), extra.lower()
    total = 0
    for t in toks:
        if t in title:
            total += 10 + (5 if title.startswith(t) else 0)
        elif t in extra:
            total += 6
        elif t in text:
            total += 1 + min(text.count(t), 5)
        else:
            return 0
    return total


def search(query, articles, snippets, notes):
    """Список (score, kind, item) по спаданню, kind: article|snippet|note."""
    res = []
    for a in articles:
        s = score(query, a.title, a.body, a.category + " " + " ".join(a.tags) + " " + a.summary)
        if s:
            res.append((s, "article", a))
    for sn in snippets:
        s = score(query, sn.title, sn.code, sn.category + " " + sn.tags)
        if s:
            res.append((s, "snippet", sn))
    for n in notes:
        s = score(query, n.title, n.text)
        if s:
            res.append((s, "note", n))
    res.sort(key=lambda r: -r[0])
    return res
