#!/bin/sh
# lobsta installer. Installs what's missing (Python 3.11+, pipx, Podman; with sudo), then
# lobsta from PyPI, then starts `lobsta setup`. Running it again updates lobsta.
#
#   curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh
#
# Read it first: the same URL without "| sh". Remove everything with uninstall.sh.
set -eu

say() { printf '%s\n' "$*"; }
fail() { printf 'lobsta install: %s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }
python_ok() { python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; }

[ "$(uname -s)" = Linux ] ||
    fail "lobsta runs on Linux. On Windows, run this in WSL2: https://github.com/nochinsky/lobsta/blob/main/docs/windows.md"

# ---- system packages: only the missing ones ----
missing=""
python_ok || missing="$missing python"
has pipx || missing="$missing pipx"
has podman || missing="$missing podman"   # preferred over Docker: rootless, no daemon
if [ -n "$missing" ]; then
    if has apt-get; then
        pm="apt-get install -y"; names="python:python3 pipx:pipx podman:podman"
    elif has dnf; then
        pm="dnf install -y"; names="python:python3 pipx:pipx podman:podman"
    elif has pacman; then
        pm="pacman -S --needed --noconfirm"; names="python:python pipx:python-pipx podman:podman"
    elif has zypper; then
        pm="zypper --non-interactive install"; names="python:python3 pipx:python3-pipx podman:podman"
    else
        fail "install these with your package manager, then run this again:$missing"
    fi
    packages=""
    for want in $missing; do
        for pair in $names; do
            [ "${pair%%:*}" = "$want" ] && packages="$packages ${pair#*:}"
        done
    done
    sudo=""
    if [ "$(id -u)" -ne 0 ]; then
        has sudo || fail "sudo is needed to install:$packages"
        sudo="sudo"
    fi
    say "Installing$packages (your password may be asked for)…"
    if has apt-get; then $sudo apt-get update -qq; fi
    # shellcheck disable=SC2086
    $sudo $pm $packages || fail "could not install:$packages"
fi
python_ok || fail "lobsta needs Python 3.11 or newer; this system has $(python3 --version 2>&1)"
has podman || has docker || say "Note: without Podman or Docker, lobsta uses a calculator instead of Python."

# ---- lobsta ----
bin=$(pipx environment --value PIPX_BIN_DIR 2>/dev/null || printf '%s' "$HOME/.local/bin")
if [ -e "$bin/lobsta" ] || [ -L "$bin/lobsta" ]; then
    case "$(readlink "$bin/lobsta" 2>/dev/null)" in
        */venvs/lobsta/*) ;;   # pipx's own link
        *) mv "$bin/lobsta" "$bin/lobsta.old" && say "Moved an old $bin/lobsta (not from pipx) to lobsta.old." ;;
    esac
fi
if pipx list --short 2>/dev/null | grep -q '^lobsta '; then
    pipx upgrade lobsta
else
    pipx install lobsta
fi
pipx ensurepath >/dev/null 2>&1 || true
"$bin/lobsta" --version

# ---- setup ----
home="${LOBSTA_HOME:-$HOME/.lobsta}"
if [ -f "$home/config.toml" ]; then
    say "Already set up. Start lobsta with:  lobsta"
elif (: </dev/tty) 2>/dev/null; then
    say ""
    "$bin/lobsta" setup </dev/tty
else
    say "Now run:  lobsta setup"
fi
has lobsta || say "(Open a new terminal for the lobsta command, or run: $bin/lobsta)"
