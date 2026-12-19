#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════
# DotGhostBoard — Start the packages on a clean Ubuntu 22.04
# The oldest Ubuntu LTS in standard support, as AppImageHub tests on: an X server
# and only the libraries every desktop has. Offline, with an empty profile, each
# package must open the DotGhostBoard window and keep running.
#
#   scripts/test_packages_clean.sh appimage DotGhostBoard-2.1.6-x86_64.AppImage
#   scripts/test_packages_clean.sh deb      dotghostboard_2.1.6_amd64.deb
# ═══════════════════════════════════════════════════════

set -euo pipefail

if [ "$#" -ne 2 ] || [[ "$1" != appimage && "$1" != deb ]]; then
    echo "usage: $0 appimage|deb FILE" >&2
    exit 2
fi

KIND="$1"
FILE="$(readlink -f "$2")"
[ -f "$FILE" ] || { echo "❌ $2 not found" >&2; exit 2; }

TOOL="$(command -v docker || command -v podman || true)"
[ -n "$TOOL" ] || { echo "❌ docker or podman is needed" >&2; exit 2; }

IMAGE="dotghostboard-clean-test:22.04"
"$TOOL" build -q -t "$IMAGE" - > /dev/null <<'DOCKERFILE'
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
        xvfb xauth x11-utils libgl1 libegl1 libfontconfig1 libglib2.0-0 libdbus-1-3 \
    > /dev/null
DOCKERFILE

# Runs inside the container: start the app, wait, then look for its window.
CHECK='
export LANG=C.UTF-8 HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/rt QT_QPA_PLATFORM=xcb
mkdir -p "$HOME" "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
xvfb-run -a -s "-screen 0 1280x800x24" bash -c "
  \"\$0\" > /tmp/app.log 2>&1 & pid=\$!
  sleep 20
  if ! kill -0 \$pid 2>/dev/null; then
    echo \"❌ exited within 20 s\"; cat /tmp/app.log; exit 1
  fi
  if ! xwininfo -root -tree | grep -q \"\\\"DotGhostBoard\\\"\"; then
    echo \"❌ no DotGhostBoard window\"; xwininfo -root -tree | head -40; cat /tmp/app.log
    kill \$pid; exit 1
  fi
  echo \"✅ DotGhostBoard window open after 20 s\"; kill \$pid
" "$APP"
'

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

case "$KIND" in
appimage)
    # The payload is what runs; the static runtime needs no libraries of its own.
    chmod +x "$FILE"
    (cd "$WORK" && "$FILE" --appimage-extract > /dev/null)
    "$TOOL" run --rm --init --network none \
        -v "$WORK/squashfs-root:/app:ro" -e APP=/app/AppRun \
        "$IMAGE" bash -c "$CHECK"
    ;;
deb)
    # Installing needs the network: apt must resolve the package's dependencies.
    cp "$FILE" "$WORK/app.deb"
    "$TOOL" run --rm --init -v "$WORK:/pkg:ro" -e APP=/usr/bin/dotghostboard "$IMAGE" bash -c "
        set -e
        apt-get update -qq && apt-get install -y -qq /pkg/app.deb > /dev/null
        echo '✅ installed with its dependencies'
        bash -c '$CHECK'
    "
    ;;
esac
