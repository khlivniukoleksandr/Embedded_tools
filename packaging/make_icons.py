"""Згенерувати іконки застосунку для пакування: packaging/icons/app.png (512), app.ico (Windows), app.icns (macOS),
і PNG-набір для hicolor (Linux). Запуск: python packaging/make_icons.py (потрібен Pillow для .ico/.icns)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.appicon import app_pixmap  # noqa: E402

OUT = os.path.join(ROOT, "packaging", "icons")


def main():
    app = QApplication.instance() or QApplication([])  # noqa: F841 — має жити до кінця
    os.makedirs(OUT, exist_ok=True)
    for sz in (16, 32, 48, 64, 128, 256, 512, 1024):
        app_pixmap(sz).save(os.path.join(OUT, f"app_{sz}.png"))
    app_pixmap(512).save(os.path.join(OUT, "app.png"))
    try:
        from PIL import Image
    except ImportError:
        print("Pillow не встановлено — .ico/.icns не створено (pip install pillow)")
        return
    big = Image.open(os.path.join(OUT, "app_1024.png"))
    big.save(os.path.join(OUT, "app.ico"), sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    big.save(os.path.join(OUT, "app.icns"))
    print("іконки:", sorted(os.listdir(OUT)))


if __name__ == "__main__":
    main()
