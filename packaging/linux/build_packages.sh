#!/usr/bin/env bash
# Linux-пакети з папки dist/dev-toolkit (збірка з EDT_ONEDIR=1): AppImage, .deb і .tar.gz.
# Використання: packaging/linux/build_packages.sh <версія> <папка для результатів>
set -euo pipefail
VERSION="$1"; OUT="$2"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DIST="${DIST:-$ROOT/dist/dev-toolkit}"
ARCH="$(uname -m)"; DEBARCH="$(dpkg --print-architecture)"
mkdir -p "$OUT"
WORK="$(mktemp -d)"

# Qt xcb-плагіну потрібна libxcb-cursor, якої немає на багатьох системах «з коробки» — кладемо поруч
for lib in libxcb-cursor.so.0; do
  src="$(ldconfig -p | awk -v l="$lib" '$1==l {print $NF; exit}')"
  [ -n "$src" ] && cp -L "$src" "$DIST/_internal/" || echo "попередження: $lib не знайдено"
done

# ---------- tar.gz ----------
tar -C "$(dirname "$DIST")" -czf "$OUT/dev-toolkit-$VERSION-linux-$ARCH.tar.gz" dev-toolkit

# ---------- AppImage (SKIP_APPIMAGE=1 — пропустити: потрібне завантаження appimagetool) ----------
if [ "${SKIP_APPIMAGE:-0}" != "1" ]; then
APPDIR="$WORK/AppDir"
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$DIST" "$APPDIR/usr/lib/dev-toolkit"
cp "$ROOT/packaging/linux/dev-toolkit.desktop" "$APPDIR/dev-toolkit.desktop"
cp "$ROOT/packaging/linux/dev-toolkit.desktop" "$APPDIR/usr/share/applications/"
cp "$ROOT/packaging/icons/app_256.png" "$APPDIR/dev-toolkit.png"
cp "$ROOT/packaging/icons/app_256.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/dev-toolkit.png"
cat > "$APPDIR/AppRun" <<'RUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/lib/dev-toolkit/dev-toolkit" "$@"
RUN
chmod +x "$APPDIR/AppRun"
TOOL="$WORK/appimagetool"
curl -fsSL -o "$TOOL" "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage"
chmod +x "$TOOL"
APPIMAGE_EXTRACT_AND_RUN=1 ARCH="$ARCH" "$TOOL" --no-appstream "$APPDIR" "$OUT/Dev_Toolkit-$VERSION-$ARCH.AppImage"
fi

# ---------- .deb ----------
PKG="$WORK/deb"
mkdir -p "$PKG/DEBIAN" "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/share/applications"
cp -a "$DIST" "$PKG/opt/dev-toolkit"
ln -s /opt/dev-toolkit/dev-toolkit "$PKG/usr/bin/dev-toolkit"
cp "$ROOT/packaging/linux/dev-toolkit.desktop" "$PKG/usr/share/applications/"
for sz in 16 32 48 64 128 256 512; do
  d="$PKG/usr/share/icons/hicolor/${sz}x${sz}/apps"; mkdir -p "$d"
  cp "$ROOT/packaging/icons/app_$sz.png" "$d/dev-toolkit.png"
done
SIZE_KB="$(du -sk "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<CTL
Package: dev-toolkit
Version: $VERSION
Section: electronics
Priority: optional
Architecture: $DEBARCH
Installed-Size: $SIZE_KB
Depends: libegl1, libxkbcommon-x11-0, libfontconfig1, libdbus-1-3, libva2, libva-drm2, libpulse0
Recommends: libxcb-cursor0, avrdude, flashrom, sigrok-cli, openocd
Maintainer: Embedded Dev Toolkit <noreply@github.com>
Homepage: https://github.com/khlivniukoleksandr/Embedded_tools
Description: Embedded development workbench in one window
 Serial monitor with protocol decoders and crash symbolization, ESP32/STM32/RP2040/AVR/nRF flashing,
 SWD debugging (RTT, SVD registers, live variables), I2C/SPI adapters, logic analyzer,
 MQTT broker/client, BLE scanner, build runner and engineering calculators.
CTL
cat > "$PKG/DEBIAN/postinst" <<'PI'
#!/bin/sh
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q /usr/share/icons/hicolor || true
exit 0
PI
chmod 755 "$PKG/DEBIAN/postinst"
fakeroot dpkg-deb --build "$PKG" "$OUT/dev-toolkit_${VERSION}_${DEBARCH}.deb" 2>/dev/null \
  || dpkg-deb --root-owner-group --build "$PKG" "$OUT/dev-toolkit_${VERSION}_${DEBARCH}.deb"
rm -rf "$WORK"
ls -la "$OUT"
