"""Спектр вібрацій із логу (без numpy): рівномірна передискретизація, вікно Ганна, усереднення сегментів
(метод Велча), пошук піків і підказка для режекторного фільтра (ArduPilot INS_HNTCH_*, Betaflight)."""
from core.i18n import _T, _TF
import bisect
import cmath
import math

MAX_SEGMENTS = 48


def _fft(x):
    """Ітеративне radix-2 FFT; len(x) — степінь двійки."""
    n = len(x)
    a = list(x)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
    size = 2
    while size <= n:
        half = size // 2
        w_step = cmath.exp(-2j * math.pi / size)
        ws = [1 + 0j]
        for _k in range(half - 1):
            ws.append(ws[-1] * w_step)
        for start in range(0, n, size):
            for k in range(half):
                u = a[start + k]
                v = a[start + k + half] * ws[k]
                a[start + k] = u + v
                a[start + k + half] = u - v
        size *= 2
    return a


def resample(t, v, t0=None, t1=None):
    """Нерівномірні (t, v) → рівномірний ряд із частотою за медіанним кроком. → (fs, значення)."""
    pts = [(a, b) for a, b in zip(t, v) if isinstance(b, (int, float)) and not isinstance(b, bool)
           and (t0 is None or a >= t0) and (t1 is None or a <= t1) and math.isfinite(b)]
    if len(pts) < 64:
        raise ValueError(_T("замало точок для спектра (потрібно щонайменше 64)"))
    ts = [a for a, _b in pts]
    steps = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
    if not steps:
        raise ValueError(_T("час у ряді не змінюється"))
    dt = steps[len(steps) // 2]
    if len(steps) == len(ts) - 1 and 0.5 * dt <= steps[0] and steps[-1] <= 1.5 * dt:
        # крок майже рівний (типово для IMU) — беремо відліки як є: лінійна інтерполяція — це фільтр нижніх частот,
        # вона занижувала б високі частоти
        return (len(ts) - 1) / (ts[-1] - ts[0]), [b for _a, b in pts]
    fs = 1.0 / dt
    n = int((ts[-1] - ts[0]) / dt) + 1
    out = []
    j = 0
    for k in range(n):
        tk = ts[0] + k * dt
        while j + 1 < len(ts) - 1 and ts[j + 1] < tk:
            j += 1
        a, b = pts[j], pts[min(j + 1, len(pts) - 1)]
        if b[0] > a[0]:
            w = min(1.0, max(0.0, (tk - a[0]) / (b[0] - a[0])))
            out.append(a[1] + (b[1] - a[1]) * w)
        else:
            out.append(a[1])
    return fs, out


def spectrum(t, v, t0=None, t1=None, nfft=None):
    """→ {"fs", "freqs", "amp", "peaks": [(Гц, амплітуда)], "segments", "nfft"}.
    Амплітуда — в одиницях ряду (пікова амплітуда синусоїди з цією частотою)."""
    fs, x = resample(t, v, t0, t1)
    if nfft is None:
        nfft = 1 << max(6, min(12, int(math.log2(max(64, len(x) // 4)))))
    nfft = min(nfft, 1 << int(math.log2(len(x))))
    hop = nfft // 2
    starts = list(range(0, len(x) - nfft + 1, hop))
    if len(starts) > MAX_SEGMENTS:                 # рівномірно вибрані сегменти — щоб довгі логи рахувались швидко
        step = len(starts) / MAX_SEGMENTS
        starts = [starts[int(i * step)] for i in range(MAX_SEGMENTS)]
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / (nfft - 1)) for i in range(nfft)]
    wsum = sum(win)
    acc = [0.0] * (nfft // 2 + 1)
    for s0 in starts:
        seg = x[s0:s0 + nfft]
        mean = sum(seg) / nfft
        spec = _fft([(a - mean) * w for a, w in zip(seg, win)])
        for k in range(len(acc)):
            acc[k] += abs(spec[k]) ** 2
    amp = [2 * math.sqrt(p / len(starts)) / wsum for p in acc]
    freqs = [k * fs / nfft for k in range(len(acc))]
    # амплітуда піка — за енергією головної пелюстки (±2 біни): не залежить від того, чи частота посередині біна
    w2 = sum(w * w for w in win)
    peaks = []
    for f, _a in find_peaks(freqs, amp):
        k = round(f * nfft / fs)
        e = sum(acc[j] for j in range(max(1, k - 2), min(len(acc), k + 3))) / len(starts)
        peaks.append((f, math.sqrt(4 * e / (nfft * w2))))
    return {"fs": fs, "freqs": freqs, "amp": amp, "peaks": peaks, "segments": len(starts), "nfft": nfft}


def find_peaks(freqs, amp, n=3, fmin=10.0):
    """Найвищі локальні максимуми, помітно вищі за медіанний рівень шуму; нижче fmin Гц — рух апарата, не вібрація."""
    lo = bisect.bisect_left(freqs, fmin)
    body = amp[lo:]
    if len(body) < 3:
        return []
    noise = sorted(body)[len(body) // 2] or 1e-12
    cands = [(amp[k], freqs[k]) for k in range(max(1, lo), len(amp) - 1)
             if amp[k] >= amp[k - 1] and amp[k] >= amp[k + 1] and amp[k] > 4 * noise]
    cands.sort(reverse=True)
    out = []
    df = freqs[1] - freqs[0] if len(freqs) > 1 else 1.0
    for a, f in cands:
        if all(abs(f - g) > 3 * df for g, _a in out):
            out.append((f, a))
        if len(out) >= n:
            break
    return out


def notch_advice(peaks, kind):
    """Підказка для налаштування фільтра за найвищим піком."""
    if not peaks:
        return _T("Виражених піків немає — вібрації низькі або рівномірно розподілені.")
    f = peaks[0][0]
    harm = any(abs(g - 2 * f) < max(3.0, 0.06 * f) for g, _a in peaks[1:])
    tail = _T(" Є гармоніка на подвоєній частоті — увімкніть фільтр і на неї.") if harm else ""
    if kind == "dataflash":
        return _TF("Основний пік ≈ {0:.0f} Гц. ArduPilot: INS_HNTCH_ENABLE = 1, INS_HNTCH_FREQ ≈ {1:.0f}, "
                   "INS_HNTCH_BW ≈ {2:.0f}; для динамічного фільтра — INS_HNTCH_MODE = 1 (газ) або 3 (ESC RPM).",
                   f, f * 0.8, f / 2) + tail
    if kind == "blackbox":
        return _TF("Основний пік ≈ {0:.0f} Гц. Betaflight: RPM-фільтр (dshot_bidir = ON) прибирає піки моторів; "
                   "динамічний notch має охоплювати цю частоту (dyn_notch_min_hz < {0:.0f} < dyn_notch_max_hz).",
                   f) + tail
    if kind == "ulog":
        return _TF("Основний пік ≈ {0:.0f} Гц. PX4: IMU_GYRO_NF0_FRQ ≈ {0:.0f}, IMU_GYRO_NF0_BW ≈ {1:.0f}, "
                   "або динамічні фільтри IMU_GYRO_DNF_EN.", f, f / 2) + tail
    return _TF("Основний пік ≈ {0:.0f} Гц.", f) + tail
