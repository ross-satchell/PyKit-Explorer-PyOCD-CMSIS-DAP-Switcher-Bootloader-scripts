#!/usr/bin/env bash
# ===========================================================================================
# install_pykit_tools.sh - set up the PyKit Explorer bootloader tools on macOS and Linux.
#
#   1. Finds Python 3.12 (or the newest Python 3.10+). If there is none, offers to install it:
#      macOS with Homebrew, Linux with apt / dnf / pacman / zypper (asks for the sudo password).
#   2. Creates (or reuses) the virtual environment .venv in this folder.
#   3. Installs the tested package versions into it:
#        python -m pip install --upgrade -r requirements.txt
#   4. Installs the SAME51 device pack for pyOCD (skipped if already installed).
#   5. Linux only: offers to install udev rules so the MPLAB Snap can be used without root.
#   6. Checks the result (package versions and the MPLAB Snap pyOCD workaround).
#
# Usage:  ./install_pykit_tools.sh [--yes] [--clean]
#   --yes    do not ask before installing Python or udev rules (system changes)
#   --clean  delete .venv and create it again
# Safe to run again at any time, e.g. after updating the project.
# ===========================================================================================
set -u
cd "$(dirname "$0")" || exit 1

YES=0
CLEAN=0
usage() {
    echo "Usage: ./install_pykit_tools.sh [--yes] [--clean]"
    echo "  --yes    do not ask before installing Python or udev rules (system changes)"
    echo "  --clean  delete .venv and create it again"
}
for arg in "$@"; do
    case "$arg" in
        --yes|-y) YES=1 ;;
        --clean)  CLEAN=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown option '$arg'"; usage; exit 2 ;;
    esac
done

VPY=".venv/bin/python"
OS="$(uname -s)"
PY_VERSION_OK='import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
fail() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# confirm "question" -> returns 0 for yes. Only used for system changes.
confirm() {
    if [ "$YES" = 1 ]; then info "$1 -> yes (--yes given)"; return 0; fi
    if [ ! -t 0 ]; then fail "cannot ask '$1' (no interactive terminal). Re-run with --yes."; fi
    printf '    %s [y/N]: ' "$1"
    read -r answer
    case "$answer" in y|Y|yes|YES|Yes) return 0 ;; *) return 1 ;; esac
}

py_ok() { "$1" -c "$PY_VERSION_OK" >/dev/null 2>&1; }

# Sets PY to the first suitable interpreter: 3.12 first, then the newest 3.10+.
find_python() {
    PY=""
    local c p
    for c in python3.12 python3.14 python3.13 python3.11 python3.10 python3 python; do
        p="$(command -v "$c" 2>/dev/null)" || continue
        if py_ok "$p"; then PY="$p"; return 0; fi
    done
    # Homebrew installs that are not on PATH yet
    for p in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
             /opt/homebrew/opt/python@3.12/bin/python3.12 /usr/local/opt/python@3.12/bin/python3.12; do
        if [ -x "$p" ] && py_ok "$p"; then PY="$p"; return 0; fi
    done
    return 1
}

install_python() {
    case "$OS" in
    Darwin)
        command -v brew >/dev/null 2>&1 || fail "Homebrew is not installed, so Python cannot be installed automatically. Install Homebrew from https://brew.sh (or Python 3.12 from https://www.python.org/downloads/macos/), then run ./install_pykit_tools.sh again."
        confirm "Install Python 3.12 with Homebrew (brew install python@3.12)?" || fail "Python was not installed."
        brew install python@3.12 || fail "brew install python@3.12 failed"
        ;;
    Linux)
        if command -v apt-get >/dev/null 2>&1; then
            confirm "Install Python with apt (uses sudo)?" || fail "Python was not installed."
            sudo apt-get update || fail "apt-get update failed"
            if apt-cache show python3.12 >/dev/null 2>&1; then
                sudo apt-get install -y python3.12 python3.12-venv || fail "apt-get install failed"
            else
                sudo apt-get install -y python3 python3-venv python3-pip || fail "apt-get install failed"
            fi
        elif command -v dnf >/dev/null 2>&1; then
            confirm "Install Python with dnf (uses sudo)?" || fail "Python was not installed."
            if dnf info python3.12 >/dev/null 2>&1; then
                sudo dnf install -y python3.12 || fail "dnf install failed"
            else
                sudo dnf install -y python3 || fail "dnf install failed"
            fi
        elif command -v pacman >/dev/null 2>&1; then
            confirm "Install Python with pacman (uses sudo)?" || fail "Python was not installed."
            sudo pacman -S --needed --noconfirm python || fail "pacman failed"
        elif command -v zypper >/dev/null 2>&1; then
            confirm "Install Python with zypper (uses sudo)?" || fail "Python was not installed."
            sudo zypper --non-interactive install python312 || sudo zypper --non-interactive install python3 || fail "zypper install failed"
        else
            fail "no supported package manager (apt, dnf, pacman, zypper) found. Install Python 3.10 or newer, then run ./install_pykit_tools.sh again."
        fi
        ;;
    *)
        fail "unsupported operating system '$OS'. Use .\install_pykit_tools.bat on Windows."
        ;;
    esac
}

# --- 1. Python ---------------------------------------------------------------------------------
step "Looking for Python 3.10 or newer (3.12 preferred)"
if ! find_python; then
    info "Python 3.10 or newer was not found."
    install_python
    find_python || fail "Python 3.10 or newer still cannot be found. Your OS may only offer an older Python; install Python 3.12 another way (e.g. https://www.python.org/downloads/), then run ./install_pykit_tools.sh again."
fi
"$PY" -c "import sys; print('    using Python', sys.version.split()[0], 'at', sys.executable)"

# --- 2. Virtual environment --------------------------------------------------------------------
step "Virtual environment .venv"
if [ "$CLEAN" = 1 ] && [ -d .venv ]; then
    info "removing .venv (--clean)"
    rm -rf .venv || fail "could not remove .venv"
fi
if [ -d .venv ] && [ ! -x "$VPY" ]; then
    fail ".venv exists but has no bin/python. Run:  ./install_pykit_tools.sh --clean"
fi
if [ -x "$VPY" ]; then
    info "reusing existing .venv"
else
    info "creating .venv"
    if ! "$PY" -m venv .venv; then
        rm -rf .venv
        # Debian/Ubuntu ship the venv module as a separate package.
        PYVER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
        if [ "$OS" = Linux ] && command -v apt-get >/dev/null 2>&1 && \
           confirm "Python's venv module is missing. Install python${PYVER}-venv with apt (uses sudo)?"; then
            sudo apt-get install -y "python${PYVER}-venv" || fail "apt-get install python${PYVER}-venv failed"
            "$PY" -m venv .venv || fail "could not create .venv with $PY"
        else
            fail "could not create .venv with $PY (on Debian/Ubuntu install the python${PYVER}-venv package)"
        fi
    fi
fi
py_ok "$VPY" || fail ".venv is broken or uses Python older than 3.10. Run:  ./install_pykit_tools.sh --clean"

# --- 3. Packages -------------------------------------------------------------------------------
step "Installing the tested package versions into .venv (requirements.txt)"
"$VPY" -m pip install --quiet --disable-pip-version-check --upgrade pip \
    || fail "could not update pip in .venv - check the internet connection"
"$VPY" -m pip install --disable-pip-version-check --upgrade -r requirements.txt \
    || fail "installing requirements.txt failed - check the internet connection and the messages above"

# --- 4. Device pack ----------------------------------------------------------------------------
step "SAME51 device pack for pyOCD"
if "$VPY" -m pyocd pack find ATSAME51J20A 2>/dev/null | grep -Eq 'ATSAME51J20A .* True'; then
    info "already installed"
else
    "$VPY" -m pyocd pack install ATSAME51J20A \
        || fail "installing the ATSAME51J20A device pack failed - check the internet connection"
fi

# --- 5. Linux udev rules -----------------------------------------------------------------------
if [ "$OS" = Linux ]; then
    step "udev rules for the MPLAB Snap"
    RULES_FILE=/etc/udev/rules.d/99-mplab-snap.rules
    RULES="$("$VPY" env_check.py --udev-rules)" || fail "could not generate the udev rules"
    if [ -f "$RULES_FILE" ] && [ "$(cat "$RULES_FILE")" = "$RULES" ]; then
        info "already installed ($RULES_FILE)"
    elif confirm "Install udev rules so the Snap works without root ($RULES_FILE, uses sudo)?"; then
        printf '%s\n' "$RULES" | sudo tee "$RULES_FILE" >/dev/null || fail "could not write $RULES_FILE"
        sudo udevadm control --reload-rules && sudo udevadm trigger \
            || fail "could not reload udev rules"
        info "installed $RULES_FILE - unplug and replug the Snap"
    else
        info "skipped - the scripts may then need to run as root to access the Snap"
    fi
fi

# --- 6. Self-check -----------------------------------------------------------------------------
step "Checking the installation"
"$VPY" env_check.py --check || fail "the installation check failed (see PROBLEM above). Try:  ./install_pykit_tools.sh --clean"

step "Done. Run the scripts from this folder, for example:"
info "python3 remove-bootloader_clear-bootprot_erase-chip.py"
info "python3 erase-chip_program-bootloader_set-bootprot.py"
info "They switch to .venv automatically."
