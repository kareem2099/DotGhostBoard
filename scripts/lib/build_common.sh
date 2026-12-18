#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════
# DotGhostBoard — Shared Build Helper & Environment Library
# ═══════════════════════════════════════════════════════

get_python() {
    if [ -x "venv/bin/python" ]; then
        printf '%s\n' "venv/bin/python"
    elif [ -x ".venv/bin/python" ]; then
        printf '%s\n' ".venv/bin/python"
    else
        printf '%s\n' "python3"
    fi
}

get_version() {
    local version=""
    local py_bin
    py_bin="$(get_python)"

    if [ -f "core/config.py" ]; then
        version=$(
            "$py_bin" - <<'PY' 2>/dev/null || true
import re

try:
    with open("core/config.py", encoding="utf-8") as f:
        text = f.read()
    m = re.search(r'APP_VERSION\s*=\s*["\']v?([^"\']+)["\']', text)
    if m:
        print(m.group(1).strip())
except Exception:
    pass
PY
        )
    fi

    if [ -z "$version" ] && [ -f "pyproject.toml" ]; then
        version=$(
            "$py_bin" - <<'PY' 2>/dev/null || true
import re

try:
    with open("pyproject.toml", encoding="utf-8") as f:
        text = f.read()
    m = re.search(r'version\s*=\s*["\']([^"\']+)["\']', text)
    if m:
        print(m.group(1).strip())
except Exception:
    pass
PY
        )
    fi

    if [ -z "$version" ] && [ -f "README.md" ]; then
        version=$( (grep -oP 'version-v\K[0-9a-zA-Z._-]+' README.md 2>/dev/null || true) | head -1 )
    fi

    if [ -z "$version" ]; then
        echo "❌ Unable to determine application version from core/config.py, pyproject.toml, or README.md." >&2
        return 1
    fi

    printf '%s\n' "$version"
}

format_deb_version() {
    # Convert upstream pre-release versions to Debian tilde format so
    # dpkg sorts pre-releases strictly below the final stable release:
    #   2.2.0-alpha.1 -> 2.2.0~alpha.1
    #   2.2.0-beta.1  -> 2.2.0~beta.1
    #   2.2.0-rc.1    -> 2.2.0~rc.1
    #   2.2.0b1       -> 2.2.0~b1
    #   2.2.0         -> 2.2.0
    local py_bin
    py_bin="$(get_python)"
    "$py_bin" - "$1" <<'PY'
import re
import sys

ver = sys.argv[1].strip().lstrip("v")
ver = re.sub(r"-(alpha|beta|rc)([.\d]*)$", r"~\1\2", ver, flags=re.IGNORECASE)
ver = re.sub(r"^(\d+(?:\.\d+)+)(a|b|rc)(\d+)$", r"\1~\2\3", ver, flags=re.IGNORECASE)
print(ver)
PY
}

format_arch_pkgver() {
    # Convert upstream pre-release versions to valid Arch pkgver without
    # hyphens so makepkg accepts it and vercmp sorts pre-releases below stable:
    #   2.2.0-alpha.1 -> 2.2.0alpha1
    #   2.2.0-beta.1  -> 2.2.0beta1
    #   2.2.0-rc.1    -> 2.2.0rc1
    #   2.2.0         -> 2.2.0
    local py_bin
    py_bin="$(get_python)"
    "$py_bin" - "$1" <<'PY'
import re
import sys

ver = sys.argv[1].strip().lstrip("v")
ver = re.sub(
    r"-(alpha|beta|rc)\.?(\d*)$", r"\1\2", ver, flags=re.IGNORECASE
)
ver = ver.replace("-", ".")
print(ver)
PY
}
