"""Статистика потоку Serial-монітора: швидкості (зараз / середня / пік), історія по секундах, паузи між даними,
гістограма байтів, рядки й рівні логів, пакети й CRC, час з'єднання, перепідключення.

Без Qt — оновлюється з GUI-потоку в _flush(), знімок віддає snapshot()."""
import time
from collections import Counter, deque

from core.i18n import _T

HISTORY_S = 600          # скільки секунд історії швидкості тримати
GAP_BUCKETS = [(0.001, _T("<1 мс")), (0.005, _T("1–5 мс")), (0.02, _T("5–20 мс")), (0.1, _T("20–100 мс")),
               (0.5, _T("0.1–0.5 с")), (2.0, _T("0.5–2 с")), (float("inf"), _T("> 2 с"))]
LEVELS = ("err", "warn", "ok", "info", "debug", "rx")


class StreamStats:
    def __init__(self):
        self.reset()

    def reset(self):
        now = time.time()
        self.started = now
        self.rx = self.tx = 0
        self.rx_chunks = 0
        self.lines = 0
        self.line_len_sum = 0
        self.line_len_max = 0
        self.levels = Counter()
        self.frames = 0
        self.crc_ok = self.crc_bad = 0
        self.proto_ok = self.proto_bad = 0
        self.bytes_hist = Counter()
        self.gaps = [0] * len(GAP_BUCKETS)
        self.gap_max = 0.0
        self.last_rx_ts = None
        self.first_rx_ts = None
        self.sec = deque()            # [секунда, rx, tx, рядки]
        self.peak_rx = 0
        self.connected_at = None
        self.connections = 0
        self.reconnects = 0
        self.port_errors = 0
        self.markers = 0

    # ------------------------------------------------------------ події
    def _bucket(self, ts):
        s = int(ts)
        if not self.sec or self.sec[-1][0] != s:
            if self.sec and self.sec[-1][0] > s:          # час «назад» (відтворення запису) — у поточну секунду
                return self.sec[-1]
            self.sec.append([s, 0, 0, 0])
            while self.sec and self.sec[0][0] < s - HISTORY_S:
                self.sec.popleft()
        return self.sec[-1]

    def on_rx(self, data, ts):
        n = len(data)
        self.rx += n
        self.rx_chunks += 1
        b = self._bucket(ts)
        b[1] += n
        if self.last_rx_ts is not None:
            gap = ts - self.last_rx_ts
            if gap >= 0:
                self.gap_max = max(self.gap_max, gap)
                for i, (lim, _) in enumerate(GAP_BUCKETS):
                    if gap < lim:
                        self.gaps[i] += 1
                        break
        else:
            self.first_rx_ts = ts
        self.last_rx_ts = ts
        if n <= 65536:
            self.bytes_hist.update(data)          # Counter над bytes рахує на C — швидко

    def on_tx(self, n, ts):
        self.tx += n
        self._bucket(ts)[2] += n

    def on_line(self, length, ts, kind="rx"):
        self.lines += 1
        self.line_len_sum += length
        if length > self.line_len_max:
            self.line_len_max = length
        self.levels[kind] += 1
        self._bucket(ts)[3] += 1

    def on_frame(self, ok=None):
        self.frames += 1
        if ok is True:
            self.crc_ok += 1
        elif ok is False:
            self.crc_bad += 1

    def on_connected(self, reconnect=False):
        self.connected_at = time.time()
        self.connections += 1
        if reconnect:
            self.reconnects += 1

    def on_disconnected(self):
        self.connected_at = None

    # ------------------------------------------------------------ звіт
    def rate(self, now=None, window=3):
        """Середня швидкість RX за останні window повних секунд, байт/с."""
        now = int(now or time.time())
        tot = sum(b[1] for b in self.sec if now - window <= b[0] < now)
        return tot / window

    def series(self, col=1, now=None, span=300):
        """[(секунда, значення)] за останні span секунд, з нулями там, де даних не було."""
        now = int(now or time.time())
        have = {b[0]: b[col] for b in self.sec}
        return [(s, have.get(s, 0)) for s in range(now - span, now)]

    def snapshot(self, now=None):
        now = now or time.time()
        for b in self.sec:
            if b[0] < int(now) and b[1] > self.peak_rx:
                self.peak_rx = b[1]
        active = (self.last_rx_ts - self.first_rx_ts) if self.first_rx_ts and self.last_rx_ts else 0
        lines_1m = sum(b[3] for b in self.sec if now - 60 <= b[0] < now)
        top = self.bytes_hist.most_common(5)
        printable = sum(c for b, c in self.bytes_hist.items() if 32 <= b < 127 or b in (9, 10, 13))
        return {
            "rx": self.rx, "tx": self.tx, "rate": self.rate(now), "rate_avg": self.rx / active if active > 1 else 0.0,
            "peak": self.peak_rx, "chunks": self.rx_chunks,
            "avg_chunk": self.rx / self.rx_chunks if self.rx_chunks else 0,
            "lines": self.lines, "lines_per_min": lines_1m,
            "line_avg": self.line_len_sum / self.lines if self.lines else 0, "line_max": self.line_len_max,
            "levels": dict(self.levels), "frames": self.frames, "crc_ok": self.crc_ok, "crc_bad": self.crc_bad,
            "proto_ok": self.proto_ok, "proto_bad": self.proto_bad,
            "gaps": list(self.gaps), "gap_max": self.gap_max,
            "connected_for": (now - self.connected_at) if self.connected_at else None,
            "connections": self.connections, "reconnects": self.reconnects, "port_errors": self.port_errors,
            "top_bytes": top, "text_pct": 100.0 * printable / self.rx if self.rx else None,
            "since": self.started, "markers": self.markers,
        }


def fmt_rate(bps):
    if bps >= 1024 * 1024:
        return f"{bps / 1048576:.2f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps:.0f} B/s"


def fmt_dur(sec):
    sec = int(sec or 0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
