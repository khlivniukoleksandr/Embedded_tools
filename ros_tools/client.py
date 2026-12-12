"""Зв'язок з ROS 2 агентом (agent.py): локально або на роботі через SSH-профіль.

Агент передається як текст (python3 -c, стиснутий) — на роботі нічого не встановлюється. Перед запуском
підключається середовище ROS: /opt/ros/<distro>/setup.bash (+ setup.bash робочого простору), ROS_DOMAIN_ID, RMW.
Python для агента — системний (/usr/bin/python3): rclpy зібраний під нього, а venv у PATH його ламає."""
from core.i18n import _T, _TF
import base64
import itertools
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import zlib

from PyQt6.QtCore import QObject, pyqtSignal

DISTROS = ["auto", "jazzy", "humble", "kilted", "rolling", "iron", "foxy", "galactic"]
RMWS = ["", "rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_zenoh_cpp", "rmw_connextdds"]


def agent_source():
    base = getattr(sys, "_MEIPASS", None)
    path = os.path.join(base, "ros_tools", "agent.py") if base else \
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.py")
    with open(path, encoding="utf-8") as f:
        return f.read()


def launch_script(distro="auto", workspace="", domain=None, rmw="", localhost_only=False, extra_env=None):
    """bash-скрипт: чисте середовище ROS 2 → exec системного python3 з агентом."""
    blob = base64.b64encode(zlib.compress(agent_source().encode(), 9)).decode()
    boot = f"import zlib,base64;exec(compile(zlib.decompress(base64.b64decode('{blob}')),'edt_ros_agent','exec'))"
    lines = [
        "unset PYTHONPATH PYTHONHOME PYTHONSTARTUP",
        # venv у PATH підміняє python3 → rclpy не імпортується
        'if [ -n "$VIRTUAL_ENV" ]; then PATH=$(printf %s "$PATH" | tr : "\\n" | grep -vF "$VIRTUAL_ENV" | paste -sd: -); '
        'unset VIRTUAL_ENV; fi',
        'PATH=$(printf %s "$PATH" | tr : "\\n" | grep -v "/\\.venv/" | paste -sd: -)',
    ]
    if distro and distro != "auto":
        lines.append(f'D={shlex.quote(distro)}')
    else:
        lines.append('D="$ROS_DISTRO"; if [ -z "$D" ] || [ ! -d "/opt/ros/$D" ]; then '
                     'for c in jazzy kilted humble rolling iron galactic foxy; do [ -d "/opt/ros/$c" ] && D=$c && break; done; '
                     '[ -z "$D" ] && D=$(ls -1 /opt/ros 2>/dev/null | tail -n1); fi')
    lines += ['if [ -f "/opt/ros/$D/setup.bash" ]; then . "/opt/ros/$D/setup.bash"; '
              'elif [ -z "$AMENT_PREFIX_PATH" ]; then echo \'{"ev":"fatal","error":"ROS 2 not found (/opt/ros/*/setup.bash)"}\'; exit 3; fi']
    if workspace:
        ws = workspace.strip()
        if ws.startswith("~/"):
            ws_q = '"$HOME"/' + shlex.quote(ws[2:])
        else:
            ws_q = shlex.quote(ws)
        lines.append(f'W={ws_q}; [ -d "$W" ] && [ -f "$W/install/setup.bash" ] && W="$W/install/setup.bash"; '
                     f'[ -d "$W" ] && [ -f "$W/setup.bash" ] && W="$W/setup.bash"; '
                     f'if [ -f "$W" ]; then . "$W"; else echo "workspace not found: $W" >&2; fi')
    if domain not in (None, ""):
        lines.append(f"export ROS_DOMAIN_ID={int(domain)}")
    if rmw:
        lines.append(f"export RMW_IMPLEMENTATION={shlex.quote(rmw)}")
    if localhost_only:
        lines.append("export ROS_LOCALHOST_ONLY=1 ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST")
    for k, v in (extra_env or {}).items():
        lines.append(f"export {k}={shlex.quote(str(v))}")
    lines += ['PY=/usr/bin/python3; [ -x "$PY" ] || PY=$(command -v python3)',
              'cd "$HOME" 2>/dev/null || cd /',
              f'exec "$PY" -u -c {shlex.quote(boot)}']
    return "\n".join(lines) + "\n"


def clean_local_env():
    env = dict(os.environ)
    for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        env.pop(k, None)
    # PyInstaller підміняє LD_LIBRARY_PATH на свій каталог — повертаємо системний
    for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        if k + "_ORIG" in env:
            env[k] = env.pop(k + "_ORIG")
        elif getattr(sys, "frozen", False):
            env.pop(k, None)
    return env


# ------------------------------------------------------------------ транспорт
class _Local:
    host = "localhost"

    def __init__(self):
        self.p = None

    def start(self, script):
        if os.name == "nt":
            raise OSError(_T("Локальний ROS 2 на Windows не підтримується — підключіться до робота / WSL через SSH-профіль."))
        self.p = subprocess.Popen(["bash", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=clean_local_env(), start_new_session=True)

    def lines(self):
        for raw in self.p.stdout:
            yield raw.decode("utf-8", "replace")

    def err_lines(self):
        for raw in self.p.stderr:
            yield raw.decode("utf-8", "replace")

    def send(self, data):
        self.p.stdin.write(data)
        self.p.stdin.flush()

    def close(self):
        if not self.p:
            return
        try:
            self.p.stdin.close()
        except Exception:
            pass
        try:
            self.p.wait(3)
        except Exception:
            try:
                os.killpg(self.p.pid, 15)
                self.p.wait(2)
            except Exception:
                try:
                    self.p.kill()
                except Exception:
                    pass


class _Ssh:
    def __init__(self, profile):
        self.profile = profile
        self.client = self.chan = None
        self.host = ""

    def start(self, script):
        from ssh import profiles_io
        from ssh.ssh_connect import connect
        profs = profiles_io.load_profiles()
        p = profs.get(self.profile)
        if not p:
            raise ConnectionError(_TF('SSH-профіль «{0}» не знайдено', self.profile))
        self.host = p.get("host", "")
        self.client = connect(p, profiles_io.resolve_jump(p, profs), timeout=10)
        tr = self.client.get_transport()
        tr.set_keepalive(10)
        self.chan = tr.open_session(timeout=10)
        # bash -l: на роботах ROS часто підключають у ~/.profile; -c — сам скрипт
        self.chan.exec_command("bash -lc " + shlex.quote(script))

    def _iter(self, recv):
        buf = b""
        while True:
            try:
                d = recv(65536)
            except Exception:
                d = b""
            if not d:
                if buf:
                    yield buf.decode("utf-8", "replace")
                return
            buf += d
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                yield line.decode("utf-8", "replace") + "\n"

    def lines(self):
        return self._iter(self.chan.recv)

    def err_lines(self):
        return self._iter(self.chan.recv_stderr)

    def send(self, data):
        self.chan.sendall(data)

    def close(self):
        try:
            if self.chan is not None:
                self.chan.shutdown_write()
                t = time.time()
                while not self.chan.exit_status_ready() and time.time() - t < 2:
                    time.sleep(0.05)
        except Exception:
            pass
        for o in (self.chan, self.client):
            try:
                if o is not None:
                    o.close()
            except Exception:
                pass


class RosLink(QObject):
    """Підключення до агента. Сигнали приходять у потоці GUI (черга Qt)."""
    connected = pyqtSignal(dict)            # info: distro, rmw, domain, host…
    disconnected = pyqtSignal(str)          # причина ("" — штатно)
    event = pyqtSignal(dict)                # msg / stats / tf / image / proc / warn
    stderr_line = pyqtSignal(str)
    _line = pyqtSignal(str)
    _ended = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tr = None
        self.info = {}
        self.pending = {}
        self._ids = itertools.count(1)
        self._alive = False
        self._ready = False
        self._err_tail = []
        self._line.connect(self._on_line)
        self._ended.connect(self._on_ended)

    # ------------------------------ керування ------------------------------
    def is_connected(self):
        return self._alive and self._ready

    def start(self, target="local", **env):
        """target: "local" або назва SSH-профілю. env → launch_script()."""
        self.stop()
        self.tr = _Local() if target in ("", "local") else _Ssh(target)
        self._alive, self._ready, self._err_tail = True, False, []
        self.info = {"target": target}
        tr = self.tr
        script = launch_script(**env)

        def run():
            try:
                tr.start(script)
            except Exception as e:      # noqa: BLE001
                self._ended.emit(f"{type(e).__name__}: {e}")
                return
            threading.Thread(target=self._pump_err, args=(tr,), daemon=True).start()
            try:
                for line in tr.lines():
                    if tr is not self.tr:
                        return
                    self._line.emit(line)
            except Exception as e:      # noqa: BLE001
                if tr is self.tr:
                    self._ended.emit(str(e))
                return
            if tr is self.tr:
                self._ended.emit("")
        threading.Thread(target=run, daemon=True).start()

    def _pump_err(self, tr):
        try:
            for line in tr.err_lines():
                line = line.rstrip()
                if line:
                    self._err_tail = (self._err_tail + [line])[-20:]
                    self.stderr_line.emit(line)
        except Exception:
            pass

    def stop(self):
        tr, self.tr = self.tr, None
        was = self._alive
        self._alive = self._ready = False
        if tr is not None:
            try:
                tr.send(b'{"op":"quit"}\n')
            except Exception:
                pass
            threading.Thread(target=tr.close, daemon=True).start()
        self._fail_pending(_T("відключено"))
        if was:
            self.disconnected.emit("")

    def _fail_pending(self, why):
        pend, self.pending = self.pending, {}
        for cb in pend.values():
            if cb:
                try:
                    cb(False, why)
                except Exception:
                    pass

    # ------------------------------ запити ------------------------------
    def request(self, op, cb=None, **args):
        """Надіслати операцію агенту; cb(ok, result_or_error) — у потоці GUI."""
        if not self._alive or self.tr is None:
            if cb:
                cb(False, _T("немає підключення до ROS 2"))
            return None
        rid = next(self._ids)
        self.pending[rid] = cb
        msg = dict(args, id=rid, op=op)
        try:
            self.tr.send((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        except Exception as e:          # noqa: BLE001
            self.pending.pop(rid, None)
            if cb:
                cb(False, str(e))
        return rid

    # ------------------------------ вхідні ------------------------------
    def _on_line(self, line):
        line = line.strip()
        if not line:
            return
        try:
            m = json.loads(line)
        except ValueError:
            self.stderr_line.emit(line)
            return
        if "id" in m and "ev" not in m:
            cb = self.pending.pop(m["id"], None)
            if cb:
                try:
                    cb(bool(m.get("ok")), m.get("result") if m.get("ok") else m.get("error", "?"))
                except Exception as e:  # noqa: BLE001
                    self.stderr_line.emit(f"callback: {type(e).__name__}: {e}")
            return
        ev = m.get("ev")
        if ev == "ready":
            self._ready = True
            self.info.update(m)
            if self.tr is not None:
                self.info["host"] = m.get("host") or self.tr.host
            self.connected.emit(dict(self.info))
        elif ev == "fatal":
            self._ended.emit(m.get("error", "fatal"))
        else:
            self.event.emit(m)

    def _on_ended(self, why):
        if not self._alive:
            return
        if not why and not self._ready:
            why = _T("агент завершився") + (": " + " | ".join(self._err_tail[-4:]) if self._err_tail else "")
        tr, self.tr = self.tr, None
        self._alive = self._ready = False
        if tr is not None:
            threading.Thread(target=tr.close, daemon=True).start()
        self._fail_pending(why or _T("з'єднання закрито"))
        self.disconnected.emit(why)
