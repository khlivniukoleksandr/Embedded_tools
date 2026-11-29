"""Історія метрик пристроїв (SQLite, є в стандартній бібліотеці Python → працює на Windows/macOS/Linux)."""
import csv
import os
import sqlite3
import threading
import time

COLS = ("ping", "temp", "load", "mem", "disk", "throttled", "failed", "clock", "volts")


class MetricsStore:
    def __init__(self, path, retention_days=7):
        self.path = path
        self.retention = retention_days * 86400
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS samples (ts REAL NOT NULL, device TEXT NOT NULL, online INTEGER NOT NULL,"
            " ping REAL, temp REAL, load REAL, mem REAL, disk REAL, throttled INTEGER, failed INTEGER,"
            " clock REAL, volts REAL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_samples ON samples(device, ts)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events (ts REAL NOT NULL, device TEXT NOT NULL, kind TEXT, text TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_events ON events(device, ts)")
        self.db.commit()
        self.purge()
        self._last_presence = {}

    # ---------------------------------------------------------------- write
    def add(self, device, online=True, ts=None, **vals):
        ts = ts or time.time()
        row = [vals.get(c) for c in COLS]
        with self._lock:
            self.db.execute(
                "INSERT INTO samples (ts, device, online, " + ", ".join(COLS) + ") VALUES (?,?,?," + ",".join("?" * len(COLS)) + ")",
                [ts, device, 1 if online else 0] + row)
            self.db.commit()

    def add_presence(self, device, ping_ms, min_gap=15.0):
        """Легка точка присутності (лише пінг/offline) — не частіше за min_gap секунд на пристрій."""
        now = time.time()
        if now - self._last_presence.get(device, 0) < min_gap:
            return False
        self._last_presence[device] = now
        self.add(device, online=ping_ms is not None, ping=ping_ms)
        return True

    def add_event(self, device, kind, text, ts=None):
        with self._lock:
            self.db.execute("INSERT INTO events (ts, device, kind, text) VALUES (?,?,?,?)",
                            (ts or time.time(), device, kind, text))
            self.db.commit()

    def purge(self):
        cutoff = time.time() - self.retention
        with self._lock:
            self.db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.commit()

    def clear_device(self, device):
        with self._lock:
            self.db.execute("DELETE FROM samples WHERE device = ?", (device,))
            self.db.execute("DELETE FROM events WHERE device = ?", (device,))
            self.db.commit()

    # ----------------------------------------------------------------- read
    def query(self, device, since, until=None):
        until = until or time.time() + 1
        with self._lock:
            cur = self.db.execute(
                "SELECT ts, online, " + ", ".join(COLS) + " FROM samples WHERE device=? AND ts>=? AND ts<=? ORDER BY ts",
                (device, since, until))
            rows = cur.fetchall()
        names = ("ts", "online") + COLS
        return [dict(zip(names, r)) for r in rows]

    def latest(self, device, col):
        """Останнє непорожнє значення колонки."""
        with self._lock:
            cur = self.db.execute(
                f"SELECT ts, {col} FROM samples WHERE device=? AND {col} IS NOT NULL ORDER BY ts DESC LIMIT 1", (device,))
            return cur.fetchone()

    def span(self, device):
        """(перше_ts, останнє_ts, кількість) або (None, None, 0)."""
        with self._lock:
            r = self.db.execute("SELECT MIN(ts), MAX(ts), COUNT(*) FROM samples WHERE device=?", (device,)).fetchone()
        return r if r and r[2] else (None, None, 0)

    def set_retention(self, days):
        self.retention = int(days) * 86400
        self.purge()

    def last_sample_ts(self):
        """Час останнього повного виміру (з метриками) будь-якого пристрою, або 0."""
        with self._lock:
            row = self.db.execute("SELECT MAX(ts) FROM samples WHERE online = 1 AND "
                                  "(temp IS NOT NULL OR mem IS NOT NULL OR load IS NOT NULL)").fetchone()
        return row[0] or 0

    def devices(self):
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT DISTINCT device FROM samples ORDER BY device")]

    def events(self, device=None, since=0, limit=300):
        q = "SELECT ts, device, kind, text FROM events WHERE ts>=?"
        args = [since]
        if device:
            q += " AND device=?"
            args.append(device)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            return self.db.execute(q, args).fetchall()

    def export_csv(self, device, since, path):
        rows = self.query(device, since)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["time", "online"] + list(COLS))
            for r in rows:
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["online"]] + [r[c] for c in COLS])
        return len(rows)

    def close(self):
        try:
            self.db.close()
        except Exception:
            pass
