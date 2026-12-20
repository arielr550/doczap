#!/bin/sh
# Install or update Kerf on macOS:
#
#   curl -fsSL https://raw.githubusercontent.com/arielr550/kerf/main/install.sh | sh
#
# Downloads the latest release into /Applications (or ~/Applications when
# /Applications is not writable).

set -eu

REPO=arielr550/kerf
# Honor existing overrides so older scripts still target the intended folder and archive.
KERF_APPS_DIR=${KERF_APPS_DIR:-${DOCZAP_APPS_DIR:-}}
KERF_ZIP_URL=${KERF_ZIP_URL:-${DOCZAP_ZIP_URL:-}}
ZIP_URL=${KERF_ZIP_URL:-https://github.com/$REPO/releases/latest/download/Kerf-macos-arm64.zip}

if [ "$(uname -s)" != Darwin ]; then
    echo "This installer is for macOS. For Windows, download Kerf-windows-x64.zip from"
    echo "https://github.com/$REPO/releases/latest"
    exit 1
fi
if [ "$(uname -m)" != arm64 ]; then
    echo "Kerf is built for Macs with Apple silicon only, for now."
    exit 1
fi

if [ -n "${KERF_APPS_DIR:-}" ]; then
    APPS_DIR=$KERF_APPS_DIR
elif [ -w /Applications ]; then
    APPS_DIR=/Applications
else
    APPS_DIR=$HOME/Applications
fi
mkdir -p "$APPS_DIR"
APP=$APPS_DIR/Kerf.app
PREVIOUS=$APP
# Keep the original bundle identifier across the rename.
is_kerf() {
    [ "$(plutil -extract CFBundleIdentifier raw -o - "$1/Contents/Info.plist" 2>/dev/null)" = io.github.arielr550.doczap ]
}

if [ -L "$APP" ] || { [ -e "$APP" ] && [ ! -d "$APP" ]; }; then
    echo "Cannot install: $APP is a symlink or is not an app directory." >&2
    exit 1
fi

# Serialize installers so an update cannot move another update's app or backup.
# Share the lock with earlier installers during the migration.
LOCK_DIR=$APPS_DIR/.doczap-install.lock
if ! mkdir "$LOCK_DIR"; then
    echo "Another install may be running. If it stopped, remove $LOCK_DIR and retry." >&2
    exit 1
fi
STAGE_DIR=
INSTALLED=0
cleanup() {
    status=$?
    trap - EXIT HUP INT TERM
    if [ -n "$STAGE_DIR" ]; then
        if [ -d "$STAGE_DIR/previous.app" ] && [ "$INSTALLED" -eq 0 ]; then
            if [ ! -e "$PREVIOUS" ] && [ ! -L "$PREVIOUS" ] && mv "$STAGE_DIR/previous.app" "$PREVIOUS"; then
                echo "Restored $PREVIOUS." >&2
            else
                # A failed restore must not turn into deletion of the backup.
                echo "The previous app is saved at $STAGE_DIR/previous.app. Restore it manually." >&2
                STAGE_DIR=
                status=1
            fi
        fi
        if [ -n "$STAGE_DIR" ]; then
            rm -rf "$STAGE_DIR"
        fi
    fi
    rmdir "$LOCK_DIR" || status=1
    exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Stage on the destination filesystem so the final moves are renames, not copies.
STAGE_DIR=$(mktemp -d "$APPS_DIR/.kerf-install.XXXXXX")
echo "Downloading Kerf…"
curl -fsSL -o "$STAGE_DIR/Kerf.zip" "$ZIP_URL"
ditto -x -k "$STAGE_DIR/Kerf.zip" "$STAGE_DIR"
NEW_APP=$STAGE_DIR/Kerf.app
if [ -L "$NEW_APP" ] || [ ! -d "$NEW_APP" ] ||
    [ ! -f "$NEW_APP/Contents/Info.plist" ] ||
    [ ! -f "$NEW_APP/Contents/MacOS/Kerf" ] ||
    [ ! -x "$NEW_APP/Contents/MacOS/Kerf" ]; then
    echo "The download does not contain a complete Kerf.app bundle." >&2
    exit 1
fi
plutil -lint "$NEW_APP/Contents/Info.plist"
if [ "$(plutil -extract CFBundleExecutable raw -o - "$NEW_APP/Contents/Info.plist")" != Kerf ]; then
    echo "The downloaded app has an unexpected executable." >&2
    exit 1
fi
if ! is_kerf "$NEW_APP"; then
    echo "The downloaded app has an unexpected bundle identifier." >&2
    exit 1
fi
codesign --verify --deep --strict "$NEW_APP"

# Recheck after download and validation, before touching an existing installation.
if [ -L "$APP" ] || { [ -e "$APP" ] && [ ! -d "$APP" ]; }; then
    echo "Cannot replace: $APP is a symlink or is not an app directory." >&2
    exit 1
fi
# Migrate a genuine DocZap installation only when Kerf is absent.
LEGACY=$APPS_DIR/DocZap.app
if [ ! -d "$APP" ] && [ ! -L "$LEGACY" ] && [ -d "$LEGACY" ] && is_kerf "$LEGACY"; then
    PREVIOUS=$LEGACY
fi
if [ -d "$PREVIOUS" ]; then
    if ! is_kerf "$PREVIOUS"; then
        echo "Cannot replace $PREVIOUS because it belongs to another app." >&2
        exit 1
    fi
    echo "Replacing $PREVIOUS"
    mv "$PREVIOUS" "$STAGE_DIR/previous.app"
fi
mv "$NEW_APP" "$APP"
INSTALLED=1
echo "Installed $APP"

if [ ! -d /Applications/LibreOffice.app ] && [ ! -d "$HOME/Applications/LibreOffice.app" ]; then
    echo
    echo "Only DOCX conversion needs LibreOffice. Install it with"
    echo "  brew install --cask libreoffice"
    echo "or from https://www.libreoffice.org/download/"
fi
