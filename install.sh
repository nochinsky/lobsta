#!/bin/sh
# lobsta installer. Installs Podman if it's missing (with sudo), then the lobsta binary from
# the latest GitHub release (checked against its SHA256SUMS), then starts `lobsta setup`.
# Running it again updates lobsta; settings and conversations stay.
#
#   curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh
#
# Read it first: the same URL without "| sh". Remove everything with uninstall.sh.
set -eu

repo=nochinsky/lobsta
bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
say() { printf '%s\n' "$*"; }
fail() { printf 'lobsta install: %s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

[ "$(uname -s)" = Linux ] ||
    fail "lobsta runs on Linux. On Windows, run this in WSL2: https://github.com/$repo/blob/main/docs/windows.md"
case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 ;;
    aarch64 | arm64) arch=arm64 ;;
    *) fail "no lobsta build for $(uname -m) (there are amd64 and arm64); build it from source with Go" ;;
esac

# ---- system packages: only the missing ones ----
missing=""
has podman || missing="$missing podman"   # the sandbox: rootless containers, no daemon
has curl || has wget || missing="$missing curl"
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

# ---- lobsta: one file ----
get() {   # get URL FILE
    if has curl; then curl -fsSL -o "$2" "$1"; else wget -qO "$2" "$1"; fi
}
mkdir -p "$bin"
tmp=$(mktemp -d "$bin/.lobsta-install.XXXXXX")   # next to it: the move below is a rename
trap 'rm -rf "$tmp"' EXIT
url="https://github.com/$repo/releases/latest/download"
say "Downloading lobsta ($arch)…"
get "$url/lobsta-linux-$arch" "$tmp/lobsta-linux-$arch" || fail "could not download $url/lobsta-linux-$arch"
get "$url/SHA256SUMS" "$tmp/SHA256SUMS" || fail "could not download $url/SHA256SUMS"
(cd "$tmp" && grep " lobsta-linux-$arch\$" SHA256SUMS | sha256sum -c --status) ||
    fail "the download doesn't match its checksum; try again"

# ---- the earlier versions were a Python package: remove it (its settings stay) ----
if has uv && uv tool list 2>/dev/null | grep -q '^lobsta '; then
    uv tool uninstall lobsta >/dev/null 2>&1 && say "Removed the earlier Python version of lobsta (uv)."
fi
if has pipx && pipx list --short 2>/dev/null | grep -q '^lobsta '; then
    pipx uninstall lobsta >/dev/null 2>&1 && say "Removed the earlier Python version of lobsta (pipx)."
fi

chmod 755 "$tmp/lobsta-linux-$arch"
mv -f "$tmp/lobsta-linux-$arch" "$bin/lobsta"   # replaces a running lobsta safely: it keeps the old file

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
case ":$PATH:" in
    *":$bin:"*) ;;
    *) say "(Add $bin to your PATH for the lobsta command, or run: $bin/lobsta)" ;;
esac
