#!/usr/bin/env bash
# macOS: dist/Dev Toolkit.app → .dmg з ярликом на «Програми». Підпису немає: перший запуск — ПКМ → «Відкрити».
set -euo pipefail
VERSION="$1"; OUT="$2"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ARCH="$(uname -m)"
mkdir -p "$OUT"
STAGE="$(mktemp -d)"
cp -R "$ROOT/dist/Dev Toolkit.app" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
# ad-hoc підпис: без нього на Apple Silicon застосунок може не запуститися взагалі
codesign --force --deep --sign - "$STAGE/Dev Toolkit.app" || true
hdiutil create -volname "Embedded Dev Toolkit" -srcfolder "$STAGE" -ov -format UDZO \
  "$OUT/Dev_Toolkit-$VERSION-macos-$ARCH.dmg"
rm -rf "$STAGE"
ls -la "$OUT"
