"""Декодер ITM/SWO: програмні пакети стимул-портів (printf через ITM_SendChar), пропуск апаратних, таймстемпів,
синхро та overflow. Джерела: TCP-вихід TPIU OpenOCD або USB-UART, підключений до піна SWO."""


class ItmDecoder:
    def __init__(self):
        self.buf = bytearray()
        self.stats = {"sw": 0, "hw": 0, "ts": 0, "sync": 0, "overflow": 0, "bad": 0}

    def feed(self, data):
        """→ список (порт, bytes) програмних пакетів."""
        self.buf += data
        out = []
        b = self.buf
        i = 0
        while i < len(b):
            h = b[i]
            if h == 0x00:                      # синхронізація: ≥5 нулів + 0x80
                j = i
                while j < len(b) and b[j] == 0:
                    j += 1
                if j >= len(b):
                    break
                if b[j] == 0x80:
                    self.stats["sync"] += 1
                    i = j + 1
                else:
                    i = j
                continue
            if h == 0x70:
                self.stats["overflow"] += 1
                i += 1
                continue
            low = h & 0x03
            if low:
                size = {1: 1, 2: 2, 3: 4}[low]
                if i + 1 + size > len(b):
                    break
                payload = bytes(b[i + 1:i + 1 + size])
                if h & 0x04:
                    self.stats["hw"] += 1
                else:
                    self.stats["sw"] += 1
                    out.append((h >> 3, payload))
                i += 1 + size
                continue
            if (h & 0x0F) == 0:                # локальний/глобальний таймстемп: продовження поки біт 7
                if h & 0x80:
                    j = i + 1
                    while j < len(b) and b[j] & 0x80:
                        j += 1
                    if j >= len(b):
                        break
                    i = j + 1
                else:
                    i += 1
                self.stats["ts"] += 1
                continue
            if (h & 0x0B) == 0x08:             # extension
                j = i
                while j < len(b) and b[j] & 0x80:
                    j += 1
                if j >= len(b):
                    break
                i = j + 1
                continue
            self.stats["bad"] += 1
            i += 1
        del self.buf[:i]
        return out


def encode_sw(port, payload):
    """Для тестів: програмний пакет ITM."""
    size_code = {1: 1, 2: 2, 4: 3}[len(payload)]
    return bytes([(port << 3) | size_code]) + payload


def openocd_swo_command(cpu_hz, swo_hz=2_000_000, tcp_port=3344, target="[target current]"):
    """Команда для OpenOCD ≥ 0.12: SWO → TCP :tcp_port, стимул-порт 0 увімкнено."""
    return (f"{target} configure -event reset-start {{}}; "
            f"tpiu create itm.tpiu -dap [dap names] -ap-num 0; "
            f"itm.tpiu configure -protocol uart -output :{tcp_port} -traceclk {cpu_hz} -pin-freq {swo_hz}; "
            f"itm.tpiu enable; itm port 0 on")
