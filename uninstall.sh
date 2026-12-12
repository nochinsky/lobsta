#!/bin/sh
# lobsta uninstaller. Removes lobsta's systemd user service (if you made one), its sandbox
# containers and image (Podman) and the lobsta command, then asks before deleting ~/.lobsta
# (settings, bot token, paired accounts, conversations). Podman stays installed.
#
#   curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/uninstall.sh | sh
set -u

say() { printf '%s\n' "$*"; }
has() { command -v "$1" >/dev/null 2>&1; }
bin="${XDG_BIN_HOME:-$HOME/.local/bin}"   # where the installer put lobsta
home="${LOBSTA_HOME:-$HOME/.lobsta}"
case "$home" in
    "" | / | "$HOME") say "LOBSTA_HOME is $home: that's not a lobsta folder; not touching it." >&2; exit 1 ;;
esac

unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/lobsta.service"   # the README's optional service
if [ -f "$unit" ]; then
    if has systemctl; then systemctl --user disable --now lobsta >/dev/null 2>&1 || true; fi
    rm -f "$unit" && say "Stopped and removed the lobsta service."
    if has systemctl; then systemctl --user daemon-reload >/dev/null 2>&1 || true; fi
fi

if [ -f "$home/lobsta.lock" ] && has flock && ! flock -n "$home/lobsta.lock" true; then
    say "lobsta is running. Stop it first (Ctrl+C in its terminal), then run this again." >&2
    exit 1
fi

if has podman; then
    containers=$(podman ps -aq --filter label=lobsta.sandbox 2>/dev/null)
    if [ -n "$containers" ]; then
        # shellcheck disable=SC2086
        podman rm -f $containers >/dev/null 2>&1 && say "Removed lobsta's containers."
    fi
    images=$(podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/)lobsta-sandbox:')
    if [ -n "$images" ]; then
        # shellcheck disable=SC2086
        podman rmi -f $images >/dev/null 2>&1 && say "Removed the sandbox image:" $images
    fi
fi

if [ -f "$bin/lobsta" ] && [ ! -L "$bin/lobsta" ]; then   # a link is the Python version's (below)
    rm -f "$bin/lobsta" && say "Removed the lobsta command."
fi
if has uv && uv tool list 2>/dev/null | grep -q '^lobsta '; then   # the Python version (0.6 and earlier)
    uv tool uninstall lobsta >/dev/null 2>&1 && say "Removed the lobsta command (uv)."
fi
if has pipx && pipx list --short 2>/dev/null | grep -q '^lobsta '; then
    pipx uninstall lobsta >/dev/null 2>&1 && say "Removed the lobsta command (pipx)."
fi

if [ -d "$home" ]; then
    answer=""
    if (: </dev/tty) 2>/dev/null; then
        printf 'Also delete %s: settings, bot token, paired accounts and conversations? [y/N] ' "$home"
        read -r answer </dev/tty || answer=""
    fi
    case "$answer" in
        y | Y | yes | YES) rm -rf -- "$home" && say "Deleted $home." ;;
        *) say "Kept $home (delete it yourself to remove your data)." ;;
    esac
fi
say "Done. The Telegram bot itself still exists: to delete it, send /deletebot to @BotFather."
