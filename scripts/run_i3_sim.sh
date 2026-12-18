#!/bin/bash
set -e

# Silence Linux GTK / AT-SPI accessibility spam in virtual X11 server
export NO_AT_BRIDGE=1
export GTK_A11Y=none

# Clean up stale locks for :2 if any
rm -f /tmp/.X2-lock /tmp/.X11-unix/X2

echo "🚀 [1/3] Starting Xephyr simulator on :2..."
Xephyr -br -ac -noreset -resizeable -screen 1280x800 :2 >/dev/null 2>&1 &
XEPHYR_PID=$!

sleep 1.5

echo "🖥️ [2/3] Starting i3 window manager inside :2..."
DISPLAY=:2 i3 >/dev/null 2>&1 &
I3_PID=$!

sleep 1

# Use isolated profile so it never conflicts with the host background daemon
export DOTGHOST_HOME="/tmp/dotghost_i3_sim"
mkdir -p "$DOTGHOST_HOME"

echo "💻 Launching terminal inside i3 for testing..."
DISPLAY=:2 qterminal >/dev/null 2>&1 &
QTERM_PID=$!

trap "echo '🧹 Cleaning up...'; kill $QTERM_PID $I3_PID $XEPHYR_PID 2>/dev/null || true; rm -f /tmp/.X2-lock /tmp/.X11-unix/X2" EXIT INT TERM

echo "👻 [3/3] Starting DotGhostBoard inside i3 on :2..."
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

DISPLAY=:2 python3 main.py
