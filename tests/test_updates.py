import pytest

from core import desktop_entry, updates


@pytest.mark.parametrize("remote, local, newer", [
    ("v1.0.1", "1.0.0", True), ("1.1", "1.0.9", True), ("v2.0.0", "10.0.0", False), ("1.0.0", "1.0.0", False),
    ("v1.0.0-rc1", "0.9.9", True), ("nightly", "1.0.0", False), ("", "1.0.0", False),
])
def test_version_compare(remote, local, newer):
    assert updates.is_newer(remote, local) is newer


ASSETS = [{"name": n, "browser_download_url": f"https://x/{n}"} for n in (
    "Dev_Toolkit-1.1.0-x86_64.AppImage", "dev-toolkit_1.1.0_amd64.deb", "dev-toolkit-1.1.0-linux-x86_64.tar.gz",
    "Dev_Toolkit-1.1.0-windows-x64-setup.exe", "dev-toolkit-1.1.0-windows-x64-portable.zip",
    "Dev_Toolkit-1.1.0-macos-arm64.dmg")]


@pytest.mark.parametrize("plat, machine, expect", [
    ("linux", "x86_64", "dev-toolkit_1.1.0_amd64.deb"),
    ("win32", "AMD64", "Dev_Toolkit-1.1.0-windows-x64-setup.exe"),
    ("darwin", "arm64", "Dev_Toolkit-1.1.0-macos-arm64.dmg"),
])
def test_asset_for_platform(plat, machine, expect):
    assert updates.asset_for_platform(ASSETS, plat, machine)[0] == expect


def test_update_checker_signals(qapp, monkeypatch):
    from conftest import pump
    monkeypatch.setattr(updates, "fetch_latest", lambda timeout=8: {
        "tag_name": "v99.0.0", "html_url": "https://example/r", "assets": ASSETS, "body": "notes"})
    got = []
    c = updates.UpdateChecker()
    c.found.connect(lambda *a: got.append(a))
    c.start()
    c.wait(5000)
    pump(0.1)
    assert got and got[0][0] == "99.0.0"


def test_desktop_entry_roundtrip(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    path = desktop_entry.install()
    text = open(path, encoding="utf-8").read()
    assert "Exec=" in text and "Icon=" in text and desktop_entry.installed()
    icon = text.split("Icon=", 1)[1].splitlines()[0]
    assert (tmp_path / icon).exists() if not icon.startswith("/") else __import__("os").path.exists(icon)
    desktop_entry.uninstall()
    assert not desktop_entry.installed()


NIGHTLY = {"tag_name": "nightly", "name": "Nightly (5bb98b1)", "prerelease": True,
           "body": "Автоматична збірка останнього коміту в main: 5bb98b1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.",
           "published_at": "2026-11-29T12:00:00Z", "html_url": "https://example/n", "assets": ASSETS}


def test_nightly_is_newer():
    assert updates.nightly_commit(NIGHTLY).startswith("5bb98b1")
    old_build = {"commit": "dca1852" + "0" * 33, "time": 1795000000}         # раніше за публікацію
    assert updates.nightly_is_newer(NIGHTLY, old_build)
    assert not updates.nightly_is_newer(NIGHTLY, {"commit": "5bb98b1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "time": 1})
    assert not updates.nightly_is_newer(NIGHTLY, {"commit": "ffff", "time": 1900000000})  # своя збірка новіша
    assert updates.nightly_is_newer(NIGHTLY, {})                              # невідомо — пропонуємо
    assert not updates.nightly_is_newer({"name": "Nightly"}, {})


def _run_checker(monkeypatch, latest, nightly, info, nightly_setting=False):
    from conftest import pump
    monkeypatch.setattr(updates, "fetch_latest", lambda timeout=8: latest)
    monkeypatch.setattr(updates, "fetch_nightly", lambda timeout=8: nightly)
    monkeypatch.setattr(updates, "build_info", lambda: info)
    found, msgs = [], []
    c = updates.UpdateChecker(nightly=nightly_setting)
    c.found.connect(lambda *a: found.append(a))
    c.checked.connect(msgs.append)
    c.start()
    c.wait(5000)
    pump(0.1)
    return found, msgs


def test_checker_falls_back_to_nightly_when_no_stable(qapp, monkeypatch):
    found, _ = _run_checker(monkeypatch, None, NIGHTLY, {"commit": "dca1852", "time": 1795000000})
    assert found and found[0][0] == "nightly 5bb98b1" and found[0][1] == "https://example/n"
    found, msgs = _run_checker(monkeypatch, None, NIGHTLY, {"commit": "5bb98b1", "time": 1795000000})
    assert not found and msgs and "404" not in msgs[0]
    found, msgs = _run_checker(monkeypatch, None, None, {})
    assert not found and msgs


def test_checker_stable_channel_ignores_nightly(qapp, monkeypatch):
    stable = {"tag_name": "v1.0.0", "html_url": "x", "assets": ASSETS}
    found, msgs = _run_checker(monkeypatch, stable, NIGHTLY, {"commit": "dca1852", "time": 1})
    assert not found and msgs
    found, _ = _run_checker(monkeypatch, stable, NIGHTLY, {"commit": "dca1852", "time": 1}, nightly_setting=True)
    assert found and found[0][0].startswith("nightly")
