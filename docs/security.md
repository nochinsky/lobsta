# Security and privacy

## Who can use the bot

- Only Telegram user IDs in `~/.lobsta/allowed-users`, and only in private chats. Groups are
  ignored; strangers get no reply (their attempts are logged).
- The first account pairs with a one-time 8-character code that exists only while nobody is
  paired (`lobsta status` shows it). Five wrong attempts replace the code. `/pair new` from a
  paired account creates a code for another account.
- **Your Telegram account is the key.** Use Telegram two-step verification.
- The bot token lets someone impersonate the bot (send messages as it, read new messages sent
  to it) but not use your tools: every message is checked against the allowed IDs. Keep
  `telegram-token` private; revoke it with @BotFather (`/revoke`) if it leaks.

## What the model can do

| Tool | Reach |
|---|---|
| `web_search`, `fetch` | Requests to Exa (and, if Exa cannot read a page, a direct HTTP GET from your machine) |
| `python` | Inside the conversation's container only |
| `calc` (no sandbox) | Pure arithmetic, evaluated without code execution |
| `send_file` | Files in that conversation's workspace, to the same chat |

The sandbox container:
- sees only `chats/<chat>/<conversation>/workspace` (bind mount) — not your home folder, other
  conversations, or lobsta's config;
- runs with `--memory`, `--cpus`, `--pids-limit 512`, `--security-opt no-new-privileges`,
  `--init`, and per-command timeouts;
- has internet access by default (`network = true`), so it can `pip install` or download data.
  Set `network = false` if you do not want code from the model to reach the internet;
- is root *inside* the container (needed for package installs). Docker isolation is good but not
  a VM: don't give the sandbox secrets, and keep Docker updated.

Prompt injection: web pages the model reads can contain instructions. The blast radius is the
conversation's sandbox and workspace, plus whatever the model then tells you — treat answers
based on web content accordingly.

## What leaves your machine

- **Telegram** sees all messages and files exchanged with the bot (bot chats are not end-to-end
  encrypted).
- **Exa** sees search queries and the URLs the model reads.
- **Your model provider**, if `base_url` is a cloud API, sees the conversations sent to it.
  With a local server, nothing does.
- Sandbox internet traffic, if enabled.

## On disk

`~/.lobsta` holds the token, allowed IDs, conversations and uploaded files in plain text.
Protect it like your home folder (setup makes it `700`). Logs (the systemd journal) redact the
token and API keys; they contain Telegram user IDs, timings and tool names, not message text.
