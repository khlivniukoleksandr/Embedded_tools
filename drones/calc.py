"""Калькулятори для дронів: батарея (напруга, енергія, струм за C-рейтингом), час польоту, тяговоозброєність,
оберти й швидкість кінця лопаті, дальність. Лише формули — UI в page.py."""
import math

CELL = {"LiPo": (3.7, 4.2, 3.5), "LiHV": (3.8, 4.35, 3.5), "Li-ion": (3.6, 4.2, 3.0), "LiFePO4": (3.2, 3.65, 2.8)}


def pack(cells, parallel, capacity_mah, chem="LiPo", c_rating=0.0):
    nom, full, empty = CELL.get(chem, CELL["LiPo"])
    cap = capacity_mah * parallel
    out = {"v_nominal": cells * nom, "v_full": cells * full, "v_empty": cells * empty, "capacity_mah": cap,
           "energy_wh": cells * nom * cap / 1000}
    if c_rating:
        out["max_current_a"] = c_rating * cap / 1000
    return out


def flight_time(capacity_mah, avg_current_a, usable=0.8):
    """Хвилини польоту: використовуємо лише `usable` частку ємності (типово 80 %, щоб не переразряджати LiPo)."""
    if avg_current_a <= 0:
        return None
    return capacity_mah / 1000 * usable / avg_current_a * 60


def hover(auw_g, motors, thrust_per_motor_g, cells, chem="LiPo", efficiency_g_per_w=None):
    """Тяговоозброєність, газ висіння (тяга ∝ газ², наближено), потужність і струм висіння за ККД (г/Вт)."""
    total = motors * thrust_per_motor_g
    twr = total / auw_g if auw_g else 0.0
    out = {"twr": twr, "total_thrust_g": total, "hover_throttle_pct": min(100.0, math.sqrt(1 / twr) * 100) if twr else None}
    if efficiency_g_per_w:
        p = auw_g / efficiency_g_per_w
        v = cells * CELL.get(chem, CELL["LiPo"])[0]
        out.update(hover_power_w=p, hover_current_a=p / v)
    out["verdict"] = ("too_low" if twr < 1.5 else "cruiser" if twr < 3 else "freestyle" if twr < 7 else "racing")
    return out


def prop(kv, cells, diameter_in, pitch_in=None, load=0.8, chem="LiPo"):
    """Оберти без навантаження та під навантаженням (≈80 %), швидкість кінця лопаті, число Маха,
    теоретична «швидкість кроку» (pitch speed)."""
    v = cells * CELL.get(chem, CELL["LiPo"])[1]
    rpm0 = kv * v
    rpm = rpm0 * load
    tip = math.pi * diameter_in * 0.0254 * rpm / 60
    out = {"voltage": v, "rpm_no_load": rpm0, "rpm_loaded": rpm, "tip_speed_ms": tip, "mach": tip / 343.0}
    if pitch_in:
        out["pitch_speed_kmh"] = rpm * pitch_in * 0.0254 * 60 / 1000
    return out


def c_check(capacity_mah, c_rating, max_current_a):
    """Чи витримає батарея піковий струм. → (дозволений струм, запас у %)."""
    allowed = capacity_mah / 1000 * c_rating
    return allowed, (allowed / max_current_a - 1) * 100 if max_current_a else None


def required_c(capacity_mah, max_current_a):
    return max_current_a / (capacity_mah / 1000) if capacity_mah else None


def range_km(flight_min, cruise_kmh, reserve=0.2):
    """Дальність в один бік з поверненням і резервом: (час·(1−резерв)/2)·швидкість."""
    return flight_min / 60 * (1 - reserve) / 2 * cruise_kmh


def link_budget(tx_dbm, sensitivity_dbm, freq_mhz, gain_db=0.0, margin_db=10.0):
    """Теоретична дальність у вільному просторі (FSPL) з запасом: d = 10^((Ptx+G−S−margin−20log f−32.44)/20) км."""
    budget = tx_dbm + gain_db - sensitivity_dbm - margin_db
    return 10 ** ((budget - 20 * math.log10(freq_mhz) - 32.44) / 20)


def mw_to_dbm(mw):
    return 10 * math.log10(mw) if mw > 0 else float("-inf")
