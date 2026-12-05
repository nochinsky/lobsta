# lobsta 🦞

**Your own AI assistant on Telegram, running on your own model.** lobsta connects a Telegram bot
to any OpenAI-compatible model server — llama.cpp, Ollama, LM Studio, vLLM, or a cloud API — and
gives it what a daily assistant needs: web search, exact maths, and a Python sandbox per
conversation for files and charts.

```
 Telegram ──► lobsta (your terminal) ──► your model server (one or many models)
                 ├── web_search, fetch    Exa (free, no key) · Brave · SearXNG
                 └── python, send_file    Docker container per conversation, with internet
```

- **Just a command.** Run `lobsta` in a terminal; Ctrl+C stops it. No daemon, no web UI.
- **Made for conversation.** Four tools that don't overlap, a short system prompt, bounded
  turns — small local models cope too. `lobsta eval` shows how well yours does.
- **Small and readable.** ~2,200 lines of Python, standard library only, plain-file storage.
- **Private.** Nothing listens on your machine (Telegram long polling); only paired accounts are
  answered; model-written code runs only in Docker.

Runs on **Linux** and **Windows via WSL2** ([guide](docs/wsl.md)); macOS should work too.

## Install

Needs Python 3.11+, Docker (for the Python sandbox; optional), and a model server.

```sh
pipx install git+https://github.com/nochinsky/lobsta     # or: uv tool install git+https://github.com/nochinsky/lobsta
lobsta setup
```

Setup asks for a Telegram bot token (create one with [@BotFather](https://t.me/BotFather):
`/newbot`), finds model servers running on this machine, lets you pick models, and prepares the
sandbox. Then:

```sh
lobsta
```

and send `/pair CODE` (shown on screen) to your bot. That's it.

## Using it

| In Telegram | |
|---|---|
| *text, photos, files* | Ask anything. Files land in the conversation's folder. |
| `/new` | New conversation |
| `/sessions` | Your recent conversations — tap one to continue it |
| `/model` | Switch model (tap) |
| `/effort` | How hard the model thinks, e.g. off / low / high (tap) |
| `/stop` | Stop the current answer |
| `/status` | Model, effort, server reachable?, conversation |

| In the terminal | |
|---|---|
| `lobsta` | Run the bot (sets up first if needed). Ctrl+C stops. |
| `lobsta setup` | First setup; later: add a model, or start over |
| `lobsta doctor` | Check everything and explain how to fix problems |
| `lobsta eval [--model M] [--effort E]` | Score a model on 13 realistic messages |
| `lobsta config` | Open the config in your editor |
| `lobsta sandbox build` | (Re)build the sandbox image |

To keep it running after you close the terminal, run it inside `tmux` or `screen`.

## Models and effort

Models are tables in `~/.lobsta/config.toml` ([every option](lobsta/data/config.example.toml)).
`lobsta setup` adds them for you, including the effort levels for your kind of server:

```toml
[models.llama]
base_url = "http://127.0.0.1:11434/v1"
model = "llama3.1:8b"
context = 32768
```

Reasoning effort works differently per server, so each model lists its own levels and the request
fields to send for each — `reasoning_effort` for OpenAI, OpenRouter, Ollama and LM Studio;
`chat_template_kwargs` for llama.cpp and vLLM. `/effort` shows exactly those levels.

**Before trusting a model, run `lobsta eval`.** It sends 13 realistic messages — small talk that
needs no tools, arithmetic, current events, reading a page, charts, files — and checks that the
model picks the right tool (or none) and gets the answer right. Add your own cases to
[`evals.toml`](lobsta/data/evals.toml). Qwen4-35B-A3B on llama.cpp: 13/13 at effort high.

## Tools

| Tool | Used for |
|---|---|
| `web_search` | Anything current or checkable |
| `fetch` | Reading a page or document |
| `python` | Calculations, data, files, charts — in the conversation's sandbox, with internet |
| `send_file` | Sending a file it made back to you |

Without Docker, `python` and `send_file` are replaced by `calc` (exact arithmetic). There is no
separate shell tool on purpose: overlapping tools are where smaller models pick wrong.

## Data and privacy

Everything lives in `~/.lobsta/` (`LOBSTA_HOME` to change): the config, the bot token, paired
accounts, and `chats/<chat>/<conversation>/` with `history.jsonl` and the conversation's files.
Telegram bot chats are not end-to-end encrypted, and search queries go to the search provider.
See [docs/security.md](docs/security.md). Use Telegram two-step verification: your Telegram
account is the key to your bot.

## Docs

[Architecture](docs/architecture.md) · [Security](docs/security.md) · [Windows / WSL](docs/wsl.md) ·
[Changelog](CHANGELOG.md) · [Contributing](AGENTS.md)

## Development

```sh
git clone https://github.com/nochinsky/lobsta && cd lobsta
python3 -m unittest discover -s tests -t .    # no network needed
python3 -m lobsta doctor                      # run from the checkout
```

MIT licensed. Inspired by [Hermes Agent](https://github.com/NousResearch/hermes-agent) and
[Pi](https://pi.dev); no code copied.
