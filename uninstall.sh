#!/usr/bin/env bash
#
# One-step uninstaller. Removes everything install.sh created and returns the
# touchscreen to stock behaviour immediately -- no reboot needed.
#
#   ./uninstall.sh
#
set -euo pipefail

APP_NAME="steamos-touch-gestures"
INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP_NAME"
LAUNCHER="$HOME/.local/bin/$APP_NAME"
UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$APP_NAME.service"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/$APP_NAME.conf"
UDEV_RULE="/etc/udev/rules.d/60-$APP_NAME.rules"
MODULES_CONF="/etc/modules-load.d/$APP_NAME-uinput.conf"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m==>\033[0m %s\n' "$*"; }

[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user, not as root." >&2; exit 1; }

say "Stopping the service"
# Stopping releases the kernel grab on the touchscreen, so normal touch input
# is restored the moment this returns.
systemctl --user stop "$APP_NAME.service" 2>/dev/null || true
systemctl --user disable "$APP_NAME.service" 2>/dev/null || true

say "Removing user files"
rm -f "$UNIT" "$LAUNCHER" "$CONFIG"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/$APP_NAME.desktop"
DESKTOP_HOME="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESKTOP_HOME" ] || DESKTOP_HOME="$HOME/Desktop"
rm -f "$DESKTOP_HOME/$APP_NAME.desktop"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/$APP_NAME.svg"
rm -rf "$INSTALL_DIR"

# Drop the PATH line the installer may have appended (marker + the line after).
if [ -f "$HOME/.bashrc" ] && grep -qF "# added by $APP_NAME" "$HOME/.bashrc" 2>/dev/null; then
    sed -i "/# added by $APP_NAME/,+1d" "$HOME/.bashrc"
fi

systemctl --user daemon-reload 2>/dev/null || true
systemctl --user reset-failed "$APP_NAME.service" 2>/dev/null || true

if [ -f "$UDEV_RULE" ] || [ -f "$MODULES_CONF" ]; then
    say "Removing system files (sudo required)"
    if sudo -v; then
        sudo rm -f "$UDEV_RULE" "$MODULES_CONF"
        sudo udevadm control --reload-rules 2>/dev/null || true
    else
        warn "sudo unavailable; leaving $UDEV_RULE and $MODULES_CONF in place."
        warn "They are inert without the daemon, but you can delete them later."
    fi
fi

# The 'input' group membership is deliberately left alone: it is a stock group
# on SteamOS, other software may rely on it, and removing it is not needed to
# fully disable this tool.

cat <<EOF

$(say "Done. The touchscreen is back to stock behaviour.")

  Removed: $INSTALL_DIR
           $LAUNCHER
           $UNIT
           $CONFIG
           $UDEV_RULE
           $MODULES_CONF
EOF
