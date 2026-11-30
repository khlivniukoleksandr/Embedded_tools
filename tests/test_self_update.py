"""Оновлення в один клік: вид встановлення, вибір файлу, SHA-256, заміна файлу й теки."""
import hashlib
import io
import os
import subprocess
import sys
import tarfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import self_update as su  # noqa: E402

ASSETS = [{"name": n, "browser_download_url": f"https://x/{n}", "size": 10} for n in (
    "Dev_Toolkit-1.1.0-x86_64.AppImage", "dev-toolkit_1.1.0_amd64.deb", "dev-toolkit-1.1.0-linux-x86_64.tar.gz",
    "Dev-Toolkit-1.1.0-setup.exe", "dev-toolkit-1.1.0-windows-x64-portable.zip", "Dev-Toolkit-1.1.0-macos-arm64.dmg",
    "Dev-Toolkit-1.1.0-macos-x86_64.dmg", "SHA256SUMS")]


def test_install_kind(tmp_path):
    assert su.install_kind(frozen=False) == "source"
    assert su.install_kind({"APPIMAGE": "/a/x.AppImage"}, True, "/tmp/.mount_x/usr/lib/dev-toolkit/dev-toolkit",
                           "/tmp/.mount_x/usr/lib/dev-toolkit/_internal", "linux") == "appimage"
    assert su.install_kind({}, True, "/opt/dev-toolkit/dev-toolkit", "/opt/dev-toolkit/_internal", "linux") == "deb"
    d = tmp_path / "dev-toolkit"
    (d / "_internal").mkdir(parents=True)
    assert su.install_kind({}, True, str(d / "dev-toolkit"), str(d / "_internal"), "linux") == "onedir"
    assert su.install_kind({}, True, str(tmp_path / "dev-toolkit"), "/tmp/_MEI12345", "linux") == "onefile"
    (tmp_path / "unins000.exe").write_text("")
    assert su.install_kind({}, True, str(tmp_path / "dev-toolkit.exe"), "", "win32") == "win-installer"
    assert su.install_kind({}, True, str(tmp_path / "x" / "dev-toolkit.exe"), "", "win32") == "win-portable"
    assert su.install_kind({}, True, "/Applications/Dev Toolkit.app/Contents/MacOS/dev-toolkit", "", "darwin") == "macos"


def test_pick_asset():
    assert su.pick_asset(ASSETS, "appimage", "x86_64")["name"].endswith(".AppImage")
    assert su.pick_asset(ASSETS, "onefile", "x86_64")["name"].endswith(".AppImage")
    assert su.pick_asset(ASSETS, "deb", "x86_64")["name"].endswith("amd64.deb")
    assert su.pick_asset(ASSETS, "onedir", "x86_64")["name"].endswith(".tar.gz")
    assert su.pick_asset(ASSETS, "win-installer")["name"].endswith("setup.exe")
    assert su.pick_asset(ASSETS, "win-portable")["name"].endswith("portable.zip")
    assert "arm64" in su.pick_asset(ASSETS, "macos", "arm64")["name"]
    assert "x86_64" in su.pick_asset(ASSETS, "macos", "x86_64")["name"]
    assert su.pick_asset(ASSETS, "source") is None
    assert su.pick_asset([], "appimage") is None


def test_checksums():
    h = "ab" * 32
    assert su.parse_sums(f"{h}  release/a.deb\n{'cd' * 32} *b.zip\njunk") == {"a.deb": h, "b.zip": "cd" * 32}
    a = {"name": "a.deb", "digest": f"sha256:{h.upper()}"}
    assert su.expected_sha256(a, []) == h
    a = {"name": "dev-toolkit_1.1.0_amd64.deb"}
    assert su.expected_sha256(a, ASSETS, fetch=lambda url: f"{h}  dev-toolkit_1.1.0_amd64.deb\n") == h
    assert su.expected_sha256(a, ASSETS[:2]) == ""


class _Resp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_download_verifies(tmp_path):
    data = b"x" * 700000
    sha = hashlib.sha256(data).hexdigest()
    seen = []
    dest = str(tmp_path / "f.bin")
    su.download("u", dest, len(data), sha, progress=lambda g, t: seen.append(g), opener=lambda u: _Resp(data))
    assert open(dest, "rb").read() == data and seen[-1] == len(data)
    with pytest.raises(su.UpdateError):
        su.download("u", str(tmp_path / "g"), len(data), "0" * 64, opener=lambda u: _Resp(data))
    assert not os.path.exists(str(tmp_path / "g")) and not os.path.exists(str(tmp_path / "g.part"))
    with pytest.raises(su.UpdateError):
        su.download("u", str(tmp_path / "h"), 5, "", opener=lambda u: _Resp(data))
    with pytest.raises(su.UpdateError, match="cancelled"):
        su.download("u", str(tmp_path / "i"), 0, "", stopped=lambda: True, opener=lambda u: _Resp(data))


def test_apply_onefile_replaces_executable(tmp_path):
    target = tmp_path / "dev-toolkit"
    target.write_bytes(b"old")
    new = tmp_path / "new.AppImage"
    new.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02" + b"\0" * 100)
    how, cmd = su.apply("onefile", str(new), str(target), args=["--x"])
    assert how == "restart" and cmd == [str(target), "--x"]
    assert target.read_bytes().startswith(b"\x7fELF") and os.access(target, os.X_OK)
    bad = tmp_path / "bad"
    bad.write_bytes(b"<html>not found</html>")
    with pytest.raises(su.UpdateError):
        su.apply("onefile", str(bad), str(target))
    elf = tmp_path / "elf"
    elf.write_bytes(b"\x7fELF" + b"\0" * 20)           # ELF, але не AppImage
    with pytest.raises(su.UpdateError):
        su.apply("appimage", str(elf), str(target))


@pytest.mark.skipif(sys.platform == "win32", reason="sh-помічник")
def test_apply_onedir_script_copies_and_keeps_data(tmp_path, monkeypatch):
    monkeypatch.setattr(su, "updates_dir", lambda: str(tmp_path / "upd"))
    os.makedirs(tmp_path / "upd")
    app = tmp_path / "apps" / "dev-toolkit"
    (app / "_internal").mkdir(parents=True)
    (app / "dev-toolkit").write_text("#!/bin/sh\necho old\n")
    (app / "_internal" / "lib.so").write_text("old")
    (app / "ssh_sessions.json").write_text("{}")             # дані портативного режиму
    src = tmp_path / "build" / "dev-toolkit"
    (src / "_internal").mkdir(parents=True)
    (src / "dev-toolkit").write_text(f"#!/bin/sh\necho ran > {tmp_path}/ran.txt\n")
    os.chmod(src / "dev-toolkit", 0o755)
    (src / "_internal" / "lib.so").write_text("new")
    tgz = tmp_path / "dev-toolkit-1.1.0-linux-x86_64.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(src, arcname="dev-toolkit")
    dead = subprocess.Popen(["true"])
    dead.wait()
    how, cmd = su.apply("onedir", str(tgz), str(app), pid=dead.pid)
    assert how == "script" and cmd[0] == "/bin/sh"
    subprocess.run(cmd, timeout=30, check=True)
    for _ in range(50):
        if (tmp_path / "ran.txt").exists():
            break
        import time
        time.sleep(0.1)
    assert (app / "_internal" / "lib.so").read_text() == "new"
    assert (app / "ssh_sessions.json").read_text() == "{}"
    assert (tmp_path / "ran.txt").exists()
    assert not any(n.startswith(".dev-toolkit-new-") for n in os.listdir(app.parent))


def test_unsafe_archives_rejected(tmp_path):
    tgz = tmp_path / "evil.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        info = tarfile.TarInfo("../../escape.txt")
        info.size = 1
        t.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(su.UpdateError):
        su._safe_extract_tar(str(tgz), str(tmp_path / "out"))
    assert not (tmp_path.parent / "escape.txt").exists()


def test_final_command():
    assert su.final_command("script", ["/bin/sh", "s"]) == ["/bin/sh", "s"]
    if not sys.platform.startswith("win"):
        c = su.final_command("restart", ["/x/app", "--a"], pid=123)
        assert c[:2] == ["/bin/sh", "-c"] and c[3] == "123" and c[4:] == ["/x/app", "--a"]


def test_install_kind_keeps_given_path_on_windows_host(monkeypatch):
    """Переданий шлях не проганяється через realpath (на Windows «/opt/…» ставав «D:\\opt\\…» → 'onedir')."""
    monkeypatch.setattr(su.os.path, "realpath", lambda p: "D:\\" + p.strip("/").replace("/", "\\"))
    assert su.install_kind({}, True, "/opt/dev-toolkit/dev-toolkit", "/opt/dev-toolkit/_internal", "linux") == "deb"
