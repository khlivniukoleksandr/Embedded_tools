"""Версія застосунку і репозиторій для перевірки оновлень. Реліз: змінити VERSION, закомітити, створити тег vVERSION.

build_info(): коміт і час збірки — щоб порівнювати з nightly-релізом. У бінарнику їх записує main.spec
(build_info.json), у запуску з вихідних кодів — береться з git."""
import json
import os
import subprocess
import sys

VERSION = "1.0.0"
REPO = "khlivniukoleksandr/Embedded_tools"
APP_ID = "io.github.khlivniukoleksandr.devtoolkit"
BUILD_INFO_NAME = "build_info.json"

_info = None


def _from_git():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%H %ct"], cwd=here, capture_output=True, text=True,
                             timeout=3).stdout.split()
        return {"commit": out[0], "time": int(out[1])} if len(out) == 2 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def build_info():
    """{'commit': sha, 'time': unix-час} або {} якщо невідомо."""
    global _info
    if _info is None:
        base = getattr(sys, "_MEIPASS", None)
        if base:
            try:
                with open(os.path.join(base, BUILD_INFO_NAME), encoding="utf-8") as f:
                    _info = json.load(f)
            except (OSError, ValueError):
                _info = {}
        else:
            _info = _from_git()
    return _info


def version_label():
    c = build_info().get("commit", "")
    return f"{VERSION} ({c[:7]})" if c else VERSION
