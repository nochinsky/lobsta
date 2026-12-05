# Architecture

## Modules

| File | Job |
|---|---|
| `lobsta/cli.py` | `setup`, `run`, systemd `service`/`start`/`stop`, `status`, `doctor`, `eval`, `sandbox` |
| `lobsta/evals.py` | `lobsta eval`: realistic cases (`data/evals.toml`) scored on tool choice and answers |
| `lobsta/config.py` | Loads `~/.lobsta/config.toml` into dataclasses; secrets from files or env |
| `lobsta/bot.py` | Telegram long-poll loop, pairing gate, commands, one worker thread per chat |
| `lobsta/agent.py` | The loop: model → tool calls → results → model …; history window; uploads |
| `lobsta/llm.py` | OpenAI-compatible `/chat/completions` client; requests cancellable from another thread |
| `lobsta/store.py` | Conversations as folders: `history.jsonl` + `workspace/`; per-chat `state.json` |
| `lobsta/access.py` | `allowed-users` file and one-time pairing codes |
| `lobsta/telegram.py` | Bot API client (JSON + multipart uploads), Markdown → Telegram HTML |
| `lobsta/tools/` | `web` (web_search, fetch), `sandbox` (python, send_file), `calc` (only without a sandbox) |
| `lobsta/data/` | Sandbox `Dockerfile`, `config.example.toml`, `evals.toml` |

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
5. Each tool call is run, its output (clipped to 6,000 characters) appended as a `tool`
   message, and the model is called again, until it answers in plain text or `max_steps` (8)
   is reached; then it is asked to summarize. An identical call repeated in the same turn is
   not re-run — the model is told to use the earlier result (small models loop otherwise).
6. The status line ("🔎 …", "🐍 …") is edited as tools run and deleted before the answer.

Everything the model saw and said is in `history.jsonl`, one JSON object per line.

## Harness design (conversation first)

lobsta is a chat assistant that sometimes needs a tool, not an autonomous agent. The harness
follows that, and is tuned so that small local models work:

- **Few, non-overlapping tools.** Tool-calling accuracy drops as tools are added, most for small
  models. Four tools; one way to run code (Python — no separate shell tool); `calc` appears only
  when there is no sandbox.
- **Short, clear descriptions** that say *when* to use each tool; the system prompt adds one line
  per enabled tool and says when *not* to (e.g. calculate with python, never in your head).
- **Small tool output** (6,000 characters, head and tail kept) and **shortened old results** in
  the history window, so the context stays on the conversation.
- **Bounded turns:** 8 steps, duplicate-call guard, `/stop`, per-command timeouts.
- **Measured, not guessed:** `lobsta eval` checks tool choice (including "no tool needed") and
  answers per model; run it before switching models.

## Sandbox

One container per conversation (`lobsta-<chat>-<conversation>`), started on the first python
call from `lobsta-sandbox:1` with the workspace bind-mounted at `/workspace`. Code runs via
`docker exec … timeout -k 5 <n> python -`; `/stop` kills it. A janitor thread removes containers
idle for `idle_minutes`; stopping lobsta removes all. Files persist on the host. Each python
call is a fresh process (no notebook state): the model is told to keep state in files.

## Running

`lobsta service install` writes a systemd user unit (`~/.config/systemd/user/lobsta.service`)
that runs `python3 -m lobsta run` from the checkout, restarts it on failure and starts it at
boot (with lingering enabled). Logs go to the journal. `lobsta run` holds a lock so two bots
never poll the same token. Windows: see [wsl.md](wsl.md).

## Design decisions

| Decision | Why | Rejected |
|---|---|---|
| Standard library only | Nothing to install or audit; runs anywhere Python 3.11+ does. | `python-telegram-bot`, `openai`, `httpx` (convenient, but dependencies for ~200 lines of HTTP). |
| OpenAI-compatible API only | Every local server and most cloud providers speak it; models are config, not code. | Provider SDKs. |
| Non-streaming replies | Telegram shows whole messages; a status line covers progress. Simpler and cancellable. | Streaming with message edits (rate limits, flicker). |
| Docker sandbox per conversation | Real Linux, real isolation, files on the host; disposable. | Running code on the host; Jupyter kernels (state, but heavier and leakier). |
| Python only, no bash tool | One code tool; overlapping tools hurt small models. ChatGPT's sandbox was Python-only for years. | Separate python and bash tools. |
| Linux only (Windows via WSL2) | systemd, journald, native Docker, one code path to test. | Native Windows (detached processes, lock files, WSL path translation). |
| Exa MCP for search and fetch | Free without a key, good results, works behind VPNs; sites see Exa, not you. | Scraping DuckDuckGo (blocks VPN IPs), self-hosted SearXNG (extra service). |
| Plain files for state | Inspectable with `cat`; trivial backup; no migrations. | SQLite. |
| Own small project, not a Hermes fork | Hermes is ~1.2M lines with Telegram, sandbox and agent intertwined; cutting it down would be a rewrite of code we don't understand. | Forking Hermes Agent / OpenClaw. |

## Not done (yet)

Voice messages, scheduled tasks, MCP tools, other chat platforms, memory across conversations.
