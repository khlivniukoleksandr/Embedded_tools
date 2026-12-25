"""netctl: валідатори, nmcli, wpa_cli, detect (без запуску реальних команд)."""
import shlex
import shutil
import subprocess
import sys

import pytest

from ssh.netctl import detect, nm, wpa
from ssh.netctl.models import (
    Capabilities,
    NetctlError,
    SavedConn,
    check_ifname,
    check_ipv4_config,
    check_mac,
    check_uuid,
    check_wifi_password,
    run_cmd,
    split_terse,
    strip_ansi,
)

U1 = "11111111-2222-3333-4444-555555555555"
U2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
U3 = "99999999-8888-7777-6666-555555555555"

# sh з Git for Windows інакше обробляє CRLF/шляхи — тести, що запускають згенеровані скрипти, лише на POSIX.
_NO_SH = sys.platform == "win32" or not shutil.which("sh")


SCAN = (
    " :Home\\: 5G:AA\\:BB\\:CC\\:DD\\:EE\\:01:70:WPA2:36:5180 MHz\n"
    "*:Home\\: 5G:AA\\:BB\\:CC\\:DD\\:EE\\:02:40:WPA2:1:2412 MHz\n"
    " :Кав'ярня ☕:AA\\:BB\\:CC\\:DD\\:EE\\:03:55:WPA1 WPA2:6:2437 MHz\n"
    " ::AA\\:BB\\:CC\\:DD\\:EE\\:04:30:WPA2:11:2462 MHz\n"
    " :Open:AA\\:BB\\:CC\\:DD\\:EE\\:05:90:--:3:2422 MHz\n"
    "garbage line\n"
)

DEV_SHOW = (
    "GENERAL.DEVICE:eth0\nGENERAL.TYPE:ethernet\nGENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:01\n"
    "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Wired connection 1\nCAP.SPEED:1000 Mb/s\n"
    "IP4.ADDRESS[1]:192.168.1.10/24\nIP4.ADDRESS[2]:10.0.0.2/8\n\n"
    "GENERAL.DEVICE:wlan0\nGENERAL.TYPE:wifi\nGENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:02\n"
    "GENERAL.STATE:30 (disconnected)\nGENERAL.CONNECTION:--\n"
)

SAVED = (
    "Wired connection 1:" + U1 + ":802-3-ethernet:eth0:yes:0\n"
    "Дім\\: Wi-Fi:" + U2 + ":802-11-wireless::yes:10\n"
    "---\n" + U1 + "\n-1\n" + U2 + "\n600\n"
)


def test_split_terse_escapes():
    assert split_terse("a\\:b:c\\\\d::e") == ["a:b", "c\\d", "", "e"]


def test_validators():
    assert check_mac("aa:bb:cc:dd:ee:ff") == "AA:BB:CC:DD:EE:FF"
    for bad in ("aa:bb", "aa:bb:cc:dd:ee:ff; rm -rf /", "", "gg:bb:cc:dd:ee:ff"):
        with pytest.raises(NetctlError):
            check_mac(bad)
    for bad in ("", "eth0; reboot", "a" * 16, "$(id)"):
        with pytest.raises(NetctlError):
            check_ifname(bad)
    with pytest.raises(NetctlError):
        check_uuid("nope")
    assert check_wifi_password("") is None
    with pytest.raises(NetctlError) as e:
        check_wifi_password("short")
    assert "short" not in str(e.value)
    assert check_wifi_password("a" * 64)


def test_ipv4_validation():
    assert check_ipv4_config("192.168.1.5", 24, "192.168.1.1", ["8.8.8.8"]) == ("192.168.1.5/24", "192.168.1.1", ["8.8.8.8"])
    for args in (("300.1.1.1", 24, "", []), ("10.0.0.1", 33, "", []), ("10.0.0.1", 24, "10.1.0.1", []),
                 ("10.0.0.1", 24, "10.0.0.1", []), ("10.0.0.1", 24, "", ["x"]), ("0.0.0.0", 24, "", [])):
        with pytest.raises(NetctlError):
            check_ipv4_config(*args)


def test_parse_devices():
    d = nm.parse_devices(DEV_SHOW)
    assert [x.device for x in d] == ["eth0", "wlan0"]
    e = d[0]
    assert (e.type, e.state, e.connection, e.mac, e.speed_mbps) == ("ethernet", "connected", "Wired connection 1",
                                                                    "DE:AD:BE:EF:00:01", 1000)
    assert e.ip4 == ["192.168.1.10/24", "10.0.0.2/8"]
    assert d[1].connection == "" and d[1].state == "disconnected" and d[1].speed_mbps is None


def test_parse_wifi_scan_dedupe_hidden_unicode():
    aps = nm.parse_wifi_scan(SCAN)
    by = {a.ssid: a for a in aps if not a.hidden}
    assert set(by) == {"Home: 5G", "Кав'ярня ☕", "Open"}
    home = by["Home: 5G"]
    assert home.signal == 70 and home.bssid == "AA:BB:CC:DD:EE:01" and home.in_use and home.channel == 36
    assert home.freq_mhz == 5180 and home.secured and not by["Open"].secured
    assert sum(a.hidden for a in aps) == 1
    assert [a.signal for a in aps] == sorted((a.signal for a in aps), reverse=True)


def test_parse_saved():
    c = nm.parse_saved_list(SAVED)
    assert [x.name for x in c] == ["Wired connection 1", "Дім: Wi-Fi"]
    assert c[0].route_metric is None and c[1].route_metric == 600 and c[1].priority == 10
    assert c[0].kind == "ethernet" and c[1].kind == "wifi" and c[0].autoconnect


def test_wifi_connect_quoting_and_stdin():
    ssid = "My $WiFi; `id` \"q\" 'x'"
    c = nm.build_wifi_connect(ssid, "p@ss w0rd;$(id)", "wlan0", hidden=True)
    toks = shlex.split(c.body)
    assert toks[:4] == ["nmcli", "dev", "wifi", "connect"] and toks[4] == ssid
    assert toks[toks.index("password") + 1] == "$S1"           # у тексті команди пароля немає
    assert toks[-2:] == ["hidden", "yes"] and "wlan0" in toks
    assert c.secrets == ("p@ss w0rd;$(id)",)
    assert c.stdin == f"EDT-{c.nonce}\np@ss w0rd;$(id)\n" and f"EDT-{c.nonce}" in c.cmd
    assert "p@ss" not in c.cmd and "IFS= read -r S1" in c.cmd and "exec </dev/null" in c.cmd
    _sh_n(c.cmd)
    o = nm.build_wifi_connect("Open")
    assert "password" not in o.body and o.stdin is None and o.cmd == o.body
    for bad in (lambda: nm.build_wifi_connect(""), lambda: nm.build_wifi_connect("x" * 33),
                lambda: nm.build_wifi_connect("ok", "pw", "wlan0; reboot")):
        with pytest.raises(NetctlError):
            bad()


def test_run_cmd_passes_stdin_only_with_secrets():
    calls = []

    def run(cmd, sudo, stdin=None):
        calls.append((sudo, stdin))
        return 0, "ok"

    c = nm.build_wifi_connect("A", "12345678")
    run_cmd(run, c, True)
    run_cmd(run, nm.build_wifi_connect("A"), True)
    run_cmd(run, "echo hi", False)
    assert calls == [(True, f"EDT-{c.nonce}\n12345678\n"), (True, None), (False, None)]

    def run2(cmd, sudo):                     # старий 2-аргументний runner теж працює без секретів
        return 0, "ok"

    assert run_cmd(run2, nm.build_wifi_connect("A"), True)[0] == 0
    assert nm.connect_wifi(lambda c, s, i=None: (1, "Error: bad 12345678"), "A", "12345678").message.count("12345678") == 0


def test_result_scrubs_password():
    r = nm.parse_nm_result(4, "Error: Connection activation failed: secret123 wrong\n", ["secret123"])
    assert not r.ok and "secret123" not in r.message and "secret123" not in r.raw
    assert nm.parse_nm_result(0, "Device 'wlan0' successfully activated\n").ok


def test_hotspot_requires_password():
    with pytest.raises(NetctlError):
        nm.build_hotspot_start("Net", "")
    h = nm.build_hotspot_start("Net", "12345678", "wlan0")
    assert "hotspot" in h.body and "12345678" not in h.body and h.secrets == ("12345678",)
    assert nm.build_hotspot_stop().endswith("EDT-Hotspot") and U1 in nm.build_hotspot_stop(U1)
    assert "802-11-wireless-security.psk" in nm.build_hotspot_password(U1)


def test_ipv4_commands():
    assert "ipv4.method auto" in nm.build_ipv4_dhcp(U1)
    cmd = nm.build_ipv4_manual(U1, "192.168.1.5", 24, "192.168.1.1", ["8.8.8.8", "1.1.1.1"])
    assert "ipv4.addresses 192.168.1.5/24" in cmd and "ipv4.dns 8.8.8.8,1.1.1.1" in cmd
    with pytest.raises(NetctlError):
        nm.build_ipv4_manual(U1, "192.168.1.5", 24, "10.9.9.9")
    with pytest.raises(NetctlError):
        nm.build_forget("x; reboot")


def test_priority_and_ethernet_first():
    cmds = nm.build_priority([U1, U2, U3], {U1: "eth0", U3: "wwan0"})
    assert "ipv4.route-metric 100 ipv6.route-metric 100 connection.autoconnect-priority 30" in cmds[0]
    assert "ipv4.route-metric 300" in cmds[2] and "autoconnect-priority 10" in cmds[2]
    assert len(cmds) == 5 and cmds[3].startswith("nmcli dev reapply eth0 || nmcli con up uuid")
    with pytest.raises(NetctlError):
        nm.build_priority([U1, U1])
    conns = [SavedConn("w", U2, "802-11-wireless"), SavedConn("vpn", U3, "vpn"), SavedConn("e", U1, "ethernet")]
    assert nm.ethernet_first(conns) == [U1, U2]


def test_runner_helpers():
    calls = []

    def run(cmd, sudo):
        calls.append((cmd, sudo))
        return 0, DEV_SHOW

    assert len(nm.list_devices(run)) == 2 and calls[0][1] is False


def test_radio():
    assert nm.parse_radio("enabled\n") and not nm.parse_radio("disabled\n")
    assert nm.build_radio_set(False) == "nmcli radio wifi off"


# ---------------------------------------------------------------- wpa

WPA_SCAN = (
    "bssid / frequency / signal level / flags / ssid\n"
    "aa:bb:cc:dd:ee:01\t2412\t-45\t[WPA2-PSK-CCMP][ESS]\tHome\\x20Net\n"
    "aa:bb:cc:dd:ee:02\t2437\t-80\t[WPA2-PSK-CCMP][ESS]\tHome\\x20Net\n"
    "aa:bb:cc:dd:ee:03\t5180\t-60\t[ESS]\t\\xd0\\x9a\\xd0\\xb0\\xd1\\x84\\xd0\\xb5\n"
    "aa:bb:cc:dd:ee:04\t2462\t-70\t[WPA-PSK-TKIP][WPA2-PSK-CCMP+TKIP][ESS]\t\n"
    "aa:bb:cc:dd:ee:05\t2462\t-50\t[SAE-CCMP][ESS]\tSae\n"
)


def test_wpa_parsers():
    aps = wpa.parse_scan_results(WPA_SCAN)
    by = {a.ssid: a for a in aps}
    assert by["Home Net"].signal == 110 - 10 and by["Home Net"].security == "WPA2"
    assert "Кафе" in by and by["Кафе"].security == ""
    assert by["Sae"].security == "WPA3" and any(a.hidden for a in aps)
    nets = wpa.parse_list_networks("network id / ssid / bssid / flags\n0\tHome\tany\t[CURRENT]\n1\tOther\tany\t[DISABLED]\n")
    assert nets[0].current and nets[1].disabled and nets[1].id == 1
    assert wpa.parse_status("wpa_state=COMPLETED\nssid=Home\nip_address=1.2.3.4\n")["ssid"] == "Home"


def test_wpa_connect_script_safe():
    c = wpa.build_connect("A \"b\" $x;'", "wlan0", "pass word;$(id)", hidden=True)
    assert "pass word" not in c.cmd and ";$(id)" not in c.cmd            # секрет лише в stdin (хеш)
    assert c.secrets == (wpa.psk_hex("A \"b\" $x;'", "pass word;$(id)"),)
    assert wpa.psk_hex("IEEE", "password") == "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"
    assert "remove_network" in c.body and "wpa_cli -i wlan0" in c.body and "scan_ssid 1" in c.body
    _sh_n(c.cmd)
    assert wpa.build_connect("Open", "wlan0").secrets == ()
    with pytest.raises(NetctlError):
        wpa.build_connect("x", "wlan0", "short")
    with pytest.raises(NetctlError):
        wpa.build_status("wlan0;id")


def test_wpa_extras():
    assert wpa.build_select(2, "wlan0").endswith("select_network 2")
    assert "disable_network 3" in wpa.build_enable(3, False, "wlan0")
    assert wpa.build_reconnect("wlan0").endswith("reconnect")
    assert wpa.parse_signal_poll("RSSI=-45\nLINKSPEED=72\nNOISE=9999\nFREQUENCY=2412\n")["RSSI"] == -45
    _sh_n(wpa.build_conf_path())
    assert wpa.parse_conf_path("/etc/wpa_supplicant.conf\n") == "/etc/wpa_supplicant.conf"
    assert wpa.parse_result(0, "WARN nosave\nOK\n").ok and not wpa.parse_result(0, "FAIL set_network\n").ok


def test_strip_ansi_everywhere():
    colored = "\x1b[1mwlan0\x1b[0m\r"
    assert strip_ansi(colored) == "wlan0"
    out = "GENERAL.DEVICE:\x1b[32meth0\x1b[0m\r\nGENERAL.TYPE:ethernet\r\n"
    assert nm.parse_devices(out)[0].device == "eth0"
    assert nm.parse_radio("\x1b[32menabled\x1b[0m\r\n")
    assert nm.build_wifi_scan().startswith("LC_ALL=C nmcli --colors no -t -e yes")


def _sh_n(script):
    if shutil.which("sh"):
        body = shlex.split(script)[2] if script.startswith("sh -c ") else script
        r = subprocess.run(["sh", "-n", "-c", body], check=False, capture_output=True)
        assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------- detect

PROBE = (
    "uid=1000\nhas:nmcli=1\nhas:wpa_cli=0\nhas:iw=1\nhas:iwctl=0\nhas:rfkill=1\nhas:bluetoothctl=1\nhas:ip=1\n"
    "has:busctl=1\nhas:gdbus=0\nhas:systemd-run=1\nhas:sudo=1\nnm=1\nnmver=1.42.4\n"
    "act:eth0:" + U1 + "\nact:lo:" + U3 + "\nbtd=1\nbtad=1\nwifi:wlan0\nssh=1\nsrv=192.168.1.10\ncli=192.168.1.2\n"
    "sif=eth0\nsifrouted=1\nroute:default via 192.168.1.1 dev eth0 proto dhcp metric 100\n"
    "route:default via 10.0.0.1 dev wlan0 proto dhcp metric 600\nroute:junk\n"
)


def test_parse_probe():
    c = detect.parse_probe(PROBE)
    assert c.backend == "nm" and c.bluetooth_ok and c.via_ssh and c.session_iface == "eth0"
    assert c.active_conns == {"eth0": U1} and c.session_routed and not c.session_virtual
    assert c.nm_version == (1, 42, 4) and c.has_busctl and c.checkpoint_ok and not c.is_root and c.uid == 1000
    assert c.wifi_devices == ["wlan0"] and c.has_sudo and c.has_systemd_run
    assert [(r.dev, r.gateway, r.metric) for r in c.default_routes] == [("eth0", "192.168.1.1", 100),
                                                                         ("wlan0", "10.0.0.1", 600)]
    assert all(isinstance(m, str) for m in c.missing())
    assert Capabilities().missing()          # порожній хост — список проблем


def test_probe_wpa_root_fields():
    c = detect.parse_probe("uid=0\nhas:wpa_cli=1\nwpaif=wlan0\nwpa=1\nwpaconf=/etc/wpa.conf\nwpaupd=1\n"
                           "sif=tun0\nsifvirt=1\nnmver=1.8.0\nhas:busctl=1\n")
    assert c.is_root and c.backend == "wpa" and c.wpa_iface == "wlan0" and c.wpa_update_config
    assert c.session_virtual and not c.checkpoint_ok
    assert any("update_config" in m for m in detect.parse_probe("has:wpa_cli=1\nwpa=1\n").missing())


def test_rfkill():
    out = ("0: phy0: Wireless LAN\n\tSoft blocked: yes\n\tHard blocked: no\n"
           "1: hci0: Bluetooth\n\tSoft blocked: no\n\tHard blocked: no\n")
    r = detect.parse_rfkill(out)
    assert r["wlan"].blocked and r["wlan"].soft and not r["wlan"].hard and not r["bluetooth"].blocked


def test_saved_single_call_and_ipv4_parse():
    cmd = nm.build_saved_list()
    assert cmd.count("con show \"$@\"") == 1 and "route-metric con show uuid" not in cmd
    _sh_n(cmd)
    cfg = nm.parse_conn_ipv4("ipv4.method:manual\nipv4.addresses:192.168.1.5/24, 10.0.0.1/8\nipv4.gateway:192.168.1.1\n"
                             "ipv4.dns:8.8.8.8, 1.1.1.1\nipv4.route-metric:200\n")
    assert cfg.method == "manual" and cfg.addresses == ["192.168.1.5/24", "10.0.0.1/8"] and cfg.dns == ["8.8.8.8", "1.1.1.1"]
    assert cfg.gateway == "192.168.1.1" and cfg.route_metric == 200
    assert nm.parse_conn_ipv4("ipv4.method:auto\nipv4.gateway:--\nipv4.route-metric:-1\n").route_metric is None
    assert "ipv4.method" in nm.build_conn_ipv4(U1)


def test_misc_builders():
    assert "rfkill unblock wifi" in nm.build_radio_set(True) and nm.build_radio_set(False) == "nmcli radio wifi off"
    assert nm.build_connection_down(U1).endswith(U1)
    d = nm.parse_devices(DEV_SHOW + "GENERAL.DEVICE:eth1\nIP4.GATEWAY:10.0.0.1\nIP4.DNS[1]:8.8.8.8\n")
    assert d[2].gateway == "10.0.0.1" and d[2].dns == ["8.8.8.8"]
    cmds = nm.build_priority([U1 if i == 0 else f"{i:08d}-0000-0000-0000-000000000000" for i in range(120)])
    assert all(int(c.rsplit(" ", 1)[1]) <= 999 for c in cmds)


def test_probe_cmd_syntax():
    _sh_n(detect.PROBE_CMD)
    assert "systemd-run" in detect.PROBE_CMD and "sifvirt" in detect.PROBE_CMD


def _run_sh(script, stdin):
    return subprocess.run(["sh", "-c", shlex.split(script)[2]], input=stdin, capture_output=True, text=True,
                          check=False)


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_stdin_marker_protocol():
    """Cmd із секретом локально (лише printf): зайві рядки перед маркером ігноруються, без маркера — abort."""
    from ssh.netctl.models import Cmd
    c = Cmd('printf "<%s>" "$S1"', ("sec ret$1",))
    assert _run_sh(c.cmd, c.stdin).stdout == "<sec ret$1>"
    assert _run_sh(c.cmd, "sudo_password\nextra\n" + c.stdin).stdout == "<sec ret$1>"   # sudo не з'їв пароль
    bad = _run_sh(c.cmd, "sudo_password\nsec ret$1\n")
    assert "EDT_ABORT stdin" in bad.stdout and bad.returncode == 1 and "<" not in bad.stdout
    assert "sec ret" not in c.cmd
    assert c.nonce != Cmd("x", ("y",)).nonce
    assert not nm.parse_nm_result(1, bad.stdout).ok and "stdin" in nm.parse_nm_result(0, bad.stdout).message
    assert not wpa.parse_result(0, bad.stdout).ok
