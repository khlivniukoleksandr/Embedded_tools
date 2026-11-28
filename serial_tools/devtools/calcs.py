"""Калькулятори для схемотехніки та МК. Кожен калькулятор — опис входів і функція, що повертає рядки результату.

Вхід: (key, назва, типове значення, одиниця[, варіанти]). Значення вводяться як текст: «4.7k», «100n», «16M», «3.3».
Результат: список (назва, значення[, рівень]) + необов'язкова примітка."""
import math

SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
      "R": 1}


def num(s, default=None):
    """'4.7k' → 4700, '4k7' → 4700, '100n' → 1e-7, '16M' → 16e6, '1e-3' → 0.001."""
    s = str(s).strip().replace(",", ".").replace(" ", "").replace("Ω", "").replace("Ом", "")
    for unit in ("Hz", "Гц", "F", "Ф", "V", "В", "A", "А", "s", "с", "мА·год", "mAh", "%", "°C"):
        if s.endswith(unit) and len(s) > len(unit):
            s = s[: -len(unit)]
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        pass
    for k, m in SI.items():
        if k and k in s:
            a, _, b = s.partition(k)
            try:
                return float((a or "0") + ("." + b if b else "")) * m
            except ValueError:
                return default
    return default


def eng(v, unit="", digits=3):
    """4700 → '4.7 k', 1e-7 → '100 n'."""
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "—"
    if v == 0:
        return f"0 {unit}".strip()
    for p, m in (("Г", 1e9), ("М", 1e6), ("к", 1e3), ("", 1), ("м", 1e-3), ("мк", 1e-6), ("н", 1e-9), ("п", 1e-12)):
        if abs(v) >= m * 0.9999:
            x = v / m
            return f"{x:.{digits}g} {p}{unit}".strip()
    return f"{v:.3g} {unit}"


E_SERIES = {
    "E6": [1.0, 1.5, 2.2, 3.3, 4.7, 6.8],
    "E12": [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2],
    "E24": [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8,
            7.5, 8.2, 9.1],
    "E96": [round(10 ** (i / 96), 2) for i in range(96)],
}
E_SERIES["E96"] = [1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18, 1.21, 1.24, 1.27, 1.30, 1.33, 1.37, 1.40, 1.43, 1.47,
                   1.50, 1.54, 1.58, 1.62, 1.65, 1.69, 1.74, 1.78, 1.82, 1.87, 1.91, 1.96, 2.00, 2.05, 2.10, 2.15, 2.21,
                   2.26, 2.32, 2.37, 2.43, 2.49, 2.55, 2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09, 3.16, 3.24, 3.32,
                   3.40, 3.48, 3.57, 3.65, 3.74, 3.83, 3.92, 4.02, 4.12, 4.22, 4.32, 4.42, 4.53, 4.64, 4.75, 4.87, 4.99,
                   5.11, 5.23, 5.36, 5.49, 5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65, 6.81, 6.98, 7.15, 7.32, 7.50,
                   7.68, 7.87, 8.06, 8.25, 8.45, 8.66, 8.87, 9.09, 9.31, 9.53, 9.76]


def bits_of(text, default):
    """Розрядність АЦП/таймера: 1…32. Без обмеження 2 ** 1e30 вішає програму."""
    b = num(text, default)
    if b is None or b != b or b in (float("inf"), float("-inf")):
        return default
    return min(32, max(1, int(b)))


def nearest_e(v, series="E24", mode="near"):
    """Найближчий номінал ряду. mode: near / up / down."""
    if not v or v <= 0:
        return None
    dec = 10 ** math.floor(math.log10(v))
    cands = [x * dec * k for x in E_SERIES[series] for k in (0.1, 1, 10)]
    if mode == "up":
        c = [x for x in cands if x >= v * 0.9999]
        return min(c) if c else None
    if mode == "down":
        c = [x for x in cands if x <= v * 1.0001]
        return max(c) if c else None
    return min(cands, key=lambda x: abs(math.log(x / v)))


# ------------------------------ колірне маркування ------------------------------
COLORS = ["чорний", "коричневий", "червоний", "оранжевий", "жовтий", "зелений", "синій", "фіолетовий", "сірий", "білий"]
COLOR_HEX = ["#111111", "#7c3f00", "#dc2626", "#f97316", "#facc15", "#16a34a", "#2563eb", "#7c3aed", "#9ca3af", "#f9fafb"]
MULT_COLORS = {-2: ("срібний", "#c0c0c0"), -1: ("золотий", "#d4af37")}
TOL = {1: "коричневий (±1%)", 2: "червоний (±2%)", 0.5: "зелений (±0.5%)", 5: "золотий (±5%)", 10: "срібний (±10%)"}


def color_bands(r, bands=4):
    if r <= 0:
        return None
    digits = 2 if bands == 4 else 3
    exp = math.floor(math.log10(r)) - (digits - 1)
    sig = round(r / 10 ** exp)
    if sig >= 10 ** digits:
        sig //= 10
        exp += 1
    if exp < -2 or exp > 9:
        return None
    ds = [int(c) for c in str(sig).zfill(digits)]
    out = [(COLORS[d], COLOR_HEX[d]) for d in ds]
    out.append(MULT_COLORS[exp] if exp < 0 else (COLORS[exp], COLOR_HEX[exp]))
    return out, sig * 10 ** exp


EIA96 = {i + 1: v for i, v in enumerate([100, 102, 105, 107, 110, 113, 115, 118, 121, 124, 127, 130, 133, 137, 140, 143,
                                          147, 150, 154, 158, 162, 165, 169, 174, 178, 182, 187, 191, 196, 200, 205, 210,
                                          215, 221, 226, 232, 237, 243, 249, 255, 261, 267, 274, 280, 287, 294, 301, 309,
                                          316, 324, 332, 340, 348, 357, 365, 374, 383, 392, 402, 412, 422, 432, 442, 453,
                                          464, 475, 487, 499, 511, 523, 536, 549, 562, 576, 590, 604, 619, 634, 649, 665,
                                          681, 698, 715, 732, 750, 768, 787, 806, 825, 845, 866, 887, 909, 931, 953, 976])}
EIA96_MULT = {"Z": 0.001, "Y": 0.01, "R": 0.01, "X": 0.1, "S": 0.1, "A": 1, "B": 10, "H": 10, "C": 100, "D": 1e3,
              "E": 1e4, "F": 1e5}


def smd_code(code):
    """SMD-маркування резистора: 472, 4R7, 1002, R10, 01C (EIA-96) → Ом."""
    c = code.strip().upper()
    if not c:
        return None
    if len(c) == 3 and c[:2].isdigit() and c[2] in EIA96_MULT:
        v = EIA96.get(int(c[:2]))
        return v * EIA96_MULT[c[2]] if v else None
    if "R" in c:
        try:
            return float(c.replace("R", "."))
        except ValueError:
            return None
    if c.isdigit() and len(c) in (3, 4):
        return int(c[:-1]) * 10 ** int(c[-1])
    return None


# ------------------------------ калькулятори ------------------------------
LED_VF = [("red", "червоний ≈ 2.0 В", 2.0), ("yellow", "жовтий ≈ 2.1 В", 2.1), ("green", "зелений (старий) ≈ 2.2 В", 2.2),
          ("green_hb", "зелений яскравий ≈ 3.0 В", 3.0), ("blue", "синій ≈ 3.1 В", 3.1), ("white", "білий ≈ 3.1 В", 3.1),
          ("ir", "ІЧ 940 нм ≈ 1.3 В", 1.3), ("custom", "свій (поле нижче)", None)]


def c_led(v):
    vs, i = num(v["vs"]), num(v["i"]) / 1000
    col = v["color"]
    vf = next((x[2] for x in LED_VF if x[0] == col), None)
    if vf is None:
        vf = num(v["vf"])
    n = min(1000, max(1, int(num(v["n"], 1) or 1)))
    vf_tot = vf * n
    if vs <= vf_tot:
        return [("Помилка", f"Напруги {vs:g} В не вистачає на {n}×{vf:g} В", "err")], ""
    r = (vs - vf_tot) / i
    out = [("Розрахунковий R", eng(r, "Ом")), ("Падіння на LED", f"{vf_tot:g} В")]
    for s in ("E12", "E24"):
        rr = nearest_e(r, s, "up")
        ia = (vs - vf_tot) / rr * 1000
        out.append((f"Найближчий {s} (≥)", f"{eng(rr, 'Ом')} → {ia:.1f} мА, {(vs - vf_tot) ** 2 / rr * 1000:.0f} мВт на R"))
    p = (vs - vf_tot) * i
    out.append(("Потужність резистора", f"{p * 1000:.0f} мВт → брати ≥ {'0.125' if p < 0.06 else '0.25' if p < 0.12 else '0.5' if p < 0.25 else '1'} Вт",
                "warn" if p > 0.25 else "ok"))
    note = ""
    if i > 0.012:
        note = "З GPIO краще ≤ 10–12 мА (ESP32 до 20–40 мА, STM32 до 20–25 мА на пін, але сумарний струм порту обмежений)."
    return out, note


def c_divider(v):
    vin, r1, r2 = num(v["vin"]), num(v["r1"]), num(v["r2"])
    vadc, bits = num(v["vadc"]), bits_of(v["bits"], 12)
    out = []
    if r1 and r2:
        k = r2 / (r1 + r2)
        vout = vin * k
        out += [("Vout", f"{vout:.4g} В", "err" if vadc and vout > vadc else "ok"), ("Коефіцієнт", f"{k:.5f} (×{1 / k:.4f} назад)"),
                ("Струм через дільник", f"{vin / (r1 + r2) * 1e6:.1f} мкА"), ("Вихідний опір", eng(r1 * r2 / (r1 + r2), "Ом"))]
        if vadc:
            lsb = vadc / (2 ** bits) / k
            out.append(("1 відлік АЦП =", f"{lsb * 1000:.3f} мВ на вході"))
            out.append(("Макс. вимірювана Vin", f"{vadc / k:.3g} В"))
    if vadc and vin:
        k = vadc / vin * 0.95
        # підбір пари E24 з R2 ≈ 10k…100k
        best = None
        for base in (10e3, 22e3, 47e3, 100e3):
            r2c = nearest_e(base, "E24")
            r1c = nearest_e(r2c * (1 - k) / k, "E24", "up")
            kk = r2c / (r1c + r2c)
            if vin * kk <= vadc and (best is None or abs(kk - k) < abs(best[2] - k)):
                best = (r1c, r2c, kk)
        if best:
            out.append(("Підбір (E24) під Vadc", f"R1 = {eng(best[0], 'Ом')}, R2 = {eng(best[1], 'Ом')} → Vout max {vin * best[2]:.3g} В"))
    note = "Для АЦП ESP32 вихідний опір дільника ≤ 10–50 кОм або конденсатор 100 нФ на вході АЦП."
    return out, note


def c_rc(v):
    r, c, f = num(v["r"]), num(v["c"]), num(v["f"])
    out = []
    if r and c:
        tau = r * c
        out += [("Частота зрізу fc", eng(1 / (2 * math.pi * tau), "Гц")), ("τ = RC", eng(tau, "с")),
                ("Встановлення 99% (5τ)", eng(5 * tau, "с"))]
    if f and c:
        rr = 1 / (2 * math.pi * f * c)
        out.append((f"R для {eng(f, 'Гц')} при C", f"{eng(rr, 'Ом')} (E24: {eng(nearest_e(rr, 'E24'), 'Ом')})"))
    if f and r:
        cc = 1 / (2 * math.pi * f * r)
        out.append((f"C для {eng(f, 'Гц')} при R", f"{eng(cc, 'Ф')} (E6: {eng(nearest_e(cc, 'E6'), 'Ф')})"))
    return out, "Фільтр першого порядку: −3 дБ на fc, далі −20 дБ/декаду."


def c_ohm(v):
    V, I, R, P = (num(v[k]) for k in ("v", "i", "r", "p"))
    I = I / 1000 if I is not None else None
    P = P / 1000 if P is not None else None
    known = sum(x is not None for x in (V, I, R, P))
    if known < 2:
        return [("Підказка", "Заповніть будь-які два поля")], ""
    if V is not None and I is not None:
        R, P = (V / I if I else None), V * I
    elif V is not None and R is not None:
        I = V / R
        P = V * I
    elif V is not None and P is not None:
        I = P / V
        R = V / I if I else None
    elif I is not None and R is not None:
        V = I * R
        P = V * I
    elif I is not None and P is not None:
        V = P / I
        R = V / I
    elif R is not None and P is not None:
        V = math.sqrt(P * R)
        I = V / R
    return [("U", f"{V:.4g} В"), ("I", f"{I * 1000:.4g} мА"), ("R", eng(R, "Ом")), ("P", f"{P * 1000:.4g} мВт")], ""


def c_uart(v):
    fclk, baud = num(v["fclk"]), num(v["baud"])
    fam = v["fam"]
    out = []
    if not fclk or not baud:
        return [("Підказка", "Вкажіть частоту і швидкість")], ""

    def row(name, actual):
        err = (actual - baud) / baud * 100
        lvl = "ok" if abs(err) < 1.5 else "warn" if abs(err) < 2.5 else "err"
        out.append((name, f"{actual:.1f} бод, похибка {err:+.2f}%", lvl))
    if fam == "stm32":
        for ov in (16, 8):
            usartdiv = fclk / baud
            if ov == 16:
                brr = round(usartdiv)
                act = fclk / brr
                row(f"STM32 OVER8=0: BRR=0x{brr:04X}", act)
            else:
                d = round(2 * fclk / baud)
                brr = (d & 0xFFF0) | ((d & 0xF) >> 1)
                row(f"STM32 OVER8=1: BRR=0x{brr:04X}", 2 * fclk / d)
    elif fam == "avr":
        for u2x in (0, 1):
            div = 16 if u2x == 0 else 8
            ubrr = max(0, round(fclk / (div * baud) - 1))
            row(f"AVR U2X={u2x}: UBRR={ubrr}", fclk / (div * (ubrr + 1)))
    elif fam == "esp32":
        div = fclk / baud
        integ = int(div)
        frag = round((div - integ) * 16)
        if frag == 16:
            integ, frag = integ + 1, 0
        row(f"ESP32: CLKDIV={integ}, FRAG={frag}", fclk / (integ + frag / 16))
    else:
        d = round(fclk / (16 * baud))
        row(f"Дільник /16: {d}", fclk / (16 * d) if d else 0)
    out.append(("Допуск", "сумарна похибка обох сторін < ±2–3% (кадр 10 біт)"))
    return out, "STM32: fclk — частота шини USART (APB1/APB2). AVR: частота кварцу. ESP32: APB 80 МГц."


def c_timer(v):
    ftim, f, duty = num(v["ftim"]), num(v["f"]), num(v["duty"], 50)
    bits = bits_of(v["bits"], 16)
    if not ftim or not f:
        return [("Підказка", "Вкажіть частоту таймера і потрібну частоту")], ""
    top = 2 ** bits
    ticks = ftim / f
    best = None
    psc = max(0, math.ceil(ticks / top) - 1)
    for p in range(psc, min(psc + 64, 65536)):
        arr = round(ticks / (p + 1)) - 1
        if arr < 1 or arr >= top:
            continue
        act = ftim / ((p + 1) * (arr + 1))
        err = abs(act - f) / f
        if best is None or err < best[2] - 1e-12 or (abs(err - best[2]) < 1e-12 and arr > best[1]):
            best = (p, arr, err, act)
        if err == 0:
            break
    if not best:
        return [("Помилка", "Частота недосяжна", "err")], ""
    p, arr, err, act = best
    ccr = round((arr + 1) * duty / 100)
    return [("PSC", f"{p}"), ("ARR", f"{arr}"), ("Фактична частота", f"{eng(act, 'Гц', 6)} (похибка {err * 100:.4f}%)",
                                                   "ok" if err < 0.001 else "warn"),
            ("CCR для заповнення", f"{ccr} → {ccr / (arr + 1) * 100:.2f}%"),
            ("Роздільність ШІМ", f"{arr + 1} кроків ≈ {math.log2(arr + 1):.1f} біт"),
            ("Період тіку", eng((p + 1) / ftim, "с"))], \
        "STM32: якщо APB-дільник ≠ 1, частота таймера = 2 × PCLK. Режим PWM1: CCR/(ARR+1)."


def c_i2c(v):
    vcc, cb = num(v["vcc"]), num(v["cb"])
    mode = v["mode"]
    tr = {"100": 1000e-9, "400": 300e-9, "1000": 120e-9}[mode]
    vol, iol = (0.4, 3e-3) if mode != "1000" else (0.4, 20e-3)
    rmin = (vcc - vol) / iol
    rmax = tr / (0.8473 * cb)
    out = [("Rmin (струм стоку)", eng(rmin, "Ом")), ("Rmax (час фронту)", eng(rmax, "Ом"),
                                                       "ok" if rmax > rmin else "err")]
    if rmax > rmin:
        rec = nearest_e(math.sqrt(rmin * rmax), "E12")
        out.append(("Рекомендовано", eng(rec, "Ом") + f" (між {eng(rmin, 'Ом')} і {eng(rmax, 'Ом')})"))
    else:
        out.append(("Висновок", "Ємність шини завелика для цієї швидкості — знизьте швидкість/довжину або буфер (P82B715)", "err"))
    return out, "Ємність: ~10 пФ на пристрій + ~50–100 пФ/м дроту. Модулі часто мають свої підтяжки 4.7–10 кОм — вони паралельні."


def c_battery(v):
    cap = num(v["cap"])
    ia, isl = num(v["ia"]), num(v["isl"], 0) / 1000
    duty = num(v["duty"], 100) / 100
    derate = num(v["derate"], 85) / 100
    iavg = ia * duty + isl * (1 - duty)
    h = cap * derate / iavg if iavg else None
    out = [("Середній струм", f"{iavg:.3f} мА")]
    if h:
        out.append(("Час роботи", f"{h:.1f} год = {h / 24:.1f} доби" + (f" = {h / 24 / 30:.1f} міс." if h > 24 * 60 else "")))
    return out, "Сон: ESP32 deep-sleep ≈ 10 мкА (модуль), але DevKit з LDO/USB-UART споживає 5–15 мА."


def c_ntc(v):
    r25, b, rf = num(v["r25"]), num(v["b"]), num(v["rf"])
    bits, raw = bits_of(v["bits"], 12), num(v["raw"])
    t = num(v["t"])
    pos = v["pos"]
    out = []
    top = 2 ** bits - 1
    if raw is not None and 0 < raw < top:
        ratio = raw / top
        rntc = rf * ratio / (1 - ratio) if pos == "low" else rf * (1 - ratio) / ratio
        tk = 1 / (1 / 298.15 + math.log(rntc / r25) / b)
        out += [("R термістора", eng(rntc, "Ом")), ("Температура", f"{tk - 273.15:.2f} °C")]
    if t is not None:
        rt = r25 * math.exp(b * (1 / (t + 273.15) - 1 / 298.15))
        ratio = rt / (rt + rf) if pos == "low" else rf / (rt + rf)
        out += [(f"R при {t:g} °C", eng(rt, "Ом")), (f"Відлік АЦП при {t:g} °C", f"{ratio * top:.0f}")]
    return out, "pos=«NTC знизу»: Vcc — Rfix — ADC — NTC — GND. Таблицю для прошивки — у «Генераторі таблиць»."


def c_regulator(v):
    vref, vout, r1 = num(v["vref"]), num(v["vout"]), num(v["r1"])
    if not (vref and vout and r1) or vout <= vref:
        return [("Підказка", "Vout має бути > Vref")], ""
    r2 = r1 * (vout / vref - 1)
    out = [("R2 (верхній)", eng(r2, "Ом"))]
    for s in ("E24", "E96"):
        rr = nearest_e(r2, s)
        out.append((f"Найближчий {s}", f"{eng(rr, 'Ом')} → Vout = {vref * (1 + rr / r1):.3f} В"))
    return out, "Vout = Vref·(1 + R2/R1), R1 — нижній. LM317: Vref 1.25 В, R1 240 Ом. MP1584/LM2596-ADJ: 0.8/1.23 В."


def c_crystal(v):
    cl, cs = num(v["cl"]), num(v["cs"])
    c = 2 * (cl - cs)
    return [("C1 = C2", f"{c:.1f} пФ"), ("Найближчий E12", f"{eng(nearest_e(c * 1e-12, 'E12'), 'Ф')}")], \
        "C = 2·(CL − Cstray), Cstray ≈ 2–5 пФ."


def c_resistor_code(v):
    out = []
    r = num(v["r"])
    if r:
        for nb in (4, 5):
            res = color_bands(r, nb)
            if res:
                bands, val = res
                tol = "золотий (±5%)" if nb == 4 else "коричневий (±1%)"
                out.append((f"{nb} смуг", " · ".join(b[0] for b in bands) + f" · {tol}", "colors:" + ",".join(b[1] for b in bands)))
        e3 = round(r / 10 ** max(0, math.floor(math.log10(r)) - 1)) if r >= 10 else None
        if r >= 10:
            exp = math.floor(math.log10(r)) - 1
            out.append(("SMD (3 цифри)", f"{int(round(r / 10 ** exp)):02d}{exp}"))
        elif r < 10:
            out.append(("SMD", f"{r:g}".replace(".", "R")))
        _ = e3
    code = v["code"].strip()
    if code:
        val = smd_code(code)
        out.append((f"Код «{code}»", eng(val, "Ом") if val is not None else "не розпізнано", "ok" if val else "err"))
    return out, "SMD: 472 = 47·10² = 4.7 кОм, 4R7 = 4.7 Ом, 1002 = 10 кОм, 01C (EIA-96) = 10 кОм."


def c_adc(v):
    bits, vref, raw, volt = bits_of(v["bits"], 12), num(v["vref"]), num(v["raw"]), num(v["volt"])
    top = 2 ** bits - 1
    out = [("1 LSB", f"{vref / (top + 1) * 1000:.4f} мВ")]
    if raw is not None:
        out.append((f"Відлік {raw:g} →", f"{raw / top * vref:.4f} В"))
    if volt is not None:
        out.append((f"{volt:g} В →", f"{volt / vref * top:.0f}"))
    return out, "ESP32: АЦП нелінійний біля 0 і > 2.5 В (атенюація 11 дБ) — використовуйте analogReadMilliVolts()/калібрування."


CALCS = [
    {"key": "led", "name": "💡 Резистор для світлодіода", "fn": c_led, "inputs": [
        ("vs", "Напруга живлення", "3.3", "В"), ("color", "Колір", "red", "", [(a, b) for a, b, _ in LED_VF]),
        ("vf", "Своя Vf", "2.0", "В"), ("i", "Струм", "10", "мА"), ("n", "LED послідовно", "1", "шт")]},
    {"key": "div", "name": "➗ Дільник напруги / АЦП", "fn": c_divider, "inputs": [
        ("vin", "Vin (макс.)", "12", "В"), ("r1", "R1 (верхній)", "100k", "Ом"), ("r2", "R2 (нижній)", "33k", "Ом"),
        ("vadc", "Макс. напруга АЦП", "3.3", "В"), ("bits", "Розрядність АЦП", "12", "біт")]},
    {"key": "adc", "name": "📏 АЦП: відлік ↔ напруга", "fn": c_adc, "inputs": [
        ("bits", "Розрядність", "12", "біт"), ("vref", "Vref", "3.3", "В"), ("raw", "Відлік", "2048", ""),
        ("volt", "Напруга", "1.65", "В")]},
    {"key": "rc", "name": "〰 RC-фільтр", "fn": c_rc, "inputs": [
        ("r", "R", "10k", "Ом"), ("c", "C", "100n", "Ф"), ("f", "Бажана fc", "1k", "Гц")]},
    {"key": "ohm", "name": "Ω Закон Ома / потужність", "fn": c_ohm, "inputs": [
        ("v", "U", "5", "В"), ("i", "I", "", "мА"), ("r", "R", "220", "Ом"), ("p", "P", "", "мВт")]},
    {"key": "code", "name": "🎨 Маркування резисторів", "fn": c_resistor_code, "inputs": [
        ("r", "Опір", "4.7k", "Ом"), ("code", "SMD-код", "472", "")]},
    {"key": "uart", "name": "🔌 UART: похибка швидкості", "fn": c_uart, "inputs": [
        ("fam", "МК", "stm32", "", [("stm32", "STM32 (USART)"), ("avr", "AVR (Arduino)"), ("esp32", "ESP32"),
                                    ("generic", "Дільник /16")]),
        ("fclk", "Частота шини / кварцу", "72M", "Гц"), ("baud", "Швидкість", "115200", "бод")]},
    {"key": "tim", "name": "⏱ Таймер STM32: PSC/ARR/ШІМ", "fn": c_timer, "inputs": [
        ("ftim", "Частота таймера", "72M", "Гц"), ("f", "Потрібна частота", "50", "Гц"), ("duty", "Заповнення", "7.5", "%"),
        ("bits", "Розрядність таймера", "16", "біт")]},
    {"key": "i2c", "name": "🔗 Підтяжки I2C", "fn": c_i2c, "inputs": [
        ("vcc", "Vcc", "3.3", "В"), ("cb", "Ємність шини", "100p", "Ф"),
        ("mode", "Швидкість", "400", "", [("100", "Standard 100 кГц"), ("400", "Fast 400 кГц"), ("1000", "Fast+ 1 МГц")])]},
    {"key": "bat", "name": "🔋 Час роботи від батареї", "fn": c_battery, "inputs": [
        ("cap", "Ємність", "2200", "мА·год"), ("ia", "Струм активний", "80", "мА"), ("isl", "Струм у сні", "15", "мкА"),
        ("duty", "Частка часу активний", "5", "%"), ("derate", "Корисна ємність", "85", "%")]},
    {"key": "ntc", "name": "🌡 NTC-термістор", "fn": c_ntc, "inputs": [
        ("r25", "R25", "10k", "Ом"), ("b", "B (β)", "3950", ""), ("rf", "Фіксований R", "10k", "Ом"),
        ("pos", "Схема", "low", "", [("low", "NTC знизу (до GND)"), ("high", "NTC зверху (до Vcc)")]),
        ("bits", "АЦП", "12", "біт"), ("raw", "Відлік", "2048", ""), ("t", "Температура", "25", "°C")]},
    {"key": "reg", "name": "⚙ Дільник зворотного зв'язку (LM317 / DC-DC)", "fn": c_regulator, "inputs": [
        ("vref", "Vref", "1.25", "В"), ("vout", "Потрібна Vout", "5", "В"), ("r1", "R1 (нижній)", "240", "Ом")]},
    {"key": "xtal", "name": "💎 Конденсатори кварцу", "fn": c_crystal, "inputs": [
        ("cl", "CL кварцу (з datasheet)", "12", "пФ"), ("cs", "Паразитна ємність", "3", "пФ")]},
]

# Додаткові калькулятори (живлення, CAN, PCB, ключі, IWDG, РЧ, обмін) — окремий модуль, щоб файл не розростався
from .calcs_extra import EXTRA_CALCS  # noqa: E402
CALCS += EXTRA_CALCS
