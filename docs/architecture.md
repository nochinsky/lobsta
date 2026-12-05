# Architecture

## Modules

| File | Job |
|---|---|
| `lobsta/cli.py` | `lobsta` (run in the foreground, banner), `setup`, `doctor`, `eval`, `config`, `sandbox` |
| `lobsta/bot.py` | Telegram long-poll loop, pairing gate, commands and buttons, one worker thread per chat |
| `lobsta/agent.py` | System prompt; the loop model → tool calls → results → model …; history window; uploads |
| `lobsta/llm.py` | OpenAI-compatible `/chat/completions` client; requests cancellable from another thread |
| `lobsta/config.py` | `~/.lobsta/config.toml` → dataclasses: models (with effort levels), search, sandbox |
| `lobsta/store.py` | Conversations as folders (`history.jsonl` + `workspace/`); listing and switching |
| `lobsta/access.py` | `allowed-users` file and one-time pairing codes |
| `lobsta/telegram.py` | Bot API client (JSON + multipart uploads), Markdown → Telegram HTML |
| `lobsta/evals.py` | `lobsta eval`: realistic cases (`data/evals.toml`) scored on tool choice and answers |
| `lobsta/tools/` | `web` (web_search, fetch: Exa, Brave, SearXNG), `sandbox` (python, send_file), `calc` |
| `lobsta/data/` | Sandbox `Dockerfile`, `config.example.toml`, `evals.toml` |

## Running

`lobsta` runs in the foreground: it checks Telegram, each model server, search and the sandbox,
prints a short banner, and logs one line per answered message (who, tools, time, model, effort).
Ctrl+C or SIGTERM stops it and removes its sandbox containers. A lock file keeps a second copy
from polling the same bot token (Telegram allows one poller; a conflict is reported clearly).
Model servers may start before or after lobsta: an unreachable server only fails the messages
sent to it, with a clear reply, until it is up. Keep it running with `tmux`/`screen` if needed.

## A message, end to end

1. `bot.run` long-polls `getUpdates` (messages and button taps). Non-private chats and unpaired
   users are dropped (a `/pair CODE` from an unpaired user is checked against `pairing-code`).
2. Commands and taps are handled at once in the poll thread (`/stop` must work mid-answer).
   Messages — and conversation changes from `/new` and `/sessions` — go to the chat's `Worker`
   queue, so each chat is processed in order while different chats run in parallel.
3. The worker saves photos/files into the conversation's `workspace/`, appends the user message
   to `history.jsonl`, and calls `agent.run` with the chat's model and effort level.
4. `agent.run` sends the system prompt, `window(conversation)`, the tool schemas and the effort
   level's request fields. `window` resolves the current turn's images to data URLs (vision
   models only), shortens old tool output, drops old reasoning, closes tool calls left
   unanswered by a `/stop`, and trims from the oldest turn to fit ~60% of the context (text
   counted as written, an image at a fixed ~1,000 tokens). If the current turn alone is too
   long (a research turn with many pages), its oldest tool results are shortened.
5. Each tool call runs, its output (clipped to 6,000 characters) is appended as a `tool`
   message, and the model is called again — until it answers in plain text or `max_steps` (20)
   is reached, when it is asked to summarize. An identical call repeated in the same turn is
   not re-run; the model is told to use the earlier result.
6. A status line ("🔎 …", "🐍 …") is edited as tools run and deleted before the answer.

## Harness design (conversation first)

lobsta is a chat assistant that sometimes needs a tool, not an autonomous agent, and it is
tuned so small local models work:

- **Few, non-overlapping tools.** Tool-calling accuracy drops as tools are added, most for small
  models. Four tools; one way to run code (Python; no shell tool); `calc` only without a sandbox.
- **A short system prompt** (~130 words): who it is and the date, then one line per enabled tool
  (front-loaded — small models follow the first rules best), then honesty, tone and Telegram
  formatting. No edge-case lists. Measured with reasoning off (5 cases: small talk and
  arithmetic, two runs each): tool rules first passed 9/10, tool rules last 7/10.
  `~/.lobsta/system.md` replaces it for people who want their own.
- **Small tool output** and **shortened old results** keep the context on the conversation.
- **Bounded turns:** 20 steps (room for research: several searches and pages), duplicate-call
  guard, `/stop`, per-call timeouts.
- **Measured, not guessed:** `lobsta eval` per model and effort level.

## Reasoning effort

Servers disagree on how to ask for it: OpenAI and OpenRouter use `reasoning_effort`
(OpenRouter also `reasoning.effort`); Ollama maps `reasoning_effort` on its OpenAI endpoint;
llama.cpp and vLLM pass `chat_template_kwargs` to the model's chat template (`enable_thinking`
for Qwen, `reasoning_effort` for gpt-oss and some custom templates). So a model's config lists
its levels as request fields (`[models.X.effort]`), setup fills them from a preset, and
`/effort` shows exactly those. `lobsta eval --effort LEVEL` checks each level works — e.g. it
found that llama.cpp rejects `reasoning_effort = "off"` for Qwen (it sends
`enable_thinking=true` by default), so "off" must be `enable_thinking = false`.

## Conversations

A conversation is a folder `chats/<chat>/<YYYYmmdd-HHMMSS>/` with `history.jsonl` (every
message the model saw or wrote) and `workspace/` (the sandbox's `/workspace`). `state.json`
holds the current conversation, model and effort. `/sessions` lists the 8 most recently used
non-empty conversations (title = first message) as buttons; switching only changes
`state.json`. `/new` refuses to create a second empty conversation.

## Sandbox

One container per conversation (`lobsta-<chat>-<conversation>`), started on the first python
call from `lobsta-sandbox:1` with the workspace bind-mounted at `/workspace`, with internet.
It runs as the host user (so files it writes stay yours; rootless Docker and Podman map users
themselves) with all capabilities dropped and `HOME=/tmp` (pip falls back to a user install).
Code runs via `docker exec … timeout -k 5 <n> python -`; `/stop` kills it. Containers idle for
`idle_minutes`, or of a conversation you leave, are removed; files stay. Each call is a fresh
process (state lives in files). Setup pulls the published image
(`ghcr.io/nochinsky/lobsta-sandbox`) when available, else builds `lobsta/data/Dockerfile`.

## Search

`web_search` uses Exa's free MCP endpoint by default (no key; an API key raises limits), or the
Brave Search API, or your own SearXNG. With Exa, `fetch` reads pages through Exa (handles
JavaScript pages and PDFs; sites see Exa, not you); otherwise, and when Exa can't read a page,
it downloads the page directly, from public addresses only (also after redirects): a page the
model read must not steer it to services on this machine or the local network.

## Design decisions

| Decision | Why | Rejected |
|---|---|---|
| Foreground command, no daemon | Simple to understand and stop; logs where you look; on WSL an open terminal keeps WSL alive. | systemd service (WSL stops idle distros even with services; extra moving parts). Maybe later as an option. |
| Standard library only | Nothing to install or audit; runs anywhere Python 3.11+ does. | `python-telegram-bot`, `openai`, `httpx`. |
| OpenAI-compatible API only | Every local server and most clouds speak it; models are config, not code. | Provider SDKs. |
| Effort as per-model request fields | Servers differ; config can express any of them. | Guessing per server type; a single on/off switch. |
| `/sessions` buttons | Works in every Telegram app. | Telegram topics in bot chats (Bot API 9.3+): nicer, but needs per-user BotFather setup and had regressions in 2026. |
| Docker sandbox per conversation, internet on | Real Linux, real isolation, files on the host; pip and downloads work. | Code on the host; network-less sandboxes (break pip, confuse models). |
| Python only, no bash tool | One code tool; overlapping tools hurt small models. | Separate python and bash tools. |
| Non-streaming replies | Telegram shows whole messages; a status line covers progress. | Streaming via message edits (rate limits, flicker). |
| Plain files for state | Inspectable with `cat`; trivial backup; no migrations. | SQLite. |
| Linux only (Windows via WSL2) | One code path; native Docker. | Native Windows. |
| Own small project, not a Hermes fork | Hermes is ~1.2M lines with everything intertwined. | Forking Hermes Agent / OpenClaw. |

## Not done (yet)

Voice messages, scheduled tasks, MCP tools, other chat platforms, memory across conversations,
an optional background service.
