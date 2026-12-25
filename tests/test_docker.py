"""Docker по SSH: розбір виводу docker, команди, панель з фейковим SSH-клієнтом."""
import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ssh import docker_tools as dt  # noqa: E402

PS = [
    {"Command": "\"/docker-entrypoint.sh\"", "CreatedAt": "2026-11-20 10:00:00 +0200 EET", "ID": "a1b2c3d4e5f6a1b2",
     "Image": "eclipse-mosquitto:2", "Labels": "com.docker.compose.project=iot,com.docker.compose.service=mqtt,"
     "com.docker.compose.project.working_dir=/home/pi/iot,com.docker.compose.project.config_files=/home/pi/iot/a.yml,/home/pi/iot/b.yml",
     "Names": "iot-mqtt-1", "Ports": "0.0.0.0:1883->1883/tcp, :::1883->1883/tcp", "RunningFor": "9 days ago",
     "State": "running", "Status": "Up 9 days"},
    {"ID": "ffeeddccbbaa0011", "Image": "nodered/node-red", "Labels": "", "Names": "nodered",
     "Ports": "0.0.0.0:1880->1880/tcp", "State": "running", "Status": "Up 2 hours (unhealthy)"},
    {"ID": "0011223344556677", "Image": "busybox", "Labels": "", "Names": "job", "Ports": "",
     "State": "exited", "Status": "Exited (1) 3 minutes ago"},
    {"ID": "9988776655443322", "Image": "alpine", "Labels": "", "Names": "done", "Ports": "",
     "State": "exited", "Status": "Exited (0) 1 day ago"},
]
STATS = [{"BlockIO": "0B / 0B", "CPUPerc": "1.25%", "Container": "a1b2c3d4e5f6", "ID": "a1b2c3d4e5f6",
          "MemPerc": "0.40%", "MemUsage": "3.1MiB / 905.6MiB", "Name": "iot-mqtt-1", "NetIO": "1kB / 2kB", "PIDs": "1"},
         {"CPUPerc": "93.00%", "ID": "ffeeddccbbaa", "MemPerc": "12.0%", "MemUsage": "110MiB / 905.6MiB",
          "Name": "nodered", "NetIO": "5MB / 1MB"}]
LIST_OUT = "\n".join(json.dumps(d) for d in PS) + f"\n{dt.SEP}\n" + "\n".join(json.dumps(d) for d in STATS) + "\n"


def test_probe_state():
    assert dt.probe_state("@nodocker\n")[0] == "missing"
    assert dt.probe_state("@version=27.3.1\n") == ("ok", "27.3.1", "")
    assert dt.probe_state("permission denied while trying to connect to the Docker daemon socket at "
                          "unix:///var/run/docker.sock")[0] == "denied"
    assert dt.probe_state("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
                          "Is the docker daemon running?")[0] == "down"


def test_parse_list_and_stats():
    conts, err = dt.parse_list(LIST_OUT)
    assert err == "" and [c.name for c in conts] == ["iot-mqtt-1", "nodered", "job", "done"]
    mq, nr, job, done = conts
    assert mq.project == "iot" and mq.service == "mqtt" and mq.project_dir == "/home/pi/iot"
    assert mq.labels["com.docker.compose.project.config_files"] == "/home/pi/iot/a.yml,/home/pi/iot/b.yml"
    assert mq.cpu == "1.25%" and mq.mem.startswith("3.1MiB") and mq.web_ports() == [(1883, 1883)]
    assert nr.unhealthy and nr.problem and dt.percent(nr.cpu) == 93.0
    assert job.problem and job.exit_code == 1 and not done.problem
    assert set(dt.projects(conts)) == {"iot"}
    conts, err = dt.parse_list("permission denied\n" + dt.SEP + "\n")
    assert conts == [] and "permission denied" in err


def test_old_docker_without_state():
    c = dt.Container({"Names": "x", "Status": "Up 3 minutes (Paused)"})
    assert c.state == "paused"
    assert dt.Container({"Names": "y", "Status": "Exited (137) 5 s ago"}).state == "exited"


def test_images():
    out = json.dumps({"Repository": "alpine", "Tag": "3.20", "ID": "sha256:abc", "Size": "7.8MB",
                      "CreatedSince": "2 weeks ago"}) + "\n" + json.dumps({"Repository": "<none>", "Tag": "<none>",
                                                                          "ID": "def", "Size": "1MB"}) + \
        f"\n{dt.SEP}\nTYPE TOTAL\nImages 2\n"
    rows, df = dt.parse_images(out)
    assert rows[0]["repo"] == "alpine" and rows[1]["dangling"] and df.startswith("TYPE")


def test_commands_are_quoted():
    assert dt.action_cmd("restart", "my app") == "docker restart 'my app'"
    try:
        dt.action_cmd("rm -rf", "x")
        assert False
    except ValueError:
        pass
    assert dt.remove_cmd("x", force=True, volumes=True) == "docker rm -f -v x"
    assert "--tail 300" in dt.logs_cmd("x") and "-f " in dt.logs_cmd("x")
    c = dt.compose_cmd("/home/pi/my iot", "update")
    assert c.startswith("cd '/home/pi/my iot' && ") and "$DC pull && $DC up -d" in c
    r = dt.run_cmd("eclipse-mosquitto:2", "mqtt", "1883:1883, 9001:9001", "TZ=Europe/Kyiv\nA=b c", "/srv/m:/mosquitto/data")
    assert r.startswith("docker run -d --name mqtt --restart unless-stopped -p 1883:1883 -p 9001:9001 ")
    assert "-e TZ=Europe/Kyiv -e 'A=b c'" in r and r.endswith("eclipse-mosquitto:2 2>&1")
    assert dt.with_sudo("a; b") == "sh -c 'a; b'"
    assert "docker exec -it x sh -c" in dt.exec_shell_cmd("x")


# ----------------------------------------------------------------- панель
class _Chan:
    def __init__(self, code):
        self.code = code

    def settimeout(self, t):
        pass

    def recv_exit_status(self):
        return self.code


class _Out(io.BytesIO):
    def __init__(self, data, code=0):
        super().__init__(data.encode())
        self.channel = _Chan(code)


class _Stdin:
    """stdin команди: пароль sudo пишеться сюди (не в argv)."""
    def __init__(self):
        self.written = ""
        self.channel = self

    def write(self, d):
        self.written += d

    def flush(self):
        pass

    def shutdown_write(self):
        pass


class FakeSsh:
    def __init__(self, responses):
        self.responses = responses
        self.cmds = []

    def exec_command(self, cmd, get_pty=False, timeout=None):
        self.cmds.append(cmd)
        for key, out in self.responses:
            if key in cmd:
                return _Stdin(), _Out(out), _Out("")
        return _Stdin(), _Out(""), _Out("")


def _wait(app, cond, sec=5):
    t0 = time.time()
    while time.time() - t0 < sec:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_panel_with_fake_ssh(qapp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])
    from qfluentwidgets import LineEdit
    from ssh.docker_panel import DockerPanel

    class Host(QWidget):
        def __init__(self):
            super().__init__()
            self.ssh_client = FakeSsh([("docker version", "@version=27.3.1\n"), ("docker ps -a", LIST_OUT),
                                       ("docker restart", "nodered\n")])
            self.logs = []
            self.sent = []
            self.host_input = LineEdit()
            self.host_input.setText("10.0.0.5")

        def log(self, t):
            self.logs.append(t)

        def handle_connection_loss(self, m):
            pass

        def terminal_send_line(self, c):
            self.sent.append(c)

    host = Host()
    p = DockerPanel(host)
    p.on_connected()
    p.probe()
    assert _wait(app, lambda: p.table.rowCount() == 4)
    assert "27.3.1" in p.chip.text() and "2" in p.chip.text()           # 2 проблеми
    assert p.cmp_tbl.rowCount() == 1 and p.cmp_tbl.item(0, 3).text() == "1/1"
    p.chk_running.setChecked(True)
    assert sum(not p.table.isRowHidden(r) for r in range(4)) == 2
    p.chk_running.setChecked(False)
    p.search.setText("mosquitto")
    assert sum(not p.table.isRowHidden(r) for r in range(4)) == 1
    p.search.setText("")
    p.bottom.setCurrentIndex(2)                                          # не запускати потік логів
    p._selected = "nodered"
    p._update_buttons()
    assert p.act_btns["shell"].isEnabled() and not p.act_btns["start"].isEnabled()
    p._shell()
    assert host.sent and "docker exec -it nodered" in host.sent[0]
    p.action("restart")
    assert _wait(app, lambda: any("docker restart nodered" in c for c in host.ssh_client.cmds))
    assert _wait(app, lambda: any("[УСПІХ]" in l or "[SUCCESS]" in l for l in host.logs))
    p.shutdown()


def test_panel_falls_back_to_sudo(qapp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])
    from ssh.docker_panel import DockerPanel

    class Host(QWidget):
        _sudo_pw_cache = None

        def __init__(self):
            super().__init__()
            self.ssh_client = FakeSsh([("docker ps -a", LIST_OUT), ("sudo -S", "@version=24.0.7\n"),
                                       ("docker version", "permission denied while trying to connect to the Docker "
                                                          "daemon socket")])

        def _get_sudo_password(self):
            return "pw"

        def log(self, t):
            pass

        def handle_connection_loss(self, m):
            pass

    host = Host()
    p = DockerPanel(host)
    p.probe()
    assert _wait(app, lambda: p.table.rowCount() == 4)
    assert p.sudo and "sudo" in p.chip.text() and p.btn_group.isVisibleTo(p)
    list_cmd = next(c for c in host.ssh_client.cmds if "docker ps -a" in c)
    assert list_cmd.startswith("sudo -S -p '' sh -c ") and "pw" not in list_cmd.split("docker")[0]
    p.shutdown()
