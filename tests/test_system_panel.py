"""Вкладка «Система»: контейнер підрозділів, «Процеси» і «Пакети» (розбір виводу, план команд, UI на підставних
виконавцях — без SSH і без реальних команд)."""

import os
import re
import shutil
import subprocess
import sys
import time

import pytest

from ssh import system_packages as sp
from ssh import system_processes as pr

SUDO_PW = "s3cret-sudo"

# ---------------------------------------------------------------- зразки виводу

STAT_LINES = (
    "1 (systemd) S 0 1 1 0 -1 4194560 1 1 1 1 150 80 0 0 20 0 1 0 5 170000000 3000 18446744073709551615\n"
    "2 (kthreadd) S 0 0 0 0 -1 2129984 0 0 0 0 0 0 0 0 20 0 1 0 5 0 0 18446744073709551615\n"
    "45 (kworker/0:1) I 2 0 0 0 -1 69238880 0 0 0 0 0 9 0 0 20 0 1 0 60 0 0 18446744073709551615\n"
    "612 (sshd) S 1 612 612 0 -1 4194560 1 1 1 1 10 5 0 0 20 0 1 0 900 13000000 1500 18446744073709551615\n"
    "3901 (sshd) S 612 3901 3901 0 -1 4194560 1 1 1 1 3 1 0 0 20 0 1 0 2000000 13000000 1700 18446744073709551615\n"
    "3950 (sshd) S 3901 3901 3901 0 -1 4194560 1 1 1 1 3 1 0 0 20 0 1 0 2000100 13000000 1100 18446744073709551615\n"
    "3960 (bash) S 3950 3960 3960 0 -1 4194560 1 1 1 1 3 1 0 0 20 0 1 0 2000200 9000000 900 18446744073709551615\n"
    "4000 (sh) S 3950 4000 4000 0 -1 4194560 1 1 1 1 0 0 0 0 20 0 1 0 26000000 3000000 300 18446744073709551615\n"
    "4004 (ps) R 4000 4000 4000 0 -1 4194560 1 1 1 1 0 0 0 0 20 0 1 0 26000000 3000000 300 18446744073709551615\n"
    "1234 (python3 (my) app) R 1 1234 1234 0 -1 4194560 1 1 1 1 {ticks} 3000 0 0 20 5 3 0 100000 90000000 20000 0\n"
    "777 (mosquitto) S 1 777 777 0 -1 4194560 1 1 1 1 400 100 0 0 20 0 1 0 1500 12000000 2100 0\n"
    "bad line without parens\n"
)

PS_PROCPS = (
    "    1 root     /sbin/init splash\n"
    "    2 root     [kthreadd]\n"
    "   45 root     [kworker/0:1]\n"
    "  612 root     sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups\n"
    " 3901 root     sshd: pi [priv]\n"
    " 3950 pi       sshd: pi@notty\n"
    " 3960 pi       -bash\n"
    " 1234 pi       python3 /home/pi/app.py --port 8080\n"
    "  777 mosquitto /usr/sbin/mosquitto -c /etc/mosquitto/mosquitto.conf\n"
)

PS_BUSYBOX = (
    "  PID USER       VSZ STAT COMMAND\n"
    "    1 root      1640 S    init\n"
    "  123 root      1650 S    /usr/sbin/dropbear -R -p 22\n"
    "  130 default   2000 R    ./app --fast\n"
)


def procs_output(
    ticks=52000,
    uptime="268871.43",
    cpu="10000 50 5000 900000 2000 0 300 0 0 0",
    ps=PS_PROCPS,
):
    return (
        "@@meta\nself=4000\nme=pi\nncpu=4\ntck=100\npgsz=4096\nnow=1766667731 +0200\n"
        "loadavg=0.21 0.18 0.12 2/187 4005\n"
        f"uptime={uptime} 1000000.0\ncpu  {cpu}\nbtime 1766398860\n"
        "@@mem\nMemTotal:        3884108 kB\nMemFree:          120000 kB\nMemAvailable:    2884108 kB\n"
        "SwapTotal:        102396 kB\nSwapFree:          51198 kB\n"
        "@@stat\n" + STAT_LINES.format(ticks=ticks) + "\n@@ps\n" + ps
    )


DETECT_APT = (
    "has:dpkg-query\nhas:apt-get\nhas:apt-cache\nnow=1766667731\nlists=1766581331\n"
)
DETECT_OPKG = "has:opkg\nnow=1766667731\nlists=\n"

DPKG_QUERY = (
    "ii \tbash\t5.2.15-2+b7\tarm64\t7148\tGNU Bourne Again SHell\n"
    "ii \tcurl\t7.88.1-10+deb12u8\tarm64\t495\tcommand line tool for transferring data with URL syntax\n"
    "rc \told-removed\t1.0\tarm64\t10\tleftover config\n"
    "hi \tlibssl3\t3.0.15-1~deb12u1\tarm64\t6224\tSecure Sockets Layer toolkit - shared libraries\n"
    "ii \topenssh-server\t1:9.2p1-2+deb12u3\tarm64\t1949\tsecure shell (SSH) server\n"
    "broken line\n"
)

APT_UPGRADABLE = (
    "Listing...\n"
    "curl/stable-security 7.88.1-10+deb12u12 arm64 [upgradable from: 7.88.1-10+deb12u8]\n"
    "libssl3/stable-security 3.0.16-1~deb12u1 arm64 [upgradable from: 3.0.15-1~deb12u1]\n"
)

SIM_INSTALL = (
    "NOTE: This is only a simulation!\n"
    "Reading package lists...\n"
    "The following NEW packages will be installed:\n  libcjson1 libwebsockets17 mosquitto\n"
    "0 upgraded, 3 newly installed, 0 to remove and 2 not upgraded.\n"
    "Inst libcjson1 (1.7.15-1+deb12u2 Debian:12.9/stable [arm64])\n"
    "Inst libwebsockets17 (4.1.6-3 Debian:12.9/stable [arm64])\n"
    "Inst mosquitto (2.0.11-1.2+deb12u1 Debian:12.9/stable [arm64])\n"
    "Conf libcjson1 (1.7.15-1+deb12u2 Debian:12.9/stable [arm64])\n"
)

SIM_REMOVE_SSH = (
    "The following packages will be REMOVED:\n  openssh-server task-ssh-server\n"
    "0 upgraded, 0 newly installed, 2 to remove and 2 not upgraded.\n"
    "Remv task-ssh-server [3.71]\nRemv openssh-server [1:9.2p1-2+deb12u3]\n"
)

SIM_UPGRADE = (
    "2 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.\n"
    "Inst curl [7.88.1-10+deb12u8] (7.88.1-10+deb12u12 Debian-Security:12/stable-security [arm64])\n"
    "Inst libssl3 [3.0.15-1~deb12u1] (3.0.16-1~deb12u1 Debian-Security:12/stable-security [arm64])\n"
)

DF = (
    "Filesystem     1024-blocks    Used Available Capacity Mounted on\n"
    "/dev/mmcblk0p2    29286400 8203456  19867904      30% /\n"
)

LOCK_ERR = (
    "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 2345 (unattended-upgr)\n"
    "E: Unable to acquire the dpkg frontend lock (/var/lib/dpkg/lock-frontend), is another process using it?\n"
)

APT_STREAM = [
    "@@pid 5555",
    "Reading package lists...",
    "dlstatus:1:0.0000:Retrieving file 1 of 3",
    "dlstatus:3:66.6667:Retrieving file 3 of 3",
    "Get:1 http://deb.debian.org/debian bookworm/main arm64 libcjson1 arm64 1.7.15-1+deb12u2 [21.6 kB]",
    "pmstatus:libcjson1:arm64:20.0000:Preparing libcjson1:arm64",
    "pmstatus:mosquitto:80.0000:Setting up mosquitto (arm64)",
    "Setting up mosquitto (2.0.11-1.2+deb12u1) ...",
]

SHOW_OUT = (
    "Package: mosquitto\nVersion: 2.0.11-1.2+deb12u1\nInstalled-Size: 812\nMaintainer: Debian IoT\n"
    "Section: net\nDepends: libc6 (>= 2.34), libcjson1\nHomepage: https://mosquitto.org/\n"
    "Description: MQTT version 5.0/3.1.1/3.1 compatible message broker\n"
    " This is a message broker that supports version 5.0 of the MQTT protocol.\n .\n Second paragraph.\n"
    "\nPackage: mosquitto\nVersion: 1.0\n"
    "@@policy\nmosquitto:\n  Installed: (none)\n  Candidate: 2.0.11-1.2+deb12u1\n"
)


# ---------------------------------------------------------------- Процеси: чисті функції


def test_parse_stat_line_handles_parens_and_rejects_garbage():
    p = pr.parse_stat_line(STAT_LINES.format(ticks=5).splitlines()[9])
    assert (
        p is not None and p.pid == 1234 and p.comm == "python3 (my) app" and p.ppid == 1
    )
    assert (
        p.state == "R" and p.nice == 5 and p.ticks == 3005 and p.start_ticks == 100000
    )
    assert pr.parse_stat_line("bad line") is None
    assert pr.parse_stat_line("12 (x) S 1 2 3") is None  # замало полів
    assert pr.parse_stat_line("12 (x) S abc " + "0 " * 30) is None  # нечисловий ppid


def test_parse_ps_procps_and_busybox():
    procps = pr.parse_ps(PS_PROCPS.splitlines())
    assert procps[1234] == ("pi", "python3 /home/pi/app.py --port 8080")
    assert procps[612][1].startswith("sshd: /usr/sbin/sshd -D [listener]")
    bb = pr.parse_ps(PS_BUSYBOX.splitlines())
    assert bb == {
        1: ("root", "init"),
        123: ("root", "/usr/sbin/dropbear -R -p 22"),
        130: ("default", "./app --fast"),
    }
    assert pr.parse_ps([]) == {}


def test_parse_sample_excludes_own_command_and_finds_session():
    s = pr.parse_sample(procs_output())
    assert 4000 not in s.procs and 4004 not in s.procs, (
        "оболонку команди і її дітей не показуємо"
    )
    assert s.session_pids == {3901, 3950}, (
        "слухач sshd (дитина init) — не частина сесії"
    )
    info = s.info
    assert (
        info.ncpu == 4
        and info.me == "pi"
        and info.tz_offset_s == 7200
        and info.load == (0.21, 0.18, 0.12)
    )
    assert info.mem_total_kb == 3884108 and info.swap_total_kb == 102396
    py = s.procs[1234]
    assert (
        py.user == "pi" and py.rss_kb == 20000 * 4 and py.command.startswith("python3 ")
    )
    assert s.procs[45].kernel_thread and s.procs[45].command == "[kworker/0:1]"


def test_parse_sample_rejects_non_proc_output():
    with pytest.raises(ValueError):
        pr.parse_sample("sh: ps: not found\n")
    with pytest.raises(ValueError):
        pr.parse_sample("@@meta\nself=1\n@@stat\ngarbage\n")


def test_compute_usage_is_interval_based():
    prev = pr.parse_sample(procs_output(ticks=52000, uptime="2000.00"))
    pr.compute_usage(prev, None)
    assert prev.procs[1234].cpu > 0  # перший знімок — середнє за час життя
    cur = pr.parse_sample(
        procs_output(
            ticks=52150, uptime="2002.00", cpu="10200 50 5000 900600 2000 0 300 0 0 0"
        )
    )
    pr.compute_usage(cur, prev)
    assert cur.procs[1234].cpu == pytest.approx(75.0)  # 150 тактів / 100 Гц / 2 с
    assert cur.procs[777].cpu == 0.0
    assert cur.info.cpu_pct == pytest.approx(200 / 800 * 100)
    assert cur.procs[1234].mem == pytest.approx(80000 * 100 / 3884108)


def test_command_builders_validate_input():
    term = pr.build_signal_cmd(1234, "TERM", 100000)
    assert (
        term.endswith("kill -TERM 1234")
        and "/proc/1234/stat" in term
        and "= 100000 ]" in term
    )
    assert pr.build_signal_cmd(1234, "KILL", 5).endswith("kill -KILL 1234")
    assert pr.build_renice_cmd(77, -5, 9).endswith("renice -n -5 -p 77")
    for bad in (0, -1, "12; reboot", True, 3.5):
        with pytest.raises(ValueError):
            pr.build_signal_cmd(bad, "TERM", 1)
    with pytest.raises(ValueError):
        pr.build_signal_cmd(12, "HUP; reboot", 1)
    for bad_start in (-1, "1; reboot", True):
        with pytest.raises(ValueError):
            pr.build_signal_cmd(12, "TERM", bad_start)
    for bad in (-21, 20, "5", False):
        with pytest.raises(ValueError):
            pr.build_renice_cmd(12, bad, 1)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("sh"),
    reason="потрібні /proc і sh",
)
def test_guard_cmd_rejects_reused_pid_locally():
    """Перевірка starttime у справжньому sh (лише читання /proc і echo — нічого не вбиваємо)."""
    pid = os.getpid()
    with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
        me = pr.parse_stat_line(f.read())
    ok = subprocess.run(
        ["sh", "-c", pr.guard_cmd(pid, me.start_ticks, "echo GUARD_OK")],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert ok.returncode == 0 and ok.stdout.strip() == "GUARD_OK"
    bad = subprocess.run(
        ["sh", "-c", pr.guard_cmd(pid, me.start_ticks + 1, "echo GUARD_OK")],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert bad.returncode == 1 and "GUARD_OK" not in bad.stdout
    assert pr.action_message(bad.returncode, bad.stdout) == "Процес уже завершився"


def test_stat_lines_with_newline_in_comm():
    tail = " S 1 5 5 0 -1 4194560 1 1 1 1 7 3 0 0 20 0 1 0 4242 1000 10 0"
    good = "6 (ok)" + tail
    procs = pr.parse_stat_lines(
        ["5 (bad", "name)" + tail, good, "7 (broken", "8 (x)" + tail]
    )
    assert [(p.pid, p.comm) for p in procs] == [(5, "bad?name"), (6, "ok"), (8, "x")]
    assert procs[0].start_ticks == 4242


def test_kill_risk_and_permission_detection():
    s = pr.parse_sample(procs_output())
    assert "PID 1" in pr.kill_risk(s.procs[1], s)
    assert "SSH-сесія" in pr.kill_risk(s.procs[3950], s)
    assert "SSH-сервер" in pr.kill_risk(s.procs[612], s)
    assert pr.kill_risk(s.procs[1234], s) == ""
    assert pr.is_permission_error(1, "sh: kill: (1) - Operation not permitted")
    assert pr.is_permission_error(
        1, "renice: failed to set priority for 12 (process ID): Permission denied"
    )
    assert not pr.is_permission_error(0, "Operation not permitted")
    assert (
        pr.action_message(1, "kill: (99) - No such process") == "Процес уже завершився"
    )


def test_visible_pids_filters_and_keeps_tree_ancestors():
    s = pr.parse_sample(procs_output())
    all_user = pr.visible_pids(s, "", False, False, False)
    assert 45 not in all_user and 2 not in all_user and 1234 in all_user
    assert 45 in pr.visible_pids(s, "", False, True, False)
    mine = pr.visible_pids(s, "", True, False, False)
    assert mine == {3950, 3960, 1234}
    assert pr.visible_pids(s, "mosq", False, False, False) == {777}
    assert pr.visible_pids(s, "bash", False, False, True) == {3960, 3950, 3901, 612, 1}
    assert pr.visible_pids(s, "1234", False, False, False) == {1234}


def test_formatting_helpers():
    info = pr.SysInfo(now=1766667731, tz_offset_s=7200)
    assert pr.format_start(1766667731 - 60, info) == "15:01"
    assert pr.format_start(1766667731 - 3 * 86400, info) == "22.12"
    assert pr.format_uptime(3 * 86400 + 2 * 3600 + 5) == "3 д 2 год"
    assert pr.format_uptime(125) == "2 хв"


# ---------------------------------------------------------------- Пакети: чисті функції


def test_check_package_and_build_apt_cmd():
    assert sp.check_package("libc6:arm64") == "libc6:arm64"
    for bad in ("", "a", "Foo", "x;reboot", "-rf", "pkg name", "$(id)", "nginx\n"):
        with pytest.raises(sp.PackageError):
            sp.check_package(bad)
    sim = sp.build_apt_cmd("install", ["mosquitto", "g++"], simulate=True)
    assert sim == "LC_ALL=C apt-get -s install -- mosquitto g++"
    assert sp.build_apt_cmd("install", ["libc6:arm64"], simulate=True).endswith(
        "-- libc6:arm64"
    )
    real = sp.build_apt_cmd("remove", ["curl"])
    assert (
        real.startswith("apt-get -y")
        and "APT::Status-Fd=1" in real
        and real.endswith("remove -- curl")
    )
    start = sp.build_start_cmd("remove", ["curl"])
    assert (
        "DEBIAN_FRONTEND=noninteractive" in start
        and "remove -- curl" in start
        and "@@dir" in start
    )
    assert sp.build_apt_cmd("upgrade_all").endswith(" upgrade")
    assert "install --only-upgrade -- curl" in sp.build_apt_cmd("upgrade", ["curl"])
    with pytest.raises(sp.PackageError):
        sp.build_apt_cmd("install", [])
    with pytest.raises(sp.PackageError):
        sp.build_apt_cmd("purge-everything", ["curl"])


def test_search_command_quotes_term():
    assert (
        sp.build_search_cmd("i2c tools")
        == "apt-cache search -- 'i2c tools' 2>/dev/null | head -n 200"
    )
    assert "'$(reboot)'" in sp.build_search_cmd("$(reboot)")
    for bad in ("a", "x" * 65, "bad\nterm"):
        with pytest.raises(sp.PackageError):
            sp.build_search_cmd(bad)
    res = sp.parse_search(
        "mosquitto - MQTT broker\nBAD NAME - x\nmosquitto-clients - clients\n"
    )
    assert [p.name for p in res] == ["mosquitto", "mosquitto-clients"]


def test_parse_detect_installed_upgradable():
    tools, age = sp.parse_detect(DETECT_APT)
    assert {"dpkg-query", "apt-get", "apt-cache"} <= tools and age == 86400
    assert sp.parse_detect(DETECT_OPKG) == ({"opkg"}, -1)
    pkgs = sp.parse_installed(DPKG_QUERY)
    assert [p.name for p in pkgs] == ["bash", "curl", "libssl3", "openssh-server"], (
        "rc — не встановлений"
    )
    assert pkgs[0].size_kb == 7148 and pkgs[1].summary.startswith("command line tool")
    ups = sp.parse_upgradable(APT_UPGRADABLE)
    assert next((u.name, u.old, u.new, u.suite) for u in ups) == (
        "curl",
        "7.88.1-10+deb12u8",
        "7.88.1-10+deb12u12",
        "stable-security",
    )


def test_parse_simulation_and_df():
    plan = sp.parse_simulation(SIM_INSTALL)
    assert [n for n, _v in plan.install] == [
        "libcjson1",
        "libwebsockets17",
        "mosquitto",
    ]
    assert not plan.remove and not plan.upgrade and plan.not_upgraded == 2
    up = sp.parse_simulation(SIM_UPGRADE)
    assert up.upgrade[0] == ("curl", "7.88.1-10+deb12u8", "7.88.1-10+deb12u12")
    rm = sp.parse_simulation(SIM_REMOVE_SSH)
    assert [n for n, _v in rm.remove] == ["task-ssh-server", "openssh-server"]
    assert sp.ssh_risk_packages(rm) == ["openssh-server"]
    assert sp.parse_simulation("E: Unable to locate package nope\n").errors == [
        "Unable to locate package nope"
    ]
    assert sp.parse_df(DF) == 19867904 and sp.parse_df("") == -1


def test_parse_status_lines():
    ev = sp.parse_status_line("pmstatus:libc6:arm64:42.5:Unpacking libc6:arm64")
    assert ev == sp.StatusEvent(
        "pmstatus", "libc6:arm64", 42.5, "Unpacking libc6:arm64"
    )
    dl = sp.parse_status_line("dlstatus:2:33.3:Retrieving file 2 of 6")
    assert dl is not None and dl.kind == "dlstatus" and dl.pct == pytest.approx(33.3)
    assert sp.parse_status_line("Setting up curl ...") is None
    assert sp.parse_status_line("pmstatus:x:abc") is None


def test_friendly_errors():
    msg = sp.friendly_error(LOCK_ERR)
    assert "unattended-upgr" in msg and "2345" in msg and sp.is_lock_error(LOCK_ERR)
    assert "dpkg --configure -a" in sp.friendly_error(
        "E: dpkg was interrupted, you must manually run ..."
    )
    assert "місця" in sp.friendly_error(
        "E: You don't have enough free space in /var/cache/apt/archives/."
    )
    assert sp.friendly_error("all fine") == ""


def test_parse_show_merges_policy():
    f = sp.parse_show(SHOW_OUT)
    assert (
        f["Version"] == "2.0.11-1.2+deb12u1" and f["Candidate"] == "2.0.11-1.2+deb12u1"
    )
    assert f["Installed"] == "(none)" and "Second paragraph." in f["Description"]


def test_detached_job_helpers_parse():
    assert sp.parse_start("noise\n@@dir /tmp/edt-apt.Ab12Cd\n") == "/tmp/edt-apt.Ab12Cd"
    for bad in (
        "@@dir /etc\n",
        "@@dir /tmp/edt-apt.x;rm\n",
        "sudo: 3 incorrect password attempts\n",
    ):
        with pytest.raises(sp.PackageError):
            sp.parse_start(bad)
    with pytest.raises(sp.PackageError):
        sp.build_poll_cmd("/tmp/../etc", 0)
    with pytest.raises(sp.PackageError):
        sp.build_poll_cmd("/tmp/edt-apt.Ab12Cd", -1)
    poll = sp.parse_poll("@@rc \n@@size 12\n@@data\nline1\nline2")
    assert poll.rc is None and poll.size == 12 and poll.data == "line1\nline2"
    assert sp.parse_poll("@@rc 100\n@@size 0\n@@data\n").rc == 100
    assert sp.parse_poll("@@gone\n").gone
    jobs = sp.parse_jobs(
        "@@job /tmp/edt-apt.Ab12Cd\t\tinstall mosquitto\n@@job /tmp/edt-apt.Zz99Yy\t0\tupgrade_all\n"
        "@@job /tmp/edt-apt.Bad000\t\tinstall x;reboot\n@@job /etc\t\tinstall curl\n"
    )
    assert [(j.path, j.rc, j.op, j.names) for j in jobs] == [
        ("/tmp/edt-apt.Ab12Cd", None, "install", ["mosquitto"]),
        ("/tmp/edt-apt.Zz99Yy", 0, "upgrade_all", []),
    ]
    cancel = sp.build_cancel_cmd("/tmp/edt-apt.Ab12Cd")
    assert "/tmp/edt-apt.Ab12Cd/apid" in cancel and 'kill -TERM "$p"' in cancel
    assert sp.finish_message(0, True, True) == "Операцію виконано успішно"
    assert "не змінено" in sp.finish_message(130, True, False)
    assert "не змінено" not in sp.finish_message(130, True, True)
    assert sp.finish_message(100, False, False) == ""


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("sh"), reason="потрібен sh"
)
def test_detached_job_plumbing_locally(monkeypatch):
    """Каркас відокремленого запуску у справжньому sh; apt-get підмінено на echo (нічого не встановлюється)."""
    monkeypatch.setattr(
        sp,
        "build_apt_cmd",
        lambda op, names=(), simulate=False: (
            "sh -c 'echo dlstatus:1:50.0:Get; echo pmstatus:x:100.0:Done; exit 3'"
        ),
    )

    def sh(cmd):
        return subprocess.run(
            ["sh", "-c", cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout

    job_dir = sp.parse_start(sh(sp.build_start_cmd("install", ["mosquitto"])))
    try:
        res = sp.Poll(None, 0, "")
        for _ in range(100):
            res = sp.parse_poll(sh(sp.build_poll_cmd(job_dir, 0)))
            if res.rc is not None:
                break
            time.sleep(0.05)
        assert (
            res.rc == 3
            and "pmstatus:x:100.0:Done" in res.data
            and res.size == len(res.data.encode())
        )
        assert sp.parse_poll(sh(sp.build_poll_cmd(job_dir, res.size))).data == ""
        jobs = [j for j in sp.parse_jobs(sh(sp.JOBS_CMD)) if j.path == job_dir]
        assert (
            jobs
            and jobs[0].rc == 3
            and jobs[0].op == "install"
            and jobs[0].names == ["mosquitto"]
        )
    finally:
        sh(sp.build_cleanup_cmd(job_dir))
    assert not os.path.exists(job_dir)


# ---------------------------------------------------------------- UI


class FakeRunner:
    """Підставні відповіді за фрагментами команд; записує (cmd, sudo)."""

    def __init__(self, table=None, perm_denied=False, sudo_probe="1000\nhas_sudo\n"):
        self.table = table or {}
        self.perm_denied = perm_denied
        self.sudo_probe = sudo_probe
        self.calls = []
        self.sudo_password = None
        self.is_root = False
        self.sudo_ok = True
        # відокремлене завдання apt: шматки журналу, що «з'являються» по одному на кожне читання
        self.job_chunks = []
        self.job_log = ""
        self.job_rc = 0
        self.job_hold = (
            False  # True — завдання ще працює, навіть коли шматки скінчились
        )
        self.cancel_out = (0, "")
        self.cleaned = []

    def with_pw(self, pw, root=False):
        self.sudo_password = pw
        self.is_root = root
        return self

    def validate_sudo(self):
        return self.sudo_ok

    def __call__(self, cmd, sudo, stdin=None):
        self.calls.append((cmd, sudo))
        if cmd.startswith("id -u; command -v sudo"):
            return 0, self.sudo_probe
        if "mktemp -d /tmp/edt-apt." in cmd:
            return 0, "@@dir /tmp/edt-apt.Ab12Cd\n"
        if "@@size" in cmd:
            return 0, self._poll(cmd)
        if "/apid" in cmd:
            return self.cancel_out
        if cmd.startswith("rm -rf /tmp/edt-apt."):
            self.cleaned.append(cmd)
            return 0, ""
        if "kill -" in cmd or "renice -n" in cmd:
            if self.perm_denied and not sudo:
                return 1, "sh: kill: (1234) - Operation not permitted"
            return 0, ""
        for key, out in self.table.items():
            if key in cmd:
                return out if isinstance(out, tuple) else (0, out)
        return 0, ""

    def _poll(self, cmd):
        offset = int(re.search(r"tail -c \+(\d+)", cmd).group(1)) - 1
        if self.job_chunks:
            self.job_log += self.job_chunks.pop(0)
        running = self.job_chunks or self.job_hold
        raw = self.job_log.encode()
        rc = "" if running else str(self.job_rc)
        return f"@@rc {rc}\n@@size {len(raw)}\n@@data\n" + raw[offset:].decode()


class FakeNotifier:
    def __init__(self):
        self.messages = []

    def show_message(self, title, text, kind="info"):
        self.messages.append((title, text, kind))


def make_host():
    from PyQt6.QtWidgets import QMainWindow

    class Host(QMainWindow):
        def __init__(self):
            super().__init__()
            self.ssh_client = object()
            self.connected_user = "pi"
            self.connection_credentials = {
                "host": "192.168.1.10",
                "port": 22,
                "user": "pi",
            }
            self._sudo_pw_cache = None
            self._connection_loss_handled = False
            self.logs = []
            self.notifier = FakeNotifier()
            self.sudo_asked = 0

        def log(self, text):
            self.logs.append(text)

        def _get_sudo_password(self):
            self.sudo_asked += 1
            self._sudo_pw_cache = SUDO_PW
            return SUDO_PW

    return Host()


def make_processes(qapp, runner):
    host = make_host()
    panel = pr.ProcessesPanel(host)
    host.setCentralWidget(panel)
    host.resize(1100, 760)
    panel.inline = True
    panel.runner_factory = lambda pw, root: runner.with_pw(pw, root)
    panel.confirm_signal = lambda proc, sig: True
    return host, panel


def test_processes_panel_renders_and_keeps_selection(qapp):
    runner = FakeRunner({"@@meta": procs_output()})
    host, panel = make_processes(qapp, runner)
    assert panel.state == "disconnected"
    panel.refresh()
    assert panel.state == "content" and 1234 in panel.items and 45 not in panel.items
    assert all(not sudo for _c, sudo in runner.calls), "читання — без sudo"
    assert panel.kpi_procs.value.text() == str(len(panel.sample.procs))
    panel.select_pid(1234)
    runner.table["@@meta"] = procs_output(ticks=52300, uptime="268873.43")
    panel.refresh()
    assert panel.selected_pid() == 1234, "вибір за PID зберігається між оновленнями"
    assert panel.btn_term.isEnabled() and "1234" in panel.sel_title.text()
    panel.filter.setText("mosq")
    assert [i for i in panel.items] == [777]
    panel.filter.setText("")
    panel.btn_tree.setChecked(True)
    assert panel.items[3960].parent() is panel.items[3950]
    host.close()


def test_processes_kill_retries_with_sudo_on_permission_error(qapp):
    runner = FakeRunner({"@@meta": procs_output()}, perm_denied=True)
    host, panel = make_processes(qapp, runner)
    panel.refresh()
    panel.select_pid(777)
    panel.signal_selected("TERM")
    kills = [(c, s) for c, s in runner.calls if "kill -" in c]
    assert [(c.rsplit("; ", 1)[-1], s) for c, s in kills] == [
        ("kill -TERM 777", False),
        ("kill -TERM 777", True),
    ]
    assert all("/proc/777/stat" in c and "= 1500 ]" in c for c, _s in kills), (
        "перевірка starttime перед kill"
    )
    assert host.sudo_asked == 1 and panel.gate.validated
    assert any("[УСПІХ]" in line for line in host.logs)
    # повторна дія — пароль уже перевірено, нова перевірка sudo не потрібна
    panel.select_pid(777)
    panel.signal_selected("KILL")
    assert host.sudo_asked == 2 and any(
        c.endswith("kill -KILL 777") and sudo for c, sudo in runner.calls
    )
    host.close()


def test_processes_wrong_sudo_password_resets_cache(qapp):
    runner = FakeRunner({"@@meta": procs_output()}, perm_denied=True)
    runner.sudo_ok = False
    host, panel = make_processes(qapp, runner)
    panel.refresh()
    panel.select_pid(777)
    panel.signal_selected("TERM")
    assert host._sudo_pw_cache is None and not panel.gate.validated
    assert any("Невірний пароль sudo" in m[1] for m in host.notifier.messages)
    host.close()


def test_processes_disconnect_and_failure_states(qapp):
    runner = FakeRunner({"@@meta": (-1, "Помилка SSH: EOFError")})
    host, panel = make_processes(qapp, runner)
    panel.refresh()
    assert panel.state == "error" and "EOFError" in panel.error.hint_label.text()
    panel.on_disconnected()
    assert panel.state == "disconnected" and not panel.timer.isActive()
    host.close()


def make_packages(qapp, runner):
    host = make_host()
    panel = sp.PackagesPanel(host)
    host.setCentralWidget(panel)
    host.resize(1100, 760)
    panel.inline = True
    panel.runner_factory = lambda pw, root: runner.with_pw(pw, root)
    panel.plans = []
    panel.confirm_plan = lambda op, plan: panel.plans.append((op, plan)) or True
    return host, panel


def apt_runner(**extra):
    table = {
        "for t in dpkg-query": DETECT_APT,
        "dpkg-query -W": DPKG_QUERY,
        "apt list --upgradable": APT_UPGRADABLE,
        "apt-get -s install -- mosquitto": SIM_INSTALL,
        "apt-get -s remove -- openssh-server": SIM_REMOVE_SSH,
        "apt-get -s upgrade": SIM_UPGRADE,
        "df -Pk": DF,
        "apt-cache search": "mosquitto - MQTT broker\ncurl - transfer tool\n",
        "apt-cache show": SHOW_OUT,
    }
    table.update(extra)
    return FakeRunner(table)


def test_packages_load_and_no_apt(qapp):
    host, panel = make_packages(qapp, apt_runner())
    panel.refresh()
    assert panel.state == "content" and panel.inst_table.topLevelItemCount() == 4
    assert (
        panel.upg_table.topLevelItemCount() == 2 and panel.btn_upgrade_all.isEnabled()
    )
    panel.inst_filter.setText("ssl")
    assert "1 з 4" in panel.inst_note.text()
    host.close()
    host, panel = make_packages(qapp, FakeRunner({"for t in dpkg-query": DETECT_OPKG}))
    panel.refresh()
    assert panel.state == "no_apt" and "opkg" in panel.no_apt.hint_label.text()
    host.close()


def test_packages_install_runs_detached_and_reads_log(qapp):
    runner = apt_runner()
    runner.job_chunks = [
        "\n".join(APT_STREAM[:4]) + "\n",
        "\n".join(APT_STREAM[4:]) + "\nSetting up done",
    ]
    host, panel = make_packages(qapp, runner)
    panel.refresh()
    panel.show_tab("search")
    panel.search_edit.setText("mosq")
    panel.run_search()
    assert panel.srch_table.topLevelItemCount() == 2
    items = {
        panel.srch_table.topLevelItem(i).text(0): panel.srch_table.topLevelItem(i)
        for i in range(2)
    }
    assert items["curl"].text(1) == "встановлено"
    panel.srch_table.setCurrentItem(items["mosquitto"])
    panel.install_selected()
    op, plan = panel.plans[0]
    assert op.op == "install" and len(plan.install) == 3 and plan.free_kb == 19867904
    start = [(c, s) for c, s in runner.calls if "mktemp -d /tmp/edt-apt." in c]
    assert len(start) == 1 and start[0][1], "запуск — через sudo"
    cmd = start[0][0]
    assert (
        SUDO_PW not in cmd
        and "setsid" in cmd
        and "install -- mosquitto" in cmd
        and "</dev/null" in cmd
    )
    polls = [(c, s) for c, s in runner.calls if "@@size" in c]
    assert polls and all(not s for _c, s in polls), "читання журналу — без sudo"
    assert op.job_dir == "/tmp/edt-apt.Ab12Cd" and op.dpkg_started and op.finished
    assert op.output[-1] == "Setting up done", "незавершений останній рядок дочитано"
    assert panel.op_kind == "success" and panel.op_bar.value() == 100
    assert runner.cleaned == ["rm -rf /tmp/edt-apt.Ab12Cd"]
    assert any(m[2] == "success" for m in host.notifier.messages)
    assert all(not s for c, s in runner.calls if "apt-get -s" in c), (
        "симуляція — без sudo"
    )
    host.close()


def test_packages_lock_error_offers_retry(qapp):
    runner = apt_runner()
    runner.job_chunks = [LOCK_ERR]
    runner.job_rc = 100
    host, panel = make_packages(qapp, runner)
    panel.refresh()
    panel.update_lists()
    assert panel.op_kind == "danger" and not panel.op_retry.isHidden()
    assert "unattended-upgr" in panel.op_phase.text()
    host.close()


def _running_install(qapp, runner):
    runner.job_chunks = ["dlstatus:1:10.0:Retrieving file 1 of 3\n"]
    runner.job_hold = True
    host, panel = make_packages(qapp, runner)
    panel.refresh()
    panel.start_change("install", ["mosquitto"], "Встановлення")
    op = panel.op
    assert (
        op is not None
        and not op.finished
        and op.job_dir
        and panel.op_cancel.isEnabled()
    )
    return host, panel, op


def test_packages_cancel_only_after_confirmed_kill(qapp):
    runner = apt_runner()
    runner.cancel_out = (3, "@@nopid\n")
    host, panel, op = _running_install(qapp, runner)
    panel.cancel_operation()
    assert not op.cancelled and panel.op_cancel.isEnabled(), (
        "kill не вдався — не «скасовано»"
    )
    runner.cancel_out = (0, "")
    panel.cancel_operation()
    assert op.cancelled and not op.finished
    runner.job_hold = False
    runner.job_rc = 143
    panel._poll()
    assert op.finished and panel.op_kind == "info"
    assert "не змінено" in panel.op_phase.text()
    host.close()


def test_packages_cancel_race_with_success_and_dpkg(qapp):
    runner = apt_runner()
    host, panel, op = _running_install(qapp, runner)
    panel.cancel_operation()
    assert op.cancelled
    runner.job_chunks = ["pmstatus:mosquitto:90.0:Setting up mosquitto\n"]
    runner.job_hold = False
    runner.job_rc = 0
    panel._poll()
    assert panel.op_kind == "success" and "не змінено" not in panel.op_phase.text()
    host.close()
    runner = apt_runner()
    host, panel, op = _running_install(qapp, runner)
    panel.cancel_operation()
    runner.job_chunks = ["pmstatus:mosquitto:40.0:Unpacking mosquitto\n"]
    runner.job_hold = False
    runner.job_rc = 130
    panel._poll()
    assert panel.op_kind == "danger" and "dpkg --configure -a" in panel.op_phase.text()
    host.close()


def test_packages_disconnect_keeps_job_and_reattaches(qapp):
    runner = apt_runner()
    host, panel, _op = _running_install(qapp, runner)
    panel.on_disconnected()
    assert panel.op is None and any(
        "продовжується на платі" in line for line in host.logs
    )
    assert not any(c.startswith("rm -rf") for c, _s in runner.calls), (
        "тека операції лишається на платі"
    )
    runner.table["@@job"] = "@@job /tmp/edt-apt.Ab12Cd\t\tinstall mosquitto\n"
    panel.on_connected()
    panel.refresh()
    assert panel.op is not None and panel.op.job_dir == "/tmp/edt-apt.Ab12Cd"
    assert panel.op_title.text().startswith("Встановлення «mosquitto»")
    assert not panel.op_cancel.isEnabled()
    runner.job_hold = False
    panel._poll()
    assert panel.op_kind == "success" and runner.cleaned
    host.close()


def test_packages_remove_ssh_requires_ack(qapp):
    from ssh.system_panel import ConfirmDialog

    host, panel = make_packages(qapp, apt_runner())
    panel.refresh()
    plan = sp.parse_simulation(SIM_REMOVE_SSH)
    seen = {}

    def fake_exec(self):
        seen["yes"] = self.yesButton.isEnabled()
        seen["danger"] = self.danger.text()
        self.ack.setChecked(True)
        seen["yes_after"] = self.yesButton.isEnabled()
        return 0

    orig = ConfirmDialog.exec
    ConfirmDialog.exec = fake_exec
    try:
        accepted = sp.PackagesPanel.confirm_plan(
            panel, sp.Operation("Видалення", "remove", ["openssh-server"]), plan
        )
    finally:
        ConfirmDialog.exec = orig
    assert not accepted and seen["yes"] is False and seen["yes_after"] is True
    assert "SSH" in seen["danger"]
    host.close()


def test_packages_cancel_disabled_after_dpkg_starts(qapp):
    host, panel = make_packages(qapp, apt_runner())
    panel.refresh()
    op = sp.Operation("x", "install", ["mosquitto"])
    panel.op = op
    panel._open_op_card(op)
    panel._on_line("dlstatus:1:10.0:Retrieving file 1 of 3")
    assert panel.op_cancel.isEnabled()
    panel._on_line("pmstatus:mosquitto:30.0:Unpacking mosquitto")
    assert not panel.op_cancel.isEnabled() and op.dpkg_started
    panel.cancel_operation()
    assert not op.cancelled, "dpkg уже працює — не скасовуємо"
    host.close()


def test_processes_drop_stale_samples(qapp):
    runner = FakeRunner({"@@meta": procs_output()})
    host, panel = make_processes(qapp, runner)
    panel.refresh()
    old_gen = panel._gen
    panel.on_connected()
    stale = pr.parse_sample(procs_output(ticks=99999))
    panel._on_loaded(stale, old_gen)
    assert panel.sample is None, "знімок зі старого з'єднання відкинуто"
    panel.refresh()
    assert panel.sample is not None and panel.sample.procs[1234].ticks == 55000
    host.close()


def test_system_panel_shutdown_shares_deadline(qapp, monkeypatch):
    from ssh import system_panel

    host = make_host()
    panel = system_panel.SystemPanel(host)
    seen = []

    class WithDeadline:
        def shutdown(self, deadline=None):
            seen.append(("new", deadline))

    class Legacy:
        def shutdown(self):
            seen.append(("old", None))

    panel.pages = {"a": WithDeadline(), "b": Legacy()}
    panel.shutdown()
    assert (
        seen[0][0] == "new"
        and seen[0][1] > time.monotonic()
        and seen[1] == ("old", None)
    )
    assert seen[0][1] - time.monotonic() <= system_panel.SHUTDOWN_BUDGET_S


# ---------------------------------------------------------------- контейнер


def test_system_panel_lazy_loads_and_forwards_hooks(qapp, monkeypatch):
    from ssh import system_panel

    pages = (
        system_panel.SubPage(
            "processes",
            "Процеси",
            system_panel.FIF.APPLICATION,
            "ssh.system_processes",
            "ProcessesPanel",
        ),
        system_panel.SubPage(
            "missing", "Немає", system_panel.FIF.INFO, "ssh.no_such_module_xyz", "Nope"
        ),
    )
    monkeypatch.setattr(system_panel, "SUBPAGES", pages)
    host = make_host()
    host.ssh_client = None  # без з'єднання: показ панелі не запускає фонових потоків зі справжнім SshRunner
    panel = system_panel.SystemPanel(host)
    host.setCentralWidget(panel)
    assert panel.pages == {}, "до першого показу нічого не створюється"
    host.show()
    qapp.processEvents()
    procs = panel.page("processes")
    assert isinstance(procs, pr.ProcessesPanel)
    calls = []
    procs.on_disconnected = lambda: calls.append("disc")
    procs.shutdown = lambda: calls.append("shutdown")
    panel.show_page("missing")
    assert (
        "missing" in panel.failed
        and panel.page("missing").title_label.text() == "Розділ недоступний"
    )
    panel.on_disconnected()
    panel.shutdown()
    assert calls == ["disc", "shutdown"]
    host.close()


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_panels_render_in_both_themes(qapp, theme_name):
    from core.app_settings import settings

    old = settings.get("theme")
    settings.update(theme=theme_name)
    try:
        host, panel = make_processes(qapp, FakeRunner({"@@meta": procs_output()}))
        panel.refresh()
        assert not host.grab().isNull()
        host.close()
        host, pk = make_packages(qapp, apt_runner())
        pk.refresh()
        assert not host.grab().isNull()
        host.close()
    finally:
        settings.update(theme=old)
