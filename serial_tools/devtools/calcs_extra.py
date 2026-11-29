"""Додаткові калькулятори: живлення (LDO, buck/boost), CAN-таймінги, доріжки PCB, ключі, IWDG, РЧ, швидкість обміну.

Формат той самий, що й у calcs.py: функція отримує dict текстових значень і повертає (рядки, примітка),
рядок = (назва, значення[, рівень ok/warn/err/info])."""
from core.i18n import _T, _TF
import math

from .calcs import eng, nearest_e, num


def _lvl(value, warn, err):
    return "err" if value >= err else "warn" if value >= warn else "ok"


# ------------------------------ живлення ------------------------------
def c_ldo(v):
    vin, vout = num(v["vin"]), num(v["vout"])
    i = (num(v["i"]) or 0) / 1000
    iq = (num(v["iq"]) or 0) / 1000
    theta, ta = num(v["theta"]), num(v["ta"], 25)
    tjmax = num(v["tjmax"], 125)
    if not (vin and vout and theta) or vin <= vout:
        return [(_T("Підказка"), _T("Vin має бути більшою за Vout"))], ""
    pd = (vin - vout) * i + vin * iq
    tj = ta + pd * theta
    eff = vout * i / (vin * (i + iq)) * 100 if (i + iq) else 0
    pmax = (tjmax - ta) / theta
    imax = max(0.0, (pmax - vin * iq) / (vin - vout)) if vin > vout else 0
    return [
        (_T("Розсіювана потужність"), eng(pd, _T("Вт"))),
        (_T("Температура кристала Tj"), f"{tj:.1f} °C", _lvl(tj, tjmax - 25, tjmax)),
        (_T("Запас до Tj max"), f"{tjmax - tj:.1f} °C", _lvl(-(tjmax - tj), -25, 0)),
        (_T("ККД"), f"{eff:.1f} %", "warn" if eff < 50 else ""),
        (_T("Макс. струм при цьому корпусі"), eng(imax, _T("А"))),
    ], (_T("Pd = (Vin − Vout)·I + Vin·Iq, Tj = Ta + Pd·θJA. Типові θJA: SOT-23-5 ≈ 200, SOT-223 ≈ 60–90, "
        "DPAK ≈ 50–80, TO-220 без радіатора ≈ 50 °C/Вт. Великий перепад напруги — краще DC-DC."))


def c_smps(v):
    topo = v["topo"]
    vin, vout = num(v["vin"]), num(v["vout"])
    iout, fsw = num(v["iout"]), num(v["fsw"])
    r = (num(v["ripple"]) or 30) / 100
    dv = (num(v["dv"]) or 20) / 1000
    eta = (num(v["eta"]) or 90) / 100
    if not (vin and vout and iout and fsw):
        return [(_T("Підказка"), _T("Заповніть Vin, Vout, Iout і частоту"))], ""
    if topo == "buck":
        if vout >= vin:
            return [(_T("Помилка"), _T("Для buck Vout має бути меншою за Vin"), "err")], ""
        d = vout / (vin * eta)
        di = r * iout
        lmin = (vin - vout) * d / (fsw * di)
        ipk = iout + di / 2
        cout = di / (8 * fsw * dv)
        iin = vout * iout / (vin * eta)
        rows = [(_T("Коефіцієнт заповнення D"), f"{d * 100:.1f} %", "warn" if d > 0.9 else ""),
                (_T("Пульсації струму ΔI"), eng(di, _T("А"))),
                (_T("Індуктивність L (мін.)"), eng(lmin, _T("Гн"))),
                (_T("Найближча стандартна L"), eng(nearest_e(lmin, "E6", "up"), _T("Гн"))),
                (_T("Піковий струм дроселя"), eng(ipk, _T("А"))),
                (_T("Вихідна ємність (мін., за ΔV)"), eng(cout, _T("Ф"))),
                (_T("Вхідний струм"), eng(iin, _T("А")))]
    else:
        if vout <= vin:
            return [(_T("Помилка"), _T("Для boost Vout має бути більшою за Vin"), "err")], ""
        d = 1 - vin * eta / vout
        iin = iout / (1 - d)
        di = r * iin
        lmin = vin * d / (fsw * di)
        ipk = iin + di / 2
        cout = iout * d / (fsw * dv)
        rows = [(_T("Коефіцієнт заповнення D"), f"{d * 100:.1f} %", "warn" if d > 0.85 else ""),
                (_T("Середній струм дроселя"), eng(iin, _T("А"))),
                (_T("Пульсації струму ΔI"), eng(di, _T("А"))),
                (_T("Індуктивність L (мін.)"), eng(lmin, _T("Гн"))),
                (_T("Найближча стандартна L"), eng(nearest_e(lmin, "E6", "up"), _T("Гн"))),
                (_T("Піковий струм дроселя / ключа"), eng(ipk, _T("А"))),
                (_T("Вихідна ємність (мін., за ΔV)"), eng(cout, _T("Ф")))]
    return rows, (_T("Струм насичення дроселя бери ≥ 1.3 × піковий. ESR вихідного конденсатора додає ΔV ≈ ΔI·ESR — "
                  "для малих пульсацій ставте кераміку X7R. Значення приблизні, звіряйте з datasheet контролера."))


# ------------------------------ CAN ------------------------------
def c_can(v):
    fclk, rate = num(v["fclk"]), num(v["rate"])
    sp_t = (num(v["sp"]) or 87.5) / 100
    fam = v["fam"]
    if not (fclk and rate):
        return [(_T("Підказка"), _T("Вкажіть частоту шини і швидкість CAN"))], ""
    ts1_max, ts2_max, brp_max = (16, 8, 1024) if fam == "bxcan" else (256, 128, 512)
    cands = []
    for brp in range(1, brp_max + 1):
        tq_total = fclk / (brp * rate)
        n = round(tq_total)
        if n < 8 or n > 1 + ts1_max + ts2_max or abs(tq_total - n) > 1e-6 * n:
            continue
        ts2 = max(1, min(ts2_max, round(n * (1 - sp_t))))
        ts1 = n - 1 - ts2
        if not (1 <= ts1 <= ts1_max):
            continue
        sp = (1 + ts1) / n
        cands.append((abs(sp - sp_t), -n, brp, ts1, ts2, n, sp))
    if not cands:
        return [(_T("Помилка"), _T("Точного поділу не знайдено — змініть частоту тактування"), "err")], ""
    cands.sort()
    rows = []
    for i, (_, _, brp, ts1, ts2, n, sp) in enumerate(cands[:6]):
        sjw = min(4 if fam == "bxcan" else ts2, ts2)
        if fam == "bxcan":
            reg = f"BTR=0x{((sjw - 1) << 24) | ((ts2 - 1) << 20) | ((ts1 - 1) << 16) | (brp - 1):08X}"
        else:
            reg = f"NBTP: NBRP={brp - 1} NTSEG1={ts1 - 1} NTSEG2={ts2 - 1} NSJW={sjw - 1}"
        rows.append((f"{'★ ' if i == 0 else ''}BRP={brp}, {n} tq",
                     f"TS1={ts1} TS2={ts2} SJW={sjw} · SP {sp * 100:.1f}% · {reg}",
                     "ok" if abs(sp - sp_t) < 0.02 else "warn"))
    return rows, (_T("Bit = 1 (sync) + TS1 + TS2 квантів. Рекомендована точка вибірки: 87.5% (CANopen) для ≤ 800 кбіт/с, "
                  "75–80% для 1 Мбіт/с. Перевага — більше квантів на біт (точніше підлаштування)."))


# ------------------------------ PCB ------------------------------
def c_trace(v):
    i, dt = num(v["i"]), num(v["dt"], 10)
    oz = num(v["oz"], 1)
    layer = v["layer"]
    length = (num(v["len"]) or 0) / 1000
    if not (i and dt and oz):
        return [(_T("Підказка"), _T("Вкажіть струм, нагрів і товщину міді"))], ""
    k = 0.048 if layer == "ext" else 0.024
    area_mil2 = (i / (k * dt ** 0.44)) ** (1 / 0.725)
    t_mil = 1.378 * oz
    w_mil = area_mil2 / t_mil
    w_m = w_mil * 25.4e-6
    t_m = t_mil * 25.4e-6
    rows = [(_T("Мін. ширина доріжки"), _TF('{0:.3f} мм ({1:.1f} mil)', w_m * 1000, w_mil)),
            (_T("Товщина міді"), _TF('{0:.1f} мкм', t_m * 1e6))]
    if length:
        res = 1.72e-8 * length / (w_m * t_m)
        rows += [(_T("Опір доріжки"), eng(res, _T("Ом"))), (_T("Спад напруги"), eng(res * i, _T("В"))),
                 (_T("Втрати"), eng(res * i * i, _T("Вт")))]
    return rows, (_T("IPC-2221: зовнішні шари k = 0.048, внутрішні k = 0.024. 1 oz ≈ 35 мкм. "
                  "Для сильнострумових ліній додайте запас 20–50% і полігони/переходи паралельно."))


# ------------------------------ ключі ------------------------------
def c_switch(v):
    vdrv, vbe = num(v["vdrv"]), num(v["vbe"], 0.7)
    ic = (num(v["ic"]) or 0) / 1000
    hfe, k = num(v["hfe"]), num(v["k"], 5)
    igpio = (num(v["igpio"]) or 0) / 1000
    if not (vdrv and ic and hfe) or vdrv <= vbe:
        return [(_T("Підказка"), _T("Вкажіть напругу керування > Vbe, струм навантаження і hFE"))], ""
    ib = ic / hfe * k
    rb = (vdrv - vbe) / ib
    rb_e = nearest_e(rb, "E24", "down")
    ib_e = (vdrv - vbe) / rb_e
    return [(_T("Струм бази (з запасом)"), eng(ib, _T("А"))),
            (_T("Rb розрахунковий"), eng(rb, _T("Ом"))),
            (_T("Rb (E24, вниз)"), eng(rb_e, _T("Ом"))),
            (_T("Фактичний Ib"), eng(ib_e, _T("А")), "err" if igpio and ib_e > igpio else "ok"),
            (_T("Запас насичення"), f"×{ib_e * hfe / ic:.1f}")], \
        (_T("Коефіцієнт запасу 3–10 гарантує насичення (Vce(sat) ≈ 0.1–0.3 В). Між базою і емітером — 10–100 кОм, "
         "для індуктивного навантаження обов'язково зворотний діод. Для струмів > 0.5 А — logic-level MOSFET."))


# ------------------------------ STM32 IWDG ------------------------------
def c_iwdg(v):
    lsi = num(v["lsi"], 32000)
    target = num(v["t"])
    rows = []
    best = None
    for pr, div in enumerate((4, 8, 16, 32, 64, 128, 256)):
        tmax = div * 4096 / lsi
        if target:
            rl = round(target * lsi / div) - 1
            if 0 <= rl <= 4095:
                real = div * (rl + 1) / lsi
                cand = (abs(real - target), pr, div, rl, real)
                best = min(best, cand) if best else cand
        rows.append((f"PR={pr} (/{div})", _TF('крок {0}, максимум {1}', eng(div / lsi, _T('с')), eng(tmax, _T('с')))))
    if target:
        if best:
            _, pr, div, rl, real = best
            rows.insert(0, (_T("★ Для заданого часу"), f"PR={pr} (/{div}), RLR={rl} (0x{rl:03X}) → {eng(real, _T('с'))}", "ok"))
        else:
            rows.insert(0, (_T("Помилка"), _T("Час поза межами IWDG при цій частоті LSI"), "err"))
    return rows, (_T("t = 4·2^PR·(RLR+1) / f_LSI. LSI нестабільний (±10–50%), тому закладайте запас. "
                  "STM32F1: ~40 кГц, F4/L4/G0: ~32 кГц."))


# ------------------------------ РЧ ------------------------------
def c_rf(v):
    dbm = num(v["dbm"])
    mw = num(v["mw"])
    z = num(v["z"], 50)
    if dbm is None and mw:
        dbm = 10 * math.log10(mw)
    if dbm is None:
        return [(_T("Підказка"), _T("Вкажіть dBm або мВт"))], ""
    p = 10 ** (dbm / 10) / 1000
    vrms = math.sqrt(p * z)
    return [(_T("Потужність"), eng(p, _T("Вт"))), ("dBm", f"{dbm:.2f}"), ("dBW", f"{dbm - 30:.2f}"),
            (_TF('Vrms на {0:g} Ом', z), eng(vrms, _T("В"))), (_T("Vpp (синус)"), eng(vrms * 2 * math.sqrt(2), _T("В"))),
            ("dBµV", f"{20 * math.log10(vrms * 1e6):.1f}")], \
        _T("0 dBm = 1 мВт. +3 дБ ≈ ×2 потужності, +10 дБ = ×10. ESP32 Wi-Fi ≈ +20 dBm, BLE ≈ 0…+9 dBm, LoRa до +22 dBm.")


# ------------------------------ обмін даними ------------------------------
def c_throughput(v):
    bus = v["bus"]
    rate = num(v["rate"])
    size = num(v["size"])
    if not (rate and size):
        return [(_T("Підказка"), _T("Вкажіть швидкість і обсяг даних"))], ""
    bits_per_byte = {"uart8n1": 10, "uart8e1": 11, "uart8n2": 11, "spi": 8, "i2c": 9}[bus]
    eff_bits = bits_per_byte
    t = size * eff_bits / rate
    bps = rate / eff_bits
    rows = [(_T("Корисна швидкість"), f"{eng(bps, _T('Б/с'))} ({eng(bps * 8, _T('біт/с'))})"),
            (_T("Час передачі"), eng(t, _T("с"))),
            (_T("Ефективність кадру"), f"{8 / eff_bits * 100:.0f} %")]
    if bus.startswith("uart"):
        rows.append((_T("Час одного байта"), eng(eff_bits / rate, _T("с"))))
    return rows, (_T("UART 8N1: старт + 8 біт + стоп = 10 біт на байт. I2C: 8 біт + ACK = 9, без урахування адреси і "
                  "старт/стоп. Реальна швидкість нижча через паузи між кадрами і обробку на МК."))


def c_rc_charge(v):
    r, c = num(v["r"]), num(v["c"])
    vcc, v0, vt = num(v["vcc"]), num(v["v0"], 0), num(v["vt"])
    if not (r and c and vcc and vt is not None):
        return [(_T("Підказка"), _T("Заповніть R, C, Vcc і поріг"))], ""
    if not (min(v0, vcc) < vt < max(v0, vcc)):
        return [(_T("Помилка"), _T("Поріг має лежати між V0 і Vcc"), "err")], ""
    tau = r * c
    t = -tau * math.log(1 - (vt - v0) / (vcc - v0))
    return [("τ = R·C", eng(tau, _T("с"))), (_T("Час до порогу"), eng(t, _T("с")), "ok"),
            ("63% (1τ)", eng(tau, _T("с"))), ("99% (5τ)", eng(5 * tau, _T("с")))], \
        (_T("t = −RC·ln(1 − (Vth − V0)/(Vcc − V0)). Типово: затримка RESET/EN (ESP32 EN: 10 кОм + 1 мкФ ≈ 10 мс), "
         "антидребезг кнопки, м'який старт."))


STEPPERS = [("a4988", "A4988 (Pololu, Rs 0,068 Ом)", 0.068, 8), ("a4988c", _T("A4988 (клон, Rs 0,1 Ом)"), 0.1, 8),
            ("drv8825", "DRV8825 (Rs 0,1 Ом)", 0.1, 5), ("tmc2209", "TMC2209 / TMC2208 (BTT)", None, None),
            ("custom", _T("Свій Rs (поле нижче)"), None, 8)]


def c_stepper(v):
    i, pct = num(v["i"]), num(v["pct"], 80)
    drv = next(x for x in STEPPERS if x[0] == v["drv"])
    if not i:
        return [(_T("Підказка"), _T("Вкажіть номінальний струм двигуна (на фазу)"))], ""
    it = i * pct / 100
    if drv[0] == "tmc2209":
        vref = it * 1.41
        out = [(_T("Цільовий струм (RMS)"), _TF('{0:.2f} А', it)), ("Vref", _TF('{0:.2f} В', vref), "ok")]
        note = _T("Для модулів BigTreeTech: Vref ≈ I_rms · 1,41 (до ~2,5 В). У режимі UART струм задається програмно, Vref не діє.")
    else:
        rs = drv[2] if drv[2] else num(v["rs"])
        vref = it * drv[3] * rs
        out = [(_T("Цільовий струм"), _TF('{0:.2f} А', it)), ("Vref", _TF('{0:.3f} В', vref), "ok"),
               (_T("Формула"), _TF('Vref = I · {0:g} · Rs', drv[3]))]
        note = _T("Vref міряють між потенціометром і GND при ввімкненому живленні. Повний крок: реальний струм ≈ 70 % від заданого.")
    if it > 2.0 and drv[0] in ("a4988", "a4988c"):
        out.append((_T("Увага"), _T("A4988 без радіатора — до ~1 А, з радіатором — до ~1,5…2 А"), "warn"))
    elif it > 2.2 and drv[0] == "drv8825":
        out.append((_T("Увага"), _T("DRV8825 — до ~1,5 А без обдуву, 2,2 А максимум"), "warn"))
    return out, note


EXTRA_CALCS = [
    {"key": "ldo", "name": _T("🔥 LDO: нагрів і запас"), "fn": c_ldo, "inputs": [
        ("vin", "Vin", "5", _T("В")), ("vout", "Vout", "3.3", _T("В")), ("i", _T("Струм навантаження"), "300", _T("мА")),
        ("iq", _T("Власний струм Iq"), "0.05", _T("мА")), ("theta", _T("θJA корпусу"), "90", _T("°C/Вт")),
        ("ta", _T("Температура середовища"), "25", "°C"), ("tjmax", "Tj max", "125", "°C")]},
    {"key": "smps", "name": _T("🌀 DC-DC buck / boost: L і C"), "fn": c_smps, "inputs": [
        ("topo", _T("Топологія"), "buck", "", [("buck", _T("Buck (понижувальний)")), ("boost", _T("Boost (підвищувальний)"))]),
        ("vin", "Vin", "12", _T("В")), ("vout", "Vout", "5", _T("В")), ("iout", "Iout", "2", _T("А")),
        ("fsw", _T("Частота перемикання"), "500k", _T("Гц")), ("ripple", _T("Пульсації струму"), "30", "%"),
        ("dv", _T("Допустимі пульсації Vout"), "20", _T("мВ")), ("eta", _T("ККД"), "90", "%")]},
    {"key": "can", "name": _T("🚌 CAN: бітові таймінги"), "fn": c_can, "inputs": [
        ("fam", _T("Контролер"), "bxcan", "", [("bxcan", "STM32 bxCAN (F1/F4)"), ("fdcan", _T("STM32 FDCAN (G4/H7), номінальна"))]),
        ("fclk", _T("Частота тактування CAN (APB1)"), "36M", _T("Гц")), ("rate", _T("Швидкість"), "500k", _T("біт/с")),
        ("sp", _T("Точка вибірки"), "87.5", "%")]},
    {"key": "trace", "name": _T("📐 PCB: ширина доріжки (IPC-2221)"), "fn": c_trace, "inputs": [
        ("i", _T("Струм"), "2", _T("А")), ("dt", _T("Допустимий нагрів"), "10", "°C"), ("oz", _T("Мідь"), "1", "oz"),
        ("layer", _T("Шар"), "ext", "", [("ext", _T("Зовнішній")), ("int", _T("Внутрішній"))]), ("len", _T("Довжина (необов'язково)"), "50", _T("мм"))]},
    {"key": "bjt", "name": _T("🔀 Транзисторний ключ: резистор бази"), "fn": c_switch, "inputs": [
        ("vdrv", _T("Напруга з GPIO"), "3.3", _T("В")), ("ic", _T("Струм навантаження"), "200", _T("мА")), ("hfe", _T("hFE (мін.)"), "100", ""),
        ("vbe", "Vbe", "0.7", _T("В")), ("k", _T("Запас насичення"), "5", "×"), ("igpio", _T("Макс. струм GPIO"), "8", _T("мА"))]},
    {"key": "iwdg", "name": _T("🐕 STM32 IWDG: тайм-аут"), "fn": c_iwdg, "inputs": [
        ("lsi", _T("Частота LSI"), "32k", _T("Гц")), ("t", _T("Потрібний тайм-аут"), "1", _T("с"))]},
    {"key": "rf", "name": _T("📡 dBm ↔ мВт ↔ В"), "fn": c_rf, "inputs": [
        ("dbm", _T("Потужність"), "", "dBm"), ("mw", _T("або потужність"), "100", _T("мВт")), ("z", _T("Імпеданс"), "50", _T("Ом"))]},
    {"key": "thr", "name": _T("⏳ Час передачі даних"), "fn": c_throughput, "inputs": [
        ("bus", _T("Інтерфейс"), "uart8n1", "", [("uart8n1", "UART 8N1"), ("uart8e1", "UART 8E1"), ("uart8n2", "UART 8N2"),
                                             ("spi", "SPI"), ("i2c", "I2C")]),
        ("rate", _T("Швидкість / тактова частота"), "115200", _T("біт/с")), ("size", _T("Обсяг"), "1M", _T("байт"))]},
    {"key": "rcc", "name": _T("⏲ RC: час заряду до порогу"), "fn": c_rc_charge, "inputs": [
        ("r", "R", "10k", _T("Ом")), ("c", "C", "1u", _T("Ф")), ("vcc", "Vcc", "3.3", _T("В")), ("v0", _T("Початкова V0"), "0", _T("В")),
        ("vt", _T("Поріг"), "2.5", _T("В"))]},
    {"key": "stepper", "name": _T("🔩 Кроковий драйвер: Vref"), "fn": c_stepper, "inputs": [
        ("drv", _T("Драйвер"), "a4988", "", [(a, b) for a, b, _r, _k in STEPPERS]),
        ("i", _T("Номінальний струм двигуна"), "1.5", _T("А")), ("pct", _T("Від номіналу"), "80", "%"),
        ("rs", _T("Свій Rs"), "0.1", _T("Ом"))]},
]
