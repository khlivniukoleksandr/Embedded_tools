"""Транспорт до польотника: Serial (USB / телеметрійне радіо), UDP, TCP або вбудований симулятор."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import QObject, pyqtSignal

OWNER = "drones"


class DroneLink(QObject):
    data = pyqtSignal(bytes, float)
    opened = pyqtSignal()
    closed = pyqtSignal(str)
    error = pyqtSignal(str)
    note = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.worker = None
        self.kind = ""            # serial | udp | tcp | sim
        self.target = ""
        self.rx = 0
        self.tx = 0
        self.t_open = 0.0
        self._device = None

    # ------------------------------ відкриття ------------------------------
    def open_serial(self, device, baud):
        from serial_tools.ports import PortRegistry
        from serial_tools.serial_io import SerialWorker
        owner = PortRegistry.instance().owner_of(device)
        if owner and owner != OWNER:
            # порт тримає інший розділ — попросити звільнити (Serial-монітор закриває порт сам)
            PortRegistry.instance().release_requested.emit(device)
        self._device = device
        PortRegistry.instance().claim(device, OWNER)
        self._start(SerialWorker(device, int(baud)), "serial", f"{device} @ {baud}")

    def open_udp(self, local_port=14550, host="", port=0):
        from serial_tools.net_io import NetWorker
        self._start(NetWorker("udp", host, port, local_port), "udp",
                    f"UDP :{local_port}" + (f" → {host}:{port}" if host and port else ""))

    def open_tcp(self, host, port):
        from serial_tools.net_io import NetWorker
        self._start(NetWorker("tcp", host, port), "tcp", f"TCP {host}:{port}")

    def open_sim(self, gen_key, params=None):
        """Вбудований віртуальний дрон (генератори з розділу «Симулятор пристроїв»)."""
        from serial_tools.sim.engine import SimWorker, new_scenario
        sc = new_scenario(gen_key)
        sc["params"].update(params or {})
        sc["rate"] = max(sc["rate"], 10.0)
        self._start(SimWorker(sc), "sim", _TF("🧪 симулятор: {0}", sc["name"]))

    def _start(self, worker, kind, target):
        self.close()
        self.worker, self.kind, self.target = worker, kind, target
        self.rx = self.tx = 0
        worker.data.connect(self._on_data)
        worker.error.connect(self.error)
        worker.opened.connect(self._on_opened)
        worker.closed.connect(self._on_closed)
        if hasattr(worker, "note"):
            worker.note.connect(self.note)
        worker.start()

    def _on_opened(self):
        self.t_open = time.time()
        self.opened.emit()

    def _on_data(self, b, ts):
        self.rx += len(b)
        self.data.emit(b, ts)

    def _on_closed(self, why):
        w = self.sender()
        if w is not None and w is not self.worker:
            return
        self._release()
        self.worker = None
        self.closed.emit(why)

    def _release(self):
        if self._device:
            try:
                from serial_tools.ports import PortRegistry
                PortRegistry.instance().release(self._device, OWNER)
            except Exception:
                pass
            self._device = None

    # ------------------------------ робота ------------------------------
    def is_open(self):
        w = self.worker
        return bool(w and getattr(w, "ser", None))

    def write(self, payload):
        if not payload or not self.worker:
            return False
        try:
            self.worker.write(bytes(payload))
        except Exception as e:                 # noqa: BLE001
            self.error.emit(str(e))
            return False
        self.tx += len(payload)
        return True

    def close(self):
        w = self.worker
        if w is None:
            return
        self.worker = None
        try:
            w.data.disconnect(self._on_data)
        except (TypeError, RuntimeError):
            pass
        w.stop()
        w.wait(1500)
        self._release()
        self.closed.emit("")

    def describe(self):
        return self.target if self.worker else _T("не підключено")
