#!/bin/sh
# Install the buddy as a background service that starts at login and restarts if it stops.
# The service file is written with this machine's paths, so it is not kept in git.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.buddy.daemon.plist"
UV="$(command -v uv)" || { echo "uv not found. Install it from https://docs.astral.sh/uv/ first."; exit 1; }
CLAUDE="$(command -v claude)" || { echo "claude not found. Install the Claude Code CLI and sign in first."; exit 1; }
CLAUDE_DIR="$(dirname "$CLAUDE")"
[ -f "$DIR/config.json" ] || { echo "config.json not found. Copy config.example.json and fill it in first."; exit 1; }
mkdir -p "$DIR/state" "$HOME/Library/LaunchAgents"
sed -e "s|{{DIR}}|$DIR|g" -e "s|{{UV}}|$UV|g" -e "s|{{PATH}}|$CLAUDE_DIR:$(dirname "$UV"):/usr/bin:/bin|g" \
    "$DIR/com.buddy.daemon.plist.template" > "$PLIST"
launchctl bootout "gui/$(id -u)/com.buddy.daemon" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Log: $DIR/state/daemon.log"
echo "Stop it with: launchctl bootout gui/$(id -u)/com.buddy.daemon"
