#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════
# DotGhostBoard — glibc compatibility check
# Fails when any ELF file under DIR needs a glibc symbol version newer than MAX,
# which means the package will not start on systems with an older glibc.
#
#   scripts/check_glibc.sh dist/dotghostboard-app 2.35   # Ubuntu 22.04
# ═══════════════════════════════════════════════════════

set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "usage: $0 DIR MAX_GLIBC_VERSION" >&2
    exit 2
fi

DIR="${1%/}"
MAX="$2"

command -v objdump >/dev/null || { echo "❌ objdump not found (install binutils)" >&2; exit 2; }

report=""
while IFS= read -r -d '' f; do
    # Only ELF files: executables and shared libraries
    [ "$(head -c 4 "$f" | od -An -c | tr -d ' \n')" = '177ELF' ] || continue
    newest=$( (objdump -T "$f" 2>/dev/null || true) \
        | grep -oE 'GLIBC_[0-9]+\.[0-9]+(\.[0-9]+)?' | sed 's/^GLIBC_//' | sort -uV | tail -1 || true)
    [ -n "$newest" ] && report+="${newest} ${f#"$DIR"/}"$'\n'
done < <(find "$DIR" -type f -print0)

if [ -z "$report" ]; then
    echo "❌ No ELF files with glibc symbols found under $DIR" >&2
    exit 1
fi

newest=$(printf '%s' "$report" | awk '{print $1}' | sort -V | tail -1)
echo "Newest glibc symbol needed: GLIBC_${newest} (allowed: GLIBC_${MAX})"

if [ "$(printf '%s\n%s\n' "$newest" "$MAX" | sort -V | tail -1)" != "$MAX" ]; then
    echo "❌ These files need a glibc newer than ${MAX}:" >&2
    printf '%s' "$report" | sort -V | awk -v max="$MAX" '
        { split($1, a, "."); split(max, m, ".");
          if (a[1] > m[1] || (a[1] == m[1] && a[2] > m[2]) ||
              (a[1] == m[1] && a[2] == m[2] && a[3] > m[3]))
              print "   GLIBC_" $1 "  " $2 }' >&2
    exit 1
fi

echo "✅ Every binary runs on glibc ${MAX} or newer"
