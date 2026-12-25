"""Вкладка «Мережа і Bluetooth»: рендер, план команд, захищене застосування (без реальних команд і SSH)."""

import re
import time

import pytest

from ssh.netctl import bt, detect, nm, safe

U1 = "11111111-2222-3333-4444-555555555555"
U2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
U3 = "99999999-8888-7777-6666-555555555555"
SUDO_PW = "s3cret-sudo"
WIFI_PW = "wifi-pass-123"

PROBE_WIFI_SESSION = (
    "uid=1000\nhas:nmcli=1\nhas:wpa_cli=0\nhas:iw=1\nhas:iwctl=0\nhas:rfkill=1\nhas:bluetoothctl=1\nhas:ip=1\n"
    "has:busctl=1\nhas:gdbus=0\nhas:systemd-run=1\nhas:sudo=1\nnm=1\nnmver=1.42.4\n"
    "act:eth0:"
    + U1
    + "\nact:wlan0:"
    + U2
    + "\nbtd=1\nbtad=1\nwifi:wlan0\nssh=1\nsrv=192.168.1.10\n"
    "cli=192.168.1.2\nsif=wlan0\nsifwifi=1\n"
    "route:default via 192.168.1.1 dev eth0 proto dhcp metric 100\n"
    "route:default via 10.0.0.1 dev wlan0 proto dhcp metric 600\n"
)
PROBE_ETH_SESSION = PROBE_WIFI_SESSION.replace("sif=wlan0\nsifwifi=1\n", "sif=eth0\n")
PROBE_EMPTY = (
    "uid=1000\nhas:nmcli=0\nhas:wpa_cli=0\nhas:ip=1\nhas:sudo=1\nhas:bluetoothctl=0\n"
)

DEV_SHOW = (
    "GENERAL.DEVICE:eth0\nGENERAL.TYPE:ethernet\nGENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:01\n"
    "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Wired connection 1\nCAP.SPEED:1000 Mb/s\n"
    "IP4.ADDRESS[1]:192.168.1.10/24\nIP4.GATEWAY:192.168.1.1\nIP4.DNS[1]:192.168.1.1\n\n"
    "GENERAL.DEVICE:eth1\nGENERAL.TYPE:ethernet\nGENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:03\n"
    "GENERAL.STATE:20 (unavailable)\nGENERAL.CONNECTION:--\nCAP.SPEED:unknown\n\n"
    "GENERAL.DEVICE:wlan0\nGENERAL.TYPE:wifi\nGENERAL.HWADDR:DE\\:AD\\:BE\\:EF\\:00\\:02\n"
    "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Home 5G\n"
    "IP4.ADDRESS[1]:10.0.0.23/24\nIP4.GATEWAY:10.0.0.1\nIP4.DNS[1]:1.1.1.1\nIP4.DNS[2]:8.8.8.8\n"
)

SCAN = (
    "*:Home 5G:AA\\:BB\\:CC\\:DD\\:EE\\:01:82:WPA2:36:5180 MHz\n"
    " :Кав'ярня ☕:AA\\:BB\\:CC\\:DD\\:EE\\:03:64:WPA1 WPA2:6:2437 MHz\n"
    " :Office-Guest:AA\\:BB\\:CC\\:DD\\:EE\\:05:47:--:11:2462 MHz\n"
    " :TP-Link_7A2C:AA\\:BB\\:CC\\:DD\\:EE\\:06:31:WPA2 WPA3:1:2412 MHz\n"
    " ::AA\\:BB\\:CC\\:DD\\:EE\\:04:30:WPA2:11:2462 MHz\n"
)

SAVED = (
    "Wired connection 1:" + U1 + ":802-3-ethernet:eth0:yes:0\n"
    "Home 5G:" + U2 + ":802-11-wireless:wlan0:yes:10\n"
    "Office:" + U3 + ":802-11-wireless::no:0\n"
    "---\n" + U1 + "\n-1\n" + U2 + "\n50\n" + U3 + "\n-1\n"
)

RFKILL = "0: phy0: Wireless LAN\n\tSoft blocked: no\n\tHard blocked: no\n1: hci0: Bluetooth\n\tSoft blocked: no\n"

BT_SHOW = (
    "Controller AA:BB:CC:DD:EE:FF (public)\n\tName: rpi-lab\n\tPowered: yes\n\tDiscoverable: no\n"
    "\tPairable: yes\n"
)
BT_INFOS = (
    "#11:22:33:44:55:66\nDevice 11:22:33:44:55:66 (public)\n\tName: WH-1000XM4\n\tAlias: WH-1000XM4\n"
    "\tIcon: audio-headset\n\tPaired: yes\n\tTrusted: yes\n\tConnected: yes\n\tBattery Percentage: 0x55 (85)\n"
    "#22:33:44:55:66:77\nDevice 22:33:44:55:66:77 (public)\n\tName: Pixel 7\n\tIcon: phone\n\tPaired: yes\n"
    "\tConnected: no\n"
    "#33:44:55:66:77:88\nDevice 33:44:55:66:77:88 (random)\n\tName: MX Master 3\n\tIcon: input-mouse\n"
    "\tPaired: no\n\tRSSI: -61\n"
    "#44:55:66:77:88:99\nDevice 44:55:66:77:88:99 (public)\n\tName: JBL Flip 5\n\tIcon: audio-card\n"
    "\tPaired: no\n\tRSSI: -74\n"
)


class FakeRunner:
    """Підставні відповіді за ключовими фрагментами команд; записує (cmd, sudo, stdin)."""

    def __init__(
        self,
        probe=PROBE_WIFI_SESSION,
        guarded_out=None,
        guarded_code=0,
        sudo_ok=True,
        decision="EDT_CONFIRMED",
        status="pending\nleft=40\n",
    ):
        self.probe = probe
        self.probe_code = 0
        self.status_code = 0
        self.revert_out = "EDT_REVERTING"
        self.after_revert = "reverted"
        self.guarded_out = guarded_out
        self.guarded_code = guarded_code
        self.pw = None
        self.nopasswd = False
        self.sudo_ok = sudo_ok
        self.decision = decision
        self.status = status
        self.calls = []
        self.client = None

    def validate_sudo(self):
        # без пароля — це перевірка NOPASSWD (`sudo -n -v`)
        return self.sudo_ok if self.pw is not None else self.nopasswd

    def with_pw(self, pw):
        self.pw = pw
        return self

    def __call__(self, cmd, sudo, stdin=None):
        self.calls.append((cmd, sudo, stdin))
        if cmd == detect.PROBE_CMD:
            return self.probe_code, self.probe
        if 'echo "EDT_ID=$ID"' in cmd:
            oid = re.search(r"ID=([0-9a-f]{16})", cmd).group(1)
            out = (
                self.guarded_out
                if self.guarded_out is not None
                else "EDT_ID={0}\nEDT_MODE=cp\nEDT_STEP 1 ok\n"
            )
            return self.guarded_code, out.format(oid)
        if "CheckpointDestroy" in cmd:  # build_confirm
            return 0, self.decision
        if (
            "echo EDT_REVERTING" in cmd
        ):  # build_revert_now: відкат іде на платі відокремлено
            self.status = self.after_revert
            return 0, self.revert_out
        if "echo pending" in cmd:  # build_status
            return self.status_code, self.status
        table = (
            ("/etc/hostname", "rpi-lab"),
            ("rfkill list", RFKILL),
            ("nmcli radio wifi", "enabled"),
            (" dev show", DEV_SHOW),
            ("AUTOCONNECT-PRIORITY", SAVED),
            ("dev wifi list", SCAN),
            ("bluetoothctl show", BT_SHOW),
            ("bluetoothctl info", BT_INFOS),
            ("pair ", "Pairing successful"),
            ("connect ", "Connection successful"),
            ("trust ", "Changing 11 trust succeeded"),
        )
        for key, out in table:
            if key in cmd:
                return 0, out
        return 0, ""

    def commands(self):
        return [c for c, _s, _i in self.calls]


class FakeNotifier:
    def __init__(self):
        self.messages = []

    def show_message(self, title, text, kind="info"):
        self.messages.append((title, text, kind))


def make_host(qapp):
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


def make_panel(qapp, runner=None, session=None):
    """Панель у підставному хості: inline-задачі, FakeRunner для поточної і «нової» SSH-сесії."""
    from ssh.network_panel import NetworkPanel

    host = make_host(qapp)
    panel = NetworkPanel(host)
    host.setCentralWidget(panel)
    host.resize(1200, 900)
    runner = runner or FakeRunner()
    session = session or runner
    panel.inline = True
    panel.runner_factory = lambda pw, root: runner.with_pw(pw)
    panel.session_factory = lambda pw, root: lambda: session
    panel._confirm = lambda title, text: True
    panel._toasts = []
    panel._toast = lambda ok, title, text: panel._toasts.append((ok, title, text))
    return host, panel, runner


def test_panel_disconnected_state(qapp):
    host, panel, _r = make_panel(qapp)
    assert panel.state == "disconnected"
    host.close()


def test_load_renders_wifi_bt_and_priority(qapp):
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    snap = panel.snap
    assert panel.state == "content"
    assert snap.hostname == "rpi-lab" and snap.radio_on and snap.caps.backend == "nm"
    assert all(not sudo for _c, sudo, _i in runner.calls), "читання стану — без sudo"
    assert panel.current_card.isVisibleTo(panel) and panel.cur_ssid.text() == "Home 5G"
    titles = [
        panel.ap_card.rows.itemAt(i).widget().title_label.text()
        for i in range(panel.ap_card.rows.count())
        if hasattr(panel.ap_card.rows.itemAt(i).widget(), "title_label")
    ]
    assert (
        "Кав'ярня ☕" in titles and "Office-Guest" in titles and "Home 5G" not in titles
    )
    assert (
        panel.badge_session.text().endswith("wlan0")
        or "wlan0" in panel.badge_session._text
    )
    # пріоритет: Home 5G (метрика 50) вище за Ethernet без метрики
    assert panel.priority_order()[0] == U2 and not panel.btn_order_apply.isEnabled()
    panel.preset_ethernet_first()
    assert panel.priority_order()[0] == U1 and panel.btn_order_apply.isEnabled()
    assert panel.bt_power.isChecked() and panel.bt_paired_card.rows.count() >= 2
    host.close()


def test_missing_tools_state(qapp):
    host, panel, _r = make_panel(qapp, FakeRunner(probe=PROBE_EMPTY))
    panel.refresh()
    assert panel.wifi_missing.isVisibleTo(panel.page_by_key["wifi"])
    assert not panel.wifi_body.isVisibleTo(panel.page_by_key["wifi"])
    assert "nmcli" in panel.wifi_missing.hint_label.text()
    assert "bluetoothctl" in panel.bt_missing.hint_label.text()
    host.close()


def test_load_failure_shows_error(qapp):
    host, panel, _r = make_panel(qapp)
    panel.runner_factory = lambda pw, root: (
        lambda cmd, sudo, stdin=None: (-1, "Помилка SSH: EOFError")
    )
    panel.refresh()
    assert panel.state == "error"
    assert "EOFError" in panel.error.hint_label.text()
    host.close()


def test_connect_over_session_wifi_is_guarded_and_kept(qapp):
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    runner.calls.clear()
    panel.connect_wifi("Кав'ярня ☕", WIFI_PW)
    flow = panel.flow
    assert flow is not None, "SSH іде через wlan0 → захищене застосування"
    guarded = [(c, s, i) for c, s, i in runner.calls if 'echo "EDT_ID=$ID"' in c]
    assert len(guarded) == 1
    cmd, sudo, stdin = guarded[0]
    assert sudo and WIFI_PW not in cmd and WIFI_PW in stdin
    assert "dev wifi connect" in cmd and "ifname wlan0" in cmd
    assert flow.dialog.step_check.state == "ok" and flow.seen_op
    assert 30 <= flow.left_s() <= 40, "відлік синхронізовано з left= плати"
    assert flow.dialog.keep_btn.isEnabled() and not flow.result, "без автопідтвердження"
    flow.keep()
    assert flow.result == "confirmed" and flow.dialog.done_
    assert any(
        t.startswith("Зміни застосовано") for t, _x, _k in host.notifier.messages
    )
    assert not any(WIFI_PW in line or SUDO_PW in line for line in host.logs)
    host.close()


def test_connect_direct_when_session_not_affected(qapp):
    host, panel, runner = make_panel(qapp, FakeRunner(probe=PROBE_ETH_SESSION))
    panel.refresh()
    runner.calls.clear()
    panel.connect_wifi("Кав'ярня ☕", WIFI_PW)
    assert panel.flow is None
    step = [(c, s, i) for c, s, i in runner.calls if "dev wifi connect" in c]
    assert (
        len(step) == 1
        and step[0][1]
        and WIFI_PW in step[0][2]
        and WIFI_PW not in step[0][0]
    )
    assert host.sudo_asked == 1
    host.close()


def test_saved_network_uses_connection_up(qapp):
    from ssh.network_panel import plan_wifi_connect

    host, panel, _r = make_panel(qapp)
    panel.refresh()
    action = plan_wifi_connect(panel.snap, "Office", None, ifname="wlan0")
    assert (
        action.steps == [nm.build_connection_up(U3)]
        and action.op.kind == "wifi_connect"
        and action.op.device == ""
    ), "con up може підняти профіль на будь-якому адаптері"
    host.close()


def test_guard_revert_and_countdown(qapp):
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    assert flow is not None and 0 < flow.left_s() <= flow.timeout_s
    flow.deadline = time.monotonic() - 1
    flow._on_tick()
    assert (
        not flow.dialog.keep_btn.isEnabled()
        and flow.dialog.step_decide.state == "running"
    )
    flow.revert()
    assert flow.result == "reverted", "EDT_REVERTING → опитування → reverted"
    assert any("EDT_REVERTING" in c and "EDT_ID" not in c for c in runner.commands())
    host.close()


def track_flows(panel):
    """Запам'ятовує кожен створений GuardFlow (після фіналу панель скидає panel.flow)."""
    from ssh.network_guard import GuardFlow

    flows = []
    orig = panel._run_guarded

    def spy(*args):
        orig(*args)
        flows.append(panel.window().findChildren(GuardFlow)[-1])

    panel._run_guarded = spy
    return flows


def test_guard_abort_and_lost_session(qapp):
    host, panel, _r = make_panel(
        qapp, FakeRunner(guarded_out="EDT_ID={0}\nEDT_ABORT nobackup\n")
    )
    panel.refresh()
    flows = track_flows(panel)
    panel.disconnect_wifi()
    assert flows[0].result == "aborted" and panel.flow is None
    assert safe.abort_message("nobackup") in flows[0].dialog.step_apply.detail.text()
    host.close()
    # обрив під час застосування: стан питаємо новим з'єднанням, плата каже «reverted»
    session = FakeRunner(status="reverted")
    lost = FakeRunner(guarded_out="", guarded_code=-1)
    host, panel, _r = make_panel(qapp, lost, session)
    panel.refresh()
    flows = track_flows(panel)
    panel.disconnect_wifi()
    assert flows[0].dialog.step_apply.state == "warn"
    assert flows[0].result == "reverted"
    host.close()


def test_new_session_failure_keeps_waiting(qapp):
    host, panel, runner = make_panel(qapp)
    down = {"on": True}

    def session():
        if down["on"]:
            raise OSError("no route")
        return runner

    panel.session_factory = lambda pw, root: session
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    assert flow.dialog.step_check.state == "fail" and not flow.result
    assert not flow.dialog.keep_btn.isEnabled(), (
        "без відліку від плати «Залишити» недоступне"
    )
    flow.keep()
    assert not flow.busy and flow.dialog.step_decide.state == "pending"
    down["on"] = False
    flow.check_session()
    assert flow.dialog.keep_btn.isEnabled()
    down["on"] = True
    flow.keep()
    assert (
        not flow.result
        and flow.dialog.step_decide.state == "fail"
        and flow.dialog.keep_btn.isEnabled()
    )
    host.close()


def test_wrong_sudo_password_clears_cache(qapp):
    host, panel, runner = make_panel(
        qapp, FakeRunner(probe=PROBE_ETH_SESSION, sudo_ok=False)
    )
    panel.refresh()
    panel.set_wifi_radio(True)
    assert host._sudo_pw_cache is None and panel._toasts and not panel._toasts[-1][0]
    assert not any("radio wifi on" in c for c in runner.commands())
    host.close()


def test_priority_apply_builds_metrics(qapp):
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    panel.preset_ethernet_first()
    panel.apply_priority()
    flow = panel.flow  # SSH-сесія — активне підключення wlan0 у списку → захищено
    assert flow is not None
    script = next(c for c in runner.commands() if 'echo "EDT_ID=$ID"' in c)
    assert "ipv4.route-metric 100" in script and U1 in script
    host.close()


def test_bluetooth_pair_and_forget_reboot_warning(qapp):
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    runner.calls.clear()
    panel.bt_pair("33:44:55:66:77:88", "MX Master 3")
    sent = [(c, s) for c, s, _i in runner.calls]
    assert (bt.build_pair("33:44:55:66:77:88"), False) in sent
    assert (bt.build_connect("33:44:55:66:77:88"), False) in sent
    asked = []
    panel._confirm = lambda title, text: asked.append(title) or False
    panel.forget(U3, "Office")
    assert asked, "забування мережі питає підтвердження"
    host.close()


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_renders_in_both_themes(qapp, theme_name):
    from core.app_settings import settings

    prev = settings.get("theme")
    settings.update(theme=theme_name)
    try:
        host, panel, _r = make_panel(qapp)
        panel.refresh()
        for key in ("wifi", "ethernet", "bluetooth", "hotspot"):
            panel.show_page(key)
            assert not host.grab().isNull()
        host.close()
    finally:
        settings.update(theme=prev)


def guarded_cmds(runner):
    return [c for c in runner.commands() if 'echo "EDT_ID=$ID"' in c]


@pytest.mark.parametrize(
    "probe_code,probe,why",
    [
        (-1, "", "Плата не відповідає"),
        (0, PROBE_WIFI_SESSION.replace("ssh=1\n", ""), "SSH-сесію"),
        (0, PROBE_WIFI_SESSION.replace("nm=1\n", "nm=0\n"), "Менеджер мережі"),
    ],
)
def test_bad_probe_runs_no_step(qapp, probe_code, probe, why):
    """Неповний/невдалий probe перед дією не трактується як «безпечно» — не виконується жоден крок."""
    host, panel, runner = make_panel(qapp)
    panel.refresh()
    runner.calls.clear()
    runner.probe_code, runner.probe = probe_code, probe
    panel.disconnect_wifi()
    assert panel.flow is None and not guarded_cmds(runner)
    assert not any("nmcli" in c for c in runner.commands() if c != detect.PROBE_CMD)
    assert panel._toasts and not panel._toasts[-1][0] and why in panel._toasts[-1][2]
    host.close()


def test_failed_or_unclear_polls_do_not_finalize(qapp):
    """Обрив, помилка sudo, порожній вивід — не фінал: блокування тримається, доки плата явно не відповість."""
    session = FakeRunner(status="")
    session.status_code = -1
    host, panel, runner = make_panel(qapp, session=session)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    assert not flow.result and flow.dialog.step_check.state == "fail"
    assert flow.dialog.ring.waiting and not flow.deadline, (
        "до першої відповіді плати — без числа"
    )
    session.status_code, session.status = 1, "sudo: a password is required\n"
    flow.check_session()
    assert not flow.result
    runner.calls.clear()
    panel.connect_wifi("Кав'ярня ☕", WIFI_PW)
    assert not guarded_cmds(runner) and panel._toasts[-1][1] == "Зачекайте"
    session.status_code, session.status = 0, "pending\nleft=wait\n"
    flow.check_session()
    assert flow.seen_op and flow.dialog.ring.waiting and not flow.result
    assert not flow.dialog.keep_btn.isEnabled(), (
        "кроки ще виконуються — підтверджувати рано"
    )
    session.status = "pending\nleft=20\n"
    flow.check_session()
    assert not flow.dialog.ring.waiting and 16 <= flow.left_s() <= 20
    session.status = "confirmed\n"
    flow.check_session()
    assert flow.result == "confirmed" and panel.flow is None
    host.close()


def test_decision_failure_and_reverting_are_not_final(qapp):
    session = FakeRunner()
    host, panel, _r = make_panel(qapp, session=session)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    session.decision = ""  # обрив під час підтвердження: невідомо, чи дійшло
    flow.keep()
    assert not flow.result and flow.dialog.step_decide.state == "fail"
    session.after_revert = "reverting"
    flow.revert()
    assert not flow.result and flow.reverting
    assert (
        not flow.dialog.keep_btn.isEnabled() and not flow.dialog.revert_btn.isEnabled()
    )
    session.status = "reverted\n"
    flow.check_session()
    assert flow.result == "reverted"
    host.close()


def test_unknown_op_after_apply_is_final(qapp):
    host, panel, _r = make_panel(qapp, session=FakeRunner(status="unknown\n"))
    panel.refresh()
    panel.disconnect_wifi()
    assert panel.flow is None, (
        "плата відповіла «операції немає» → фінал, блокування знято"
    )
    host.close()


def test_script_without_edt_id_is_aborted(qapp):
    """sudo заборонив sh / помилка оболонки: скрипт не стартував — «не застосовано», без відліку."""
    bad = FakeRunner(
        guarded_out="sudo: sorry, you are not allowed to run sh\n", guarded_code=1
    )
    host, panel, _r = make_panel(qapp, bad)
    panel.refresh()
    panel.disconnect_wifi()
    assert panel.flow is None
    assert any("not allowed" in text for _t, text, _k in host.notifier.messages)
    host.close()


def test_shutdown_detaches_pending_flow(qapp):
    host, panel, _r = make_panel(qapp)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    panel.shutdown()
    assert panel.flow is None and any("відкотить" in line for line in host.logs)
    before = len(host.notifier.messages)
    flow.keep()  # діалог лишається робочим, але панель більше не отримує зворотних викликів
    assert flow.result == "confirmed" and len(host.notifier.messages) == before
    host.close()


def test_wifi_radio_on_is_classified(qapp):
    host, panel, runner = make_panel(qapp, FakeRunner(probe=PROBE_ETH_SESSION))
    panel.refresh()
    runner.calls.clear()
    panel.set_wifi_radio(True)
    assert detect.PROBE_CMD in runner.commands(), (
        "вмикання Wi-Fi проходить через safe.risk"
    )
    assert any("radio wifi on" in c for c in runner.commands())
    host.close()


def test_revert_disabled_until_steps_finished(qapp):
    """Обрив під час застосування і плата ще без відліку: «Відкотити» недоступне (не паралельно з кроками)."""
    session = FakeRunner(status="pending\nleft=wait\n")
    lost = FakeRunner(guarded_out="", guarded_code=-1)
    host, panel, _r = make_panel(qapp, lost, session)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    assert (
        not flow.dialog.revert_btn.isEnabled() and not flow.dialog.keep_btn.isEnabled()
    )
    flow.revert()
    assert not flow.busy and not any("EDT_REVERTING" in c for c in session.commands())
    session.status = "pending\nleft=30\n"
    flow.check_session()
    assert flow.dialog.revert_btn.isEnabled() and flow.dialog.keep_btn.isEnabled()
    host.close()


def test_dead_watchdog_stops_ring_and_allows_manual_decision(qapp):
    session = FakeRunner(status="pending\nleft=wait\nwd=dead\n")
    lost = FakeRunner(guarded_out="", guarded_code=-1)
    host, panel, _r = make_panel(qapp, lost, session)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    assert flow.wd_dead and flow.dialog.ring.stopped and not flow.tick.isActive()
    assert flow.dialog.step_decide.state == "warn"
    assert "Сторож не працює" in flow.dialog.step_decide.detail.text()
    assert flow.dialog.keep_btn.isEnabled() and flow.dialog.revert_btn.isEnabled()
    flow.keep()
    assert flow.result == "confirmed"
    host.close()


def test_expired_resets_when_board_still_waits(qapp):
    host, panel, _r = make_panel(qapp)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    flow.deadline = time.monotonic() - 1
    flow._on_tick()
    assert flow.expired and not flow.dialog.keep_btn.isEnabled()
    flow.check_session()  # плата: pending, left=40
    assert not flow.expired and flow.dialog.keep_btn.isEnabled()
    assert flow.dialog.step_decide.state == "pending"
    host.close()


def test_countdown_anchored_to_request_time(qapp):
    """left= рахується від моменту запиту: повільна відповідь не «подовжує» відлік."""
    runner = FakeRunner()
    slow = {"s": 0.0}

    def session(cmd, sudo, stdin=None):
        time.sleep(slow["s"])
        return runner(cmd, sudo, stdin)

    session.commands = runner.commands
    host, panel, _r = make_panel(qapp, runner, session)
    panel.refresh()
    panel.disconnect_wifi()
    flow = panel.flow
    runner.status = "pending\nleft=20\n"
    slow["s"] = 1.2
    flow.check_session()
    assert flow.left_s() <= 17, "20 - запас 2 с - 1,2 с затримки відповіді"
    host.close()
