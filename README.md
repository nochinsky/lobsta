# lobsta 🦞

A small, self-hosted AI assistant you talk to on **Telegram**. It works with **any
OpenAI-compatible model** (llama.cpp, Ollama, LM Studio, vLLM, OpenRouter, OpenAI…), searches the
web, and gives every conversation its own **folder and Python sandbox**, so it can calculate
exactly, analyse files you send, and send back charts and files.

```
 Telegram ──► lobsta ──► your model server (any OpenAI-compatible API, one or many models)
                │
                ├── web_search, fetch   Exa (free, no key)
                └── python, send_file   Docker container per conversation
                                        └── chats/<chat>/<conversation>/workspace  ⇄  /workspace
```

- **Made for conversation, not autonomy.** Four tools that don't overlap, short tool output, a
  loop guard and a step limit — so small local models cope too. `lobsta eval` measures it.
- **Small and readable:** ~1,800 lines of Python, **standard library only**.
- **Plain files:** one TOML config; conversations are JSONL; workspaces are normal folders.
- **Private by default:** nothing listens for incoming connections (Telegram long polling);
  only paired accounts are answered; model code runs only in Docker.
- **Unix-y:** runs as a systemd user service; logs go to the journal.

Runs on **Linux** (and **Windows via WSL2** — see [docs/wsl.md](docs/wsl.md)); macOS works in the
foreground (`lobsta run`).

## Quick start

Requirements: Python 3.11+, Docker (for the Python sandbox), a Telegram bot token from
[@BotFather](https://t.me/BotFather), and an OpenAI-compatible model server.

```sh
git clone https://github.com/nochinsky/lobsta.git && cd lobsta
python3 -m lobsta setup             # token, model server, sandbox image — step by step
python3 -m lobsta service install   # systemd user service: starts now and at boot
```

Then send `/pair CODE` (printed by setup) to your bot. Tip: `alias lobsta="python3 -m lobsta"`
(run from the repository folder), or `pipx install .` for a `lobsta` command.

## Commands

| On your computer | |
|---|---|
| `lobsta setup` | Interactive setup; safe to re-run (keeps existing token and config) |
| `lobsta service install` / `uninstall` | systemd user service (enabled at boot) |
| `lobsta start` / `stop` / `restart` | Control the service; restart after editing the config |
| `lobsta status` | State, models, pairing code, recent log |
| `lobsta run` | Run in the foreground (what the service runs) |
| `lobsta doctor` | Check every model, Telegram, search and the sandbox |
| `lobsta eval [--model NAME] [--thinking]` | Score a model on realistic messages |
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

## Tools

| Tool | When the model uses it |
|---|---|
| `web_search` | Anything current or checkable |
| `fetch` | Reading a page or document |
| `python` | Calculations, data, files, charts — in the conversation's sandbox |
| `send_file` | Sending a file it made back to you |

Without Docker the sandbox tools are replaced by `calc` (exact arithmetic, no code execution).
There is deliberately no separate shell tool: it would overlap with Python, and overlapping
tools are where smaller models choose wrong. Python can still run commands via `subprocess`.

## Models and evaluation

Add models in `~/.lobsta/config.toml` (all options: [`lobsta/data/config.example.toml`](lobsta/data/config.example.toml)):

```toml
[models.llama]
base_url = "http://127.0.0.1:11434/v1"   # Ollama
model = "llama4:16b"
context = 32768
```

Before relying on a new model, run `lobsta eval --model llama`. It sends 13 realistic messages
(chat that needs no tools, arithmetic, current events, reading a page, charts, files) and checks
that the model picks the right tool — or none — and gets the answer right. Cases live in
[`lobsta/data/evals.toml`](lobsta/data/evals.toml); add your own.

Qwen4-35B-A3B on llama.cpp: 13/13 with reasoning on, ~10 s per case.

## Configuration and data

Everything lives in **`~/.lobsta/`** (override with `LOBSTA_HOME` or `--home`):

```
~/.lobsta/
├── config.toml        models, sandbox, search
├── telegram-token     the bot token (private)
├── allowed-users      Telegram user IDs allowed in (written by /pair)
├── system.md          optional: your own system prompt ({date}, {model}, {tool_notes})
└── chats/<chat>/<conversation>/history.jsonl, workspace/
```

Logs: `journalctl --user -u lobsta` (or the terminal, with `lobsta run`).

## Security

Model-generated code runs only in a Docker container that sees only that conversation's
workspace (memory/CPU/process limits, `no-new-privileges`, timeouts; internet on by default,
`network = false` turns it off). Only paired Telegram accounts in private chats are answered —
use Telegram two-step verification. Bot chats are not end-to-end encrypted; Exa sees searches.
Details: [docs/security.md](docs/security.md).

## Docs

- [docs/architecture.md](docs/architecture.md) — how it works, harness design, decisions
- [docs/security.md](docs/security.md) — threat model, sandbox, what leaves the machine
- [docs/wsl.md](docs/wsl.md) — Windows: lobsta in WSL2, model server on Windows
- [AGENTS.md](AGENTS.md) — for coding agents working on lobsta

## Development

```sh
python3 -m unittest discover -s tests -t .   # unit tests, no network
python3 -m lobsta eval                       # end to end with your real config (no Telegram)
```

MIT licensed. Inspired by [Hermes Agent](https://github.com/NousResearch/hermes-agent) and
[Pi](https://pi.dev); no code copied.
