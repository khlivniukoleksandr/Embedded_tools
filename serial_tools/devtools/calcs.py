"""Калькулятори для схемотехніки та МК. Кожен калькулятор — опис входів і функція, що повертає рядки результату.

Вхід: (key, назва, типове значення, одиниця[, варіанти]). Значення вводяться як текст: «4.7k», «100n», «16M», «3.3».
Результат: список (назва, значення[, рівень]) + необов'язкова примітка."""
from core.i18n import _T, _TF
import math

SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
      "R": 1}


def num(s, default=None):
    """'4.7k' → 4700, '4k7' → 4700, '100n' → 1e-7, '16M' → 16e6, '1e-3' → 0.001."""
    s = str(s).strip().replace(",", ".").replace(" ", "").replace("Ω", "").replace("Ом", "").replace("Ohm", "")
    for unit in ("Hz", _T("Гц"), "F", _T("Ф"), "V", _T("В"), "A", _T("А"), "s", _T("с"), _T("мА·год"), "mAh", "%", "°C"):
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
    for p, m in ((_T("Г"), 1e9), (_T("М"), 1e6), (_T("к"), 1e3), ("", 1), (_T("м"), 1e-3), (_T("мк"), 1e-6), (_T("н"), 1e-9), (_T("п"), 1e-12)):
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
COLORS = [_T("чорний"), _T("коричневий"), _T("червоний"), _T("оранжевий"), _T("жовтий"), _T("зелений"), _T("синій"), _T("фіолетовий"), _T("сірий"), _T("білий")]
COLOR_HEX = ["#111111", "#7c3f00", "#dc2626", "#f97316", "#facc15", "#16a34a", "#2563eb", "#7c3aed", "#9ca3af", "#f9fafb"]
MULT_COLORS = {-2: (_T("срібний"), "#c0c0c0"), -1: (_T("золотий"), "#d4af37")}
TOL = {1: _T("коричневий (±1%)"), 2: _T("червоний (±2%)"), 0.5: _T("зелений (±0.5%)"), 5: _T("золотий (±5%)"), 10: _T("срібний (±10%)")}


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
LED_VF = [("red", _T("червоний ≈ 2.0 В"), 2.0), ("yellow", _T("жовтий ≈ 2.1 В"), 2.1), ("green", _T("зелений (старий) ≈ 2.2 В"), 2.2),
          ("green_hb", _T("зелений яскравий ≈ 3.0 В"), 3.0), ("blue", _T("синій ≈ 3.1 В"), 3.1), ("white", _T("білий ≈ 3.1 В"), 3.1),
          ("ir", _T("ІЧ 940 нм ≈ 1.3 В"), 1.3), ("custom", _T("свій (поле нижче)"), None)]


def c_led(v):
    vs, i = num(v["vs"]), num(v["i"]) / 1000
    col = v["color"]
    vf = next((x[2] for x in LED_VF if x[0] == col), None)
    if vf is None:
        vf = num(v["vf"])
    n = min(1000, max(1, int(num(v["n"], 1) or 1)))
    vf_tot = vf * n
    if vs <= vf_tot:
        return [(_T("Помилка"), _TF('Напруги {0:g} В не вистачає на {1}×{2:g} В', vs, n, vf), "err")], ""
    r = (vs - vf_tot) / i
    out = [(_T("Розрахунковий R"), eng(r, _T("Ом"))), (_T("Падіння на LED"), _TF('{0:g} В', vf_tot))]
    for s in ("E12", "E24"):
        rr = nearest_e(r, s, "up")
        ia = (vs - vf_tot) / rr * 1000
        out.append((_TF('Найближчий {0} (≥)', s), _TF('{0} → {1:.1f} мА, {2:.0f} мВт на R', eng(rr, _T('Ом')), ia, (vs - vf_tot) ** 2 / rr * 1000)))
    p = (vs - vf_tot) * i
    out.append((_T("Потужність резистора"), _TF('{0:.0f} мВт → брати ≥ {1} Вт', p * 1000, '0.125' if p < 0.06 else '0.25' if p < 0.12 else '0.5' if p < 0.25 else '1'),
                "warn" if p > 0.25 else "ok"))
    note = ""
    if i > 0.012:
        note = _T("З GPIO краще ≤ 10–12 мА (ESP32 до 20–40 мА, STM32 до 20–25 мА на пін, але сумарний струм порту обмежений).")
    return out, note


def c_divider(v):
    vin, r1, r2 = num(v["vin"]), num(v["r1"]), num(v["r2"])
    vadc, bits = num(v["vadc"]), bits_of(v["bits"], 12)
    out = []
    if r1 and r2:
        k = r2 / (r1 + r2)
        vout = vin * k
        out += [("Vout", _TF('{0:.4g} В', vout), "err" if vadc and vout > vadc else "ok"), (_T("Коефіцієнт"), _TF('{0:.5f} (×{1:.4f} назад)', k, 1 / k)),
                (_T("Струм через дільник"), _TF('{0:.1f} мкА', vin / (r1 + r2) * 1e6)), (_T("Вихідний опір"), eng(r1 * r2 / (r1 + r2), _T("Ом")))]
        if vadc:
            lsb = vadc / (2 ** bits) / k
            out.append((_T("1 відлік АЦП ="), _TF('{0:.3f} мВ на вході', lsb * 1000)))
            out.append((_T("Макс. вимірювана Vin"), _TF('{0:.3g} В', vadc / k)))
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
            out.append((_T("Підбір (E24) під Vadc"), _TF('R1 = {0}, R2 = {1} → Vout max {2:.3g} В', eng(best[0], _T('Ом')), eng(best[1], _T('Ом')), vin * best[2])))
    note = _T("Для АЦП ESP32 вихідний опір дільника ≤ 10–50 кОм або конденсатор 100 нФ на вході АЦП.")
    return out, note


def c_rc(v):
    r, c, f = num(v["r"]), num(v["c"]), num(v["f"])
    out = []
    if r and c:
        tau = r * c
        out += [(_T("Частота зрізу fc"), eng(1 / (2 * math.pi * tau), _T("Гц"))), ("τ = RC", eng(tau, _T("с"))),
                (_T("Встановлення 99% (5τ)"), eng(5 * tau, _T("с")))]
    if f and c:
        rr = 1 / (2 * math.pi * f * c)
        out.append((_TF('R для {0} при C', eng(f, _T('Гц'))), f"{eng(rr, _T('Ом'))} (E24: {eng(nearest_e(rr, 'E24'), _T('Ом'))})"))
    if f and r:
        cc = 1 / (2 * math.pi * f * r)
        out.append((_TF('C для {0} при R', eng(f, _T('Гц'))), f"{eng(cc, _T('Ф'))} (E6: {eng(nearest_e(cc, 'E6'), _T('Ф'))})"))
    return out, _T("Фільтр першого порядку: −3 дБ на fc, далі −20 дБ/декаду.")


def c_ohm(v):
    V, I, R, P = (num(v[k]) for k in ("v", "i", "r", "p"))
    I = I / 1000 if I is not None else None
    P = P / 1000 if P is not None else None
    known = sum(x is not None for x in (V, I, R, P))
    if known < 2:
        return [(_T("Підказка"), _T("Заповніть будь-які два поля"))], ""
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
    return [("U", _TF('{0:.4g} В', V)), ("I", _TF('{0:.4g} мА', I * 1000)), ("R", eng(R, _T("Ом"))), ("P", _TF('{0:.4g} мВт', P * 1000))], ""


def c_uart(v):
    fclk, baud = num(v["fclk"]), num(v["baud"])
    fam = v["fam"]
    out = []
    if not fclk or not baud:
        return [(_T("Підказка"), _T("Вкажіть частоту і швидкість"))], ""

    def row(name, actual):
        err = (actual - baud) / baud * 100
        lvl = "ok" if abs(err) < 1.5 else "warn" if abs(err) < 2.5 else "err"
        out.append((name, _TF('{0:.1f} бод, похибка {1:+.2f}%', actual, err), lvl))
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
        row(_TF('Дільник /16: {0}', d), fclk / (16 * d) if d else 0)
    out.append((_T("Допуск"), _T("сумарна похибка обох сторін < ±2–3% (кадр 10 біт)")))
    return out, _T("STM32: fclk — частота шини USART (APB1/APB2). AVR: частота кварцу. ESP32: APB 80 МГц.")


def c_timer(v):
    ftim, f, duty = num(v["ftim"]), num(v["f"]), num(v["duty"], 50)
    bits = bits_of(v["bits"], 16)
    if not ftim or not f:
        return [(_T("Підказка"), _T("Вкажіть частоту таймера і потрібну частоту"))], ""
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
        return [(_T("Помилка"), _T("Частота недосяжна"), "err")], ""
    p, arr, err, act = best
    ccr = round((arr + 1) * duty / 100)
    return [("PSC", f"{p}"), ("ARR", f"{arr}"), (_T("Фактична частота"), _TF('{0} (похибка {1:.4f}%)', eng(act, _T('Гц'), 6), err * 100),
                                                   "ok" if err < 0.001 else "warn"),
            (_T("CCR для заповнення"), f"{ccr} → {ccr / (arr + 1) * 100:.2f}%"),
            (_T("Роздільність ШІМ"), _TF('{0} кроків ≈ {1:.1f} біт', arr + 1, math.log2(arr + 1))),
            (_T("Період тіку"), eng((p + 1) / ftim, _T("с")))], \
        _T("STM32: якщо APB-дільник ≠ 1, частота таймера = 2 × PCLK. Режим PWM1: CCR/(ARR+1).")


def c_i2c(v):
    vcc, cb = num(v["vcc"]), num(v["cb"])
    mode = v["mode"]
    tr = {"100": 1000e-9, "400": 300e-9, "1000": 120e-9}[mode]
    vol, iol = (0.4, 3e-3) if mode != "1000" else (0.4, 20e-3)
    rmin = (vcc - vol) / iol
    rmax = tr / (0.8473 * cb)
    out = [(_T("Rmin (струм стоку)"), eng(rmin, _T("Ом"))), (_T("Rmax (час фронту)"), eng(rmax, _T("Ом")),
                                                       "ok" if rmax > rmin else "err")]
    if rmax > rmin:
        rec = nearest_e(math.sqrt(rmin * rmax), "E12")
        out.append((_T("Рекомендовано"), eng(rec, _T("Ом")) + _TF(' (між {0} і {1})', eng(rmin, _T('Ом')), eng(rmax, _T('Ом')))))
    else:
        out.append((_T("Висновок"), _T("Ємність шини завелика для цієї швидкості — знизьте швидкість/довжину або буфер (P82B715)"), "err"))
    return out, _T("Ємність: ~10 пФ на пристрій + ~50–100 пФ/м дроту. Модулі часто мають свої підтяжки 4.7–10 кОм — вони паралельні.")


def c_battery(v):
    cap = num(v["cap"])
    ia, isl = num(v["ia"]), num(v["isl"], 0) / 1000
    duty = num(v["duty"], 100) / 100
    derate = num(v["derate"], 85) / 100
    iavg = ia * duty + isl * (1 - duty)
    h = cap * derate / iavg if iavg else None
    out = [(_T("Середній струм"), _TF('{0:.3f} мА', iavg))]
    if h:
        out.append((_T("Час роботи"), _TF('{0:.1f} год = {1:.1f} доби', h, h / 24) + (_TF(' = {0:.1f} міс.', h / 24 / 30) if h > 24 * 60 else "")))
    return out, _T("Сон: ESP32 deep-sleep ≈ 10 мкА (модуль), але DevKit з LDO/USB-UART споживає 5–15 мА.")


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
        out += [(_T("R термістора"), eng(rntc, _T("Ом"))), (_T("Температура"), f"{tk - 273.15:.2f} °C")]
    if t is not None:
        rt = r25 * math.exp(b * (1 / (t + 273.15) - 1 / 298.15))
        ratio = rt / (rt + rf) if pos == "low" else rf / (rt + rf)
        out += [(_TF('R при {0:g} °C', t), eng(rt, _T("Ом"))), (_TF('Відлік АЦП при {0:g} °C', t), f"{ratio * top:.0f}")]
    return out, _T("pos=«NTC знизу»: Vcc — Rfix — ADC — NTC — GND. Таблицю для прошивки — у «Генераторі таблиць».")


def c_regulator(v):
    vref, vout, r1 = num(v["vref"]), num(v["vout"]), num(v["r1"])
    if not (vref and vout and r1) or vout <= vref:
        return [(_T("Підказка"), _T("Vout має бути > Vref"))], ""
    r2 = r1 * (vout / vref - 1)
    out = [(_T("R2 (верхній)"), eng(r2, _T("Ом")))]
    for s in ("E24", "E96"):
        rr = nearest_e(r2, s)
        out.append((_TF('Найближчий {0}', s), _TF('{0} → Vout = {1:.3f} В', eng(rr, _T('Ом')), vref * (1 + rr / r1))))
    return out, _T("Vout = Vref·(1 + R2/R1), R1 — нижній. LM317: Vref 1.25 В, R1 240 Ом. MP1584/LM2596-ADJ: 0.8/1.23 В.")


def c_crystal(v):
    cl, cs = num(v["cl"]), num(v["cs"])
    c = 2 * (cl - cs)
    return [("C1 = C2", _TF('{0:.1f} пФ', c)), (_T("Найближчий E12"), f"{eng(nearest_e(c * 1e-12, 'E12'), _T('Ф'))}")], \
        _T("C = 2·(CL − Cstray), Cstray ≈ 2–5 пФ.")


def c_resistor_code(v):
    out = []
    r = num(v["r"])
    if r:
        for nb in (4, 5):
            res = color_bands(r, nb)
            if res:
                bands, val = res
                tol = _T("золотий (±5%)") if nb == 4 else _T("коричневий (±1%)")
                out.append((_TF('{0} смуг', nb), " · ".join(b[0] for b in bands) + f" · {tol}", "colors:" + ",".join(b[1] for b in bands)))
        e3 = round(r / 10 ** max(0, math.floor(math.log10(r)) - 1)) if r >= 10 else None
        if r >= 10:
            exp = math.floor(math.log10(r)) - 1
            out.append((_T("SMD (3 цифри)"), f"{int(round(r / 10 ** exp)):02d}{exp}"))
        elif r < 10:
            out.append(("SMD", f"{r:g}".replace(".", "R")))
        _ = e3
    code = v["code"].strip()
    if code:
        val = smd_code(code)
        out.append((_TF('Код «{0}»', code), eng(val, _T("Ом")) if val is not None else _T("не розпізнано"), "ok" if val else "err"))
    return out, _T("SMD: 472 = 47·10² = 4.7 кОм, 4R7 = 4.7 Ом, 1002 = 10 кОм, 01C (EIA-96) = 10 кОм.")


def c_adc(v):
    bits, vref, raw, volt = bits_of(v["bits"], 12), num(v["vref"]), num(v["raw"]), num(v["volt"])
    top = 2 ** bits - 1
    out = [("1 LSB", _TF('{0:.4f} мВ', vref / (top + 1) * 1000))]
    if raw is not None:
        out.append((_TF('Відлік {0:g} →', raw), _TF('{0:.4f} В', raw / top * vref)))
    if volt is not None:
        out.append((_TF('{0:g} В →', volt), f"{volt / vref * top:.0f}"))
    return out, _T("ESP32: АЦП нелінійний біля 0 і > 2.5 В (атенюація 11 дБ) — використовуйте analogReadMilliVolts()/калібрування.")


CALCS = [
    {"key": "led", "name": _T("💡 Резистор для світлодіода"), "fn": c_led, "inputs": [
        ("vs", _T("Напруга живлення"), "3.3", _T("В")), ("color", _T("Колір"), "red", "", [(a, b) for a, b, _ in LED_VF]),
        ("vf", _T("Своя Vf"), "2.0", _T("В")), ("i", _T("Струм"), "10", _T("мА")), ("n", _T("LED послідовно"), "1", _T("шт"))]},
    {"key": "div", "name": _T("➗ Дільник напруги / АЦП"), "fn": c_divider, "inputs": [
        ("vin", _T("Vin (макс.)"), "12", _T("В")), ("r1", _T("R1 (верхній)"), "100k", _T("Ом")), ("r2", _T("R2 (нижній)"), "33k", _T("Ом")),
        ("vadc", _T("Макс. напруга АЦП"), "3.3", _T("В")), ("bits", _T("Розрядність АЦП"), "12", _T("біт"))]},
    {"key": "adc", "name": _T("📏 АЦП: відлік ↔ напруга"), "fn": c_adc, "inputs": [
        ("bits", _T("Розрядність"), "12", _T("біт")), ("vref", "Vref", "3.3", _T("В")), ("raw", _T("Відлік"), "2048", ""),
        ("volt", _T("Напруга"), "1.65", _T("В"))]},
    {"key": "rc", "name": _T("〰 RC-фільтр"), "fn": c_rc, "inputs": [
        ("r", "R", "10k", _T("Ом")), ("c", "C", "100n", _T("Ф")), ("f", _T("Бажана fc"), "1k", _T("Гц"))]},
    {"key": "ohm", "name": _T("Ω Закон Ома / потужність"), "fn": c_ohm, "inputs": [
        ("v", "U", "5", _T("В")), ("i", "I", "", _T("мА")), ("r", "R", "220", _T("Ом")), ("p", "P", "", _T("мВт"))]},
    {"key": "code", "name": _T("🎨 Маркування резисторів"), "fn": c_resistor_code, "inputs": [
        ("r", _T("Опір"), "4.7k", _T("Ом")), ("code", _T("SMD-код"), "472", "")]},
    {"key": "uart", "name": _T("🔌 UART: похибка швидкості"), "fn": c_uart, "inputs": [
        ("fam", _T("МК"), "stm32", "", [("stm32", "STM32 (USART)"), ("avr", "AVR (Arduino)"), ("esp32", "ESP32"),
                                    ("generic", _T("Дільник /16"))]),
        ("fclk", _T("Частота шини / кварцу"), "72M", _T("Гц")), ("baud", _T("Швидкість"), "115200", _T("бод"))]},
    {"key": "tim", "name": _T("⏱ Таймер STM32: PSC/ARR/ШІМ"), "fn": c_timer, "inputs": [
        ("ftim", _T("Частота таймера"), "72M", _T("Гц")), ("f", _T("Потрібна частота"), "50", _T("Гц")), ("duty", _T("Заповнення"), "7.5", "%"),
        ("bits", _T("Розрядність таймера"), "16", _T("біт"))]},
    {"key": "i2c", "name": _T("🔗 Підтяжки I2C"), "fn": c_i2c, "inputs": [
        ("vcc", "Vcc", "3.3", _T("В")), ("cb", _T("Ємність шини"), "100p", _T("Ф")),
        ("mode", _T("Швидкість"), "400", "", [("100", _T("Standard 100 кГц")), ("400", _T("Fast 400 кГц")), ("1000", _T("Fast+ 1 МГц"))])]},
    {"key": "bat", "name": _T("🔋 Час роботи від батареї"), "fn": c_battery, "inputs": [
        ("cap", _T("Ємність"), "2200", _T("мА·год")), ("ia", _T("Струм активний"), "80", _T("мА")), ("isl", _T("Струм у сні"), "15", _T("мкА")),
        ("duty", _T("Частка часу активний"), "5", "%"), ("derate", _T("Корисна ємність"), "85", "%")]},
    {"key": "ntc", "name": _T("🌡 NTC-термістор"), "fn": c_ntc, "inputs": [
        ("r25", "R25", "10k", _T("Ом")), ("b", "B (β)", "3950", ""), ("rf", _T("Фіксований R"), "10k", _T("Ом")),
        ("pos", _T("Схема"), "low", "", [("low", _T("NTC знизу (до GND)")), ("high", _T("NTC зверху (до Vcc)"))]),
        ("bits", _T("АЦП"), "12", _T("біт")), ("raw", _T("Відлік"), "2048", ""), ("t", _T("Температура"), "25", "°C")]},
    {"key": "reg", "name": _T("⚙ Дільник зворотного зв'язку (LM317 / DC-DC)"), "fn": c_regulator, "inputs": [
        ("vref", "Vref", "1.25", _T("В")), ("vout", _T("Потрібна Vout"), "5", _T("В")), ("r1", _T("R1 (нижній)"), "240", _T("Ом"))]},
    {"key": "xtal", "name": _T("💎 Конденсатори кварцу"), "fn": c_crystal, "inputs": [
        ("cl", _T("CL кварцу (з datasheet)"), "12", _T("пФ")), ("cs", _T("Паразитна ємність"), "3", _T("пФ"))]},
]

# Додаткові калькулятори (живлення, CAN, PCB, ключі, IWDG, РЧ, обмін) — окремий модуль, щоб файл не розростався
from .calcs_extra import EXTRA_CALCS  # noqa: E402
CALCS += EXTRA_CALCS
