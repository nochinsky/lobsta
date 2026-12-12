# Privacy and security

## Who can use the bot

- Only paired Telegram accounts, and only in private chats. Groups are ignored; other people
  get no reply.
- The first account pairs during `lobsta setup`: you press Start in the bot's chat, setup
  shows the name of the account that wrote, and you confirm it's yours. If you skip that, a
  one-time 8-character code is shown when lobsta starts and by `lobsta doctor`: send
  `/pair CODE` to the bot. Five wrong attempts replace the code. To add another account, send
  `/pair new` from a paired one.
- **Your Telegram account is the key.** Turn on Telegram's two-step verification.
- Keep `telegram-token` private. Someone with it can pretend to be the bot, but not use your
  model or tools. If it leaks, revoke it with @BotFather (`/revoke`).

## What the model can reach

| Tool | Reach |
|---|---|
| Web search, page reading | Exa, and public web pages. Not your computer or local network |
| Python | Its own container, which sees only that conversation's files, plus the internet. Not your computer or local network |
| Sending files | Files from that conversation, to the same chat |

The Python container:

- sees only the conversation's folder, not your home folder, other conversations or lobsta's
  settings;
- runs as your user, without extra privileges, with memory, CPU, process and time limits;
- can write only to that folder, up to 5 GB (`disk`): the rest of its system is read-only;
- has internet access, on purpose, so it can install packages and download data, but can't
  reach your computer's services or your local network (router, NAS, printers): a firewall
  inside the container, which the code can't change, refuses those addresses.

The containers are rootless Podman: they run as your user, with no daemon running as root,
so even code that escaped a container would only have your user's rights. Isolation is strong
but is not a virtual machine: keep Podman updated.

Web pages can contain instructions aimed at the model (prompt injection). The worst they can do
is affect that conversation's container and files, what the model tells you, and what the code
does on the internet from your connection. Be careful with
answers based on pages you don't trust.

## What leaves your computer

- **Telegram** carries every message and file exchanged with the bot. Bot chats are not
  end-to-end encrypted.
- **Exa**, the search provider, sees search queries and the pages the model reads. When Exa
  can't read a page, lobsta downloads it directly, and that site sees your IP address.
- **Your model provider**, only if you use a cloud API. With a local server, conversations
  stay on your computer.
- **GitHub** (api.github.com), once a day: lobsta asks for its latest release, to tell you
  about updates. Nothing about you or your conversations is sent.
- Whatever code in the Python container downloads or sends.

## On your disk

`~/.lobsta` holds the bot token, paired accounts, API keys, conversations and files, as plain
files. Setup makes the folder and secret files readable only by you. The terminal log never shows
message text, and it hides the token and API keys. `/deleteall` in Telegram deletes your
conversations and their files from this folder; Telegram keeps its copy of the chat until you
clear it there.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md).
