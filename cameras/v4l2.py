"""Параметри USB/UVC-камер на Linux через v4l2-ctl: експозиція, фокус, баланс білого, яскравість…
(QtMultimedia їх не відкриває). Працює і локально, і на платі по SSH — та сама команда."""
import re
import shlex
import shutil
import subprocess

CTRL_RE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$")
MENU_RE = re.compile(r"^\s*(-?\d+):\s*(.+)$")


def parse_ctrls(text):
    """`v4l2-ctl --list-ctrls-menus` → [{name, type, min, max, step, default, value, flags, menu:[(v, label)]}]."""
    out = []
    for line in text.splitlines():
        m = CTRL_RE.match(line)
        if m:
            name, typ, rest = m.groups()
            kv = dict(re.findall(r"(\w+)=(-?\w+)", rest))
            fl = re.search(r"flags=(.*)$", rest)
            c = {"name": name, "type": typ, "menu": [], "flags": fl.group(1) if fl else ""}
            for k in ("min", "max", "step", "default", "value"):
                if k in kv:
                    try:
                        c[k] = int(kv[k], 0)
                    except ValueError:
                        pass
            out.append(c)
            continue
        mm = MENU_RE.match(line)
        if mm and out and out[-1]["type"] in ("menu", "intmenu"):
            out[-1]["menu"].append((int(mm.group(1)), mm.group(2).strip()))
    return [c for c in out if c["type"] in ("int", "bool", "menu", "intmenu")]


def available():
    return shutil.which("v4l2-ctl") is not None


def list_cmd(device):
    return f"v4l2-ctl -d {shlex.quote(device)} --list-ctrls-menus"


def set_cmd(device, name, value):
    return f"v4l2-ctl -d {shlex.quote(device)} -c {shlex.quote(name)}={int(value)}"


def run_local(cmd, timeout=5):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"exit {r.returncode}")
    return r.stdout


def device_for(name):
    """Знайти /dev/videoN за назвою камери з QtMultimedia (на Linux id пристрою = шлях)."""
    return name if name.startswith("/dev/") else ""
