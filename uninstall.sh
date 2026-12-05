#!/bin/sh
# lobsta uninstaller. Removes lobsta's sandbox containers and images (Podman and Docker) and
# the lobsta command, then asks before deleting ~/.lobsta (settings, bot token, paired
# accounts, conversations). Podman, Docker, pipx and Python stay installed.
#
#   curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/uninstall.sh | sh
set -u

say() { printf '%s\n' "$*"; }
has() { command -v "$1" >/dev/null 2>&1; }
home="${LOBSTA_HOME:-$HOME/.lobsta}"
case "$home" in
    "" | / | "$HOME") say "LOBSTA_HOME is $home: that's not a lobsta folder; not touching it." >&2; exit 1 ;;
esac

if [ -f "$home/lobsta.lock" ] && has flock && ! flock -n "$home/lobsta.lock" true; then
    say "lobsta is running. Stop it first (Ctrl+C in its terminal), then run this again." >&2
    exit 1
fi

for runtime in podman docker; do
    has "$runtime" || continue
    containers=$("$runtime" ps -aq --filter label=lobsta.sandbox 2>/dev/null)
    if [ -n "$containers" ]; then
        # shellcheck disable=SC2086
        "$runtime" rm -f $containers >/dev/null 2>&1 && say "Removed lobsta's $runtime containers."
    fi
    images=$("$runtime" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/)lobsta-sandbox:')
    if [ -n "$images" ]; then
        # shellcheck disable=SC2086
        "$runtime" rmi -f $images >/dev/null 2>&1 && say "Removed the sandbox image from $runtime:" $images
    fi
done

if has pipx && pipx list --short 2>/dev/null | grep -q '^lobsta '; then
    pipx uninstall lobsta >/dev/null && say "Removed the lobsta command."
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
