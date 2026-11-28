"""Додаткові калькулятори: живлення (LDO, buck/boost), CAN-таймінги, доріжки PCB, ключі, IWDG, РЧ, швидкість обміну.

Формат той самий, що й у calcs.py: функція отримує dict текстових значень і повертає (рядки, примітка),
рядок = (назва, значення[, рівень ok/warn/err/info])."""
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
        return [("Підказка", "Vin має бути більшою за Vout")], ""
    pd = (vin - vout) * i + vin * iq
    tj = ta + pd * theta
    eff = vout * i / (vin * (i + iq)) * 100 if (i + iq) else 0
    pmax = (tjmax - ta) / theta
    imax = max(0.0, (pmax - vin * iq) / (vin - vout)) if vin > vout else 0
    return [
        ("Розсіювана потужність", eng(pd, "Вт")),
        ("Температура кристала Tj", f"{tj:.1f} °C", _lvl(tj, tjmax - 25, tjmax)),
        ("Запас до Tj max", f"{tjmax - tj:.1f} °C", _lvl(-(tjmax - tj), -25, 0)),
        ("ККД", f"{eff:.1f} %", "warn" if eff < 50 else ""),
        ("Макс. струм при цьому корпусі", eng(imax, "А")),
    ], ("Pd = (Vin − Vout)·I + Vin·Iq, Tj = Ta + Pd·θJA. Типові θJA: SOT-23-5 ≈ 200, SOT-223 ≈ 60–90, "
        "DPAK ≈ 50–80, TO-220 без радіатора ≈ 50 °C/Вт. Великий перепад напруги — краще DC-DC.")


def c_smps(v):
    topo = v["topo"]
    vin, vout = num(v["vin"]), num(v["vout"])
    iout, fsw = num(v["iout"]), num(v["fsw"])
    r = (num(v["ripple"]) or 30) / 100
    dv = (num(v["dv"]) or 20) / 1000
    eta = (num(v["eta"]) or 90) / 100
    if not (vin and vout and iout and fsw):
        return [("Підказка", "Заповніть Vin, Vout, Iout і частоту")], ""
    if topo == "buck":
        if vout >= vin:
            return [("Помилка", "Для buck Vout має бути меншою за Vin", "err")], ""
        d = vout / (vin * eta)
        di = r * iout
        lmin = (vin - vout) * d / (fsw * di)
        ipk = iout + di / 2
        cout = di / (8 * fsw * dv)
        iin = vout * iout / (vin * eta)
        rows = [("Коефіцієнт заповнення D", f"{d * 100:.1f} %", "warn" if d > 0.9 else ""),
                ("Пульсації струму ΔI", eng(di, "А")),
                ("Індуктивність L (мін.)", eng(lmin, "Гн")),
                ("Найближча стандартна L", eng(nearest_e(lmin, "E6", "up"), "Гн")),
                ("Піковий струм дроселя", eng(ipk, "А")),
                ("Вихідна ємність (мін., за ΔV)", eng(cout, "Ф")),
                ("Вхідний струм", eng(iin, "А"))]
    else:
        if vout <= vin:
            return [("Помилка", "Для boost Vout має бути більшою за Vin", "err")], ""
        d = 1 - vin * eta / vout
        iin = iout / (1 - d)
        di = r * iin
        lmin = vin * d / (fsw * di)
        ipk = iin + di / 2
        cout = iout * d / (fsw * dv)
        rows = [("Коефіцієнт заповнення D", f"{d * 100:.1f} %", "warn" if d > 0.85 else ""),
                ("Середній струм дроселя", eng(iin, "А")),
                ("Пульсації струму ΔI", eng(di, "А")),
                ("Індуктивність L (мін.)", eng(lmin, "Гн")),
                ("Найближча стандартна L", eng(nearest_e(lmin, "E6", "up"), "Гн")),
                ("Піковий струм дроселя / ключа", eng(ipk, "А")),
                ("Вихідна ємність (мін., за ΔV)", eng(cout, "Ф"))]
    return rows, ("Струм насичення дроселя бери ≥ 1.3 × піковий. ESR вихідного конденсатора додає ΔV ≈ ΔI·ESR — "
                  "для малих пульсацій ставте кераміку X7R. Значення приблизні, звіряйте з datasheet контролера.")


# ------------------------------ CAN ------------------------------
def c_can(v):
    fclk, rate = num(v["fclk"]), num(v["rate"])
    sp_t = (num(v["sp"]) or 87.5) / 100
    fam = v["fam"]
    if not (fclk and rate):
        return [("Підказка", "Вкажіть частоту шини і швидкість CAN")], ""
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
        return [("Помилка", "Точного поділу не знайдено — змініть частоту тактування", "err")], ""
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
    return rows, ("Bit = 1 (sync) + TS1 + TS2 квантів. Рекомендована точка вибірки: 87.5% (CANopen) для ≤ 800 кбіт/с, "
                  "75–80% для 1 Мбіт/с. Перевага — більше квантів на біт (точніше підлаштування).")


# ------------------------------ PCB ------------------------------
def c_trace(v):
    i, dt = num(v["i"]), num(v["dt"], 10)
    oz = num(v["oz"], 1)
    layer = v["layer"]
    length = (num(v["len"]) or 0) / 1000
    if not (i and dt and oz):
        return [("Підказка", "Вкажіть струм, нагрів і товщину міді")], ""
    k = 0.048 if layer == "ext" else 0.024
    area_mil2 = (i / (k * dt ** 0.44)) ** (1 / 0.725)
    t_mil = 1.378 * oz
    w_mil = area_mil2 / t_mil
    w_m = w_mil * 25.4e-6
    t_m = t_mil * 25.4e-6
    rows = [("Мін. ширина доріжки", f"{w_m * 1000:.3f} мм ({w_mil:.1f} mil)"),
            ("Товщина міді", f"{t_m * 1e6:.1f} мкм")]
    if length:
        res = 1.72e-8 * length / (w_m * t_m)
        rows += [("Опір доріжки", eng(res, "Ом")), ("Спад напруги", eng(res * i, "В")),
                 ("Втрати", eng(res * i * i, "Вт"))]
    return rows, ("IPC-2221: зовнішні шари k = 0.048, внутрішні k = 0.024. 1 oz ≈ 35 мкм. "
                  "Для сильнострумових ліній додайте запас 20–50% і полігони/переходи паралельно.")


# ------------------------------ ключі ------------------------------
def c_switch(v):
    vdrv, vbe = num(v["vdrv"]), num(v["vbe"], 0.7)
    ic = (num(v["ic"]) or 0) / 1000
    hfe, k = num(v["hfe"]), num(v["k"], 5)
    igpio = (num(v["igpio"]) or 0) / 1000
    if not (vdrv and ic and hfe) or vdrv <= vbe:
        return [("Підказка", "Вкажіть напругу керування > Vbe, струм навантаження і hFE")], ""
    ib = ic / hfe * k
    rb = (vdrv - vbe) / ib
    rb_e = nearest_e(rb, "E24", "down")
    ib_e = (vdrv - vbe) / rb_e
    return [("Струм бази (з запасом)", eng(ib, "А")),
            ("Rb розрахунковий", eng(rb, "Ом")),
            ("Rb (E24, вниз)", eng(rb_e, "Ом")),
            ("Фактичний Ib", eng(ib_e, "А"), "err" if igpio and ib_e > igpio else "ok"),
            ("Запас насичення", f"×{ib_e * hfe / ic:.1f}")], \
        ("Коефіцієнт запасу 3–10 гарантує насичення (Vce(sat) ≈ 0.1–0.3 В). Між базою і емітером — 10–100 кОм, "
         "для індуктивного навантаження обов'язково зворотний діод. Для струмів > 0.5 А — logic-level MOSFET.")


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
        rows.append((f"PR={pr} (/{div})", f"крок {eng(div / lsi, 'с')}, максимум {eng(tmax, 'с')}"))
    if target:
        if best:
            _, pr, div, rl, real = best
            rows.insert(0, ("★ Для заданого часу", f"PR={pr} (/{div}), RLR={rl} (0x{rl:03X}) → {eng(real, 'с')}", "ok"))
        else:
            rows.insert(0, ("Помилка", "Час поза межами IWDG при цій частоті LSI", "err"))
    return rows, ("t = 4·2^PR·(RLR+1) / f_LSI. LSI нестабільний (±10–50%), тому закладайте запас. "
                  "STM32F1: ~40 кГц, F4/L4/G0: ~32 кГц.")


# ------------------------------ РЧ ------------------------------
def c_rf(v):
    dbm = num(v["dbm"])
    mw = num(v["mw"])
    z = num(v["z"], 50)
    if dbm is None and mw:
        dbm = 10 * math.log10(mw)
    if dbm is None:
        return [("Підказка", "Вкажіть dBm або мВт")], ""
    p = 10 ** (dbm / 10) / 1000
    vrms = math.sqrt(p * z)
    return [("Потужність", eng(p, "Вт")), ("dBm", f"{dbm:.2f}"), ("dBW", f"{dbm - 30:.2f}"),
            (f"Vrms на {z:g} Ом", eng(vrms, "В")), ("Vpp (синус)", eng(vrms * 2 * math.sqrt(2), "В")),
            ("dBµV", f"{20 * math.log10(vrms * 1e6):.1f}")], \
        "0 dBm = 1 мВт. +3 дБ ≈ ×2 потужності, +10 дБ = ×10. ESP32 Wi-Fi ≈ +20 dBm, BLE ≈ 0…+9 dBm, LoRa до +22 dBm."


# ------------------------------ обмін даними ------------------------------
def c_throughput(v):
    bus = v["bus"]
    rate = num(v["rate"])
    size = num(v["size"])
    if not (rate and size):
        return [("Підказка", "Вкажіть швидкість і обсяг даних")], ""
    bits_per_byte = {"uart8n1": 10, "uart8e1": 11, "uart8n2": 11, "spi": 8, "i2c": 9}[bus]
    eff_bits = bits_per_byte
    t = size * eff_bits / rate
    bps = rate / eff_bits
    rows = [("Корисна швидкість", f"{eng(bps, 'Б/с')} ({eng(bps * 8, 'біт/с')})"),
            ("Час передачі", eng(t, "с")),
            ("Ефективність кадру", f"{8 / eff_bits * 100:.0f} %")]
    if bus.startswith("uart"):
        rows.append(("Час одного байта", eng(eff_bits / rate, "с")))
    return rows, ("UART 8N1: старт + 8 біт + стоп = 10 біт на байт. I2C: 8 біт + ACK = 9, без урахування адреси і "
                  "старт/стоп. Реальна швидкість нижча через паузи між кадрами і обробку на МК.")


def c_rc_charge(v):
    r, c = num(v["r"]), num(v["c"])
    vcc, v0, vt = num(v["vcc"]), num(v["v0"], 0), num(v["vt"])
    if not (r and c and vcc and vt is not None):
        return [("Підказка", "Заповніть R, C, Vcc і поріг")], ""
    if not (min(v0, vcc) < vt < max(v0, vcc)):
        return [("Помилка", "Поріг має лежати між V0 і Vcc", "err")], ""
    tau = r * c
    t = -tau * math.log(1 - (vt - v0) / (vcc - v0))
    return [("τ = R·C", eng(tau, "с")), ("Час до порогу", eng(t, "с"), "ok"),
            ("63% (1τ)", eng(tau, "с")), ("99% (5τ)", eng(5 * tau, "с"))], \
        ("t = −RC·ln(1 − (Vth − V0)/(Vcc − V0)). Типово: затримка RESET/EN (ESP32 EN: 10 кОм + 1 мкФ ≈ 10 мс), "
         "антидребезг кнопки, м'який старт.")


EXTRA_CALCS = [
    {"key": "ldo", "name": "🔥 LDO: нагрів і запас", "fn": c_ldo, "inputs": [
        ("vin", "Vin", "5", "В"), ("vout", "Vout", "3.3", "В"), ("i", "Струм навантаження", "300", "мА"),
        ("iq", "Власний струм Iq", "0.05", "мА"), ("theta", "θJA корпусу", "90", "°C/Вт"),
        ("ta", "Температура середовища", "25", "°C"), ("tjmax", "Tj max", "125", "°C")]},
    {"key": "smps", "name": "🌀 DC-DC buck / boost: L і C", "fn": c_smps, "inputs": [
        ("topo", "Топологія", "buck", "", [("buck", "Buck (понижувальний)"), ("boost", "Boost (підвищувальний)")]),
        ("vin", "Vin", "12", "В"), ("vout", "Vout", "5", "В"), ("iout", "Iout", "2", "А"),
        ("fsw", "Частота перемикання", "500k", "Гц"), ("ripple", "Пульсації струму", "30", "%"),
        ("dv", "Допустимі пульсації Vout", "20", "мВ"), ("eta", "ККД", "90", "%")]},
    {"key": "can", "name": "🚌 CAN: бітові таймінги", "fn": c_can, "inputs": [
        ("fam", "Контролер", "bxcan", "", [("bxcan", "STM32 bxCAN (F1/F4)"), ("fdcan", "STM32 FDCAN (G4/H7), номінальна")]),
        ("fclk", "Частота тактування CAN (APB1)", "36M", "Гц"), ("rate", "Швидкість", "500k", "біт/с"),
        ("sp", "Точка вибірки", "87.5", "%")]},
    {"key": "trace", "name": "📐 PCB: ширина доріжки (IPC-2221)", "fn": c_trace, "inputs": [
        ("i", "Струм", "2", "А"), ("dt", "Допустимий нагрів", "10", "°C"), ("oz", "Мідь", "1", "oz"),
        ("layer", "Шар", "ext", "", [("ext", "Зовнішній"), ("int", "Внутрішній")]), ("len", "Довжина (необов'язково)", "50", "мм")]},
    {"key": "bjt", "name": "🔀 Транзисторний ключ: резистор бази", "fn": c_switch, "inputs": [
        ("vdrv", "Напруга з GPIO", "3.3", "В"), ("ic", "Струм навантаження", "200", "мА"), ("hfe", "hFE (мін.)", "100", ""),
        ("vbe", "Vbe", "0.7", "В"), ("k", "Запас насичення", "5", "×"), ("igpio", "Макс. струм GPIO", "8", "мА")]},
    {"key": "iwdg", "name": "🐕 STM32 IWDG: тайм-аут", "fn": c_iwdg, "inputs": [
        ("lsi", "Частота LSI", "32k", "Гц"), ("t", "Потрібний тайм-аут", "1", "с")]},
    {"key": "rf", "name": "📡 dBm ↔ мВт ↔ В", "fn": c_rf, "inputs": [
        ("dbm", "Потужність", "", "dBm"), ("mw", "або потужність", "100", "мВт"), ("z", "Імпеданс", "50", "Ом")]},
    {"key": "thr", "name": "⏳ Час передачі даних", "fn": c_throughput, "inputs": [
        ("bus", "Інтерфейс", "uart8n1", "", [("uart8n1", "UART 8N1"), ("uart8e1", "UART 8E1"), ("uart8n2", "UART 8N2"),
                                             ("spi", "SPI"), ("i2c", "I2C")]),
        ("rate", "Швидкість / тактова частота", "115200", "біт/с"), ("size", "Обсяг", "1M", "байт")]},
    {"key": "rcc", "name": "⏲ RC: час заряду до порогу", "fn": c_rc_charge, "inputs": [
        ("r", "R", "10k", "Ом"), ("c", "C", "1u", "Ф"), ("vcc", "Vcc", "3.3", "В"), ("v0", "Початкова V0", "0", "В"),
        ("vt", "Поріг", "2.5", "В")]},
]
