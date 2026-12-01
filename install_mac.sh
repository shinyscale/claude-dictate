#!/bin/bash
# Installs Claude Dictate on this Mac. No admin password, no GUI installer:
# gets a self-contained Python (the system one's Tk is too old for the
# editor), makes a venv with it, and installs this app's dependencies into
# that venv. Safe to re-run; it reuses what is already there.
#
# It also builds a real "Claude Dictate" app in ~/Applications, with its
# own name and icon, so macOS's permission prompts and the Privacy &
# Security list name it "Claude Dictate" instead of "python3.12". That app
# is what you run day to day -- double-click it, no Terminal window. This
# install script itself still opens Terminal for a bit, because it has to
# download and install the Python runtime and packages first.
set -euo pipefail
cd "$(dirname "$0")"
CHECKOUT="$(pwd)"

# Where `pip install --user` puts console scripts varies by Python build
# (~/.local/bin on Linux and python.org macOS installers; the Mac's system
# Python instead uses ~/Library/Python/<ver>/bin). Add both.
export PATH="$HOME/.local/bin:$(python3 -m site --user-base)/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (a Python installer, no admin rights needed)..."
    python3 -m pip install --user uv
fi

echo "Getting Python 3.12 (the system Python's Tk is too old for the app)..."
uv python install 3.12

if [ ! -d venv ]; then
    echo "Creating the app's venv..."
    uv venv venv --python 3.12
fi

echo "Installing dependencies..."
# uv's venvs don't bundle pip; uv installs packages into one directly.
uv pip install --python venv/bin/python -r requirements.txt

echo "Building the Claude Dictate app..."
APP_DIR="$HOME/Applications/Claude Dictate.app"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Claude Dictate</string>
    <key>CFBundleDisplayName</key>
    <string>Claude Dictate</string>
    <key>CFBundleIdentifier</key>
    <string>com.zacharymandrews.claude-dictate</string>
    <key>CFBundleExecutable</key>
    <string>ClaudeDictate</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSUIElement</key>
    <true/>
    <key>LSMinimumSystemVersion</key>
    <string>11.0</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Claude Dictate turns your held-hotkey speech into text. It needs the microphone to hear you.</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

# The launcher is its own real process (not exec'd away) so macOS's
# Privacy & Security prompts and lists attribute the Microphone,
# Accessibility and Input Monitoring requests to "Claude Dictate" -- the
# app bundle that launched it -- not to the python3.12 binary it runs.
cat > "$APP_DIR/Contents/MacOS/ClaudeDictate" <<LAUNCHER
#!/bin/bash
"$CHECKOUT/venv/bin/python3.12" "$CHECKOUT/run.py"
LAUNCHER
chmod +x "$APP_DIR/Contents/MacOS/ClaudeDictate"

if command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1 \
        && [ -f assets/claude_dictate_mac.png ]; then
    ICONSET="$(mktemp -d)/ClaudeDictate.iconset"
    mkdir -p "$ICONSET"
    sips -z 16 16 assets/claude_dictate_mac.png --out "$ICONSET/icon_16x16.png" >/dev/null
    sips -z 32 32 assets/claude_dictate_mac.png --out "$ICONSET/icon_16x16@2x.png" >/dev/null
    sips -z 32 32 assets/claude_dictate_mac.png --out "$ICONSET/icon_32x32.png" >/dev/null
    sips -z 64 64 assets/claude_dictate_mac.png --out "$ICONSET/icon_32x32@2x.png" >/dev/null
    sips -z 128 128 assets/claude_dictate_mac.png --out "$ICONSET/icon_128x128.png" >/dev/null
    sips -z 256 256 assets/claude_dictate_mac.png --out "$ICONSET/icon_128x128@2x.png" >/dev/null
    sips -z 256 256 assets/claude_dictate_mac.png --out "$ICONSET/icon_256x256.png" >/dev/null
    sips -z 512 512 assets/claude_dictate_mac.png --out "$ICONSET/icon_256x256@2x.png" >/dev/null
    sips -z 512 512 assets/claude_dictate_mac.png --out "$ICONSET/icon_512x512.png" >/dev/null
    cp assets/claude_dictate_mac.png "$ICONSET/icon_512x512@2x.png"
    iconutil -c icns "$ICONSET" -o "$APP_DIR/Contents/Resources/AppIcon.icns"
    rm -rf "$(dirname "$ICONSET")"
else
    echo "WARN: couldn't build the app icon (sips/iconutil missing) -- the app will use a blank icon."
fi

echo ""
echo "Done. Claude Dictate is in ~/Applications as a real app."
echo ""
echo "One-time setup on this Mac:"
echo "  1. Open ~/Applications and double-click Claude Dictate."
echo "  2. macOS will ask for Microphone, Accessibility, and Input Monitoring"
echo "     permission -- say yes to all three. If a prompt doesn't appear,"
echo "     open System Settings > Privacy & Security, and under each of"
echo "     those three, click + and add Claude Dictate from ~/Applications."
echo "  3. Hold Option+Command anywhere, talk, let go -- it pastes what you said."
echo ""
echo "(You can still run ./run_mac.command instead, which keeps a Terminal"
echo " window open with the log -- useful if something isn't working.)"
