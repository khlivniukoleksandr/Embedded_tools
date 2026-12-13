"""Історія метрик пристроїв (SQLite, є в стандартній бібліотеці Python → працює на Windows/macOS/Linux).

Швидкодія при великій історії (сотні тисяч рядків):
- WAL + окреме з'єднання для читання в кожному потоці: перегляд графіків не чекає на запис моніторингу і навпаки;
- список пристроїв, час останнього виміру і кількість рядків тримаються в пам'яті (раніше — повний прохід таблиці
  при кожному оновленні вкладки);
- query_cols() віддає колонки списками (без dict на кожен рядок) — для статистики і графіків."""
import csv
import os
import sqlite3
import threading
import time

COLS = ("ping", "temp", "load", "mem", "disk", "throttled", "failed", "clock", "volts",
        "uptime", "net_rx", "net_tx", "disk_r", "disk_w", "jerr", "custom")
# колонки, додані в 1.4 (старі бази доповнюються ALTER TABLE): аптайм, мережа й диск (байт/с), помилки журналу за
# інтервал, власні метрики профілю (JSON {"назва": число})
_NEW_COLS = {"uptime": "REAL", "net_rx": "REAL", "net_tx": "REAL", "disk_r": "REAL", "disk_w": "REAL",
             "jerr": "INTEGER", "custom": "TEXT"}
_FULL = ("temp", "mem", "load")          # «повний» вимір (не лише пінг присутності)


class MetricsStore:
    def __init__(self, path, retention_days=7):
        self.path = path
        self.retention = retention_days * 86400
        self._lock = threading.Lock()
        self._local = threading.local()
        self._readers = []
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._tune(self.db)
        self.db.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS samples (ts REAL NOT NULL, device TEXT NOT NULL, online INTEGER NOT NULL,"
            " ping REAL, temp REAL, load REAL, mem REAL, disk REAL, throttled INTEGER, failed INTEGER,"
            " clock REAL, volts REAL)")
        have = {r[1] for r in self.db.execute("PRAGMA table_info(samples)")}
        for col, typ in _NEW_COLS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE samples ADD COLUMN {col} {typ}")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_samples ON samples(device, ts)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts)")      # purge, «уся історія»
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events (ts REAL NOT NULL, device TEXT NOT NULL, kind TEXT, text TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_events ON events(device, ts)")
        self.db.commit()
        self._last_presence = {}
        self.purge()
        self._load_caches()

    @staticmethod
    def _tune(conn):
        # synchronous=NORMAL у режимі WAL безпечний (не псує базу при збої), а запис у рази швидший
        for pragma in ("PRAGMA synchronous=NORMAL", "PRAGMA temp_store=MEMORY", "PRAGMA cache_size=-16000"):
            try:
                conn.execute(pragma)
            except sqlite3.Error:
                pass

    def _load_caches(self):
        with self._lock:
            self._dev = {d: [last, n] for d, last, n in
                         self.db.execute("SELECT device, MAX(ts), COUNT(*) FROM samples GROUP BY device")}
            row = self.db.execute(
                "SELECT ts FROM samples WHERE online = 1 AND (temp IS NOT NULL OR mem IS NOT NULL OR load IS NOT NULL)"
                " ORDER BY ts DESC LIMIT 1").fetchone()
            self._last_full = row[0] if row else 0

    # ------------------------------------------------------------- читання
    def _reader(self):
        """З'єднання лише для читання цього потоку (WAL дозволяє читати паралельно з записом)."""
        if self.path == ":memory:":
            return None
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, check_same_thread=False)
            self._tune(conn)
            self._local.conn = conn
            with self._lock:
                self._readers.append(conn)
        return conn

    def _read(self, sql, args=()):
        conn = self._reader()
        if conn is None:
            with self._lock:
                return self.db.execute(sql, args).fetchall()
        try:
            return conn.execute(sql, args).fetchall()
        except sqlite3.ProgrammingError:          # з'єднання закрили (close()) — читаємо через основне
            with self._lock:
                return self.db.execute(sql, args).fetchall()

    # ---------------------------------------------------------------- write
    def add(self, device, online=True, ts=None, **vals):
        ts = ts or time.time()
        row = [vals.get(c) for c in COLS]
        with self._lock:
            self.db.execute(
                "INSERT INTO samples (ts, device, online, " + ", ".join(COLS) + ") VALUES (?,?,?," + ",".join("?" * len(COLS)) + ")",
                [ts, device, 1 if online else 0] + row)
            self.db.commit()
            d = self._dev.setdefault(device, [ts, 0])
            d[0] = max(d[0] or 0, ts)
            d[1] += 1
            if online and any(vals.get(c) is not None for c in _FULL):
                self._last_full = max(self._last_full, ts)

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
            n = self.db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,)).rowcount
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.commit()
        if n and hasattr(self, "_dev"):
            self._load_caches()

    def clear_device(self, device):
        with self._lock:
            self.db.execute("DELETE FROM samples WHERE device = ?", (device,))
            self.db.execute("DELETE FROM events WHERE device = ?", (device,))
            self.db.commit()
            self._dev.pop(device, None)
            self._last_presence.pop(device, None)
        self._load_caches()

    def clear_all(self, vacuum=True):
        """Видалити всі вимірювання й події і стиснути файл бази. → скільки рядків видалено."""
        with self._lock:
            n = self.db.execute("DELETE FROM samples").rowcount
            n += self.db.execute("DELETE FROM events").rowcount
            self.db.commit()
            self._dev.clear()
            self._last_presence.clear()
            self._last_full = 0
            if vacuum and self.path != ":memory:":
                try:
                    self.db.execute("VACUUM")
                    self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
        return n

    def size_bytes(self):
        """Розмір файлу бази разом із WAL."""
        if self.path == ":memory:":
            return 0
        total = 0
        for suffix in ("", "-wal"):
            try:
                total += os.path.getsize(self.path + suffix)
            except OSError:
                pass
        return total

    # ----------------------------------------------------------------- read
    def query(self, device, since, until=None):
        until = until or time.time() + 1
        rows = self._read(
            "SELECT ts, online, " + ", ".join(COLS) + " FROM samples WHERE device=? AND ts>=? AND ts<=? ORDER BY ts",
            (device, since, until))
        names = ("ts", "online") + COLS
        return [dict(zip(names, r)) for r in rows]

    def query_cols(self, device, since, until=None, cols=None):
        """Колонки списками: {"ts": [...], "online": [...], "temp": [...], ...} — у рази швидше за query()."""
        until = until or time.time() + 1
        cols = tuple(cols or COLS)
        names = ("ts", "online") + cols
        rows = self._read(
            "SELECT " + ", ".join(names) + " FROM samples WHERE device=? AND ts>=? AND ts<=? ORDER BY ts",
            (device, since, until))
        if not rows:
            return {n: [] for n in names}
        return dict(zip(names, (list(c) for c in zip(*rows))))

    def latest(self, device, col):
        """Останнє непорожнє значення колонки."""
        if col not in COLS:
            raise ValueError(col)
        rows = self._read(
            f"SELECT ts, {col} FROM samples WHERE device=? AND {col} IS NOT NULL ORDER BY ts DESC LIMIT 1", (device,))
        return rows[0] if rows else None

    def span(self, device):
        """(перше_ts, останнє_ts, кількість) або (None, None, 0)."""
        d = self._dev.get(device)
        if not d or not d[1]:
            return (None, None, 0)
        first = self._read("SELECT MIN(ts) FROM samples WHERE device=?", (device,))[0][0]
        return (first, d[0], d[1])

    def first_ts(self):
        """Найраніший вимір будь-якого пристрою (індекс за ts → миттєво), або None."""
        return self._read("SELECT MIN(ts) FROM samples")[0][0]

    def last_ts(self, device):
        d = self._dev.get(device)
        return d[0] if d else None

    def count(self, device=None):
        if device is not None:
            d = self._dev.get(device)
            return d[1] if d else 0
        return sum(d[1] for d in self._dev.values())

    def set_retention(self, days):
        self.retention = int(days) * 86400
        self.purge()

    def last_sample_ts(self):
        """Час останнього повного виміру (з метриками) будь-якого пристрою, або 0."""
        return self._last_full or 0

    def devices(self):
        return sorted(self._dev)

    def events(self, device=None, since=0, limit=300):
        q = "SELECT ts, device, kind, text FROM events WHERE ts>=?"
        args = [since]
        if device:
            q += " AND device=?"
            args.append(device)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        return self._read(q, args)

    def export_csv(self, device, since, path):
        rows = self._read("SELECT ts, online, " + ", ".join(COLS) + " FROM samples WHERE device=? AND ts>=? ORDER BY ts",
                          (device, since))
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["time", "online"] + list(COLS))
            for r in rows:
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r[0])), r[1]] + list(r[2:]))
        return len(rows)

    def close(self):
        with self._lock:
            readers, self._readers = self._readers, []
        for c in readers + [self.db]:
            try:
                c.close()
            except Exception:
                pass
