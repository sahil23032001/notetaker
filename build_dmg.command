#!/bin/bash
# Double-click on your Mac to build Notetaker.app and Notetaker.dmg (takes 2–4 minutes).
set -e
cd "$(dirname "$0")"
pause() { [ -z "$CI" ] && read -p "Press Enter to close" || true; }
trap 'echo ""; echo "❌ Build stopped. Scroll up for the error."; pause' ERR

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is needed once to build the app."
  echo "Install it from https://www.python.org/downloads/macos/ and run this again."
  pause; exit 1
fi

echo "① Getting build tools…"
python3 -m venv .build-venv
./.build-venv/bin/pip install -q --upgrade pip
./.build-venv/bin/pip install -q -r requirements.txt pyinstaller

echo "② Making the app icon…"
rm -rf build dist assets/icon.iconset
mkdir -p assets/icon.iconset
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out assets/icon.iconset/icon_${s}x${s}.png >/dev/null
  d=$((s*2)); sips -z $d $d assets/icon.png --out assets/icon.iconset/icon_${s}x${s}@2x.png >/dev/null
done
iconutil -c icns assets/icon.iconset -o assets/Notetaker.icns
rm -rf assets/icon.iconset

echo "③ Building Notetaker.app…"
./.build-venv/bin/pyinstaller --noconfirm --clean --log-level WARN notetaker.spec
codesign --force --deep --sign - dist/Notetaker.app

echo "④ Packing Notetaker.dmg…"
mkdir -p build/dmg
cp -R dist/Notetaker.app build/dmg/
ln -s /Applications build/dmg/Applications
rm -f Notetaker.dmg
hdiutil create -volname "Notetaker" -srcfolder build/dmg -ov -format UDZO Notetaker.dmg >/dev/null

# Carry over keys you already put in config.env (so the app doesn't ask again)
SUP="$HOME/Library/Application Support/Notetaker"
if [ -z "$CI" ] && [ ! -f "$SUP/config.env" ] && grep -qE '^(GROQ|GEMINI)_API_KEY=.+' config.env 2>/dev/null; then
  mkdir -p "$SUP"; cp config.env "$SUP/config.env"; chmod 600 "$SUP/config.env"
  echo "   Copied your keys into the app's settings."
fi

echo ""
echo "✅ Done: Notetaker.dmg"
echo "   Open it and drag Notetaker into Applications."
[ -z "$CI" ] && open -R Notetaker.dmg
pause
