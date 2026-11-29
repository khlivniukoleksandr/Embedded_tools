"""Мережеві утиліти: розбір цілей і портів, OUI, ping/traceroute-парсери, сканер портів, WoL, вкладки."""
import os
import socket
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from iot import netutils as nu  # noqa: E402


def test_parse_targets():
    assert nu.parse_targets("192.168.1.10-12") == ["192.168.1.10", "192.168.1.11", "192.168.1.12"]
    assert len(nu.parse_targets("10.0.0.0/24")) == 254
    assert nu.parse_targets("10.0.0.5") == ["10.0.0.5"]
    with pytest.raises(ValueError):
        nu.parse_targets("10.0.0.0/16")          # занадто велика
    with pytest.raises(ValueError):
        nu.parse_targets("10.0.0.300")


def test_parse_ports():
    assert nu.parse_ports("22, 80,8000-8002") == [22, 80, 8000, 8001, 8002]
    assert 1883 in nu.parse_ports("common") and 554 in nu.parse_ports("")
    for bad in ("0", "70000", "10-5", "1-30000"):
        with pytest.raises(ValueError):
            nu.parse_ports(bad)


def test_mac_helpers_and_oui(tmp_path):
    assert nu.norm_mac("B8-27-EB-12-34-56") == "b8:27:eb:12:34:56"
    assert nu.is_random_mac("a6:0c:a7:00:00:01") and not nu.is_random_mac("b8:27:eb:00:00:01")
    db = nu.OuiDb(paths=[])
    assert db.vendor("b8:27:eb:01:02:03") == "Raspberry Pi"
    assert db.vendor("24:0a:c4:01:02:03") == "Espressif"
    assert "random" in db.vendor("f6:75:b4:00:00:00")
    f = tmp_path / "nmap"
    f.write_text("# c\n" + "".join(f"{i:06X} Vendor{i}\n" for i in range(1500)) + "AABBCC Acme Corp\n")
    db = nu.OuiDb(paths=[str(f)])
    assert db.vendor("aa:bb:cc:00:00:00") == "Acme Corp" and db.source == str(f)
    ieee = tmp_path / "oui.txt"
    ieee.write_text("00-1A-2B   (hex)\t\tExample Ltd\n")
    db2 = nu.OuiDb(paths=[])
    db2.load_file(str(ieee))
    assert db2.vendor("00:1a:2b:11:22:33") == "Example Ltd"


def test_ping_and_hop_parsers():
    assert nu.parse_ping("64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=12.4 ms") == 12.4
    assert nu.parse_ping("Reply from 192.168.0.1: bytes=32 time<1ms TTL=64") == 0.5
    assert nu.parse_ping("Request timed out.") is None
    assert nu.parse_ping("Відповідь від 192.168.0.1: число байтів=32 час=3мс TTL=64") == 3.0
    assert nu.parse_ping("Ответ от 10.0.0.1: число байт=32 время<1мс TTL=64") == 0.5
    assert nu.parse_hop(" 1  192.168.0.1  2.345 ms") == (1, "192.168.0.1", 2.345)
    assert nu.parse_hop(" 3  * * *") == (3, None, None)
    assert nu.parse_hop(" 2:  10.0.0.1                                              4.120ms ") == (2, "10.0.0.1", 4.12)
    assert nu.parse_hop(" 5:  no reply") == (5, None, None)
    assert nu.parse_hop("  4    <1 ms    <1 ms    <1 ms  192.168.1.1") == (4, "192.168.1.1", 0.5)
    assert nu.parse_hop("traceroute to 8.8.8.8 (8.8.8.8), 30 hops max") is None
    s = nu.PingStats()
    for v in (10, None, 20, 30):
        s.add(v)
    r = s.summary()
    assert r["lost"] == 1 and r["loss"] == 25 and r["avg"] == 20 and r["jitter"] == 10


def test_scan_ports_with_banner():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def serve():
        for _ in range(2):
            try:
                c, _a = srv.accept()
                c.sendall(b"SSH-2.0-OpenSSH_9.6 test\r\n")
                c.close()
            except OSError:
                return
    threading.Thread(target=serve, daemon=True).start()
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    cport = closed.getsockname()[1]
    closed.close()
    found = nu.scan_ports("127.0.0.1", [port, cport], timeout=0.5)
    assert [p for p, *_ in found] == [port]
    assert found[0][2].startswith("SSH-2.0-OpenSSH_9.6")
    srv.close()


def test_magic_packet_and_wake():
    pkt = nu.magic_packet("01:02:03:04:05:06")
    assert len(pkt) == 102 and pkt[:6] == b"\xff" * 6 and pkt[6:12] == bytes(range(1, 7))
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    sent = nu.wake("01:02:03:04:05:06", targets=["127.0.0.1"], port=rx.getsockname()[1])
    assert sent and rx.recv(200) == pkt
    rx.close()
    with pytest.raises(ValueError):
        nu.magic_packet("zz")


def test_guess_kind():
    assert nu.guess_kind("Espressif", [81]).startswith("ESP32")
    assert nu.guess_kind("Raspberry Pi", [22]) == "Raspberry Pi"
    assert nu.guess_kind("", [554]) == "IP camera"
    assert nu.guess_kind("", [22]) == "Linux / SSH"


def test_ping_localhost():
    assert nu.ping("127.0.0.1", 1.0) is not None


def test_iot_page_has_net_tabs(monkeypatch, qapp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from iot.page import IotPage
    p = IotPage()
    names = [p.tabs.tabText(i) for i in range(p.tabs.count())]
    assert any("Wake-on-LAN" in n for n in names) and len(names) == 7
    hits = []
    p.open_ssh_host.connect(lambda h, n: hits.append(h))
    p.net._sc_add({"ip": "10.9.9.9", "rtt": 3.0, "ports": [22], "mac": "b8:27:eb:00:00:01",
                   "vendor": "Raspberry Pi", "name": "pi.lan", "kind": "Raspberry Pi", "self": False})
    p.net.sc_tbl.setCurrentCell(0, 0)
    p.net._sc_ssh()
    assert hits == ["10.9.9.9"]
    p.net._sc_wol()
    assert p.net.wol_mac.text() == "b8:27:eb:00:00:01"
    p.shutdown()
    app.processEvents()
