"""Пошук пристроїв для SSH-менеджера: злиття ping/ARP/mDNS за IP, бейджі, «вже в профілях», вгадування імені й
користувача, сканування з фейковими netutils і додавання профілю через редактор. Реальна мережа не потрібна."""

import ipaddress

import pytest
from PyQt6.QtCore import QObject, pyqtSignal

from ssh import discovery_dialog as dd
from ssh import profiles_io

PI = {
    "ip": "192.168.1.42",
    "rtt": 3.2,
    "ports": [22],
    "mac": "dc:a6:32:11:22:33",
    "vendor": "Raspberry Pi",
    "name": "",
    "self": False,
    "kind": "Raspberry Pi",
}
LUCKFOX = {
    "ip": "192.168.1.60",
    "rtt": 8.0,
    "ports": [],
    "mac": "",
    "vendor": "",
    "name": "luckfox.lan",
    "self": False,
    "kind": "",
}
ME = {
    "ip": "192.168.1.10",
    "rtt": 0.1,
    "ports": [],
    "mac": "",
    "vendor": "this PC",
    "name": "",
    "self": True,
    "kind": "",
}


def test_merge_host_by_ip_keeps_existing_values():
    hosts = {}
    dd.merge_host(
        hosts,
        "192.168.1.42",
        {"rtt": 3.2, "ports": [22], "vendor": "Raspberry Pi", "mac": "dc:a6:32:11:22:33", "self": False},
    )
    for ip, fields in dd.mdns_fields(
        {
            "host": "raspberrypi.local.",
            "type": "_ssh._tcp.local.",
            "port": 22,
            "addresses": ["192.168.1.42", "fe80::1"],
        }
    ):
        dd.merge_host(hosts, ip, fields)
    dd.merge_host(
        hosts, "192.168.1.42", {"vendor": "", "ports": [80], "services": ["_http._tcp.local."]}
    )
    assert list(hosts) == ["192.168.1.42"]  # IPv6-адресу mDNS пропущено
    h = hosts["192.168.1.42"]
    assert h["vendor"] == "Raspberry Pi"  # порожнє значення не затирає
    assert h["self"] is False
    assert h["mdns"] == "raspberrypi.local"
    assert h["ssh_port"] == 22
    assert h["ports"] == [22, 80]
    assert h["services"] == ["_http._tcp.local.", "_ssh._tcp.local."]


def test_mdns_outside_targets_is_only_a_hint():
    record = {"host": "far.local", "type": "_ssh._tcp.local.", "port": 2222, "addresses": ["10.9.9.9", "192.168.1.5"]}
    got = dict(dd.mdns_fields(record, {"192.168.1.5"}))
    assert got["192.168.1.5"]["ssh_port"] == 2222 and "outside" not in got["192.168.1.5"]
    far = got["10.9.9.9"]
    assert far["outside"] and far["ssh_hint_port"] == 2222 and "ssh_port" not in far
    h = dd.merge_host({}, "10.9.9.9", far)
    assert [t for t, _k in dd.host_badges(h, "")] == ["Поза діапазоном · SSH не перевірено"]
    assert dd.profile_preset(h)["port"] == 2222


def test_mdns_non_ssh_service_has_no_ssh_port():
    [(ip, fields)] = dd.mdns_fields(
        {
            "host": "esp-cam.local",
            "type": "_http._tcp.local.",
            "port": 80,
            "addresses": ["192.168.1.77"],
        }
    )
    assert ip == "192.168.1.77" and "ssh_port" not in fields


@pytest.mark.parametrize(
    "host,user",
    [
        (PI, "pi"),
        ({"ip": "1.2.3.4", "mdns": "raspberrypi.local"}, "pi"),
        (LUCKFOX, "root"),
        ({"ip": "1.2.3.4", "vendor": "Fuzhou Rockchip Electronics"}, "root"),
        ({"ip": "1.2.3.4", "ssh_banner": "SSH-2.0-dropbear_2022.83"}, "root"),
        (
            {"ip": "1.2.3.4", "ssh_banner": "SSH-2.0-OpenSSH_8.9p1 Ubuntu-3ubuntu0.10"},
            "ubuntu",
        ),
        ({"ip": "1.2.3.4", "vendor": "Intel Corporate"}, ""),
    ],
)
def test_guess_user(host, user):
    assert dd.guess_user(host) == user


def test_display_and_suggested_names():
    assert (
        dd.display_name({"ip": "1.2.3.4", "mdns": "raspberrypi.local"}) == "raspberrypi"
    )
    assert dd.display_name(LUCKFOX) == "luckfox"
    assert dd.display_name(PI) == "Raspberry Pi"  # без імені — тип пристрою
    assert dd.display_name({"ip": "10.0.0.9"}) == "10.0.0.9"
    h = {"ip": "192.168.1.42", "mdns": "raspberrypi.local"}
    assert dd.suggest_name(h, []) == "raspberrypi"
    assert dd.suggest_name(h, ["raspberrypi"]) == "raspberrypi (192.168.1.42)"
    assert (
        dd.suggest_name(h, ["raspberrypi", "raspberrypi (192.168.1.42)"])
        == "raspberrypi (192.168.1.42) 2"
    )


def test_find_profile_by_ip_or_mdns_name():
    profiles = {
        "lab-pi": {"host": "192.168.1.42"},
        "fox": {"host": "luckfox.lan"},
        "cam": {"host": "cam.local"},
    }
    assert dd.find_profile(PI, profiles) == "lab-pi"
    assert dd.find_profile(LUCKFOX, profiles) == "fox"
    assert (
        dd.find_profile({"ip": "192.168.1.5", "mdns": "cam.local"}, profiles) == "cam"
    )
    assert (
        dd.find_profile(
            {"ip": "192.168.1.5", "mdns": "cam.local"}, {"x": {"host": "cam"}}
        )
        == "x"
    )
    assert dd.find_profile({"ip": "192.168.1.99"}, profiles) == ""


def test_badges():
    h = dict(PI, ssh_port=22, ssh_checked=True)
    texts = dict(dd.host_badges(h, "lab-pi"))
    assert texts["SSH відкритий"] == "success"
    assert texts["Raspberry Pi"] == "neutral"
    assert texts["Вже в профілях"] == "accent"
    assert texts["3 мс"] == "neutral"
    other = dict(dd.host_badges({"ip": "1.2.3.4", "ssh_port": 2222, "rtt": 250.0}, ""))
    assert other["SSH :2222"] == "success" and other["250 мс"] == "danger"
    closed = [t for t, _k in dd.host_badges({"ip": "1.2.3.4", "ssh_checked": True}, "")]
    assert closed == ["Без SSH"]
    assert "Цей ПК" in dict(dd.host_badges(ME, ""))


def test_sort_ssh_first_then_ip():
    hosts = [
        {"ip": "192.168.1.100"},
        {"ip": "192.168.1.9", "ssh_port": 22},
        {"ip": "192.168.1.20"},
    ]
    assert [h["ip"] for h in sorted(hosts, key=dd.sort_key)] == [
        "192.168.1.9",
        "192.168.1.20",
        "192.168.1.100",
    ]


def test_profile_preset():
    p = dd.profile_preset(dict(PI, ssh_port=2222, mdns="raspberrypi.local"))
    assert p["host"] == "192.168.1.42" and p["port"] == 2222 and p["username"] == "pi"
    assert "raspberrypi.local" in p["notes"] and "Raspberry Pi" in p["notes"]
    assert dd.profile_preset({"ip": "10.0.0.2"})["port"] == 22


def test_parse_ssh_ports():
    assert dd.parse_ssh_ports("") == [22]
    assert dd.parse_ssh_ports("2222, 22") == [22, 2222]
    with pytest.raises(ValueError):
        dd.parse_ssh_ports("abc")
    with pytest.raises(ValueError):
        dd.parse_ssh_ports("1-10")


def test_check_ssh_uses_first_ssh_port_and_skips_non_ssh():
    def probe(ip, port, timeout):
        table = {
            ("10.0.0.1", 22): (True, "SSH-2.0-OpenSSH_9.2p1 Raspbian"),
            ("10.0.0.2", 2222): (True, "SSH-2.0-dropbear"),
            ("10.0.0.3", 2222): (True, "HTTP/1.0 200 OK"),
            ("10.0.0.4", 2222): (True, ""),          # відкритий, але мовчить — не SSH
        }
        return table.get((ip, port), (False, ""))

    res = dd.check_ssh(["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"], [22, 2222], probe=probe)
    assert res["10.0.0.1"] == (22, "SSH-2.0-OpenSSH_9.2p1 Raspbian")
    assert res["10.0.0.2"] == (2222, "SSH-2.0-dropbear")
    assert res["10.0.0.3"] == (None, "")
    assert res["10.0.0.4"] == (None, "")
    assert dd.check_ssh([], [22]) == {}


def test_run_scan_with_fake_discover():
    events, progress = [], []

    def fake_discover(targets, on_host=None, on_progress=None, stop=None, oui=None):
        hosts = [dict(PI), dict(ME)]
        on_progress(len(targets), len(targets))
        for h in hosts:
            on_host(h)
        return hosts

    def probe(ip, port, timeout):
        return (
            (True, "SSH-2.0-OpenSSH_9.2")
            if ip in ("192.168.1.42", "192.168.1.60")
            else (False, "")
        )

    targets = ["192.168.1.10", "192.168.1.42", "192.168.1.60"]
    ips = dd.run_scan(
        targets,
        [22],
        events.append,
        lambda d, t: progress.append((d, t)),
        lambda: False,
        extra_ips=lambda: ["192.168.1.60", "10.9.9.9"],
        discover=fake_discover,
        probe=probe,
    )
    assert ips == ["192.168.1.42", "192.168.1.10"]
    assert (
        "phase",
        "ssh",
        2,
    ) in events  # власний ПК не перевіряємо, 10.9.9.9 — поза мережею
    ssh = {e[1]: e[2] for e in events if e[0] == "ssh"}
    assert ssh == {"192.168.1.42": 22, "192.168.1.60": 22}
    assert progress[0] == (3, 3)


def test_run_scan_stopped_skips_ssh_check():
    calls = []
    dd.run_scan(
        ["10.0.0.1"],
        [22],
        calls.append,
        lambda *a: None,
        lambda: True,
        discover=lambda t, **kw: [{"ip": "10.0.0.1"}],
        probe=lambda *a: pytest.fail("не мав перевіряти"),
    )
    assert calls == []


# ---------------------------------------------------------------- Qt-вікно з фейковими мережею й mDNS
class FakeMdns(QObject):
    """Замість zeroconf: нічого не шле в мережу, записи подаємо вручну через _on_mdns або added.emit."""

    added = pyqtSignal(dict)
    state = pyqtSignal(bool, str)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False


@pytest.fixture
def dialog(qapp, monkeypatch):
    monkeypatch.setattr(
        dd.nu,
        "local_networks",
        lambda: [("eth0", "192.168.1.10", ipaddress.ip_network("192.168.1.0/24"))],
    )
    monkeypatch.setattr(dd, "MdnsBrowser", FakeMdns)
    profiles_io.save_profiles(
        {
            "lab-pi": dict(
                profiles_io.DEFAULT_PROFILE, host="192.168.1.42", username="pi"
            )
        }
    )
    dlg = dd.DiscoveryDialog()
    yield dlg
    dlg.close()
    dlg.deleteLater()


def test_dialog_rows_and_already_in_profiles(dialog):
    assert dialog.net_in.currentText() == "192.168.1.0/24"
    assert dialog.stack.currentWidget() is dialog.empty
    dialog._scanned = True
    dialog._on_item(("host", dict(PI)))
    dialog._on_item(("host", dict(LUCKFOX)))
    dialog._on_item(("ssh", "192.168.1.60", 22, "SSH-2.0-dropbear_2022.83"))
    dialog._on_mdns(
        {
            "host": "raspberrypi.local",
            "type": "_ssh._tcp.local.",
            "port": 22,
            "addresses": ["192.168.1.42"],
        }
    )
    dialog._relayout()
    assert set(dialog.rows) == {"192.168.1.42", "192.168.1.60"}
    pi_row, fox_row = dialog.rows["192.168.1.42"], dialog.rows["192.168.1.60"]
    assert pi_row.profile == "lab-pi" and not pi_row.btn_add.isVisibleTo(dialog)
    assert pi_row.btn_connect.isVisibleTo(dialog)
    assert fox_row.profile == "" and fox_row.btn_add.isVisibleTo(dialog)
    assert pi_row.title.text() == "raspberrypi"
    got = []
    dialog.connect_requested.connect(got.append)
    pi_row.btn_connect.click()
    assert got == ["lab-pi"]
    dialog.only_ssh.setChecked(True)
    dialog._relayout()
    assert fox_row.isVisibleTo(dialog)


def test_dialog_nothing_found_state(dialog):
    dialog._scanned = True
    dialog._relayout()
    assert dialog.stack.currentWidget() is dialog.nothing


def test_add_profile_opens_prefilled_editor(dialog, monkeypatch):
    seen = {}

    class FakeEditor:
        def __init__(self, parent, name, profile, groups, others, title=None):
            seen.update(name=name, profile=profile, others=others, title=title)

            class _Name:
                def setText(self, text):
                    seen["suggested"] = text

            self.name_in = _Name()

        def exec(self):
            return dd.QDialog.DialogCode.Accepted

        def result_name(self):
            return seen["suggested"]

        def result_profile(self):
            return dict(seen["profile"], auth_type="password")

    monkeypatch.setattr(dd, "ProfileEditorDialog", FakeEditor)
    dialog._on_item(("host", dict(LUCKFOX)))
    dialog._on_item(("ssh", "192.168.1.60", 22, "SSH-2.0-dropbear"))
    added = []
    dialog.profile_added.connect(added.append)
    assert dialog.add_profile("192.168.1.60") == "luckfox"
    assert seen["name"] == "" and "lab-pi" in seen["others"]
    assert (
        seen["profile"]["host"] == "192.168.1.60"
        and seen["profile"]["username"] == "root"
    )
    saved = profiles_io.get_profile("luckfox")
    assert (
        saved["host"] == "192.168.1.60"
        and saved["port"] == 22
        and saved["username"] == "root"
    )
    assert added == ["luckfox"]
    assert dialog.rows["192.168.1.60"].profile == "luckfox"
    assert dialog.add_profile("10.10.10.10") == ""


def test_add_profile_cancelled_saves_nothing(dialog, monkeypatch):
    class Cancel:
        def __init__(self, *a, **kw):
            self.name_in = type("N", (), {"setText": lambda self, t: None})()

        def exec(self):
            return dd.QDialog.DialogCode.Rejected

    monkeypatch.setattr(dd, "ProfileEditorDialog", Cancel)
    dialog._on_item(("host", dict(LUCKFOX)))
    assert dialog.add_profile("192.168.1.60") == ""
    assert profiles_io.get_profile("luckfox") is None


def test_sidebar_opens_single_discovery_window(qapp, monkeypatch):
    monkeypatch.setattr(dd.nu, "local_networks", list)
    monkeypatch.setattr(dd, "MdnsBrowser", FakeMdns)
    from ssh.profile_sidebar import ProfileSidebar

    sb = ProfileSidebar()
    first = sb.show_discovery()
    assert isinstance(first, dd.DiscoveryDialog) and first.isVisible()
    assert sb.show_discovery() is first
    opened = []
    sb.open_requested.connect(opened.append)
    first.connect_requested.emit("lab-pi")
    assert opened == [["lab-pi"]]
    first.close()
    sb.deleteLater()


class FakeJob(QObject):
    """Замість StreamJob: потік не запускається, події подаємо вручну. isRunning() завжди True — вікно має
    покладатися на власний прапорець _running, а не на стан потоку."""

    item = pyqtSignal(object)
    progress = pyqtSignal(int, int)
    done = pyqtSignal(object)
    fail = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self._stop = False

    def start(self):
        pass

    def stop(self):
        self._stop = True

    def stopped(self):
        return self._stop

    def isRunning(self):
        return True


def test_scan_button_uses_running_flag_and_ignores_stale_events(dialog, monkeypatch):
    monkeypatch.setattr(dd, "StreamJob", FakeJob)
    monkeypatch.setattr(dd.settings, "put", lambda **kw: None)
    dialog.net_in.setText("192.168.1.40-45")
    dialog.toggle_scan()
    first = dialog.job
    assert dialog._running and dialog.btn_scan.text() == "Зупинити"
    first.done.emit([])                              # нічого не знайдено
    assert not dialog._running
    assert dialog.stack.currentWidget() is dialog.nothing
    dialog.toggle_scan()                             # одразу після завершення — нове сканування, а не «стоп»
    assert dialog.job is not first and not first.stopped()
    first.item.emit(("host", dict(PI)))               # запізніла подія попереднього сканування
    assert dialog.hosts == {}
    dialog.job.item.emit(("host", dict(PI)))
    assert list(dialog.hosts) == ["192.168.1.42"]
    dialog.toggle_scan()                             # під час сканування — зупинка
    assert dialog.job.stopped()


def test_stale_mdns_events_ignored_and_browser_parked(dialog):
    dialog._targets = frozenset({"192.168.1.42", "192.168.1.60"})
    dialog._start_mdns()
    old = dialog.mdns
    old.state.emit(True, "Пошук у локальній мережі…")
    assert "Пошук" in dialog.mdns_lbl.text()
    dialog._clear()                                  # нове сканування: події старого браузера застаріли
    old.added.emit({"host": "raspberrypi.local", "type": "_ssh._tcp.local.", "port": 22,
                    "addresses": ["192.168.1.42"]})
    assert dialog.hosts == {}
    dialog._start_mdns()
    assert old in dd._PARKED_MDNS and dialog.mdns is not old
    try:
        old.added.disconnect(dialog._on_mdns_signal)
        still_connected = True
    except TypeError:
        still_connected = False
    assert not still_connected
    dialog.mdns.added.emit({"host": "luckfox.local", "type": "_ssh._tcp.local.", "port": 22,
                            "addresses": ["192.168.1.60"]})
    assert dialog.hosts["192.168.1.60"]["ssh_port"] == 22
    dialog._stop_mdns()
    assert dialog.mdns is None and dialog.mdns_lbl.text() == ""
