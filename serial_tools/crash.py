"""Розшифровка падінь прошивки з логу Serial-монітора.

• Детектор: знаходить у потоці рядків блоки падінь ESP32 (Guru Meditation, abort, stack overflow, watchdog,
  Backtrace), ESP8266 (Exception / >>>stack>>>), RISC-V ESP32-C3/C6 (MEPC/RA + Stack memory), Cortex-M
  (HardFault і подібні; адреси PC/LR, які друкує ваш обробник).
• Символізатор: адреса → функція, файл:рядок за ELF-файлом прошивки.
  Спершу шукає addr2line з тулчейну (ESP-IDF, PlatformIO, Arduino, STM32CubeIDE, PATH) — він швидкий і знає inline-функції;
  якщо немає — розбирає DWARF сам (pyelftools), тож працює і без встановлених тулчейнів.
"""
from core.i18n import _T, _TF
import bisect
import glob
import os
import re
import shutil
import struct
import subprocess
import threading
import time

ADDR_RE = re.compile(r"0x([0-9a-fA-F]{8})\b")
PAIR_RE = re.compile(r"0x([0-9a-fA-F]{8}):0x[0-9a-fA-F]{8}")

START_PATTERNS = [
    (re.compile(r"Guru Meditation Error:.*?panic'ed \(([^)]+)\)"), None),
    (re.compile(r"Guru Meditation Error"), "Guru Meditation"),
    (re.compile(r"abort\(\) was called at PC (0x[0-9a-fA-F]+)"), "abort()"),
    (re.compile(r"assert(?:ion)? failed:?\s*(.*)", re.I), "assert"),
    (re.compile(r"\*\*\*ERROR\*\*\* A stack overflow in task (\S+)"), "Stack overflow"),
    (re.compile(r"Stack canary watchpoint triggered \((\S+)\)"), "Stack canary"),
    (re.compile(r"CORRUPT HEAP"), "CORRUPT HEAP"),
    (re.compile(r"Task watchdog got triggered"), "Task watchdog"),
    (re.compile(r"Interrupt wdt timeout"), "Interrupt watchdog"),
    (re.compile(r"^\s*Backtrace:\s*0x"), "Backtrace"),
    (re.compile(r"Exception \((\d+)\):"), "ESP8266 Exception"),
    (re.compile(r">>>stack>>>"), "ESP8266 stack dump"),
    (re.compile(r"\b(HardFault|MemManage|BusFault|UsageFault)\b"), None),
    (re.compile(r"Brownout detector was triggered"), "Brownout"),
]
_START_ANY = re.compile("|".join(f"(?:{rx.pattern})" for rx, _ in START_PATTERNS), re.I)    # грубий фільтр
END_PATTERNS = re.compile(r"Rebooting\.\.\.|^ets [A-Z][a-z]{2}|^rst:0x|ESP-ROM:|<<<stack<<<|ELF file SHA256|"
                          r"CPU halted|Entering gdb stub")

REASONS = {
    "LoadProhibited": _T("Читання з недозволеної адреси (найчастіше NULL-покажчик або звільнена пам'ять). Див. EXCVADDR."),
    "StoreProhibited": _T("Запис за недозволеною адресою (NULL-покажчик, вихід за межі масиву). Див. EXCVADDR."),
    "InstrFetchProhibited": _T("Перехід на невалідну адресу коду (зіпсований покажчик на функцію, переповнення стеку)."),
    "IllegalInstruction": _T("Невалідна інструкція — пошкоджений стек/покажчик на функцію або код не у флеші."),
    "IntegerDivideByZero": _T("Ділення на нуль."),
    "LoadStoreAlignment": _T("Невирівняний доступ до пам'яті (наприклад, uint32 за непарною адресою у IRAM)."),
    "LoadStoreError": _T("Байтовий доступ до IRAM/IROM — масив розміщено не в тій пам'яті."),
    "Unhandled debug exception": _T("Спрацював watchpoint: найчастіше переповнення стеку задачі (Stack canary)."),
    "Double exception": _T("Збій під час обробки іншого збою — майже завжди переповнення стеку."),
    "Cache disabled but cached memory region accessed": _T("Переривання/функція не в IRAM звернулась до флешу під час запису у флеш. "
                                                        "Позначте обробник IRAM_ATTR."),
    "Interrupt wdt timeout on CPU0": _T("Переривання або критична секція виконувались занадто довго (обробник ISR, portENTER_CRITICAL)."),
    "Interrupt wdt timeout on CPU1": _T("Переривання або критична секція виконувались занадто довго."),
    "Load access fault": _T("RISC-V: читання за невалідною адресою (NULL-покажчик). Див. MTVAL."),
    "Store access fault": _T("RISC-V: запис за невалідною адресою. Див. MTVAL."),
    "Illegal instruction": _T("RISC-V: невалідна інструкція — пошкоджений стек або покажчик на функцію."),
    "Instruction access fault": _T("RISC-V: перехід на невалідну адресу коду."),
    "Breakpoint": _T("Спрацювала точка зупинки / assert / abort()."),
    "abort()": _T("Програма викликала abort(): assert, ESP_ERROR_CHECK з помилкою, виняток C++ без catch, std::bad_alloc."),
    "assert": _T("Не виконалась перевірка assert()."),
    "Stack overflow": _T("Переповнення стеку задачі FreeRTOS — збільште розмір стеку в xTaskCreate або зменшіть локальні масиви."),
    "Stack canary": _T("Переповнення стеку задачі — збільште стек (для loop() в Arduino: SET_LOOP_TASK_STACK_SIZE)."),
    "CORRUPT HEAP": _T("Пошкоджена купа: запис за межі malloc-буфера, подвійний free, використання після free."),
    "Task watchdog": _T("Задача довго не віддавала процесор (нескінченний цикл без delay/vTaskDelay, блокування)."),
    "Interrupt watchdog": _T("Переривання або критична секція тривали надто довго."),
    "Brownout": _T("Просіла напруга живлення: слабкий USB/кабель, пікові струми Wi-Fi. Додайте конденсатор 100–470 мкФ."),
    "HardFault": _T("Cortex-M HardFault: NULL-покажчик, невирівняний доступ, переповнення стеку або ескалація іншої помилки."),
    "MemManage": _T("Cortex-M: порушення захисту пам'яті (MPU) або виконання з забороненої області."),
    "BusFault": _T("Cortex-M: доступ до неіснуючої адреси/периферії (вимкнений тактинг периферії, невалідний покажчик)."),
    "UsageFault": _T("Cortex-M: невалідна інструкція, ділення на нуль (якщо увімкнено), невирівняний доступ."),
    "ESP8266 Exception": _T("ESP8266: виняток CPU (номер див. нижче)."),
}
ESP8266_EXC = {0: "IllegalInstruction", 2: "InstructionFetchError", 3: "LoadStoreError", 6: "IntegerDivideByZero",
               9: "LoadStoreAlignment", 28: _T("LoadProhibited (NULL-покажчик)"), 29: _T("StoreProhibited (NULL-покажчик)")}

# мітки регістрів, які вказують на місце збою / адресу повернення
PC_LABELS = re.compile(r"\b(PC|MEPC|epc1|pc|abort\(\) was called at PC)\s*[:=]?\s*$")
RET_LABELS = re.compile(r"\b(RA|A0|LR|lr)\s*[:=]?\s*$")
DATA_LABELS = re.compile(r"\b(EXCVADDR|MTVAL|excvaddr|BFAR|MMFAR|SP|sp|PS|A1|SAR|EXCCAUSE|MSTATUS|MTVEC|MCAUSE|"
                         r"MHARTID|GP|TP|S0/FP|LBEG|LEND|LCOUNT|CFSR|HFSR|xPSR|PSR|depc|epc2|epc3|excvaddr)\s*[:=]?\s*$")


class CrashReport:
    def __init__(self, ts, reason, first_line):
        self.ts = ts
        self.reason = reason
        self.lines = [first_line]
        self.last_ts = ts
        self.frames = []        # [{addr, kind, func, file, line, inlined}]
        self.excvaddr = None
        self.decoded = False
        self.note = ""

    @property
    def text(self):
        return "\n".join(self.lines)

    def explanation(self):
        r = self.reason or ""
        for k, v in REASONS.items():
            if k.lower() in r.lower():
                return v
        return ""


class CrashDetector:
    """Збирає рядки, що належать одному падінню. feed() повертає завершений звіт (або None)."""

    def __init__(self):
        self.cur = None

    def feed(self, ts, line):
        done = None
        reason = self._start(line)
        if self.cur is None:
            if reason is not None:
                self.cur = CrashReport(ts, reason, line)
            return None
        # уже збираємо
        if END_PATTERNS.search(line):
            self.cur.lines.append(line)
            done, self.cur = self.cur, None
            return done
        if reason is not None and reason not in ("Backtrace", "Guru Meditation") and len(self.cur.lines) > 3 \
                and not self.cur.reason.startswith(reason):
            # нове падіння — закриваємо попереднє
            done = self.cur
            self.cur = CrashReport(ts, reason, line)
            return done
        if reason and self.cur.reason in ("Backtrace", "ESP8266 stack dump") and reason not in ("Backtrace",):
            self.cur.reason = reason
        self.cur.lines.append(line)
        self.cur.last_ts = ts
        if len(self.cur.lines) > 120:
            done, self.cur = self.cur, None
        return done

    def idle(self, now):
        if self.cur and now - self.cur.last_ts > 1.2:
            done, self.cur = self.cur, None
            return done
        return None

    @staticmethod
    def _start(line):
        if not _START_ANY.search(line):        # один пошук замість ~15 на кожен звичайний рядок логу
            return None
        for rx, name in START_PATTERNS:
            m = rx.search(line)
            if m:
                if name is None:
                    return m.group(1)
                if name == "ESP8266 Exception":
                    n = int(m.group(1))
                    return f"ESP8266 Exception {n}: {ESP8266_EXC.get(n, '?')}"
                if name in ("Stack overflow", "Stack canary") and m.groups():
                    return _TF('{0} (задача {1})', name, m.group(1))
                return name
        return None


def extract_addresses(report, machine=None):
    """→ [(addr, kind)] у порядку важливості: pc, backtrace, ret, stack. Дані (EXCVADDR, SP) пропускаються."""
    out = []
    seen = {}
    rank = {"pc": 0, "bt": 1, "ret": 2, "other": 3, "stack": 4}

    def add(a, kind):
        if machine == "xtensa" and (a & 0xC0000000) == 0x80000000:      # адреса повернення з номером вікна
            a = (a & 0x3FFFFFFF) | 0x40000000
        if a in (0, 0xFFFFFFFF):
            return
        if a in seen:
            i = seen[a]
            if rank[kind] < rank[out[i][1]]:        # та сама адреса в бектрейсі важливіша за регістр A0/RA
                out[i] = (a, kind)
            return
        seen[a] = len(out)
        out.append((a, kind))

    in_stack = False
    for line in report.lines:
        if "EXCVADDR" in line or "MTVAL" in line:
            m = re.search(r"(EXCVADDR|MTVAL)\s*:\s*0x([0-9a-fA-F]{8})", line)
            if m:
                report.excvaddr = int(m.group(2), 16)
        if re.search(r"^\s*Backtrace:", line) or ("Backtrace:" in line and PAIR_RE.search(line)):
            for i, m in enumerate(PAIR_RE.finditer(line)):
                add(int(m.group(1), 16), "pc" if i == 0 and not out else "bt")
            continue
        if ">>>stack>>>" in line or "Stack memory:" in line:
            in_stack = True
            continue
        if "<<<stack<<<" in line:
            in_stack = False
            continue
        for m in ADDR_RE.finditer(line):
            a = int(m.group(1), 16)
            before = line[:m.start()]
            if in_stack:
                add(a, "stack")
            elif PC_LABELS.search(before):
                add(a, "pc")
            elif RET_LABELS.search(before):
                add(a, "ret")
            elif DATA_LABELS.search(before):
                continue
            else:
                add(a, "other")
    order = {"pc": 0, "bt": 1, "ret": 2, "other": 3, "stack": 4}
    pcs = [x for x in out if x[1] == "pc"][:1]
    rest = [x for x in out if x not in pcs]
    rest.sort(key=lambda x: order[x[1]])          # стабільне сортування: бектрейс лишається в порядку викликів
    return pcs + rest


# ================================ ELF / символи ================================
EM = {94: "xtensa", 243: "riscv", 40: "arm", 62: "x86_64", 3: "x86"}
TOOL_NAMES = {
    "xtensa": ["xtensa-esp32-elf-addr2line", "xtensa-esp32s3-elf-addr2line", "xtensa-esp32s2-elf-addr2line",
               "xtensa-esp-elf-addr2line", "xtensa-lx106-elf-addr2line"],
    "riscv": ["riscv32-esp-elf-addr2line", "riscv32-unknown-elf-addr2line", "riscv64-unknown-elf-addr2line"],
    "arm": ["arm-none-eabi-addr2line"],
}


def _search_dirs():
    home = os.path.expanduser("~")
    pats = [os.path.join(home, ".platformio", "packages", "toolchain-*", "bin"),
            os.path.join(home, ".espressif", "tools", "*", "*", "*", "bin"),
            os.path.join(home, ".arduino15", "packages", "*", "tools", "*", "*", "bin"),
            os.path.join(home, ".arduino15", "packages", "*", "tools", "*", "*", "*", "bin"),
            os.path.join(home, "AppData", "Local", "Arduino15", "packages", "*", "tools", "*", "*", "bin"),
            os.path.join(home, "AppData", "Local", "Arduino15", "packages", "*", "tools", "*", "*", "*", "bin"),
            os.path.join(home, "Library", "Arduino15", "packages", "*", "tools", "*", "*", "bin"),
            "/opt/st/stm32cubeide*/plugins/*gnu-tools-for-stm32*/tools/bin",
            "/Applications/STM32CubeIDE.app/Contents/Eclipse/plugins/*gnu-tools-for-stm32*/tools/bin",
            "C:/ST/STM32CubeIDE*/STM32CubeIDE/plugins/*gnu-tools-for-stm32*/tools/bin",
            "/opt/gcc-arm-none-eabi*/bin", "/usr/local/bin", "/usr/bin"]
    out = []
    for p in pats:
        out.extend(sorted(glob.glob(p), reverse=True))
    return out


def find_addr2line(machine):
    names = TOOL_NAMES.get(machine, [])
    exe = ".exe" if os.name == "nt" else ""
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for d in _search_dirs():
        for n in names:
            p = os.path.join(d, n + exe)
            if os.path.isfile(p):
                return p
    for n in ("llvm-addr2line",):        # LLVM розуміє будь-яку архітектуру
        p = shutil.which(n)
        if p:
            return p
    return None


def guess_elf_near(path):
    """ELF поруч із .bin/.hex прошивки (PlatformIO, ESP-IDF, Arduino, CubeIDE)."""
    if not path:
        return None
    d = path if os.path.isdir(path) else os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0] if os.path.isfile(path) else ""
    cands = []
    for pat in (f"{stem}.elf", f"{stem}.out", "firmware.elf", "*.ino.elf", "*.elf", "build/*.elf", "../*.elf",
                "Debug/*.elf", "Release/*.elf"):
        cands += glob.glob(os.path.join(d, pat))
    cands = [c for c in cands if os.path.isfile(c) and "bootloader" not in os.path.basename(c)]
    if not cands:
        return None
    cands.sort(key=os.path.getmtime, reverse=True)
    return cands[0]


class Symbolizer:
    """Адреса → (функція, файл, рядок, [inline-ланцюжок])."""

    def __init__(self, path):
        self.path = path
        self.mtime = os.path.getmtime(path)
        with open(path, "rb") as f:
            hdr = f.read(64)
        if hdr[:4] != b"\x7fELF":
            raise ValueError(_T("Це не ELF-файл"))
        le = hdr[5] == 1
        self.machine = EM.get(struct.unpack_from("<H" if le else ">H", hdr, 18)[0], "unknown")
        self.tool = find_addr2line(self.machine)
        self._funcs = None
        self._ranges = None
        self._dwarf = None
        self._aranges = None
        self._cu_lines = {}
        self._lock = threading.Lock()
        self._load_symbols()

    # --- таблиця символів (завжди через pyelftools: швидко) ---
    def _load_symbols(self):
        from elftools.elf.elffile import ELFFile
        self._f = open(self.path, "rb")
        self.elf = ELFFile(self._f)
        funcs = []
        st = self.elf.get_section_by_name(".symtab")
        if st is not None:
            for s in st.iter_symbols():
                if s["st_info"]["type"] == "STT_FUNC" and s["st_value"]:
                    a = s["st_value"] & ~1 if self.machine == "arm" else s["st_value"]
                    funcs.append((a, max(1, s["st_size"]), s.name))
        funcs.sort()
        self._funcs = funcs
        self._starts = [x[0] for x in funcs]
        self._ranges = []
        for sec in self.elf.iter_sections():
            if sec["sh_flags"] & 0x4 and sec["sh_size"]:          # SHF_EXECINSTR
                self._ranges.append((sec["sh_addr"], sec["sh_addr"] + sec["sh_size"], sec.name))
        self.n_funcs = len(funcs)
        self.has_dwarf = self.elf.has_dwarf_info()

    def is_code(self, addr):
        return any(a <= addr < b for a, b, _ in self._ranges)

    def func_at(self, addr):
        i = bisect.bisect_right(self._starts, addr) - 1
        if i < 0:
            return None
        a, size, name = self._funcs[i]
        if addr < a + size or (size <= 1 and addr - a < 4096):
            return _demangle(name)
        return None

    # --- рядки ---
    def lookup_many(self, addrs):
        """→ {addr: {func, file, line, inlined}}"""
        res = {}
        if self.tool and addrs:
            try:
                res = self._addr2line(addrs)
            except Exception:
                res = {}
        for a in addrs:
            r = res.get(a)
            if not r or (not r.get("func") and not r.get("file")):
                r = {"func": self.func_at(a), "file": None, "line": None, "inlined": []}
                if r["func"] and self.has_dwarf:
                    try:
                        f, ln = self._dwarf_line(a)
                        r["file"], r["line"] = f, ln
                    except Exception:
                        pass
                res[a] = r
        return res

    def _addr2line(self, addrs):
        cmd = [self.tool, "-pfiaC", "-e", self.path] + [f"0x{a:08x}" for a in addrs]
        flags = 0x08000000 if os.name == "nt" else 0     # CREATE_NO_WINDOW
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, creationflags=flags).stdout
        res = {}
        cur = None
        for line in out.splitlines():
            m = re.match(r"^0x([0-9a-fA-F]+):\s*(.*)$", line)
            if m:
                cur = int(m.group(1), 16)
                func, file, ln = _parse_a2l(m.group(2))
                res[cur] = {"func": func, "file": file, "line": ln, "inlined": []}
            elif cur is not None and "(inlined by)" in line:
                func, file, ln = _parse_a2l(line.replace("(inlined by)", "").strip())
                res[cur]["inlined"].append((func, file, ln))
        return res

    def _dwarf_line(self, addr):
        with self._lock:
            if self._dwarf is None:
                self._dwarf = self.elf.get_dwarf_info()
                try:
                    self._aranges = self._dwarf.get_aranges()
                except Exception:
                    self._aranges = None
            dw = self._dwarf
            cu_off = self._aranges.cu_offset_at_addr(addr) if self._aranges else None
            cus = [dw.get_CU_at(cu_off)] if cu_off is not None else list(dw.iter_CUs())
            for cu in cus:
                rows = self._cu_lines.get(cu.cu_offset)
                if rows is None:
                    rows = self._cu_lines[cu.cu_offset] = self._line_rows(dw, cu)
                best = None
                for seq in rows:
                    if not seq or not (seq[0][0] <= addr < seq[-1][0]):
                        continue
                    i = bisect.bisect_right([r[0] for r in seq], addr) - 1
                    if i >= 0:
                        best = seq[i]
                if best:
                    return best[1], best[2]
        return None, None

    @staticmethod
    def _line_rows(dw, cu):
        lp = dw.line_program_for_CU(cu)
        if lp is None:
            return []
        ver = lp.header["version"]
        files = lp.header["file_entry"]
        dirs = lp.header["include_directory"]
        comp_dir = ""
        try:
            top = cu.get_top_DIE()
            if "DW_AT_comp_dir" in top.attributes:
                comp_dir = top.attributes["DW_AT_comp_dir"].value.decode("utf-8", "replace")
        except Exception:
            pass

        def fname(idx):
            i = idx if ver >= 5 else idx - 1
            if not 0 <= i < len(files):
                return "?"
            fe = files[i]
            n = fe.name.decode("utf-8", "replace")
            di = fe.dir_index if ver >= 5 else fe.dir_index - 1
            if not os.path.isabs(n):
                if 0 <= di < len(dirs):
                    d = dirs[di].decode("utf-8", "replace")
                    n = os.path.join(d if os.path.isabs(d) else os.path.join(comp_dir, d), n)
                elif comp_dir:
                    n = os.path.join(comp_dir, n)
            return os.path.normpath(n)

        seqs, cur = [], []
        for e in lp.get_entries():
            s = e.state
            if s is None:
                continue
            if s.end_sequence:
                cur.append((s.address, None, None))
                seqs.append(cur)
                cur = []
            else:
                cur.append((s.address, fname(s.file), s.line))
        return seqs

    def close(self):
        try:
            self._f.close()
        except Exception:
            pass


def _parse_a2l(s):
    # "app_main at /path/main.c:42" | "?? ??:0" | "func at ??:?"
    m = re.match(r"^(.*?) at (.*?):(\d+|\?)(?: \(discriminator \d+\))?$", s.strip())
    if not m:
        return (None if s.startswith("??") else s.strip()), None, None
    func = None if m.group(1).startswith("??") else m.group(1)
    file = None if m.group(2).startswith("??") else m.group(2)
    ln = int(m.group(3)) if m.group(3).isdigit() and m.group(3) != "0" else None
    return func, file, ln


def _demangle(name):
    if name.startswith("_Z") and shutil.which("c++filt"):
        try:
            return subprocess.run(["c++filt", name], capture_output=True, text=True, timeout=2).stdout.strip() or name
        except Exception:
            return name
    return name


def decode(report, sym):
    """Заповнює report.frames. Адреси «з купи стеку» лишаються лише якщо це справді код."""
    addrs = extract_addresses(report, sym.machine if sym else None)
    if sym is None:
        report.frames = [{"addr": a, "kind": k, "func": None, "file": None, "line": None, "inlined": []}
                         for a, k in addrs if k != "stack"][:40]
        report.decoded = False
        return report
    addrs = [(a, k) for a, k in addrs if sym.is_code(a)]
    info = sym.lookup_many([a for a, _ in addrs][:64])
    frames = []
    for a, k in addrs[:64]:
        r = info.get(a, {})
        if k in ("stack", "other") and not r.get("func"):
            continue
        frames.append({"addr": a, "kind": k, **r})
    if any(f["kind"] == "bt" for f in frames):          # є повний бектрейс — регістри A0/RA лише дублюють його
        frames = [f for f in frames if f["kind"] in ("pc", "bt")]
    report.frames = frames
    report.decoded = True
    if report.excvaddr is not None and report.excvaddr < 0x1000:
        report.note = _TF('Адреса доступу 0x{0:08x} — майже напевно NULL-покажчик (+ зсув поля структури).', report.excvaddr)
    return report


KIND_NAME = {"pc": _T("місце збою"), "bt": _T("виклик"), "ret": _T("повернення"), "stack": _T("у стеку (можливо)"), "other": _T("згадано")}


def format_frame(i, fr):
    loc = ""
    if fr.get("file"):
        loc = f" — {fr['file']}" + (f":{fr['line']}" if fr.get("line") else "")
    s = f"#{i:<2} 0x{fr['addr']:08x}  {fr.get('func') or '??'}{loc}"
    for func, file, ln in fr.get("inlined") or []:
        s += _TF('\n      ↳ вбудовано в {0}', func or '??') + (f" — {file}:{ln}" if file else "")
    return s


def report_markdown(rep):
    out = [f"## 💥 {rep.reason}  ({time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(rep.ts))})", ""]
    if rep.explanation():
        out += [rep.explanation(), ""]
    if rep.note:
        out += [rep.note, ""]
    if rep.frames:
        out += ["```"] + [format_frame(i, f) for i, f in enumerate(rep.frames)] + ["```", ""]
    out += [_T("<details><summary>Лог</summary>"), "", "```", rep.text, "```", "</details>"]
    return "\n".join(out)
