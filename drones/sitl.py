"""SITL — програмний польотник на комп'ютері: ArduPilot (sim_vehicle.py) або PX4 (make px4_sitl …).
Тут лише складання команд і запуск процесу; підключення — UDP 14550, як у звичайної наземної станції."""
from core.i18n import _T, _TF
import os
import shlex
import shutil
import sys

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, pyqtSignal

AP_VEHICLES = {"ArduCopter": ["quad", "hexa", "octa", "X", "y6", "heli", "+"], "ArduPlane": ["plane", "quadplane"],
               "Rover": ["rover", "rover-skid", "boat"], "ArduSub": ["vectored"]}
PX4_TARGETS = ["gz_x500", "gz_x500_depth", "gz_rc_cessna", "gz_standard_vtol", "gz_r1_rover", "jmavsim", "none_iris"]
LOCATIONS = {"Kyiv": (50.4501, 30.5234, 180, 0), "CMAC": (-35.363261, 149.165230, 584, 353),
             "Zurich": (47.397742, 8.545594, 488, 0)}
READY_MARKERS = ("Ready to FLY", "ready to fly", "INFO  [commander] Ready for takeoff", "pxh>",
                 "Received 1 parameters", "ArduPilot Ready", "EKF2 IMU0 is using GPS", "mavproxy", "MAV>")


def ardupilot_cmd(root, vehicle="ArduCopter", frame="quad", location="Kyiv", speedup=1, extra="", dds=False,
                  out_port=14550):
    tool = os.path.join(root, "Tools", "autotest", "sim_vehicle.py") if root else "sim_vehicle.py"
    loc = LOCATIONS.get(location)
    args = [tool, "-v", vehicle, "-f", frame, f"--out=udp:127.0.0.1:{out_port}", "--speedup", str(speedup)]
    if root and os.path.isdir(os.path.join(root, "build", "sitl")):
        args.append("--no-rebuild")             # уже зібрано — не перебудовувати при кожному запуску
    if loc:
        args += ["--custom-location", ",".join(str(x) for x in loc)]
    elif location:
        args += ["-L", location]
    if dds:
        args.append("--enable-dds")
    args += shlex.split(extra or "")
    return args, root or None


def px4_cmd(root, target="gz_x500", location="Kyiv", speedup=1, extra=""):
    env = {}
    loc = LOCATIONS.get(location)
    if loc:
        env.update(PX4_HOME_LAT=str(loc[0]), PX4_HOME_LON=str(loc[1]), PX4_HOME_ALT=str(loc[2]))
    if speedup and speedup != 1:
        env["PX4_SIM_SPEED_FACTOR"] = str(speedup)
    args = ["make", "px4_sitl", target] + shlex.split(extra or "")
    return args, root or None, env


def custom_cmd(text):
    return shlex.split(text or ""), None


def missing_tool(args, cwd):
    """Повертає текст проблеми, якщо команду явно не вдасться запустити."""
    if not args:
        return _T("порожня команда")
    exe = args[0]
    if os.path.isabs(exe) or os.sep in exe:
        if not os.path.exists(exe):
            return _TF("не знайдено {0} — вкажіть каталог з кодом ArduPilot / PX4", exe)
        return None
    if cwd and not os.path.isdir(cwd):
        return _TF("немає каталогу {0}", cwd)
    if not shutil.which(exe):
        return _TF("{0} не знайдено в PATH", exe)
    return None


class SitlRunner(QObject):
    line = pyqtSignal(str)
    started = pyqtSignal()
    finished = pyqtSignal(int)
    ready = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.proc = None
        self._buf = ""
        self._ready = False

    def running(self):
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    def start(self, args, cwd=None, env=None):
        self.stop()
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        if cwd:
            self.proc.setWorkingDirectory(cwd)
        pe = QProcessEnvironment.systemEnvironment()
        for k, v in (env or {}).items():
            pe.insert(k, v)
        pe.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(pe)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _st: self.finished.emit(code))
        self.proc.started.connect(self.started)
        self.proc.errorOccurred.connect(lambda e: self.line.emit(_TF("✗ помилка запуску: {0}", e.name)))
        self._ready = False
        prog, rest = args[0], args[1:]
        if prog.endswith(".py") and sys.platform == "win32":
            prog, rest = "python", args
        self.proc.start(prog, rest)

    def _read(self):
        self._buf += bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        *lines, self._buf = self._buf.replace("\r", "\n").split("\n")
        for ln in lines:
            if not ln.strip():
                continue
            self.line.emit(ln)
            if not self._ready and any(m in ln for m in READY_MARKERS):
                self._ready = True
                self.ready.emit()

    def stop(self):
        if self.running():
            self.proc.terminate()
            if not self.proc.waitForFinished(3000):
                self.proc.kill()
                self.proc.waitForFinished(1000)
        self.proc = None
