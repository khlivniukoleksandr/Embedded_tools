"""SLCAN (протокол Lawicel): CAN-шина через USB-адаптери CANable, CANtact, USBtin, Arduino/STM32 slcan-прошивки."""
import time
from collections import deque

from .base import Decoder, Msg

BITRATES = [("10 кбіт/с", "S0"), ("20 кбіт/с", "S1"), ("50 кбіт/с", "S2"), ("100 кбіт/с", "S3"), ("125 кбіт/с", "S4"),
            ("250 кбіт/с", "S5"), ("500 кбіт/с", "S6"), ("800 кбіт/с", "S7"), ("1 Мбіт/с", "S8")]
STATUS_BITS = {0: "RX FIFO повний", 1: "TX FIFO повний", 2: "Error warning", 3: "Data overrun", 5: "Error passive",
               6: "Arbitration lost", 7: "Bus error"}


class SlcanDecoder(Decoder):
    key = "slcan"
    title = "CAN через SLCAN (CANable, USBtin, Lawicel)"
    hint = ("ASCII-протокол CAN-адаптерів: t/T — кадри (11/29-біт ID), r/R — remote. Спершу відкрийте канал: "
            "«⚙ Команди SLCAN» → швидкість шини → «Відкрити (лише слухати)». Для USB-адаптерів швидкість порту "
            "не важлива; для UART-адаптерів зазвичай 115200.")
    port = {"baud": 115200, "parity": "N", "stop": 1}
    view = "can"
    text_based = True

    def reset(self):
        super().reset()
        self.state = {"ids": {}, "frames": deque(maxlen=3000), "version": None, "status": None, "acks": 0, "errors": 0,
                      "bus_load": deque(maxlen=200)}

    def _parse(self, ts):
        out = []
        buf = self.buf
        while True:
            # відповіді: \r = OK, \a (0x07) = помилка; кадри закінчуються \r
            i = -1
            for k, b in enumerate(buf):
                if b in (0x0D, 0x07):
                    i = k
                    break
            if i < 0:
                if len(buf) > 200:
                    self.skipped += len(buf)
                    buf.clear()
                break
            line = bytes(buf[:i]).decode("ascii", "replace").strip("\n ")
            term = buf[i]
            del buf[:i + 1]
            if term == 0x07:
                self.state["errors"] += 1
                out.append(self.account(Msg(ts, "ERROR", "адаптер відповів BELL (команда не виконана)", {}, b"\x07", ok=True)))
                continue
            if not line:
                self.state["acks"] += 1
                continue
            m = self._line(ts, line)
            if m:
                out.append(self.account(m))
        return out

    def _line(self, ts, line):
        c = line[0]
        try:
            if c in "tTrR":
                ext = c in "TR"
                n = 8 if ext else 3
                cid = int(line[1:1 + n], 16)
                dlc = int(line[1 + n], 16)
                remote = c in "rR"
                data = b"" if remote else bytes.fromhex(line[2 + n:2 + n + dlc * 2])
                rest = line[2 + n + (0 if remote else dlc * 2):]
                stamp = int(rest[:4], 16) if len(rest) >= 4 else None
                return self._frame(ts, cid, ext, remote, dlc, data, stamp, line)
            if c in "zZ":
                self.state["acks"] += 1
                return None
            if c == "V" or c == "v":
                self.state["version"] = line
                return Msg(ts, "VERSION", line, {"version": line}, line.encode())
            if c == "N":
                return Msg(ts, "SERIAL", line[1:], {"serial": line[1:]}, line.encode())
            if c == "F" and len(line) >= 3:
                v = int(line[1:3], 16)
                flags = [t for b, t in STATUS_BITS.items() if v & (1 << b)]
                self.state["status"] = flags
                return Msg(ts, "STATUS", ", ".join(flags) or "OK", {"flags": v}, line.encode())
        except (ValueError, IndexError):
            self.bad += 1
            return Msg(ts, "?", line[:60], {}, line.encode(), ok=False)
        return Msg(ts, "TEXT", line[:80], {}, line.encode())

    def _frame(self, ts, cid, ext, remote, dlc, data, stamp, line):
        st = self.state
        key = (cid, ext)
        d = st["ids"].get(key)
        if d is None:
            d = st["ids"][key] = {"id": cid, "ext": ext, "count": 0, "data": b"", "prev": b"", "changed": [0] * 8,
                                  "times": deque(maxlen=40), "first": ts, "remote": remote, "dlc": dlc}
        d["prev"] = d["data"]
        if d["data"] and data != d["data"]:
            for k in range(min(8, len(data))):
                if k >= len(d["data"]) or data[k] != d["data"][k]:
                    d["changed"][k] = ts
        d["data"] = data
        d["dlc"] = dlc
        d["count"] += 1
        d["times"].append(ts)
        d["last"] = ts
        idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
        st["frames"].append((ts, idtxt, dlc, data, remote))
        # оцінка завантаження шини: біти кадру ≈ 47 (+18 для ext) + 8·dlc, з бітстафінгом ~ ×1.2
        st["bus_load"].append((ts, (47 + (18 if ext else 0) + 8 * dlc) * 1.2))
        f = {"id": idtxt, "ext": ext, "dlc": dlc, "data": data.hex(" ").upper(), "remote": remote}
        if stamp is not None:
            f["stamp_ms"] = stamp
        summary = f"{idtxt}  [{dlc}]  " + ("REMOTE" if remote else data.hex(" ").upper())
        return Msg(ts, f"ID {idtxt}", summary, f, line.encode(), src="CAN")

    def id_rate(self, d):
        t = [x for x in d["times"] if time.time() - x < 3]
        if len(t) < 2:
            return 0.0
        return (len(t) - 1) / max(t[-1] - t[0], 1e-3)

    def bus_bits_per_s(self):
        now = time.time()
        bits = sum(b for t, b in self.state["bus_load"] if now - t <= 1.0)
        return bits

    @staticmethod
    def frame_cmd(cid, data, ext=None, remote=False):
        ext = cid > 0x7FF if ext is None else ext
        c = ("R" if remote else "T") if ext else ("r" if remote else "t")
        idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
        return f"{c}{idtxt}{len(data):X}{'' if remote else data.hex().upper()}\r".encode()

    @staticmethod
    def commands():
        out = []
        for name, s in BITRATES:
            out.append((f"Відкрити {name} (лише слухати)", f"C\r{s}\rL\r".encode(),
                        "Пасивний режим: адаптер не підтверджує кадри (ACK) — безпечно на «живій» шині"))
        for name, s in BITRATES[4:]:
            out.append((f"Відкрити {name} (нормальний режим)", f"C\r{s}\rO\r".encode(), "Можна надсилати кадри"))
        out += [("Закрити канал", b"C\r", ""), ("Версія адаптера", b"V\r", ""), ("Серійний номер", b"N\r", ""),
                ("Статус помилок", b"F\r", ""), ("Позначки часу ВКЛ", b"Z1\r", "лише коли канал закритий"),
                ("Позначки часу ВИМК", b"Z0\r", "")]
        return out
