#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== HyVis Linux / macOS Setup (macOS is not tested at all!) ==="

# 1. Check git (required for vibe git dependency in pyproject.toml)
if ! command -v git >/dev/null 2>&1; then
    echo "ERROR: 'git' is required to install HyVis dependencies, but was not found on PATH." >&2
    echo "Install it first (e.g., 'sudo apt install git', 'sudo pacman -S git', or 'sudo dnf install git')." >&2
    exit 1
fi

# 2. Locate Python >= 3.11 (preferring 3.12 - 3.14)
PY_BIN=""
for candidate in python3.14 python3.13 python3.12 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
            PY_BIN="$(command -v "$candidate")"
            break
        fi
    fi
done

if [[ -z "$PY_BIN" ]]; then
    for candidate in python3.11 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
                PY_BIN="$(command -v "$candidate")"
                break
            fi
        fi
    done
fi

if [[ -z "$PY_BIN" ]]; then
    echo "ERROR: Python 3.11+ was not found (Python 3.12 - 3.14 recommended)." >&2
    exit 1
fi

PY_VER="$("$PY_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')"
echo "Found Python $PY_VER at $PY_BIN"

if "$PY_BIN" -c "import sys; sys.exit(0 if sys.version_info < (3, 12) else 1)" >/dev/null 2>&1; then
    echo "INFO: Python 3.12+ is recommended (Python 3.11 support may be dropped soon)."
    read -r -p "Continue with Python $PY_VER anyway? [y/N]: " ans
    if [[ ! "$ans" =~ ^[Yy]$ ]]; then
        echo "Aborted. Please install Python 3.12+ and re-run."
        exit 1
    fi
fi

# 3. Create .venv if missing or incomplete
VENV_PY="$SCRIPT_DIR/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
    echo "Creating virtual environment in .venv..."
    if ! "$PY_BIN" -m venv "$SCRIPT_DIR/.venv"; then
        echo "ERROR: Failed to create virtual environment." >&2
        echo "Hint (Debian/Ubuntu): sudo apt install python3-venv" >&2
        rm -rf "$SCRIPT_DIR/.venv"
        exit 1
    fi
fi

# Guard against half-created venv missing pip (unless uv is available)
if ! "$VENV_PY" -m pip --version >/dev/null 2>&1 && ! command -v uv >/dev/null 2>&1; then
    echo "ERROR: .venv is missing pip and 'uv' is not installed." >&2
    echo "Hint (Debian/Ubuntu): sudo apt install python3-venv, then delete .venv and re-run." >&2
    exit 1
fi

# 4. Run interactive Python setup inside .venv
exec "$VENV_PY" "$SCRIPT_DIR/setup.py" "$@"