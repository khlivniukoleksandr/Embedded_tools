"""Перевірка зібраної програми на будь-якій ОС: --self-test (усі компоненти в збірці) + запуск вікна без дисплея
на кілька секунд (не впало). Використання: python packaging/smoke.py <шлях до виконуваного файлу>"""
import os
import subprocess
import sys
import tempfile
import time


def main():
    exe = os.path.abspath(sys.argv[1])
    home = tempfile.mkdtemp(prefix="edt_smoke_")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SSHFM_HOME=home, EDT_NO_UPDATE_CHECK="1",
               EDT_SELFTEST_OUT=os.path.join(home, "selftest.txt"))
    rc = subprocess.run([exe, "--self-test"], env=env, timeout=180).returncode
    with open(env["EDT_SELFTEST_OUT"], encoding="utf-8") as f:
        report = f.read()
    print(report)
    if rc != 0 or "ERR" in report:
        sys.exit(f"self-test не пройшов (код {rc})")

    p = subprocess.Popen([exe], env=env)
    deadline = time.time() + 12
    while time.time() < deadline and p.poll() is None:
        time.sleep(0.5)
    alive = p.poll() is None
    if alive:
        p.terminate()          # onefile-завантажувач передає SIGTERM програмі; kill() лишив би її сиротою
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(10)
    log = os.path.join(home, "crash.log")
    crash = open(log, encoding="utf-8", errors="replace").read() if os.path.exists(log) else ""
    if crash.strip():
        print("crash.log:\n" + crash)
    if not alive:
        sys.exit(f"програма завершилась сама з кодом {p.returncode}")
    if "Traceback" in crash:
        sys.exit("у crash.log є винятки")
    print("smoke OK: вікно працювало 12 с без помилок")


if __name__ == "__main__":
    main()
