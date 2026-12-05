# lobsta 🦞

A small, self-hosted AI assistant you talk to on **Telegram**. It runs on your own machine, works
with **any OpenAI-compatible model** (llama.cpp, Ollama, LM Studio, vLLM, OpenRouter, OpenAI…),
searches the web, and gives every conversation its own **folder and Linux sandbox** where it can
run Python and shell commands, read the files you send it and send files back.

```
 Telegram ──► lobsta ──► your model server (any OpenAI-compatible API, one or many models)
                │
                ├── web_search, fetch      Exa (free, no key)
                ├── calc                   exact arithmetic
                └── python, bash, send_file   Docker container per conversation
                                           └── chats/<chat>/<conversation>/workspace  ⇄  /workspace
```

- **Small and readable:** ~1,800 lines of Python, **standard library only** — no dependencies to install.
- **Plain files:** config is one TOML file; conversations are JSONL; workspaces are normal folders.
- **Private by default:** nothing listens for incoming connections (Telegram long polling); only
  paired accounts are answered.
- **Bring your own models:** add as many as you like; `/model` switches per chat.

## Quick start

Requirements: Python 3.11+, a Telegram bot token from [@BotFather](https://t.me/BotFather), an
OpenAI-compatible model server, and (optional, for python/bash) Docker.

```sh
git clone https://github.com/nochinsky/lobsta.git
cd lobsta
python -m lobsta setup      # token, model server, sandbox image — asks step by step
python -m lobsta start      # runs in the background
```

Then send `/pair CODE` (printed by setup/start) to your bot. That's it.

On Windows you can use `lobsta.cmd` from the repository folder instead of `python -m lobsta`.

## Commands

| On your computer | |
|---|---|
| `lobsta setup` | Interactive setup; safe to re-run (keeps existing token and config) |
| `lobsta start` / `stop` | Run in the background / stop (also removes sandbox containers) |
| `lobsta status` | Running?, models, pairing code, recent log |
| `lobsta run` | Run in the foreground (Ctrl+C stops) |
| `lobsta doctor` | Check every model, Telegram, search and the sandbox |
| `lobsta sandbox build` / `clean` | Build the sandbox image / remove all sandbox containers |

| In Telegram | |
|---|---|
| *text, photos, files* | Ask anything; files land in the conversation's `/workspace` |
| `/new` | Fresh conversation (new folder; the old one stays on disk) |
| `/stop` | Stop the current answer |
| `/model [name]` | List models / switch this chat's model |
| `/think on\|off` | Reasoning on (better) or off (faster), if the model supports it |
| `/files` | Files in this conversation's workspace |
| `/status` | Model, conversation, tools |
| `/pair new` | One-time code to let another Telegram account in |

## Configuration

Everything lives in **`~/.lobsta/`** (override with `LOBSTA_HOME` or `--home`):

```
~/.lobsta/
├── config.toml        models, sandbox, search  — documented in lobsta/data/config.example.toml
├── telegram-token     the bot token (private)
├── allowed-users      Telegram user IDs allowed in (written by /pair)
├── system.md          optional: your own system prompt ({date}, {model}, {tool_notes})
├── chats/<chat>/<conversation>/history.jsonl, workspace/
└── logs/lobsta.log
```

Adding a model is one table in `config.toml`:

```toml
[models.llama]
base_url = "http://127.0.0.1:11434/v1"   # Ollama
model = "llama4:16b"
context = 32768
```

Edit the config, then `lobsta stop` and `lobsta start`.

## Security

- **Sandbox:** python/bash run in a Docker container that sees only that conversation's
  workspace, with memory/CPU/process limits and `no-new-privileges`. It has internet access by
  default (`network = false` disables it). Containers are removed when idle; files stay.
  lobsta never runs model-generated code on the host. Without Docker, those tools are off.
- **Access:** only paired Telegram accounts, private chats only. Your Telegram account is the
  key to the bot: turn on Telegram two-step verification.
- **Privacy:** Telegram bot chats are not end-to-end encrypted. Web searches and page reads go
  through Exa (it sees queries and URLs, not your IP). Everything else stays on your machine
  unless your model server is a cloud API.
- Details: [docs/security.md](docs/security.md).

## Docs

- [docs/architecture.md](docs/architecture.md) — how it works, design decisions
- [docs/security.md](docs/security.md) — threat model, sandbox, what leaves the machine
- [AGENTS.md](AGENTS.md) — for coding agents working on lobsta

## Development

```sh
python -m unittest discover -s tests -t .   # unit tests, no network
python scripts/live_check.py [--thinking]   # end to end with your real config (no Telegram)
```

MIT licensed. Inspired by [Hermes Agent](https://github.com/NousResearch/hermes-agent) and
[Pi](https://pi.dev); no code copied.
