"""Модель проєкту плати: екземпляри компонентів, дроти, мережі, перевірки підключень, генерація pins.h / розпіновки."""
from core.i18n import _T, _TF
import copy
import json
import re
import sys
import time

from . import library, power

VERSION = 1


def new_project(name=_T("Новий проєкт")):
    return {"version": VERSION, "name": name, "notes": "", "created": time.time(), "parts": {}, "instances": [],
            "wires": [], "notes_items": []}


def load(path):
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    p.setdefault("parts", {})
    p.setdefault("instances", [])
    p.setdefault("wires", [])
    p.setdefault("notes_items", [])
    p.setdefault("notes", "")
    # компоненти, яких немає у вбудованій копії проєкту, беремо з бібліотеки
    for inst in p["instances"]:
        if inst["part"] not in p["parts"]:
            d = library.get(inst["part"])
            if d:
                p["parts"][inst["part"]] = d
    for part in p["parts"].values():
        library.upgrade_part(part)
    return p


def save(project, path):
    used = {i["part"] for i in project["instances"]}
    project["parts"] = {k: v for k, v in project["parts"].items() if k in used}
    project["modified"] = time.time()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(project, f, ensure_ascii=False, indent=1)
    import os
    os.replace(tmp, path)


def next_ref(project, part):
    prefix = "U" if library.is_mcu(part) else {_T("Пасивні"): "D", _T("Живлення"): "PS", _T("Виконавчі"): "K", _T("Дисплеї"): "DS"}.get(
        part.get("category"), "M")
    if part.get("id") == "led":
        prefix = "LED"
    elif part.get("id") == "button":
        prefix = "SW"
    used = {i["id"] for i in project["instances"]}
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def inst_by_id(project, iid):
    return next((i for i in project["instances"] if i["id"] == iid), None)


def part_of(project, inst):
    return project["parts"].get(inst["part"]) or {"pins": [], "name": inst["part"], "family": "module"}


def pin_info(project, iid, idx):
    inst = inst_by_id(project, iid)
    if not inst:
        return None, None, None
    part = part_of(project, inst)
    if idx >= len(part["pins"]):
        return inst, part, None
    p = dict(part["pins"][idx])
    power.apply_pin_params(p, part, inst)
    nm = inst.get("pin_names", {}).get(str(idx))
    if nm:
        p["name"] = nm
    p["label"] = inst.get("pin_labels", {}).get(str(idx), "")
    return inst, part, p


def pin_title(project, ref):
    inst, part, p = pin_info(project, *ref)
    if not p:
        return f"{ref[0]}.?"
    return f"{inst['id']}.{p['name']}"


# ============================== мережі ==============================
def nets(project):
    """Об'єднує піни, з'єднані дротами, у мережі. → [{pins: [(iid, idx)], wires: [wid], name, kind, color}]"""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for w in project["wires"]:
        a, b = tuple(w["a"]), tuple(w["b"])
        parent[find(a)] = find(b)
    groups = {}
    for w in project["wires"]:
        r = find(tuple(w["a"]))
        g = groups.setdefault(r, {"pins": set(), "wires": []})
        g["pins"].update([tuple(w["a"]), tuple(w["b"])])
        g["wires"].append(w["id"])
    out = []
    for g in groups.values():
        pins = sorted(g["pins"])
        infos = [pin_info(project, *r) for r in pins]
        kinds = {p["kind"] for _, _, p in infos if p}
        labels = [w.get("label") for w in project["wires"] if w["id"] in g["wires"] and w.get("label")]
        name = labels[0] if labels else ""
        kind = "signal"
        if "gnd" in kinds:
            kind = "gnd"
            name = name or "GND"
        elif "power" in kinds:
            volts = sorted({p.get("volt") for _, _, p in infos if p and p["kind"] == "power" and p.get("volt")})
            kind = "power"
            name = name or ("+" + "/".join(f"{v:g}V" for v in volts) if volts else "VCC")
        if not name:
            # назва від піна мікроконтролера + роль периферії
            mcu = [(inst, p) for inst, part, p in infos if p and library.is_mcu(part)]
            roles = [p.get("role") for _, _, p in infos if p and p.get("role")]
            role = ROLE_NAME.get(roles[0], "") if roles else ""
            periph = [p["name"] for inst, part, p in infos if p and not library.is_mcu(part)]
            base = mcu[0][1]["name"].split("·")[-1] if mcu else (periph[0] if periph else "NET")
            name = f"{base}" + (f" ({role})" if role else (f" ({periph[0]})" if mcu and periph else ""))
        out.append({"pins": pins, "wires": g["wires"], "name": name, "kind": kind, "roles": {p.get("role") for _, _, p in infos if p}})
    out.sort(key=lambda n: (n["kind"] != "power", n["kind"] != "gnd", n["name"]))
    return out


ROLE_NAME = {"i2c_sda": "SDA", "i2c_scl": "SCL", "spi_sck": "SCK", "spi_mosi": "MOSI", "spi_miso": "MISO",
             "spi_cs": "CS", "uart_tx": "TX→", "uart_rx": "→RX", "pwm": "PWM", "adc": "ADC", "1wire": "1-Wire"}
ROLE_COLOR = {"i2c_sda": "#3b82f6", "i2c_scl": "#eab308", "spi_sck": "#a855f7", "spi_mosi": "#c084fc",
              "spi_miso": "#8b5cf6", "spi_cs": "#d946ef", "uart_tx": "#22c55e", "uart_rx": "#10b981", "pwm": "#f97316",
              "adc": "#14b8a6", "1wire": "#06b6d4"}
PALETTE = ["#38bdf8", "#f472b6", "#a3e635", "#fb923c", "#2dd4bf", "#c084fc", "#facc15", "#60a5fa", "#f87171", "#34d399"]


def net_color(net, i=0):
    if net["kind"] == "gnd":
        return "#64748b"
    if net["kind"] == "power":
        return "#ef4444" if "5" in net["name"] or "12" in net["name"] else "#f97316"
    for r in ("i2c_sda", "i2c_scl", "spi_sck", "spi_mosi", "spi_miso", "spi_cs", "uart_tx", "uart_rx", "1wire", "pwm", "adc"):
        if r in net["roles"]:
            return ROLE_COLOR[r]
    return PALETTE[i % len(PALETTE)]


def connections_of(project, ref, nets_=None):
    nets_ = nets_ or nets(project)
    ref = tuple(ref)
    for n in nets_:
        if ref in n["pins"]:
            return n, [r for r in n["pins"] if r != ref]
    return None, []


# ============================== перевірки ==============================
def _has(funcs, *words):
    f = (funcs or "").upper()
    return any(w in f for w in words)


def check(project):
    """→ [(рівень 'err'|'warn'|'info', текст, [refs])]"""
    out = []
    ns = nets(project)
    pin_net = {}
    for n in ns:
        for r in n["pins"]:
            pin_net[r] = n
    pa = power.analyze(project, sys.modules[__name__])
    for n in ns:
        infos = [(r,) + pin_info(project, *r) for r in n["pins"]]
        infos = [x for x in infos if x[3]]
        kinds = [p["kind"] for *_, p in infos]
        refs = n["pins"]
        names = ", ".join(pin_title(project, r) for r in refs)
        volts = {p.get("volt") for *_, p in infos if p["kind"] == "power" and p.get("volt")}
        if "gnd" in kinds and "power" in kinds:
            out.append(("err", _TF("КОРОТКЕ ЗАМИКАННЯ: живлення з'єднане з GND ({0})", names), refs))
        if "power" in kinds and any(k in ("io", "in", "out") for k in kinds) and "gnd" not in kinds:
            io = [r for r, inst, part, p in infos if p["kind"] in ("io", "in", "out") and library.is_mcu(part)]
            if io:
                out.append(("err", _TF('Живлення подано на GPIO мікроконтролера: {0}', ', '.join(pin_title(project, r) for r in io)), refs))
        if "gnd" in kinds:
            io = [r for r, inst, part, p in infos if p["kind"] in ("io", "out") and library.is_mcu(part)]
            if io:
                out.append(("warn", _TF("GPIO з'єднаний напряму з GND: {0} (якщо це кнопка — додайте компонент «Кнопка»)", ', '.join(pin_title(project, r) for r in io)), refs))
        mcu_pins = [(r, inst, part, p) for r, inst, part, p in infos if library.is_mcu(part)]
        periph = [(r, inst, part, p) for r, inst, part, p in infos if not library.is_mcu(part)]
        roles = [p.get("role") for *_, p in periph if p.get("role")]
        # змішані ролі
        if "i2c_sda" in roles and "i2c_scl" in roles:
            out.append(("err", _TF("SDA і SCL з'єднані разом: {0}", names), refs))
        if roles.count("uart_tx") > 1:
            out.append(("warn", _TF('Кілька виходів TX в одній лінії: {0} — TX має йти на RX', names), refs))
        if len(mcu_pins) > 1 and n["kind"] == "signal":
            out.append(("warn", _TF("Два піни мікроконтролера з'єднані між собою: {0}", names), refs))
        for r, inst, part, p in mcu_pins:
            fam = part.get("family")
            flags = set(p.get("flags", []))
            title = pin_title(project, r)
            if "flash" in flags:
                out.append(("err", _TF('{0}: пін SPI-флешу — використання зламає роботу плати', title), [r]))
            if "input_only" in flags and any(pp["kind"] == "in" or pp.get("role") in ("uart_rx", "spi_cs", "spi_sck",
                                                                                       "spi_mosi", "i2c_scl", "pwm")
                                             for *_, pp in periph):
                out.append(("err", _TF('{0}: лише вхід, а підключено вхід периферії (потрібен вихід МК)', title), [r]))
            if "input_only" in flags and any(pp.get("role") in ("i2c_sda", "1wire") for *_, pp in periph):
                out.append(("err", _TF('{0}: лише вхід — не підходить для двонапрямленої лінії', title), [r]))
            if "strap" in flags and n["kind"] == "signal":
                out.append(("warn", _TF('{0}: strapping-пін. {1}', title, p.get('note') or _T('Стан при старті впливає на завантаження.')), [r]))
            if "usb" in flags:
                out.append(("warn", _TF('{0}: лінія USB — плата втратить USB/прошивку через USB', title), [r]))
            if "swd" in flags and fam == "stm32":
                out.append(("warn", _TF('{0}: пін SWD — якщо перепризначити, прошивка через ST-Link потребуватиме «connect under reset»', title), [r]))
            if "psram" in flags:
                out.append(("info", f"{title}: {p.get('note') or _T('може бути зайнятий PSRAM')}", [r]))
            if "adc" in roles and "adc2" in flags:
                out.append(("warn", _TF('{0}: ADC2 не працює, коли увімкнено Wi-Fi — краще ADC1', title), [r]))
            if "adc" in roles and fam in ("esp32", "esp32s3", "esp32c3", "stm32", "rp2040", "avr") and not _has(p.get("funcs"), "ADC"):
                out.append(("err", _TF('{0}: немає АЦП на цьому піні', title), [r]))
            # фіксовані апаратні функції (STM32 / RP2040 / AVR)
            if fam in ("stm32", "rp2040", "avr"):
                need = {"i2c_sda": ("SDA",), "i2c_scl": ("SCL",), "spi_sck": ("SCK",), "spi_mosi": ("MOSI", "TX"),
                        "spi_miso": ("MISO", "RX"), "uart_tx": ("RX",), "uart_rx": ("TX",)}
                for role in set(roles):
                    if role in need and not _has(p.get("funcs"), *need[role]):
                        what = {"uart_tx": "UART RX", "uart_rx": "UART TX"}.get(role, ROLE_NAME.get(role, role))
                        out.append(("warn", _TF('{0}: на цьому піні немає апаратного {1} — лише програмна реалізація (або оберіть інший пін)', title, what), [r]))
            # UART навхрест
            if any(pp.get("role") == "uart_tx" for *_, pp in periph) and _has(p.get("funcs"), "TX") and not _has(p.get("funcs"), "RX"):
                out.append(("err", _TF('{0}: TX периферії підключено до TX мікроконтролера — потрібно навхрест (TX→RX)', title), [r]))
            # рівні напруги
            for rr, ii, pt, pp in periph:
                if fam != "avr" and _T("5 В вихід") in (pp.get("funcs") or "") and "ft" not in flags:
                    out.append(("err", _TF('{0} видає 5 В на {1} (логіка 3.3 В) — потрібен дільник/перетворювач рівня', pin_title(project, rr), title), [r, rr]))
    # живлення периферії
    for inst in project["instances"]:
        part = part_of(project, inst)
        if library.is_mcu(part):
            continue
        pins = part["pins"]
        power_idx = [i for i, p in enumerate(pins) if p["kind"] == "power"]
        gnd_idx = [i for i, p in enumerate(pins) if p["kind"] == "gnd"]
        connected = {i for i in range(len(pins)) if (inst["id"], i) in pin_net}
        if not connected:
            out.append(("info", _TF('{0} ({1}): ще нічого не підключено', inst['id'], part['name']), [(inst["id"], 0)]))
            continue
        if gnd_idx and not any(i in connected for i in gnd_idx):
            out.append(("warn", _TF('{0}: GND не підключено', inst['id']), [(inst["id"], gnd_idx[0])]))
        if power_idx and not any(i in connected for i in power_idx) and part.get("category") not in (_T("Живлення"),):
            out.append(("warn", _TF('{0}: живлення не підключено', inst['id']), [(inst["id"], power_idx[0])]))
        for i in power_idx:
            if i in connected and "src" not in pins[i].get("flags", []):
                k = pa["pin_net"].get((inst["id"], i))
                own_src = (inst["id"], i) in pa["src"]
                v0 = pa["net_volt"].get(k)
                has_src = any(pa["pin_net"].get(r) == k for r in pa["src"])
                _, _, pi = pin_info(project, inst["id"], i)
                need = pi.get("volt")
                rng = pi.get("volt_range")
                supplied = {v0} if (v0 is not None and has_src and not own_src) else set()
                for v in supplied:
                    if rng and not (rng[0] <= v <= rng[1]):
                        out.append(("err", _TF('{0}.{1}: живлення {2:g} В поза межами {3:g}–{4:g} В', inst['id'], pins[i]['name'], v, rng[0], rng[1]), [(inst["id"], i)]))
                    elif not rng and need and abs(v - need) > 0.5 and pins[i]["name"] not in ("VIN",):
                        out.append(("err" if v > need else "warn",
                                    _TF('{0}.{1}: потрібно {2:g} В, а подано {3:g} В', inst['id'], pins[i]['name'], need, v), [(inst["id"], i)]))
    # вхід живлення плат МК проти допустимого діапазону
    for iid, b in pa["boards"].items():
        if b == "USB":
            continue
        part = part_of(project, inst_by_id(project, iid))
        for i, p in enumerate(part["pins"]):
            if p["name"] == b:
                k = pa["pin_net"].get((iid, i))
                v = pa["net_volt"].get(k)
                rng = p.get("volt_range")
                if v is not None and rng and not (rng[0] - 0.01 <= v <= rng[1] + 0.01):
                    out.append(("err", _TF('{0}.{1}: подано {2:g} В, допустимо {3:g}–{4:g} В', iid, b, v, rng[0], rng[1]), [(iid, i)]))
                break
    # I2C: конфлікти адрес + карта адрес
    out += power.i2c_conflicts(project, sys.modules[__name__], ns)
    out += pa["issues"]
    # дублікати
    seen = set()
    uniq = []
    for lvl, text, refs in out:
        if (lvl, text) not in seen:
            seen.add((lvl, text))
            uniq.append((lvl, text, refs))
    order = {"err": 0, "warn": 1, "info": 2}
    uniq.sort(key=lambda x: order[x[0]])
    return uniq


# ============================== розпіновка / код ==============================
def pinout_rows(project):
    """Рядки таблиці: МК, пін МК, функції, мережа, підключено до, мітка."""
    ns = nets(project)
    rows = []
    for inst in project["instances"]:
        part = part_of(project, inst)
        if not library.is_mcu(part):
            continue
        for i, p in enumerate(part["pins"]):
            _, _, pi = pin_info(project, inst["id"], i)
            n, peers = connections_of(project, (inst["id"], i), ns)
            if not n and not pi.get("label"):
                continue
            rows.append({"mcu": inst["id"], "pin": pi["name"], "gpio": pi.get("gpio"), "funcs": pi.get("funcs", ""),
                         "net": n["name"] if n else "", "to": ", ".join(pin_title(project, r) for r in peers),
                         "label": pi.get("label", ""), "kind": pi["kind"]})
    # периферія без МК (живлення тощо)
    return rows


def _ident(s):
    s = re.sub(r"[^A-Za-z0-9]+", "_", s.upper()).strip("_")
    return s if s and not s[0].isdigit() else "P_" + s


def pins_header(project):
    ns = nets(project)
    lines = [_TF('// Розпіновка проєкту «{0}» — згенеровано Embedded Dev Toolkit {1}', project['name'], time.strftime('%Y-%m-%d %H:%M')),
             "#pragma once", ""]
    for inst in project["instances"]:
        part = part_of(project, inst)
        if not library.is_mcu(part):
            continue
        fam = part.get("family")
        lines.append(f"// ===== {inst['id']}: {part['name']}" + (f" — {inst.get('label')}" if inst.get("label") else "") + " =====")
        used = set()
        for i, p in enumerate(part["pins"]):
            _, _, pi = pin_info(project, inst["id"], i)
            if pi["kind"] in ("power", "gnd", "nc") or pi.get("gpio") is None:
                continue
            n, peers = connections_of(project, (inst["id"], i), ns)
            names = []
            if pi.get("label"):
                names.append(_ident(pi["label"]))
            for r in ([] if names else peers):
                pinst, ppart, pp = pin_info(project, *r)
                if pp and not library.is_mcu(ppart):
                    base = pinst.get("label") or ppart.get("id") or pinst["id"]
                    names.append(_ident(f"{base}_{pp['name'].split('(')[0]}"))
            if not names:
                continue
            g = pi["gpio"]
            for nm in names:
                if nm in used:
                    nm = f"{nm}_{inst['id']}"
                used.add(nm)
                comment = f"  // {pi['name']}" + (f" — {pi['funcs']}" if pi.get("funcs") else "")
                if fam == "stm32" and isinstance(g, str) and re.match(r"P[A-K]\d+", g):
                    lines.append(f"#define {nm}_PORT GPIO{g[1]}")
                    lines.append(f"#define {nm}_PIN  GPIO_PIN_{g[2:]}{comment}")
                elif fam == "avr" and isinstance(g, str):
                    lines.append(f"#define {nm:<28} {g}{comment}")
                else:
                    lines.append(f"#define {nm:<28} {g}{comment}")
        lines.append("")
    return "\n".join(lines)


def pinout_markdown(project):
    rows = pinout_rows(project)
    out = [f"# {project['name']}", ""]
    if project.get("notes"):
        out += [project["notes"], ""]
    out += [_T("## Компоненти"), "", _T("| Позн. | Компонент | Підпис |"), "|---|---|---|"]
    for inst in project["instances"]:
        part = part_of(project, inst)
        out.append(f"| {inst['id']} | {part['name']} | {inst.get('label', '')} |")
    out += ["", _T("## Розпіновка"), "", _T("| МК | Пін | Функції | Мережа | Підключено до | Мітка |"), "|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['mcu']} | {r['pin']} | {r['funcs']} | {r['net']} | {r['to']} | {r['label']} |")
    out += ["", _T("## Мережі"), ""]
    for n in nets(project):
        out.append(f"- **{n['name']}**: " + ", ".join(pin_title(project, r) for r in n["pins"]))
    issues = check(project)
    if issues:
        out += ["", _T("## Перевірка"), ""]
        icon = {"err": "❌", "warn": "⚠️", "info": "ℹ️"}
        for lvl, text, _ in issues:
            out.append(f"- {icon[lvl]} {text}")
    return "\n".join(out) + "\n"


def snapshot(project):
    return json.dumps(project, ensure_ascii=False, sort_keys=True)


def restore(snap):
    return json.loads(snap)


def clone(project):
    return copy.deepcopy(project)
