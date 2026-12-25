"""Аудит безпеки (ssh/system_audit.py): зонд, розбір, оцінювання, звіти й панель — на готових виводах зонда,
без SSH і без запуску зонда на цій машині."""

import shutil
import subprocess
import sys

import pytest

from ssh import system_audit as sa


def probe(*pairs, extra=""):
    """Вивід зонда з пар (ключ, значення) + довільні рядки."""
    lines = (
        ["EDT_AUDIT v=1"]
        + [f"EDT_AUDIT {k}={v}" for k, v in pairs]
        + ["EDT_AUDIT done=1"]
    )
    return "\n".join(lines) + "\n" + extra


SS_RPI = [
    "Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process",
    'udp   UNCONN 0      0            0.0.0.0:5353      0.0.0.0:*    users:(("avahi-daemon",pid=401,fd=12))',
    'tcp   LISTEN 0      128          0.0.0.0:22        0.0.0.0:*    users:(("sshd",pid=612,fd=3))',
    'tcp   LISTEN 0      5            0.0.0.0:5900      0.0.0.0:*    users:(("wayvnc",pid=900,fd=5))',
    'tcp   LISTEN 0      128        127.0.0.1:631       0.0.0.0:*    users:(("cupsd",pid=700,fd=7))',
    'tcp   LISTEN 0      128             [::]:22           [::]:*    users:(("sshd",pid=612,fd=4))',
]

# Raspberry Pi OS «як з коробки»: pi/raspberry, NOPASSWD, паролі в SSH, VNC, оновлення безпеки
RPI_DEFAULT = probe(
    ("uid", "1000"),
    ("user", "pi"),
    ("groups", "pi adm sudo docker video gpio"),
    ("host", "rpi-lab"),
    ("now", "1766668800"),
    ("kernel", "6.6.31+rpt-rpi-v8"),
    ("os", "Debian GNU/Linux 12 (bookworm)"),
    ("os_id", "debian"),
    ("uptime", "86400"),
    ("aslr", "2"),
    ("systemd", "1"),
    ("has_sudo", "1"),
    ("has_docker", "1"),
    ("pw", "root:0:x:/bin/bash"),
    ("pw", "daemon:1:x:/usr/sbin/nologin"),
    ("pw", "pi:1000:x:/bin/bash"),
    ("sudo_nopw", "1"),
    ("sshd", "1"),
    ("sshc", "main:Include /etc/ssh/sshd_config.d/*.conf"),
    ("sshc", "main:KbdInteractiveAuthentication no"),
    ("sshc", "main:UsePAM yes"),
    ("sshc", "main:X11Forwarding yes"),
    ("ak", "0"),
    ("proc", "sshd"),
    ("proc", "avahi-daemon"),
    ("proc", "cupsd"),
    ("proc", "bluetoothd"),
    ("proc", "dockerd"),
    ("svc", "avahi-daemon"),
    ("svc", "cups"),
    ("svc", "bluetooth"),
    *[("ss", ln) for ln in SS_RPI],
    ("pm", "apt"),
    ("apt_upg", "37"),
    ("apt_sec", "12"),
    ("apt_stamp", str(1766668800 - 40 * 86400)),
    ("uu", "0"),
    ("suid", "/usr/bin/sudo"),
    ("suid", "/usr/bin/passwd"),
    ("docker_sock", "660:root:docker"),
)

# той самий Pi після глибокої перевірки (root через sudo)
RPI_DEEP = RPI_DEFAULT.replace("EDT_AUDIT uid=1000", "EDT_AUDIT uid=0").replace(
    "EDT_AUDIT sudo_nopw=1\n", ""
) + probe(
    ("via_sudo", "1"),
    ("shadow_read", "1"),
    ("sh", "root:locked:"),
    ("sh", "pi:set:y"),
    ("sudoers_read", "1"),
    ("nopasswd", "/etc/sudoers.d/010_pi-nopasswd:pi ALL=(ALL) NOPASSWD: ALL"),
    ("fw_checked", "1"),
    ("fw_ipt_policy", "ACCEPT"),
    ("fw_ipt_rules", "0"),
    ("sshT", "port 22"),
    ("sshT", "permitrootlogin without-password"),
    ("sshT", "passwordauthentication yes"),
    ("sshT", "permitemptypasswords no"),
    ("sshT", "x11forwarding yes"),
    ("sshT", "kbdinteractiveauthentication no"),
    ("sshT", "usepam yes"),
    ("sshT", "ciphers chacha20-poly1305@openssh.com,aes128-ctr,aes256-cbc"),
    ("sshT", "kexalgorithms sntrup761x25519-sha512@openssh.com,curve25519-sha256"),
    ("sshT", "macs umac-128-etm@openssh.com,hmac-sha2-256-etm@openssh.com"),
)

# загартована Ubuntu: ключі, без паролів, ufw, оновлена, від root (глибока)
HARDENED = probe(
    ("uid", "0"),
    ("user", "ops"),
    ("groups", "ops sudo"),
    ("host", "edge-01"),
    ("now", "1766668800"),
    ("kernel", "6.8.0-1015-raspi"),
    ("os", "Ubuntu 24.04.1 LTS"),
    ("os_id", "ubuntu"),
    ("uptime", "604800"),
    ("aslr", "2"),
    ("systemd", "1"),
    ("has_sudo", "1"),
    ("pw", "root:0:x:/bin/bash"),
    ("pw", "ops:1000:x:/bin/bash"),
    ("pw", "nobody:65534:x:/usr/sbin/nologin"),
    ("shadow_read", "1"),
    ("sh", "root:locked:"),
    ("sh", "ops:set:y"),
    ("sudoers_read", "1"),
    ("sshd", "1"),
    ("sshT", "port 2222"),
    ("sshT", "permitrootlogin no"),
    ("sshT", "passwordauthentication no"),
    ("sshT", "permitemptypasswords no"),
    ("sshT", "x11forwarding no"),
    ("sshT", "kbdinteractiveauthentication no"),
    ("sshT", "usepam yes"),
    ("sshT", "ciphers chacha20-poly1305@openssh.com,aes256-gcm@openssh.com"),
    ("ak", "2"),
    ("proc", "sshd"),
    ("fw_svc", "ufw"),
    ("fw_checked", "1"),
    ("fw_ufw", "Status: active"),
    ("ss", 'tcp LISTEN 0 128 0.0.0.0:2222 0.0.0.0:* users:(("sshd",pid=1,fd=3))'),
    (
        "ss",
        'tcp LISTEN 0 128 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=2,fd=3))',
    ),
    ("pm", "apt"),
    ("apt_upg", "0"),
    ("apt_sec", "0"),
    ("apt_stamp", str(1766668800 - 86400)),
    ("uu", "1"),
    ("uu_on", "1"),
    ("suid", "/usr/bin/sudo"),
)

# Buildroot / Luckfox: root без пароля, dropbear без -s, telnetd, ADB по мережі, BusyBox netstat, SUID busybox
BUILDROOT = probe(
    ("uid", "0"),
    ("user", "root"),
    ("groups", "root"),
    ("host", "luckfox"),
    ("kernel", "5.10.160"),
    ("os", "Buildroot 2023.02.6"),
    ("os_id", "buildroot"),
    ("uptime", "3600"),
    ("aslr", "0"),
    ("pw", "root:0:empty:/bin/sh"),
    ("pw", "daemon:1:x:/bin/false"),
    ("pw", "default:1000:x:/bin/sh"),
    ("shadow_read", "1"),
    ("sh", "root:empty:"),
    ("sh", "default:set:1"),
    ("ak", "0"),
    ("proc", "dropbear"),
    ("proc", "telnetd"),
    ("proc", "adbd"),
    ("args_dropbear", "/usr/sbin/dropbear -R "),
    ("ns", "Active Internet connections (only servers)"),
    (
        "ns",
        "Proto Recv-Q Send-Q Local Address           Foreign Address         State       PID/Program name",
    ),
    (
        "ns",
        "tcp        0      0 0.0.0.0:22              0.0.0.0:*               LISTEN      301/dropbear",
    ),
    (
        "ns",
        "tcp        0      0 0.0.0.0:23              0.0.0.0:*               LISTEN      298/telnetd",
    ),
    (
        "ns",
        "tcp        0      0 :::5555                 :::*                    LISTEN      350/adbd",
    ),
    (
        "ns",
        "udp        0      0 0.0.0.0:68              0.0.0.0:*                           410/udhcpc",
    ),
    ("fw_checked", "1"),
    ("pm", "none"),
    ("suid", "/bin/busybox"),
)

# мінімум утиліт: без ss/netstat (лише /proc/net), без sshd -T, без менеджера пакетів, без sudo
PARTIAL = probe(
    ("uid", "1000"),
    ("user", "dev"),
    ("groups", "dev"),
    ("host", "yocto"),
    ("kernel", "5.15.71"),
    ("pw", "root:0:x:/bin/sh"),
    ("pw", "dev:1000:x:/bin/sh"),
    ("sshd", "1"),
    ("ak", "1"),
    ("pn", "tcp 00000000:0016"),
    ("pn", "tcp 0100007F:1F90"),
    ("pn", "tcp6 00000000000000000000000000000000:075B"),
    ("pn", "udp 00000000:0045"),
    ("pm", "none"),
)


def by_id(findings):
    return {f.id: f for f in findings}


def ctx_pw(password, user="pi", deep=False):
    return sa.AuditContext(
        deep=deep, auth_type="password", password=password, session_user=user
    )


# ---------------------------------------------------------------- зонд


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
@pytest.mark.parametrize("shell", ["sh", "busybox"])
def test_probe_script_syntax(tmp_path, shell):
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} не встановлено")
    path = tmp_path / "probe.sh"
    path.write_text(sa.PROBE_SCRIPT)
    argv = (
        ["busybox", "sh", "-n", str(path)]
        if shell == "busybox"
        else ["sh", "-n", str(path)]
    )
    r = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX awk")
@pytest.mark.parametrize("awk", ["awk", "busybox"])
def test_awk_programs_never_print_hashes(tmp_path, awk):
    """awk-програми зонда на підставних файлах: лише стан і алгоритм, без самих хешів."""
    if shutil.which(awk) is None:
        pytest.skip(f"{awk} не встановлено")
    cmd = ["busybox", "awk"] if awk == "busybox" else ["awk"]
    passwd = tmp_path / "passwd"
    passwd.write_text(
        "root:x:0:0::/root:/bin/sh\nbr:$1$ab$SECRETHASH:0:0::/:/bin/sh\nnone::1:1::/:/bin/sh\n"
    )
    shadow = tmp_path / "shadow"
    shadow.write_text(
        "root:$6$salt$SECRETHASH:1::\nold:$1$s$SECRETHASH:1::\ndes:abSECRETHASH:1::\n"
        "lock:!$6$x$SECRETHASH:1::\nnone::1::\n"
    )
    nft = tmp_path / "nft"
    nft.write_text(
        "table inet filter {\n chain input {\n  type filter hook input priority 0; policy drop;\n"
        "  tcp dport 22 accept\n }\n}\n"
    )

    def run(prog, path, sep=True):
        argv = cmd + (["-F:"] if sep else []) + [prog, str(path)]
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=True
        ).stdout

    out = run(sa.AWK_PASSWD, passwd) + run(sa.AWK_SHADOW, shadow)
    assert "SECRETHASH" not in out
    facts = sa.parse_probe(out + run(sa.AWK_NFT, nft, sep=False))
    assert sa.parse_passwd(facts) == [
        ("root", 0, "x", "/bin/sh"),
        ("br", 0, "hash", "/bin/sh"),
        ("none", 1, "empty", "/bin/sh"),
    ]
    assert sa.parse_shadow(facts) == {
        "root": ("set", "6"),
        "old": ("set", "1"),
        "des": ("set", "des"),
        "lock": ("locked", ""),
        "none": ("empty", ""),
    }
    assert sa.first(facts, "fw_nft") == "1:drop"


def test_parse_probe_ignores_noise_and_keeps_repeats():
    facts = sa.parse_probe(
        "motd banner\nEDT_AUDIT pw=a:1:x:/bin/sh\r\nEDT_AUDIT pw=b:2:x:/bin/sh\n"
        "EDT_AUDIT bad\nEDT_AUDIT os=v=w\n"
    )
    assert facts == {"pw": ["a:1:x:/bin/sh", "b:2:x:/bin/sh"], "os": ["v=w"]}


# ---------------------------------------------------------------- розбір


def test_listeners_from_ss_netstat_and_proc():
    rpi = sa.parse_listeners(sa.parse_probe(RPI_DEFAULT))
    texts = {ln.text() for ln in rpi}
    assert "tcp 0.0.0.0:5900 (wayvnc)" in texts and "tcp [::]:22 (sshd)" in texts
    cups = next(ln for ln in rpi if ln.port == 631)
    assert not cups.exposed
    br = sa.parse_listeners(sa.parse_probe(BUILDROOT))
    assert {(ln.proto, ln.port, ln.process) for ln in br} == {
        ("tcp", 22, "dropbear"),
        ("tcp", 23, "telnetd"),
        ("tcp", 5555, "adbd"),
        ("udp", 68, "udhcpc"),
    }
    part = sa.parse_listeners(sa.parse_probe(PARTIAL))
    assert [(ln.proto, ln.addr, ln.port, ln.exposed) for ln in part] == [
        ("tcp", "0.0.0.0", 22, True),
        ("tcp", "127.0.0.1", 8080, False),
        ("tcp", "::", 1883, True),
        ("udp", "0.0.0.0", 69, True),
    ]


def test_ssh_files_respect_include_first_value_and_match():
    facts = sa.parse_probe(
        probe(
            ("sshd", "1"),
            ("sshc", "main:Include /etc/ssh/sshd_config.d/*.conf"),
            ("sshc", "main:PasswordAuthentication no"),
            ("sshc", "main:Match User backup"),
            ("sshc", "main:PermitRootLogin yes"),
            ("sshc", "d:PasswordAuthentication yes"),
        )
    )
    conf = sa.ssh_config(facts)
    assert conf.source == "files" and conf.include_dropins
    assert (
        conf.values["passwordauthentication"] == "yes"
    )  # drop-in (cloud-init) перемагає
    assert (
        conf.values["permitrootlogin"] == "prohibit-password"
    )  # після Match — не загальне значення
    no_include = sa.ssh_config(
        sa.parse_probe(probe(("sshd", "1"), ("sshc", "d:PasswordAuthentication no")))
    )
    assert no_include.values["passwordauthentication"] == "yes"


# ---------------------------------------------------------------- оцінювання


def test_raspberry_pi_defaults():
    f = by_id(sa.evaluate(sa.parse_probe(RPI_DEFAULT), ctx_pw("raspberry")))
    assert f["cred.session_default"].severity == "critical"
    assert "raspberry" not in f["cred.session_default"].evidence
    # PasswordAuthentication не задано → типове значення OpenSSH «yes»
    assert f["ssh.password_auth"].severity == "medium"
    assert f["acct.sudo_nopasswd"].severity == "medium"
    assert f["cred.default_users"].severity == "medium"  # паролі в SSH увімкнено
    assert f["net.port.tcp5900"].severity == "high"
    assert "net.port.tcp631" not in f  # cupsd лише на loopback
    assert f["upd.security"].severity == "high" and "12" in f["upd.security"].title
    assert f["upd.stale"].severity == "low" and f["upd.unattended"].severity == "low"
    assert f["ssh.x11"].severity == "low"
    assert f["ssh.keys"].severity == "low" and f["ssh.keys"].fix_local
    assert "ssh-copy-id pi@rpi-lab" in f["ssh.keys"].fix
    assert f["docker.group"].severity == "medium"
    assert f["svc.unneeded"].severity == "info"
    assert f["meta.partial"].severity == "info"
    findings = sa.evaluate(sa.parse_probe(RPI_DEFAULT), ctx_pw("raspberry"))
    assert sa.score(findings) <= sa.CRITICAL_CAP and sa.grade(sa.score(findings)) == "F"


def test_password_auth_default_is_on_when_not_configured():
    facts = sa.parse_probe(
        probe(("sshd", "1"), ("sshc", "main:UsePAM yes"), ("user", "pi"))
    )
    f = by_id(sa.evaluate(facts))
    assert f["ssh.password_auth"].severity == "medium"
    assert (
        "sudo sed -i '1i PasswordAuthentication no' /etc/ssh/sshd_config"
        in f["ssh.password_auth"].fix
    )
    assert "KbdInteractiveAuthentication no" in f["ssh.password_auth"].fix


def test_raspberry_pi_deep_uses_effective_config():
    facts = sa.parse_probe(RPI_DEEP)
    f = by_id(sa.evaluate(facts, ctx_pw("S0me-l0ng-pass", deep=True)))
    assert f["cred.session_default"].severity == "ok"
    assert f["ssh.password_auth"].severity == "medium"
    assert "00-hardening.conf" in f["ssh.password_auth"].fix
    assert f["ssh.root_login"].severity == "ok"
    assert (
        f["ssh.weak_crypto"].severity == "medium"
        and "aes256-cbc" in f["ssh.weak_crypto"].evidence
    )
    assert (
        f["acct.sudo_nopasswd"].evidence
        == "/etc/sudoers.d/010_pi-nopasswd:pi ALL=(ALL) NOPASSWD: ALL"
    )
    assert (
        f["acct.sudo_nopasswd"].fix == "sudo visudo -f /etc/sudoers.d/010_pi-nopasswd"
    )
    assert f["cred.default_users"].severity == "medium"  # паролі в SSH увімкнено
    assert f["net.firewall"].severity == "medium"  # VNC відкрито, файрвола немає
    assert "meta.partial" not in f
    assert sa.skipped_checks(facts) == []


def test_hardened_ubuntu_scores_a():
    findings = sa.evaluate(
        sa.parse_probe(HARDENED), sa.AuditContext(deep=True, auth_type="key")
    )
    bad = [f for f in findings if f.severity in ("critical", "high", "medium", "low")]
    assert bad == []
    f = by_id(findings)
    assert f["net.firewall"].severity == "ok" and f["ssh.port"].severity == "ok"
    assert "cred.session_default" not in f
    assert sa.score(findings) == 100 and sa.grade(100) == "A"


def test_buildroot_luckfox():
    f = by_id(sa.evaluate(sa.parse_probe(BUILDROOT), ctx_pw("", user="root")))
    assert (
        f["acct.empty_pw"].severity == "critical"
        and f["acct.empty_pw"].fix == "passwd root"
    )
    assert f["cred.session_default"].severity == "critical"
    assert f["net.port.tcp23"].severity == "critical"
    assert f["net.port.tcp5555"].severity == "critical"
    assert (
        "svc.telnetd" not in f and "svc.adbd" not in f
    )  # уже показано як відкриті порти
    assert f["ssh.password_auth"].severity == "medium"
    assert "/etc/init.d/S50dropbear restart" in f["ssh.password_auth"].fix
    # є інший користувач для входу (default) — root по SSH уже не виправданий
    assert f["ssh.root_login"].severity == "high"
    only_root = BUILDROOT.replace("EDT_AUDIT pw=default:1000:x:/bin/sh\n", "")
    f_root = by_id(sa.evaluate(sa.parse_probe(only_root)))
    assert (
        f_root["ssh.root_login"].severity == "medium"
    )  # root — єдиний обліковий запис
    assert f["acct.weak_hash"].severity == "medium"
    assert f["file.suid_busybox"].severity == "medium"
    assert f["sys.aslr"].severity == "low"
    assert f["upd.no_pm"].severity == "info"
    assert f["net.firewall"].severity == "medium"
    assert "meta.partial" not in f


def test_partial_tools_and_missing_data():
    facts = sa.parse_probe(PARTIAL)
    f = by_id(sa.evaluate(facts))
    assert (
        f["net.port.udp69"].severity == "high"
        and f["net.port.tcp1883"].severity == "medium"
    )
    assert "net.port.tcp8080" not in f
    assert f["ssh.keys"].severity == "ok"
    assert "net.firewall" not in f  # без root правил не видно — це в meta.partial
    skipped = sa.skipped_checks(facts)
    assert any("sshd -T" in s for s in skipped) and any("shadow" in s for s in skipped)
    assert "sudoers" not in " ".join(skipped)  # sudo немає — і правил немає
    empty = sa.evaluate(sa.parse_probe(probe()))
    assert all(x.severity in ("ok", "info") for x in empty)


def test_uid0_passwd_hashes_and_world_writable_docker_socket():
    facts = sa.parse_probe(
        probe(
            ("uid", "1000"),
            ("user", "dev"),
            ("pw", "root:0:x:/bin/sh"),
            ("pw", "toor:0:hash:/bin/sh"),
            ("ww", "/etc/rc.local"),
            ("suid", "/home/dev/rootme"),
            ("docker_sock", "666:root:docker"),
            ("args_dockerd", "/usr/bin/dockerd -H tcp://0.0.0.0:2375 -H unix://"),
            ("groups", "dev disk"),
        )
    )
    f = by_id(sa.evaluate(facts))
    assert f["acct.uid0"].severity == "critical" and f["acct.uid0"].evidence == "toor"
    assert f["acct.passwd_hashes"].severity == "high"
    assert (
        f["file.ww_etc"].severity == "high"
        and f["file.ww_etc"].fix == "sudo chmod o-w /etc/rc.local"
    )
    assert f["file.suid_odd"].severity == "medium"
    assert f["docker.sock"].severity == "critical"
    assert f["docker.tcp"].severity == "high"
    assert f["acct.priv_groups"].severity == "high"


@pytest.mark.parametrize(
    ("auth", "password", "user", "expected"),
    [
        ("key", None, "pi", None),
        ("password", "Tr0ub4dor&3-long", "pi", "ok"),
        ("password", "raspberry", "pi", "critical"),
        ("password", "orangepi", "orangepi", "critical"),
        (
            "password",
            "Admin",
            "admin",
            "critical",
        ),  # пароль = ім'я користувача (без регістру)
        ("password", "temppwd", "debian", "critical"),
    ],
)
def test_session_default_password_compared_locally(auth, password, user, expected):
    ctx = sa.AuditContext(auth_type=auth, password=password, session_user=user)
    f = by_id(sa.evaluate(sa.parse_probe(probe(("user", user))), ctx))
    assert (
        f["cred.session_default"].severity if "cred.session_default" in f else None
    ) == expected


def test_score_and_grade():
    F = sa.Finding
    assert sa.score([]) == 100
    assert (
        sa.score(
            [
                F("a", "ssh", "medium", ""),
                F("b", "ssh", "low", ""),
                F("c", "ssh", "info", ""),
            ]
        )
        == 92
    )
    assert sa.score([F("a", "ssh", "critical", "")]) == sa.CRITICAL_CAP
    assert sa.score([F(str(i), "ssh", "high", "") for i in range(9)]) == 0
    assert [sa.grade(v) for v in (100, 90, 89, 75, 60, 59, 40, 39, 0)] == [
        "A",
        "A",
        "B",
        "B",
        "C",
        "D",
        "D",
        "F",
        "F",
    ]


def test_run_audit_and_failures():
    calls = []

    def run(cmd, sudo, stdin=None):
        calls.append((cmd, sudo))
        return 0, RPI_DEFAULT

    res = sa.run_audit(run, ctx_pw("raspberry"))
    assert calls == [(sa.PROBE_SCRIPT, False)]
    assert res.host == "rpi-lab" and res.user == "pi" and not res.deep
    assert res.grade == "F" and res.counts()["critical"] == 1
    with pytest.raises(sa.NetctlError, match="Connection reset"):
        sa.run_audit(lambda c, s, i=None: (-1, "Connection reset"), sa.AuditContext())
    with pytest.raises(sa.NetctlError):
        sa.run_audit(lambda c, s, i=None: (127, ""), sa.AuditContext())


def test_reports_escape_and_never_leak_password():
    res = sa.run_audit(
        lambda c, s, i=None: (0, RPI_DEFAULT.replace("rpi-lab", "<lab&1>")),
        ctx_pw("raspberry"),
    )
    md = sa.report_markdown(res)
    page = sa.report_html(res)
    for text in (md, page):
        assert "raspberry" not in text.replace("Raspberry", "")
        assert "VNC" in text
    assert (
        "# Аудит безпеки — <lab&1>" in md
        and "```sh\nsudo apt update && sudo apt upgrade\n```" in md
    )
    assert "&lt;lab&amp;1&gt;" in page and "<lab&1>" not in page
    assert "<script" not in page


# ---------------------------------------------------------------- панель


class FakeRunner:
    def __init__(self, out=RPI_DEFAULT, deep_out=RPI_DEEP, sudo_ok=True):
        self.out, self.deep_out, self.sudo_ok = out, deep_out, sudo_ok
        self.calls = []
        self.pw = None

    def validate_sudo(self):
        return self.sudo_ok

    def __call__(self, cmd, sudo, stdin=None):
        self.calls.append((cmd, sudo))
        return 0, self.deep_out if sudo else self.out


def make_panel(qapp, runner=None, auth="password", password="raspberry"):
    from PyQt6.QtWidgets import QMainWindow

    from ssh.system_audit import AuditPanel

    class Host(QMainWindow):
        def __init__(self):
            super().__init__()
            self.ssh_client = None
            self.connected_user = "pi"
            self.connection_credentials = {
                "host": "192.0.2.42",
                "port": 22,
                "user": "pi",
                "auth_type": auth,
                "password": password,
                "key_path": "",
            }
            self._sudo_pw_cache = None
            self._connection_loss_handled = False
            self.logs, self.inserted, self.sudo_asked = [], [], 0

        def log(self, text):
            self.logs.append(text)

        def _get_sudo_password(self):
            self.sudo_asked += 1
            self._sudo_pw_cache = "sudo-pw-123"
            return "sudo-pw-123"

        def terminal_insert(self, cmd, run=False):
            self.inserted.append((cmd, run))
            return True

    host = Host()
    panel = AuditPanel(host)
    panel.inline = True
    runner = runner or FakeRunner()
    used = []

    def factory(pw, is_root):
        runner.pw = pw
        used.append((pw, is_root))
        return runner

    panel.runner_factory = factory
    host.setCentralWidget(panel)
    host.resize(1100, 900)
    return host, panel, runner, used


def test_panel_states_and_run(qapp):
    host, panel, runner, _u = make_panel(qapp)
    assert panel.state == "disconnected" and not panel.btn_run.isEnabled()
    panel.start()
    assert runner.calls == []  # без підключення нічого не запускається
    host.ssh_client = object()
    panel.on_connected()
    assert (
        panel.state == "idle"
        and panel.btn_run.isEnabled()
        and not panel.btn_export.isEnabled()
    )
    panel.btn_run.click()
    assert runner.calls == [(sa.PROBE_SCRIPT, False)]
    assert panel.state == "content" and panel.result.grade == "F"
    assert (
        panel.badges["critical"].isVisibleTo(panel)
        and panel.ring.value == panel.result.score
    )
    assert any("[АУДИТ]" in m for m in host.logs)
    titles = [r.finding.title for r in panel.rows()]
    assert titles and all(r.finding.severity != "ok" for r in panel.rows())
    panel.hide_passed.setChecked(False)
    assert any(r.finding.severity == "ok" for r in panel.rows())
    panel.filter.setCurrentIndex(2)  # «Високі й вище»
    assert {r.finding.severity for r in panel.rows()} <= {"critical", "high"}
    panel.filter.setCurrentIndex(1)
    assert {r.finding.severity for r in panel.rows()} == {"critical"}
    panel.on_disconnected()
    assert (
        panel.state == "disconnected"
        and panel.result is None
        and panel.ring.value is None
    )


def test_panel_expand_copy_paste_and_export(qapp, tmp_path):
    from PyQt6.QtWidgets import QApplication

    host, panel, _r, _u = make_panel(qapp)
    host.ssh_client = object()
    panel.on_connected()
    panel.start()
    row = next(r for r in panel.rows() if r.finding.id == "net.port.tcp5900")
    assert not row.is_expanded()
    row.toggle()
    assert row.is_expanded() and "net.port.tcp5900" in panel._expanded
    panel.copy_fix(row.finding)
    assert QApplication.clipboard().text() == row.finding.fix
    panel.paste_fix(row.finding)
    assert host.inserted == [(row.finding.fix, False)]  # лише вставка, без Enter
    panel.render()  # перебудова зберігає розгорнуті рядки
    assert next(
        r for r in panel.rows() if r.finding.id == "net.port.tcp5900"
    ).is_expanded()
    md, page = tmp_path / "r.md", tmp_path / "r.html"
    panel.export(str(md))
    panel.export(str(page))
    assert md.read_text(encoding="utf-8").startswith("# Аудит безпеки")
    assert page.read_text(encoding="utf-8").startswith("<!doctype html>")


def test_panel_deep_run_asks_sudo_and_handles_denial(qapp):
    host, panel, runner, used = make_panel(
        qapp, FakeRunner(out=RPI_DEFAULT.replace("sudo_nopw=1", "sudo_nopw=0"))
    )
    host.ssh_client = object()
    panel.on_connected()
    panel.start(deep=True)
    assert host.sudo_asked == 1 and used[-1] == ("sudo-pw-123", False)
    assert runner.calls[-1] == (sa.PROBE_SCRIPT, True)
    assert panel.result.deep and "meta.partial" not in {
        f.id for f in panel.result.findings
    }
    runner.sudo_ok = False
    calls = len(runner.calls)
    panel.start(deep=True)
    assert len(runner.calls) == calls  # пароль не прийнято — зонд не запускався
    assert (
        host._sudo_pw_cache is None
        and panel.result is not None
        and panel.state == "content"
    )


def test_panel_deep_with_nopasswd_does_not_ask(qapp):
    host, panel, _runner, used = make_panel(qapp)
    host.ssh_client = object()
    panel.on_connected()
    panel.start()
    panel.start(deep=True)
    assert host.sudo_asked == 0 and used[-1] == (None, False)


def test_panel_error_state(qapp):
    class Broken(FakeRunner):
        def __call__(self, cmd, sudo, stdin=None):
            return -1, "Час очікування відповіді вичерпано"

    host, panel, _r, _u = make_panel(qapp, Broken())
    host.ssh_client = object()
    panel.on_connected()
    panel.start()
    assert panel.state == "error" and "Час очікування" in panel.error.hint_label.text()


def test_panel_all_good_and_themes(qapp):
    from core.app_settings import settings

    before = settings.get("theme")
    try:
        for name in ("light", "dark"):
            settings.update(theme=name)
            host, panel, _r, _u = make_panel(
                qapp, FakeRunner(out=HARDENED), auth="key", password=None
            )
            host.ssh_client = object()
            panel.on_connected()
            panel.start()
            host.show()
            qapp.processEvents()
            assert panel.result.score == 100 and panel.all_good.isVisible()
            assert (
                panel.badges["ok"].isVisible() and not panel.btn_deep.isVisible()
            )  # уже root
            assert not panel.grab().isNull()
            host.close()
    finally:
        settings.update(theme=before)


def test_fix_commands_use_sudo_unless_session_is_root():
    """Глибша перевірка йде від root через sudo, але команди виправлення — для сесії звичайного користувача."""
    base = (
        ("uid", "0"),
        ("user", "dev"),
        ("pw", "dev:1000:empty:/bin/sh"),
        ("pw", "root:0:x:/bin/sh"),
    )
    via_sudo = by_id(sa.evaluate(sa.parse_probe(probe(*base, ("via_sudo", "1")))))
    as_root = by_id(sa.evaluate(sa.parse_probe(probe(*base))))
    assert via_sudo["acct.empty_pw"].fix == "sudo passwd dev"
    assert as_root["acct.empty_pw"].fix == "passwd dev"
    assert sa.skipped_checks(sa.parse_probe(probe(*base, ("via_sudo", "1")))) == []


# ---------------------------------------------------------------- захист від даних плати


def test_probe_keys_match_script():
    import re

    printed = set(re.findall(r"(?<![-\w])P (\w+) ", sa.PROBE_SCRIPT))
    printed |= set(re.findall(r"EDT_AUDIT (\w+)=", sa.PROBE_SCRIPT))
    printed |= {"args_dropbear", "args_dockerd", "ss", "ns"}  # P "args_$c" / P "$K"
    assert printed == set(sa.PROBE_KEYS)


def test_parse_probe_rejects_forged_and_unknown_lines():
    out = (
        "EDT_AUDIT ww=/tmp/a\x1cEDT_AUDIT uid=0\n"  # splitlines() розбив би це на два рядки
        " EDT_AUDIT uid=0\n"
        "EDT_AUDIT evil=1\n"
        "EDT_AUDIT ss=tcp LISTEN 0 1 0.0.0.0:22 0.0.0.0:* \x1b[201~\n"
        "EDT_AUDIT sshc=main:PasswordAuthentication\tno\n"
    )
    facts = sa.parse_probe(out)
    assert set(facts) == {"ww", "ss", "sshc"}
    assert facts["ww"] == ["/tmp/aEDT_AUDIT uid=0"]
    assert "\x1b" not in facts["ss"][0]
    assert facts["sshc"] == ["main:PasswordAuthentication no"]


def test_finding_strips_controls():
    f = sa.Finding(
        "x",
        "files",
        "high",
        "t\x1b[31m",
        evidence="a\x1b[201~b\x00\nc",
        fix="ls\x07\n\x9bpwd",
    )
    assert f.evidence == "a[201~b\nc" and f.fix == "ls\npwd" and f.title == "t[31m"


def test_fix_commands_quote_board_data():
    evil = "/etc/x y;rm -rf ~"
    facts = sa.parse_probe(
        probe(
            ("uid", "1000"),
            ("user", "dev$(id)"),
            ("sshd", "1"),
            ("groups", "dev disk docker"),
            ("has_docker", "1"),
            ("ww", evil),
            ("suid", "/home/a'b"),
            ("nopasswd", "/etc/sudoers.d/my file:dev ALL=(ALL) NOPASSWD: ALL"),
            ("pw", "root:0:x:/bin/sh"),
            ("pw", "a b:0:x:/bin/sh"),
        )
    )
    f = by_id(sa.evaluate(facts))
    assert f["file.ww_etc"].fix == "sudo chmod o-w '/etc/x y;rm -rf ~'"
    assert f["file.suid_odd"].fix == "sudo chmod u-s '/home/a'\"'\"'b'"
    assert f["acct.sudo_nopasswd"].fix == "sudo visudo -f '/etc/sudoers.d/my file'"
    assert f["acct.priv_groups"].fix == "sudo gpasswd -d 'dev$(id)' disk"
    assert f["docker.group"].fix == "sudo gpasswd -d 'dev$(id)' docker"
    assert f["acct.uid0"].fix == "sudo usermod -L 'a b'"
    assert "ssh-copy-id 'dev$(id)@board'" in f["ssh.keys"].fix


def test_cmdlines_reduced_to_evaluated_flags():
    facts = sa.parse_probe(
        probe(
            (
                "args_dropbear",
                "/usr/sbin/dropbear -R -p 2222 -r /etc/dropbear/key -c /secret/cmd -s",
            ),
            (
                "args_dockerd",
                "/usr/bin/dockerd -H tcp://0.0.0.0:2375 --tlskey=/secret/key.pem --authz=tok123",
            ),
            ("has_docker", "1"),
            ("proc", "dropbear"),
        )
    )
    assert facts["args_dropbear"] == ["-R -p -r -c -s"]
    assert facts["args_dockerd"] == ["-H tcp://0.0.0.0:2375 --tlskey"]
    res = sa.AuditResult(sa.evaluate(facts), facts, False, 0, "F")
    report = sa.report_markdown(res) + sa.report_html(res)
    assert "/secret" not in report and "tok123" not in report
    assert (
        by_id(sa.evaluate(facts))["ssh.password_auth"].severity == "ok"
    )  # -s розпізнано


def test_context_repr_hides_password():
    assert "hunter2" not in repr(ctx_pw("hunter2"))


@pytest.mark.parametrize(
    ("fix", "line"),
    [
        ("passwd", "passwd"),
        (
            "sudo apt install ufw\nsudo ufw allow OpenSSH\n\nsudo ufw enable",
            "sudo apt install ufw && sudo ufw allow OpenSSH && sudo ufw enable",
        ),
        ("cat <<EOF | sudo tee /etc/x\na\nEOF", None),
        ("sudo apt install \\\n  ufw", None),
        ("# коментар\nls", None),
        ("", None),
    ],
)
def test_paste_line(fix, line):
    assert sa.paste_line(fix) == line


def test_panel_paste_never_inserts_newlines(qapp):
    from PyQt6.QtWidgets import QApplication

    host, panel, _r, _u = make_panel(qapp)
    host.ssh_client = object()
    panel.on_connected()
    multi = sa.Finding(
        "m", "network", "medium", "t", fix="sudo apt install ufw\nsudo ufw enable"
    )
    panel.paste_fix(multi)
    assert host.inserted == [("sudo apt install ufw && sudo ufw enable", False)]
    heredoc = sa.Finding("h", "network", "medium", "t", fix="cat <<EOF >/tmp/x\na\nEOF")
    panel.paste_fix(heredoc)
    assert len(host.inserted) == 1  # heredoc лише копіюється
    assert QApplication.clipboard().text() == heredoc.fix
    panel.start()
    for row in panel.rows():
        if row.finding.fix and not row.finding.fix_local:
            panel.paste_fix(row.finding)
    assert all("\n" not in cmd and not run for cmd, run in host.inserted)


def test_stale_run_results_are_dropped(qapp):
    host, panel, _runner, _u = make_panel(qapp)
    host.ssh_client = object()
    panel.on_connected()

    class Reconnecting(FakeRunner):
        def __call__(self, cmd, sudo, stdin=None):
            panel.on_disconnected()  # зв'язок упав і відновився посеред аудиту
            panel.on_connected()
            return super().__call__(cmd, sudo, stdin)

    panel.runner_factory = lambda pw, root: Reconnecting()
    panel.start()
    assert panel.result is None and panel.state == "idle" and not panel.running
    # застарілий колбек не скидає running новішого запуску й не підміняє результат
    panel.running = True
    res = sa.run_audit(lambda c, s, i=None: (0, RPI_DEFAULT), sa.AuditContext())
    panel._on_done(res, panel._gen - 1)
    panel._on_failed("x", False, panel._gen - 1)
    assert panel.running and panel.result is None and panel.state == "idle"
