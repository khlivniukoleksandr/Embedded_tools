"""netctl.bt: розбір bluetoothctl та будівники команд."""
import pytest

from ssh.netctl import bt
from ssh.netctl.models import NetctlError

SHOW = """Controller AA:BB:CC:DD:EE:FF (public)
\tName: raspberrypi
\tAlias: raspberrypi
\tClass: 0x006c0000
\tPowered: yes
\tPowerState: on
\tDiscoverable: no
\tPairable: yes
\tUUID: Audio Source (0000110a-0000-1000-8000-00805f9b34fb)
"""

INFO = """Device 11:22:33:44:55:66 (public)
\tName: WH-1000XM4
\tAlias: Мої навушники
\tClass: 0x00240404
\tIcon: audio-headset
\tPaired: yes
\tBonded: yes
\tTrusted: no
\tBlocked: no
\tConnected: yes
\tUUID: Headset (00001108-0000-1000-8000-00805f9b34fb)
\tRSSI: -54
\tBattery Percentage: 0x55 (85)
"""

MAC = "11:22:33:44:55:66"


def test_parse_show():
    a = bt.parse_show(SHOW)
    assert a and a.address == "AA:BB:CC:DD:EE:FF" and a.powered and a.pairable and not a.discoverable
    assert a.name == "raspberrypi" and a.power_state == "on"
    assert bt.parse_show("No default controller available\n") is None


def test_parse_info():
    d = bt.parse_info(INFO)
    assert d and d.mac == MAC and d.alias == "Мої навушники" and d.icon == "audio-headset"
    assert d.paired and d.bonded and d.connected and not d.trusted
    assert d.rssi == -54 and d.battery == 85
    assert bt.parse_info("Device 11:22:33:44:55:66 not available\n").battery is None
    assert bt.parse_info("garbage") is None


def test_parse_devices_old_and_new():
    out = "Device 11:22:33:44:55:66 WH-1000XM4\nDevice AA:AA:AA:AA:AA:AA My Phone\n[NEW] Device BB:BB:BB:BB:BB:BB X\nfoo\n"
    d = bt.parse_devices(out)
    assert [x.mac for x in d] == [MAC, "AA:AA:AA:AA:AA:AA", "BB:BB:BB:BB:BB:BB"] and d[1].name == "My Phone"
    assert bt.build_devices("connected").endswith("devices Connected")
    with pytest.raises(NetctlError):
        bt.build_devices("paired")          # paired — через list_paired (info), а не `devices Paired`


def test_list_paired_via_info_and_misc():
    out = f"#{MAC}\n{INFO}#AA:AA:AA:AA:AA:AA\nDevice AA:AA:AA:AA:AA:AA (random)\n\tName: Tag\n\tPaired: no\n"
    assert [d.mac for d in bt.list_paired(lambda c, s: (0, out))] == [MAC]
    assert bt.build_scan_stop().endswith("scan off")
    assert "PIN" in bt.parse_result(1, "Failed to pair: org.bluez.Error.AuthenticationFailed").message
    assert bt.parse_info("\x1b[0mDevice 11:22:33:44:55:66 (public)\r\n\tPaired: yes\r\n").paired


def test_info_blocks():
    out = f"#{MAC}\n{INFO}#AA:AA:AA:AA:AA:AA\nDevice AA:AA:AA:AA:AA:AA (random)\n\tName: Tag\n\tPaired: no\n\tConnected: no\n"
    devs = bt.parse_info_blocks(out)
    assert [d.name for d in devs] == ["WH-1000XM4", "Tag"] and devs[0].connected and not devs[1].paired


def test_commands_validate_mac():
    assert bt.build_pair(MAC).endswith(f"pair {MAC}") and "--agent NoInputNoOutput" in bt.build_pair(MAC)
    for fn in (bt.build_trust, bt.build_connect, bt.build_disconnect, bt.build_remove, bt.build_pair, bt.build_info):
        with pytest.raises(NetctlError):
            fn("11:22:33:44:55:66; reboot")
    assert "untrust" in bt.build_trust(MAC, False)
    assert "rfkill unblock bluetooth" in bt.build_power(True) and "rfkill" not in bt.build_power(False)
    assert "--timeout 120" in bt.build_scan(9999)


@pytest.mark.parametrize("out,ok", [
    ("Attempting to pair with 11:22:33:44:55:66\n[CHG] Device 11:22:33:44:55:66 Paired: yes\nPairing successful\n", True),
    ("Attempting to connect to X\nConnection successful\n", True),
    ("Successful disconnected\n", True),
    ("[CHG] Device X Trusted: yes\nChanging 11:22:33:44:55:66 trust succeeded\n", True),
    ("[DEL] Device 11:22:33:44:55:66 X\nDevice has been removed\n", True),
    ("Failed to pair: org.bluez.Error.AuthenticationFailed\n", False),
    ("Failed to connect: org.bluez.Error.Failed\n", False),
    ("Failed to set power on: org.bluez.Error.Blocked\n", False),
    ("Device 11:22:33:44:55:66 not available\n", False),
    ("No default controller available\n", False),
])
def test_parse_result(out, ok):
    assert bt.parse_result(0, out).ok is ok


def test_result_messages():
    r = bt.parse_result(1, "Failed to pair: org.bluez.Error.AuthenticationFailed\n")
    assert "автентиф" in r.message.lower() and not r.ok
    assert "org.bluez.Error.Blocked" in bt.parse_result(1, "Failed to set power on: org.bluez.Error.Blocked").message
