#!/bin/sh
# lobsta installer. Installs what's missing (uv, and Podman with sudo), then lobsta from PyPI
# (uv brings Python 3.11+ if the system's is older), then starts `lobsta setup`. Running it
# again updates lobsta.
#
#   curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh
#
# Read it first: the same URL without "| sh". Remove everything with uninstall.sh.
set -eu

say() { printf '%s\n' "$*"; }
fail() { printf 'lobsta install: %s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }
PATH="$PATH:${XDG_BIN_HOME:-$HOME/.local/bin}"   # where uv installs itself and lobsta

[ "$(uname -s)" = Linux ] ||
    fail "lobsta runs on Linux. On Windows, run this in WSL2: https://github.com/nochinsky/lobsta/blob/main/docs/windows.md"

# ---- system packages: only the missing ones ----
missing=""
has podman || missing="$missing podman"   # the sandbox: rootless containers, no daemon
has uv || has curl || has wget || missing="$missing curl"   # to download uv
if [ -n "$missing" ]; then
    if has apt-get; then pm="apt-get install -y"
    elif has dnf; then pm="dnf install -y"
    elif has pacman; then pm="pacman -S --needed --noconfirm"
    elif has zypper; then pm="zypper --non-interactive install"
    else fail "install these with your package manager, then run this again:$missing"
    fi
    sudo=""
    if [ "$(id -u)" -ne 0 ]; then
        has sudo || fail "sudo is needed to install:$missing"
        sudo="sudo"
    fi
    say "Installing$missing (your password may be asked for)…"
    if has apt-get; then $sudo apt-get update -qq; fi
    # shellcheck disable=SC2086
    $sudo $pm $missing || fail "could not install:$missing"
fi
has podman || say "Note: without Podman, lobsta uses a calculator instead of Python."

# ---- uv: Astral's official installer, into ~/.local/bin, no sudo ----
if ! has uv; then
    say "Installing uv…"
    if has curl; then curl -LsSf https://astral.sh/uv/install.sh | sh
    else wget -qO- https://astral.sh/uv/install.sh | sh
    fi
    has uv || fail "could not install uv: https://docs.astral.sh/uv/getting-started/installation/"
fi

# ---- lobsta ----
if has pipx && pipx list --short 2>/dev/null | grep -q '^lobsta '; then
    pipx uninstall lobsta >/dev/null && say "Moved lobsta from pipx to uv."
fi
bin=$(uv tool dir --bin)
if [ -e "$bin/lobsta" ] || [ -L "$bin/lobsta" ]; then
    case "$(readlink "$bin/lobsta" 2>/dev/null)" in
        */tools/lobsta/*) ;;   # uv's own link
        *) mv "$bin/lobsta" "$bin/lobsta.old" && say "Moved an old $bin/lobsta (not from uv) to lobsta.old." ;;
    esac
fi
if uv tool list 2>/dev/null | grep -q '^lobsta '; then
    uv tool upgrade lobsta
else
    uv tool install --python '>=3.11' lobsta
fi
uv tool update-shell >/dev/null 2>&1 || true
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
