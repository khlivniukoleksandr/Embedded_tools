"""Профілі проєктів прошивки: система збірки, команди, артефакти (ELF/BIN), порт і швидкість монітора.
Без Qt — логіку можна тестувати окремо."""
from core.i18n import _T, _TF
import glob
import json
import os
import re
import shlex
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field

from core.app_paths import data_file

SYSTEMS = {
    "pio": "PlatformIO",
    "idf": "ESP-IDF (idf.py)",
    "cmake": "CMake",
    "make": "Make",
    "custom": _T("Своя команда"),
}
FLASH_MODES = {
    "tool": _T("Командою системи збірки (pio upload / idf.py flash)"),
    "page": _T("Через сторінку ESP32 / STM32 цієї програми"),
    "custom": _T("Своєю командою"),
    "none": _T("Не прошивати"),
}
FAMILIES = {"esp32": "ESP32 / ESP8266", "stm32": "STM32", "other": _T("Інше")}


@dataclass
class Project:
    name: str
    folder: str
    system: str = "custom"
    env: str = ""                 # PlatformIO env або build-тип CMake
    build_cmd: str = ""
    clean_cmd: str = ""
    flash_mode: str = "tool"
    flash_cmd: str = ""
    family: str = "esp32"
    port: str = ""
    baud: int = 115200
    monitor_after: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    last_build: float = 0.0
    last_ok: bool | None = None


# ------------------------------ збереження ------------------------------
def store_path():
    return data_file("projects.json")


def load_projects():
    try:
        with open(store_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    known = set(Project.__dataclass_fields__)
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and r.get("folder"):
            out.append(Project(**{k: v for k, v in r.items() if k in known}))
    return out


def save_projects(projects):
    tmp = store_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump([asdict(p) for p in projects], f, ensure_ascii=False, indent=2)
    os.replace(tmp, store_path())


# ------------------------------ визначення ------------------------------
def _read(path, limit=200_000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def detect_system(folder):
    """→ (system, family, підказка)."""
    if os.path.isfile(os.path.join(folder, "platformio.ini")):
        ini = _read(os.path.join(folder, "platformio.ini")).lower()
        fam = "esp32" if "espressif" in ini else "stm32" if "ststm32" in ini else "other"
        return "pio", fam, _T("Знайдено platformio.ini")
    cm = os.path.join(folder, "CMakeLists.txt")
    if os.path.isfile(cm):
        txt = _read(cm)
        if "project.cmake" in txt and ("IDF_PATH" in txt or "idf" in txt.lower()):
            return "idf", "esp32", _T("CMakeLists.txt підключає ESP-IDF")
        fam = "stm32" if re.search(r"stm32|cortex-m|arm-none-eabi", txt, re.I) else "other"
        return "cmake", fam, _T("Знайдено CMakeLists.txt")
    for mk in ("Makefile", "makefile", "GNUmakefile"):
        if os.path.isfile(os.path.join(folder, mk)):
            txt = _read(os.path.join(folder, mk))
            fam = "stm32" if re.search(r"stm32|arm-none-eabi", txt, re.I) else "other"
            return "make", fam, _TF('Знайдено {0}', mk)
    return "custom", "other", _T("Систему збірки не розпізнано — вкажіть команду вручну")


def pio_envs(folder):
    txt = _read(os.path.join(folder, "platformio.ini"))
    return re.findall(r"^\s*\[env:([^\]]+)\]", txt, re.M)


def find_tool(*names):
    extra = [os.path.expanduser("~/.platformio/penv/bin"), os.path.expanduser("~/.local/bin")]
    for n in names:
        p = shutil.which(n)
        if p:
            return p
        for d in extra:
            cand = os.path.join(d, n)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return None


def idf_path():
    for p in (os.environ.get("IDF_PATH"), os.path.expanduser("~/esp/esp-idf"), os.path.expanduser("~/esp-idf")):
        if p and os.path.isfile(os.path.join(p, "export.sh")):
            return p
    return None


def tool_status(system):
    """→ (ok, текст) — чи є потрібний інструмент."""
    if system == "pio":
        p = find_tool("pio", "platformio")
        return (True, p) if p else (False, _T("PlatformIO не знайдено: pip install platformio"))
    if system == "idf":
        p = idf_path()
        return (True, p) if p else (False, _T("ESP-IDF не знайдено (IDF_PATH або ~/esp/esp-idf)"))
    if system == "cmake":
        p = find_tool("cmake")
        return (True, p) if p else (False, _T("cmake не встановлено: sudo apt install cmake"))
    if system == "make":
        p = find_tool("make")
        return (True, p) if p else (False, _T("make не встановлено: sudo apt install build-essential"))
    return True, ""


def _q(s):
    return shlex.quote(str(s))


def default_commands(p):
    """→ (build, clean, flash) для системи проєкту. {port} і {baud} підставляються під час запуску."""
    jobs = max(1, os.cpu_count() or 1)
    if p.system == "pio":
        pio = _q(find_tool("pio", "platformio") or "pio")
        env = f" -e {_q(p.env)}" if p.env else ""
        return (f"{pio} run{env}", f"{pio} run{env} -t clean", f"{pio} run{env} -t upload --upload-port {{port}}")
    if p.system == "idf":
        exp = f"source {_q(os.path.join(idf_path() or '$IDF_PATH', 'export.sh'))} >/dev/null && "
        return (exp + "idf.py build", exp + "idf.py fullclean", exp + "idf.py -p {port} -b 460800 flash")
    if p.system == "cmake":
        bt = f" -DCMAKE_BUILD_TYPE={_q(p.env)}" if p.env else ""
        return (f"cmake -S . -B build{bt} && cmake --build build -j{jobs}", "cmake --build build --target clean", "")
    if p.system == "make":
        return (f"make -j{jobs}", "make clean", "")
    return ("", "", "")


def commands(p):
    b, c, f = default_commands(p)
    return (p.build_cmd or b, p.clean_cmd or c, p.flash_cmd if p.flash_mode == "custom" else f)


def fill(cmd, p):
    return cmd.replace("{port}", _q(p.port or "")).replace("{baud}", str(p.baud))


# ------------------------------ артефакти ------------------------------
def _newest(paths):
    paths = [x for x in paths if os.path.isfile(x)]
    return max(paths, key=os.path.getmtime) if paths else ""


def artifacts(p):
    """→ dict(elf=…, bin=…, hex=…, flash_dir=…) — що вдалося знайти після збірки."""
    f = p.folder
    out = {"elf": "", "bin": "", "hex": "", "flash_dir": ""}
    if p.system == "pio":
        base = os.path.join(f, ".pio", "build")
        envs = [p.env] if p.env else sorted(os.listdir(base)) if os.path.isdir(base) else []
        dirs = [os.path.join(base, e) for e in envs if os.path.isdir(os.path.join(base, e))]
        if dirs:
            d = max(dirs, key=os.path.getmtime)
            out.update(elf=_newest(glob.glob(os.path.join(d, "*.elf"))), bin=_newest(glob.glob(os.path.join(d, "*.bin"))),
                       hex=_newest(glob.glob(os.path.join(d, "*.hex"))), flash_dir=d)
        return out
    if p.system == "idf":
        d = os.path.join(f, "build")
        try:
            with open(os.path.join(d, "project_description.json"), encoding="utf-8") as fh:
                desc = json.load(fh)
            elf = desc.get("app_elf", "")
            out["elf"] = elf if os.path.isabs(elf) else os.path.join(d, elf)
            out["bin"] = os.path.join(d, desc.get("app_bin", "")) if desc.get("app_bin") else ""
        except (OSError, ValueError):
            out["elf"] = _newest(glob.glob(os.path.join(d, "*.elf")))
        out["flash_dir"] = d if os.path.isdir(d) else ""
        return out
    cands = []
    for pat in ("build/*.elf", "build/*/*.elf", "*.elf", "Debug/*.elf", "Release/*.elf", "out/*.elf", "bin/*.elf"):
        cands += glob.glob(os.path.join(f, pat))
    elf = _newest(cands)
    out["elf"] = elf
    if elf:
        stem = os.path.splitext(elf)[0]
        out["bin"] = stem + ".bin" if os.path.isfile(stem + ".bin") else ""
        out["hex"] = stem + ".hex" if os.path.isfile(stem + ".hex") else ""
        out["flash_dir"] = os.path.dirname(elf)
    return out


def flash_target(p, art):
    """Що передати сторінці прошивки: для ESP32 — папку збірки (flasher_args.json), для STM32 — hex/bin/elf."""
    if p.family == "esp32":
        return art.get("flash_dir") or art.get("bin")
    return art.get("hex") or art.get("bin") or art.get("elf")


# ------------------------------ діагностика компілятора ------------------------------
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
DIAG_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\s][^:]*?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
                     r"(?P<sev>fatal error|error|warning|note|Error|Warning)\s*:\s*(?P<msg>.*)$")
LINKER_RE = re.compile(r"(undefined reference to|multiple definition of|region `?\S+'? overflowed|"
                       r"will not fit in region|ld returned \d+ exit status)")


@dataclass
class Diag:
    severity: str     # error / warning / note
    file: str
    line: int
    col: int
    message: str


def strip_ansi(s):
    return ANSI_RE.sub("", s)


def parse_diag(line, cwd=""):
    s = strip_ansi(line).rstrip()
    m = DIAG_RE.match(s)
    if m:
        sev = m.group("sev").lower().replace("fatal error", "error")
        path = m.group("file").strip()
        if cwd and not os.path.isabs(path):
            path = os.path.normpath(os.path.join(cwd, path))
        return Diag(sev, path, int(m.group("line")), int(m.group("col") or 0), m.group("msg").strip())
    if LINKER_RE.search(s):
        return Diag("error", "", 0, 0, s.strip())
    return None


def line_kind(line):
    s = strip_ansi(line).lower()
    if re.search(r"\berror\b|fatal|failed|undefined reference|overflowed|will not fit", s):
        return "err"
    if re.search(r"\bwarning\b", s):
        return "warn"
    if re.search(r"success|\bok\b|done|built target|linking .*elf|hash of data verified", s):
        return "ok"
    return "rx"


def editor_command(path, line, col=0):
    """Команда, що відкриває файл на потрібному рядку в першому знайденому редакторі."""
    for exe, args in (("code", ["-g", f"{path}:{line}:{col or 1}"]), ("codium", ["-g", f"{path}:{line}:{col or 1}"]),
                      ("clion", ["--line", str(line), path]), ("subl", [f"{path}:{line}:{col or 1}"]),
                      ("kate", ["-l", str(line), path]), ("gedit", [f"+{line}", path])):
        found = shutil.which(exe)
        if found:
            return [found, *args]
    if os.name == "nt":
        return ["cmd", "/c", "start", "", path]
    opener = shutil.which("xdg-open") or shutil.which("open")
    return [opener, path] if opener else []


# ------------------------------ знімки розміру ------------------------------
def snapshot_dir(p):
    d = data_file(os.path.join("build_snapshots", p.id))
    os.makedirs(d, exist_ok=True)
    return d


def keep_snapshot(p, elf):
    """Зберегти ELF як «попередню збірку». → шлях до попереднього знімка (або '' якщо його не було)."""
    d = snapshot_dir(p)
    prev = os.path.join(d, "previous.elf")
    last = os.path.join(d, "last.elf")
    if os.path.isfile(last):
        os.replace(last, prev)
    shutil.copy2(elf, last)
    return prev if os.path.isfile(prev) else ""


def stamp():
    return time.time()
