"""Прошивка Luckfox Pico (SPI NAND / eMMC) офіційним upgrade_tool від Rockchip: перевірка образу, завантаження
утиліти з wiki Luckfox, розбір прогресу. Сама утиліта закрита й є лише для Linux x86_64 (на Windows — SocToolKit)."""
from core.i18n import _T, _TF
import os
import platform
import re
import shutil
import stat
import struct
import time
import urllib.request
import zipfile

from core.app_paths import data_dir

UPGRADE_TOOL_URL = "https://wiki.luckfox.com/assets/files/upgrade_tool_v2.17-bfd48dcdba9fd8013872ca2abff19a8d.zip"
SOCTOOLKIT_URL = "https://files.luckfox.com/wiki/Luckfox-Pico/Software/SocToolKit_v1.98_20240705_01_win.zip"
DRIVER_URL = "https://github.com/LuckfoxTECH/luckfox-aura-docs/releases/tag/v0.0.1"
FLASH_DOC = "https://wiki.luckfox.com/Luckfox-Pico-Plus-Mini/Flash-image"


def supported():
    return platform.system() == "Linux" and platform.machine() in ("x86_64", "AMD64")


def tools_dir():
    d = os.path.join(data_dir(), "tools", "upgrade_tool")
    os.makedirs(d, exist_ok=True)
    return d


def find_upgrade_tool(configured=""):
    for p in (configured, os.path.join(tools_dir(), "upgrade_tool"), shutil.which("upgrade_tool") or ""):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return ""


def download_upgrade_tool(progress=None, url=UPGRADE_TOOL_URL):
    """Завантажити офіційний архів із wiki Luckfox і розпакувати upgrade_tool + config.ini. → шлях до утиліти."""
    dest = tools_dir()
    tmp = os.path.join(dest, "download.zip")
    req = urllib.request.Request(url, headers={"User-Agent": "dev-toolkit"})
    with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(64 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(int(got * 100 / total))
    out = ""
    with zipfile.ZipFile(tmp) as z:
        for info in z.infolist():
            base = os.path.basename(info.filename)
            if base in ("upgrade_tool", "config.ini", "revision.txt") and not info.is_dir():
                target = os.path.join(dest, base)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if base == "upgrade_tool":
                    os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    out = target
    os.remove(tmp)
    if not out:
        raise RuntimeError(_T("В архіві немає upgrade_tool"))
    if not os.path.exists(os.path.join(dest, "config.ini")):
        open(os.path.join(dest, "config.ini"), "w").close()
    return out


# ------------------------------------------------------------------ образи
BOARD_TOKENS = [("pro_max", ("Luckfox Pico Pro", "Luckfox Pico Max")), ("ultra", ("Luckfox Pico Ultra",)),
                ("mini_b", ("Luckfox Pico Mini B",)), ("mini_a", ("Luckfox Pico Mini A",)),
                ("mini", ("Luckfox Pico Mini A", "Luckfox Pico Mini B")), ("plus", ("Luckfox Pico Plus",)),
                ("zero", ("Luckfox Pico Zero",)), ("webbee", ("Luckfox Pico WebBee",)), ("pi", ("Luckfox Pico Pi",))]


def image_board(name):
    """З назви архіву/папки (Luckfox_Pico_Mini_B_Flash_250313) → (токен, [моделі], носій)."""
    n = re.sub(r"[^a-z0-9]+", "_", name.lower())
    media = "sd" if ("microsd" in n or "_sd_" in f"_{n}_" or "tf" in n.split("_")) else \
        "emmc" if "emmc" in n else "flash" if ("flash" in n or "spi_nand" in n or "nand" in n) else ""
    for tok, models in BOARD_TOKENS:
        if f"_{tok}_" in f"_{n}_" or (tok == "pro_max" and ("_pro_" in f"_{n}_" or "_max_" in f"_{n}_")):
            return tok, list(models), media
    if "luckfox_pico" in n:
        return "pico", ["Luckfox Pico"], media
    return "", [], media


def image_date(name):
    m = re.search(r"(?<!\d)(2\d)(0[1-9]|1[0-2])([0-3]\d)(?!\d)", name)
    return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def read_rkfw(path):
    """Заголовок update.img (RKFW): {'ok', 'size', 'date', 'chip'}."""
    info = {"ok": False, "size": 0, "date": "", "chip": ""}
    try:
        info["size"] = os.path.getsize(path)
        with open(path, "rb") as f:
            h = f.read(64)
    except OSError:
        return info
    if h[:4] != b"RKFW":
        return info
    info["ok"] = True
    try:
        year, mon, day, hh, mm = struct.unpack_from("<HBBBB", h, 14)
        if 2015 <= year <= 2100 and 1 <= mon <= 12 and 1 <= day <= 31:
            info["date"] = f"{year:04d}-{mon:02d}-{day:02d} {hh:02d}:{mm:02d}"
        chip = h[21:25]
        info["chip"] = "".join(chr(c) for c in reversed(chip) if 32 < c < 127) or chip.hex()
    except struct.error:
        pass
    return info


def find_update_img(path):
    """Шлях до update.img у файлі/папці або None."""
    if os.path.isfile(path):
        return path if path.lower().endswith(".img") else None
    best = None
    for root, _dirs, files in os.walk(path):
        for f in files:
            if f.lower() == "update.img":
                return os.path.join(root, f)
            if f.lower().endswith(".img") and best is None:
                p = os.path.join(root, f)
                if read_rkfw(p)["ok"]:
                    best = p
    return best


def extract_zip(zpath, progress=None):
    """Розпакувати архів образу в каталог даних програми (поряд — не в Завантаження). → папка."""
    name = os.path.splitext(os.path.basename(zpath))[0]
    dest = os.path.join(data_dir(), "luckfox_images", re.sub(r"[^\w.-]+", "_", name))
    stamp = os.path.join(dest, ".edt_done")
    if os.path.exists(stamp) and os.path.getmtime(stamp) >= os.path.getmtime(zpath):
        return dest
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    with zipfile.ZipFile(zpath) as z:
        items = []
        for i in z.infolist():
            target = os.path.realpath(os.path.join(dest, i.filename))
            if not i.is_dir() and target.startswith(root + os.sep):   # шляхи з ../ — пропускаємо
                items.append((i, target))
        total = sum(i.file_size for i, _t in items) or 1
        done = 0
        for i, target in items:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(i) as src, open(target, "wb") as dst:
                while True:
                    b = src.read(1 << 20)
                    if not b:
                        break
                    dst.write(b)
                    done += len(b)
                    if progress:
                        progress(int(done * 100 / total))
    with open(stamp, "w") as f:
        f.write(str(time.time()))
    if progress:
        progress(100)
    return dest


def check_image(path, board_model=""):
    """→ (update.img або None, [(рівень, текст)])."""
    notes = []
    name = os.path.basename(path.rstrip("/\\"))
    tok, models, media = image_board(name)
    img = find_update_img(path) if not zipfile.is_zipfile(path) else None
    if img is None and not zipfile.is_zipfile(path):
        notes.append(("err", _T("Не знайдено update.img. Для SPI NAND / eMMC потрібен архів «…_Flash_…» або «…_eMMC_…».")))
    if media == "sd":
        notes.append(("err", _T("Це образ для microSD-картки, а не для вбудованої пам'яті. Запишіть його на картку "
                                "(balenaEtcher, dd) або виберіть образ «…_Flash_…».")))
    if board_model and models and not any(board_model.startswith(m) for m in models):
        notes.append(("err", _TF('Образ для {0}, а підключена плата — {1}.', ', '.join(models), board_model)))
    d = image_date(name)
    if d:
        notes.append(("info", _TF('Дата збірки за назвою: {0}', d)))
    if img:
        h = read_rkfw(img)
        if not h["ok"]:
            notes.append(("err", _TF('{0} — не образ Rockchip (немає підпису RKFW).', os.path.basename(img))))
        else:
            notes.append(("ok", _TF('{0}: {1:.1f} МБ{2}', os.path.basename(img), h['size'] / 1048576,
                                    f", {h['date']}" if h["date"] else "")))
    return img, notes


# ------------------------------------------------------------------ вивід upgrade_tool
PCT = re.compile(r"\((\d{1,3})%\)")
PROMPT = re.compile(r"(Rescan press <R>|Select input DevNo|press <Q>)", re.I)
FAIL = re.compile(r"(Fail|failed|ERROR|Error:|not match|No found)", re.I)
DEV_LINE = re.compile(r"DevNo=(\d+)\s+Vid=0x([0-9a-f]+),Pid=0x([0-9a-f]+),LocationID=([0-9a-f]+)\s+Mode=(\w+)"
                      r"(?:\s+SerialNo=(\S*))?", re.I)


def parse_devices(text):
    """Вивід `upgrade_tool ld` → [{'no', 'vid', 'pid', 'loc', 'mode', 'serial'}]."""
    out = []
    for m in DEV_LINE.finditer(text):
        out.append({"no": int(m.group(1)), "vid": int(m.group(2), 16), "pid": int(m.group(3), 16),
                    "loc": m.group(4), "mode": m.group(5), "serial": m.group(6) or ""})
    return out


class ProgressParser:
    """Рядки upgrade_tool uf → етап, відсоток, помилки. Етапи: boot → firmware → done."""

    STAGES = [("Loading firmware", _T("Читання образу")), ("Check Chip", _T("Перевірка чипа")),
              ("Download Boot Start", _T("Завантажувач у RAM")), ("Wait For", _T("Очікування плати")),
              ("Download Firmware Start", _T("Запис у пам'ять")), ("Download Image", _T("Запис у пам'ять")),
              ("Check Image", _T("Перевірка запису")), ("Download Firmware Success", _T("Готово")),
              ("Reset Device", _T("Перезапуск плати"))]

    def __init__(self):
        self.stage = ""
        self.percent = 0
        self.errors = []
        self.success = False
        self.prompt = False

    def feed(self, text):
        changed = False
        for line in re.split(r"[\r\n]+", text):
            line = line.strip()
            if not line:
                continue
            for key, title in self.STAGES:
                if key.lower() in line.lower() and self.stage != title:
                    self.stage, changed = title, True
            m = PCT.search(line)
            if m:
                self.percent = min(100, int(m.group(1)))
                changed = True
            if "Download Firmware Success" in line or "Upgrade firmware ok" in line:
                self.success = True
            if PROMPT.search(line):
                self.prompt = True
            if FAIL.search(line) and "Success" not in line:
                self.errors.append(line)
        return changed


def explain(errors):
    t = " ".join(errors)
    if re.search(r"No found (any )?rockusb|Fail to find specific rockusb", t, re.I):
        return _T("Плата не в режимі прошивки. Затисніть BOOT і підключіть USB (або «Перевести в режим прошивки»).")
    if "not match" in t:
        return _T("Образ для іншого чипа (RV1103 / RV1106). Виберіть образ саме для вашої плати.")
    if re.search(r"claim interface|LIBUSB_ERROR_ACCESS|errno 13|Permission", t, re.I):
        return _T("Немає доступу до USB-пристрою: встановіть правило udev для Rockchip або запустіть від root.")
    if "partition too small" in t:
        return _T("Образ більший за пам'ять плати — він для іншої моделі.")
    return ""
