"""Параметри екземплярів і аналіз живлення: джерела, напруги шин, струми через перетворювачі, перевантаження,
час роботи від батареї."""
from core.i18n import _T, _TF
from . import library
from .library_extra import CHEM, LED_VF


# ============================== параметри ==============================
def inst_params(part, inst):
    """Значення параметрів екземпляра (типові + змінені) + похідні (напруга батареї тощо)."""
    out = {}
    for pr in part.get("params", []):
        v = (inst.get("params") or {}).get(pr["key"], pr.get("default"))
        if pr["type"] in ("float",):
            try:
                v = float(v)
            except (TypeError, ValueError):
                v = float(pr.get("default") or 0)
        elif pr["type"] == "int":
            try:
                v = int(float(v))
            except (TypeError, ValueError):
                v = int(pr.get("default") or 0)
        out[pr["key"]] = v
    d = part.get("derive")
    if d == "battery":
        chem = CHEM.get(out.get("chem", "liion"), CHEM["liion"])
        n = max(1, int(out.get("cells", 1)))
        out.update({"volt": round(chem[1] * n, 2), "vmin": round(chem[2] * n, 2), "vmax": round(chem[3] * n, 2),
                    "chem_name": chem[0]})
    elif d == "led":
        name, vf = LED_VF.get(out.get("color", "red"), LED_VF["red"])
        out.update({"vf": vf, "color_name": name})
    elif d == "ws2812":
        n = max(1, int(out.get("count", 1)))
        out["i_ma_calc"] = [n * 1.0 + 1, n * 60.0]
    elif d == "divider":
        r1, r2 = max(1, out.get("r1", 1)), max(1, out.get("r2", 1))
        out["ratio"] = r2 / (r1 + r2)
    for k in ("volt",):
        if k in out and isinstance(out[k], str):
            try:
                out[k] = float(out[k])
            except ValueError:
                pass
    return out


def own_current(part, params):
    """Власне споживання [типове, пікове], мА."""
    if "i_ma_calc" in params:
        return params["i_ma_calc"]
    if "i_ma" in params and isinstance(params["i_ma"], (int, float)):
        base = part.get("i_ma") or [params["i_ma"], params["i_ma"]]
        k = params["i_ma"] / max(base[0], 1e-9) if base[0] else 1
        return [params["i_ma"], base[1] * k if base[0] else params["i_ma"]]
    return list(part.get("i_ma") or [0, 0])


def badge(part, inst):
    """Короткий підсумок параметрів для корпусу на схемі."""
    if not part.get("params"):
        return ""
    p = inst_params(part, inst)
    d = part.get("derive")
    if d == "battery":
        return (_TF('🔋 {0}S {1} · {2:g} В ({3:g}–{4:g}) · {5} мА·год', p['cells'], p['chem_name'], p['volt'], p['vmin'], p['vmax'], p['capacity']))
    if d == "led":
        return _TF('{0} · {1} Ом', p['color_name'], p['r'])
    if d == "ws2812":
        return _TF('{0} шт · до {1:.1f} А', p['count'], p['count'] * 60 / 1000)
    if d == "divider":
        return _TF('R1 {0} / R2 {1} Ом · ×{2:.3f}', p['r1'], p['r2'], p['ratio'])
    if part.get("power") and "volt" in p:
        return _TF('⚡ вихід {0:g} В · до {1} мА', float(p['volt']), p.get('i_max', '?'))
    if "volt" in p and "i_max" in p:
        return _TF('⚡ {0:g} В · до {1} мА', float(p['volt']), p['i_max'])
    if "addr" in p:
        return f"I2C {p['addr']}"
    if "value" in p:
        return f"{p['value']}" + (f" · {p.get('note')}" if p.get("note") else "")
    if "i_ma" in p:
        return _TF('{0} мА', p['i_ma'])
    return ""


def apply_pin_params(pin, part, inst):
    """Напруга/ліміт струму піна з параметрів екземпляра."""
    if not (pin.get("volt_param") or pin.get("imax_param")):
        return pin
    p = inst_params(part, inst)
    vp = pin.get("volt_param")
    if vp and vp in p:
        try:
            pin["volt"] = float(p[vp])
        except (TypeError, ValueError):
            pass
    ip = pin.get("imax_param")
    if ip and ip in p:
        pin["i_max"] = p[ip]
    return pin


# ============================== аналіз живлення ==============================
def analyze(project, model):
    """→ {
        rails: [{net, name, volt, sources: [{ref, title, i_max, kind}], load: [typ, peak], consumers: [(iid, typ, peak)],
                 battery: {...} | None}],
        inst: {iid: {"in": [typ, peak], "feed": net|USB|None}},
        boards: {iid: "pin name" | "USB"},
        issues: [(lvl, text, refs)]
    }"""
    ns = model.nets(project)
    pin_net = {}
    for k, n in enumerate(ns):
        for r in n["pins"]:
            pin_net[r] = k
    insts = {i["id"]: i for i in project["instances"]}
    parts = {iid: model.part_of(project, inst) for iid, inst in insts.items()}
    issues = []

    def pinfo(r):
        return model.pin_info(project, *r)[2]

    # --- явні джерела (батарея, БЖ, виходи DC-DC/LDO-модулів, адаптери) ---
    src = {}       # ref → {volt, i_max, kind, iid}
    for iid, part in parts.items():
        for i, p in enumerate(part["pins"]):
            if p.get("kind") == "power" and "src" in p.get("flags", []) and (iid, i) in pin_net:
                pi = pinfo((iid, i))
                src[(iid, i)] = {"volt": pi.get("volt"), "i_max": pi.get("i_max"),
                                 "kind": "battery" if part.get("derive") == "battery" else "reg" if part.get("power") else "supply"}
    # --- виходи плат МК (3V3 з LDO) — джерела завжди; вхід плати визначаємо за наявністю зовнішнього джерела ---
    board_in = {}
    for iid, part in parts.items():
        pw = part.get("power")
        if not pw or not library.is_mcu(part):
            continue
        idx = {p["name"]: i for i, p in reversed(list(enumerate(part["pins"])))}
        chosen = None
        for name in pw["in"]:
            for i, p in enumerate(part["pins"]):
                if p["name"] != name or p["kind"] != "power" or (iid, i) not in pin_net:
                    continue
                k = pin_net[(iid, i)]
                ext = [r for r in src if pin_net.get(r) == k and r[0] != iid]
                if ext:
                    chosen = (name, i)
                    break
            if chosen:
                break
        board_in[iid] = chosen[0] if chosen else "USB"
        for name in pw["out"]:
            if chosen and name == chosen[0]:
                continue
            for i, p in enumerate(part["pins"]):
                if p["name"] == name and p["kind"] == "power" and (iid, i) in pin_net:
                    pi = pinfo((iid, i))
                    src[(iid, i)] = {"volt": pi.get("volt"), "i_max": pi.get("i_max"), "kind": "board"}
        if not chosen and pw.get("usb"):
            for i, p in enumerate(part["pins"]):
                if p["name"] == pw["usb"] and p["kind"] == "power" and (iid, i) in pin_net:
                    src[(iid, i)] = {"volt": 5.0, "i_max": 500, "kind": "usb"}
                    break
        _ = idx

    # --- напруга кожної шини: від джерел, інакше номінальна ---
    net_volt = {}
    for k, n in enumerate(ns):
        if n["kind"] != "power":
            continue
        sv = sorted({round(s["volt"], 2) for r, s in src.items() if pin_net.get(r) == k and s.get("volt")})
        if len(sv) > 1:
            issues.append(("err", _TF("Шина {0}: з'єднано джерела з різною напругою ({1}) — зворотний струм, можна спалити регулятор", n['name'], ', '.join(_TF('{0:g} В', v) for v in sv)),
                           [r for r in n["pins"] if r in src]))
        if sv:
            net_volt[k] = sv[0]
        else:
            vs = [pinfo(r).get("volt") for r in n["pins"] if pinfo(r) and pinfo(r).get("volt")]
            net_volt[k] = vs[0] if vs else None

    # --- звідки живиться кожен екземпляр («feed»: вхідний пін) ---
    def feed_pin(iid):
        part = parts[iid]
        pw = part.get("power")
        if pw and library.is_mcu(part):
            b = board_in.get(iid)
            if b == "USB":
                return "USB"
            for i, p in enumerate(part["pins"]):
                if p["name"] == b and (iid, i) in pin_net:
                    return (iid, i)
            return None
        if pw:
            for i, p in enumerate(part["pins"]):
                if p["name"] in pw["in"] and (iid, i) in pin_net:
                    return (iid, i)
            return None
        for i, p in enumerate(part["pins"]):
            if p["kind"] == "power" and "src" not in p.get("flags", []) and (iid, i) in pin_net:
                return (iid, i)
        return None

    feeds = {iid: feed_pin(iid) for iid in insts}
    memo, busy = {}, set()

    def rail_load(k, exclude):
        tot = [0.0, 0.0]
        cons = []
        for iid, fp in feeds.items():
            if iid == exclude or not isinstance(fp, tuple) or pin_net.get(fp) != k:
                continue
            c = inst_in(iid)
            tot[0] += c[0]
            tot[1] += c[1]
            cons.append((iid, c[0], c[1]))
        return tot, cons

    def inst_in(iid):
        if iid in memo:
            return memo[iid]
        if iid in busy:
            return [0.0, 0.0]
        busy.add(iid)
        part = parts[iid]
        own = own_current(part, inst_params(part, insts[iid])) if part.get("derive") != "led" else led_current(iid)
        pw = part.get("power")
        res = list(own)
        if pw:
            load = [0.0, 0.0]
            for (sid, si), s in src.items():
                if sid != iid or s["kind"] not in ("board", "reg", "usb"):
                    continue
                l, _ = rail_load(pin_net[(sid, si)], iid)
                load[0] += l[0]
                load[1] += l[1]
            tot = [own[0] + load[0], own[1] + load[1]]
            typ = pw.get("type", "ldo")
            if typ == "ldo":
                res = tot
            else:
                fp = feeds.get(iid)
                vin = net_volt.get(pin_net.get(fp)) if isinstance(fp, tuple) else 5.0
                vout = next((s["volt"] for (sid, _), s in src.items() if sid == iid and s["kind"] in ("board", "reg")
                             and s.get("volt")), None)
                eff = pw.get("eff", 0.88)
                if vin and vout:
                    res = [tot[0] * vout / (vin * eff), tot[1] * vout / (vin * eff)]
                else:
                    res = tot
            # перевірка перетворювача: напруга входу проти виходу
            fp = feeds.get(iid)
            vin = net_volt.get(pin_net.get(fp)) if isinstance(fp, tuple) else (5.0 if fp == "USB" else None)
            vout = next((s["volt"] for (sid, _), s in src.items() if sid == iid and s["kind"] in ("board", "reg")
                         and s.get("volt")), None)
            if vin and vout:
                drop = pw.get("dropout", 0)
                if typ in ("ldo", "buck") and vin < vout + drop - 0.01:
                    issues.append(("err" if vin < vout else "warn",
                                   _TF('{0}: на вході {1:g} В, а для виходу {2:g} В {3} стабілізатору потрібно ≥ {4:g} В (падіння {5:g} В)', iid, vin, vout, _T('знижувальному') if typ == 'buck' else _T('лінійному'), vout + drop, drop), [fp] if isinstance(fp, tuple) else []))
                if typ == "boost" and vin > vout:
                    issues.append(("err", _TF('{0}: підвищувальний перетворювач — вихід {1:g} В нижчий за вхід {2:g} В (напруга пройде через діод без регулювання)', iid, vout, vin), [fp]))
                if typ == "ldo" and tot[0] and vin > vout:
                    heat = (vin - vout) * tot[0] / 1000
                    if heat > 0.8:
                        issues.append(("warn", _TF('{0}: лінійний стабілізатор розсіює ≈{1:.1f} Вт ((Vin−Vout)·I) — сильно грітиметься; краще DC-DC', iid, heat), [fp] if isinstance(fp, tuple) else []))
        memo[iid] = res
        busy.discard(iid)
        return res

    def led_current(iid):
        part = parts[iid]
        p = inst_params(part, insts[iid])
        a = next(((iid, i) for i, pp in enumerate(part["pins"]) if pp["kind"] == "in"), None)
        if not a or a not in pin_net:
            return [0, 0]
        k = pin_net[a]
        v = net_volt.get(k)
        if v is None:
            for r in ns[k]["pins"]:
                inst, pt, pi = model.pin_info(project, *r)
                if pi and library.is_mcu(pt) and pi["kind"] in ("io", "out"):
                    v = 5.0 if pt.get("family") == "avr" else 3.3
                    break
        if not v:
            return [0, 0]
        i = max(0.0, (v - p["vf"]) / max(1, p["r"]) * 1000)
        return [i, i]

    # LED: перевірка струму (живлення від GPIO)
    for iid, part in parts.items():
        if part.get("derive") != "led":
            continue
        i = led_current(iid)[0]
        if i > 0:
            a = next(((iid, k) for k, pp in enumerate(part["pins"]) if pp["kind"] == "in"), None)
            from_gpio = any(library.is_mcu(parts[r[0]]) for r in ns[pin_net[a]]["pins"]) if a in pin_net else False
            lim = 12 if from_gpio else 20
            if i > lim:
                issues.append(("warn", _TF('{0}: струм світлодіода ≈ {1:.1f} мА — забагато', iid, i)
                                       + (_T(" для GPIO (рекомендовано ≤ 10–12 мА)") if from_gpio else "") + _T("; збільште резистор"), [a]))
            else:
                issues.append(("info", _TF('{0}: струм світлодіода ≈ {1:.1f} мА', iid, i), [a]))

    # --- шини: джерела, навантаження, запас ---
    rails = []
    for k, n in enumerate(ns):
        if n["kind"] != "power":
            continue
        sources = [{"ref": r, "title": model.pin_title(project, r), **s} for r, s in src.items() if pin_net.get(r) == k]
        excl = sources[0]["ref"][0] if len(sources) == 1 else None
        load, cons = rail_load(k, excl)
        rail = {"net": k, "name": n["name"], "volt": net_volt.get(k), "sources": sources, "load": load, "consumers": cons,
                "battery": None}
        cap = sum(s["i_max"] or 0 for s in sources)
        only_usb = sources and all(s["kind"] == "usb" for s in sources)     # перевіряється в рядку «USB → плата»
        if sources and cap and not only_usb:
            rail["cap"] = cap
            if load[0] > cap:
                issues.append(("err", _TF('Шина {0}: навантаження {1:.0f} мА перевищує можливості джерела ({2:.0f} мА: {3})', n['name'], load[0], cap, ', '.join(s['title'] for s in sources)), [s["ref"] for s in sources]))
            elif load[1] > cap:
                issues.append(("warn", _TF('Шина {0}: пікове навантаження {1:.0f} мА > {2:.0f} мА джерела — можливі просідання/перезавантаження (brownout)', n['name'], load[1], cap), [s["ref"] for s in sources]))
        for s in sources:
            if s["kind"] == "battery":
                inst = insts[s["ref"][0]]
                p = inst_params(parts[s["ref"][0]], inst)
                rail["battery"] = {"iid": s["ref"][0], "capacity": p.get("capacity"), "vmin": p.get("vmin"),
                                   "vmax": p.get("vmax"), "volt": p.get("volt"),
                                   "hours": (p.get("capacity", 0) * 0.85 / load[0]) if load[0] > 0 else None}
                # діапазон батареї проти входів споживачів
                for iid, _, _ in cons:
                    fp = feeds[iid]
                    pi = pinfo(fp)
                    rng = pi.get("volt_range") if pi else None
                    if rng and p.get("vmin") is not None:
                        if p["vmax"] > rng[1] + 0.01:
                            issues.append(("err", _TF('{0}: заряджена батарея дає {1:g} В > {2:g} В допустимих', model.pin_title(project, fp), p['vmax'], rng[1]), [fp]))
                        elif p["vmin"] < rng[0] - 0.01:
                            issues.append(("warn", _TF('{0}: розряджена батарея ({1:g} В) нижче мінімуму {2:g} В — пристрій вимкнеться раніше, ніж сяде батарея', model.pin_title(project, fp), p['vmin'], rng[0]),
                                           [fp]))
        if sources or cons:
            rails.append(rail)
    usb_boards = [iid for iid, b in board_in.items() if b == "USB"]
    for iid in usb_boards:
        c = inst_in(iid)
        rails.append({"net": None, "name": f"USB → {iid}", "volt": 5.0, "sources": [{"ref": None, "title": _T("USB-порт ПК"),
                                                                                      "i_max": 500, "kind": "usb"}],
                      "load": c, "consumers": [(iid, c[0], c[1])], "battery": None, "cap": 500})
        if c[0] > 500:
            issues.append(("err", _TF('{0}: від USB споживається {1:.0f} мА > 500 мА порту ПК', iid, c[0]), []))
        elif c[1] > 500:
            issues.append(("warn", _TF('{0}: пікове споживання від USB {1:.0f} мА > 500 мА — можливий brownout; використайте зарядку 1–2 А або окреме живлення', iid, c[1]), []))
    out_inst = {iid: {"in": inst_in(iid), "feed": feeds[iid]} for iid in insts}
    return {"rails": rails, "inst": out_inst, "boards": board_in, "issues": issues, "src": src, "net_volt": net_volt,
            "pin_net": pin_net}


# ============================== I2C-адреси ==============================
def i2c_conflicts(project, model, ns=None):
    ns = ns or model.nets(project)
    out = []
    for n in ns:
        if "i2c_sda" not in n["roles"]:
            continue
        by = {}
        for r in n["pins"]:
            inst, part, pi = model.pin_info(project, *r)
            if not part or library.is_mcu(part) or not part.get("i2c"):
                continue
            a = inst_params(part, inst).get("addr") or f"0x{part['i2c'][0]:02X}"
            by.setdefault(a.upper().replace("0X", "0x"), []).append(inst["id"])
        for a, ids in by.items():
            ids = sorted(set(ids))
            if len(ids) > 1:
                out.append(("err", _TF('Конфлікт I2C-адрес на шині {0}: {1} мають адресу {2} — змініть адресу перемичкою (параметр «I2C-адреса») або рознесіть через TCA9548A', n['name'], ', '.join(ids), a), n["pins"]))
        if by:
            out.append(("info", _TF('I2C-шина {0}: ', n['name']) + ", ".join(f"{a} — {', '.join(sorted(set(v)))}" for a, v in sorted(by.items())),
                        n["pins"]))
    return out
