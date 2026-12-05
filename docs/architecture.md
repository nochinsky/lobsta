# Architecture

## Modules

| File | Job |
|---|---|
| `lobsta/cli.py` | `setup`, `start`/`stop` (single-instance lock), `status`, `run`, `doctor`, `sandbox` |
| `lobsta/config.py` | Loads `~/.lobsta/config.toml` into dataclasses; secrets from files or env |
| `lobsta/bot.py` | Telegram long-poll loop, pairing gate, commands, one worker thread per chat |
| `lobsta/agent.py` | The loop: model → tool calls → results → model …; history window; uploads |
| `lobsta/llm.py` | OpenAI-compatible `/chat/completions` client; requests cancellable from another thread |
| `lobsta/store.py` | Conversations as folders: `history.jsonl` + `workspace/`; per-chat `state.json` |
| `lobsta/access.py` | `allowed-users` file and one-time pairing codes |
| `lobsta/telegram.py` | Bot API client (JSON + multipart uploads), Markdown → Telegram HTML |
| `lobsta/tools/` | `calc`, `web` (web_search, fetch), `sandbox` (python, bash, send_file) |
| `lobsta/data/` | Sandbox `Dockerfile`, `config.example.toml` |

## A message, end to end

1. `bot.run` long-polls `getUpdates`. Updates from non-private chats or unpaired users are
   dropped (a `/pair CODE` from an unpaired user is checked against `pairing-code`).
2. Commands are handled at once in the poll thread (`/stop` must work while a reply runs).
   Other messages go to the chat's `Worker` queue, so one chat is processed in order while
   different chats run in parallel.
3. The worker saves photos/files into the conversation's `workspace/`, appends the user message
   to `history.jsonl`, and calls `agent.run`.
4. `agent.run` sends the system prompt plus `window(conversation)` and the tool schemas.
   - `window` resolves the current turn's images to data URLs (vision models only), shortens
     tool output and drops reasoning from earlier turns, closes tool calls left unanswered by a
     `/stop`, and trims from the oldest user turn to fit ~60% of the model's context.
5. Each tool call is run, its (clipped) output appended as a `tool` message, and the model is
   called again, until it answers in plain text or `max_steps` is reached.
6. The status line ("🔎 …", "🐍 …") is edited as tools run and deleted before the answer.

Everything the model saw and said is in `history.jsonl`, one JSON object per line.

## Sandbox

One container per conversation (`lobsta-<chat>-<conversation>`), started on the first
python/bash call from `lobsta-sandbox:1` with the workspace bind-mounted at `/workspace`.
Commands run via `docker exec … timeout -k 5 <n> …`; `/stop` kills them. A janitor thread
removes containers idle for `idle_minutes`; `lobsta stop` removes all. Files persist on the
host. Each python call is a fresh process (no notebook state): the model is told to keep state
in files. On Windows with Docker inside WSL, set `docker = "wsl docker"`; host paths are
translated to `/mnt/<drive>/…`.

## Design decisions

| Decision | Why | Rejected |
|---|---|---|
| Standard library only | Nothing to install or audit; runs anywhere Python 3.11+ does. | `python-telegram-bot`, `openai`, `httpx` (convenient, but dependencies for ~200 lines of HTTP). |
| OpenAI-compatible API only | Every local server and most cloud providers speak it; models are config, not code. | Provider SDKs. |
| Non-streaming replies | Telegram shows whole messages; a status line covers progress. Simpler and cancellable. | Streaming with message edits (rate limits, flicker). |
| Docker sandbox per conversation | Real Linux, real isolation, files on the host; disposable. | Running code on the host; Jupyter kernels (state, but heavier and leakier). |
| Exa MCP for search and fetch | Free without a key, good results, works behind VPNs; sites see Exa, not you. | Scraping DuckDuckGo (blocks VPN IPs), self-hosted SearXNG (extra service). |
| Plain files for state | Inspectable with `cat`; trivial backup; no migrations. | SQLite. |
| Own small project, not a Hermes fork | Hermes is ~1.2M lines with Telegram, sandbox and agent intertwined; cutting it down would be a rewrite of code we don't understand. | Forking Hermes Agent / OpenClaw. |

## Not done (yet)

Voice messages, scheduled tasks, MCP tools, other chat platforms, autostart helpers.
