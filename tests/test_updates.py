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
