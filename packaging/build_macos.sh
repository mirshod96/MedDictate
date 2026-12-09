#!/usr/bin/env bash
# Сборка MedDictate для macOS (Apple Silicon): .app → подпись → DMG → (опционально) нотаризация.
#
#   ./packaging/build_macos.sh
#
# Необязательные переменные окружения:
#   MACOS_SIGN_IDENTITY="Developer ID Application: Имя (TEAMID)"   — подпись Developer ID
#   NOTARY_PROFILE="meddictate-notary"                              — профиль `xcrun notarytool store-credentials`
# Без них приложение подписывается ad-hoc: оно запускается на этом Mac,
# а на других — через правый клик → «Открыть» (Gatekeeper).
set -euo pipefail
cd "$(dirname "$0")/.."

ARCH="$(uname -m)"
[ "$ARCH" = "arm64" ] || echo "⚠ Сборка на $ARCH: движок MLX доступен только на Apple Silicon (будет faster-whisper)."
PY="${PYTHON:-python3}"
VERSION="$("$PY" -c 'import re;print(re.search(r"__version__ = \"([^\"]+)\"", open("dictation/__init__.py", encoding="utf-8").read()).group(1))')"
echo "== MedDictate $VERSION ($ARCH)"

if ! command -v brew >/dev/null; then echo "Нужен Homebrew: https://brew.sh"; exit 1; fi
brew list portaudio >/dev/null 2>&1 || brew install portaudio
brew list ffmpeg >/dev/null 2>&1 || brew install ffmpeg

"$PY" -m venv .venv-build
source .venv-build/bin/activate
pip install -q --upgrade pip wheel
pip install -q -r requirements.txt pyinstaller

python packaging/make_icons.py
pyinstaller --noconfirm --clean packaging/meddictate.spec

APP="dist/MedDictate.app"
ENT="packaging/macos/entitlements.plist"

echo "== Подпись"
if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
  # изнутри наружу: сначала все Mach-O внутри бандла, затем сам бандл
  find "$APP/Contents" -type f \( -name "*.dylib" -o -name "*.so" -o -perm -111 \) -print0 |
    xargs -0 -I{} codesign --force --timestamp --options runtime --entitlements "$ENT" \
      --sign "$MACOS_SIGN_IDENTITY" "{}" 2>/dev/null || true
  codesign --force --timestamp --options runtime --entitlements "$ENT" --sign "$MACOS_SIGN_IDENTITY" "$APP"
else
  codesign --force --deep --entitlements "$ENT" --sign - "$APP"
fi
codesign --verify --deep --strict "$APP" && echo "подпись OK"

echo "== Самопроверка сборки"
"$APP/Contents/MacOS/MedDictate" --self-test --out dist/selftest-macos.json || {
  echo "✗ Самопроверка не пройдена — см. dist/selftest-macos.json"; exit 1; }

echo "== DMG"
STAGE="dist/dmg"
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="dist/MedDictate-$VERSION-macOS-$ARCH.dmg"
rm -f "$DMG"
hdiutil create -volname "MedDictate $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
  codesign --force --timestamp --sign "$MACOS_SIGN_IDENTITY" "$DMG"
fi

if [ -n "${NOTARY_PROFILE:-}" ] && [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
  echo "== Нотаризация"
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
fi

echo "✅ Готово: $DMG"
