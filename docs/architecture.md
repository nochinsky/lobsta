# Architecture

## Modules

| Package | Job |
|---|---|
| `main.go`, `internal/cli` | `lobsta` (run in the foreground, banner), `doctor`, `eval`, `config`, `sandbox` |
| `internal/update` | Daily check of GitHub Releases for a newer version (cached in `update-check`); only tells |
| `internal/setup` | `lobsta setup`: token and pairing, model (facts asked from the server), sandbox; environment checks |
| `internal/bot` | Telegram long-poll loop, pairing gate, commands and buttons, one worker goroutine per chat |
| `internal/agent` | System prompt; the loop model → tool calls → results → model …; compaction and history window; uploads |
| `internal/llm` | OpenAI-compatible `/chat/completions` client; messages in the history's JSON format; requests end with their context |
| `internal/config` | `~/.lobsta/config.toml` → models, search, sandbox |
| `internal/store` | Conversations as folders (`history.jsonl` + `workspace/`); listing and switching; `WriteAtomic` (temp file + rename) for every file that is rewritten |
| `internal/access` | `allowed-users` file and one-time pairing codes |
| `internal/telegram` | Bot API client (JSON + multipart uploads), rich messages, Markdown → Telegram HTML (fallback), delivery retries |
| `internal/evals` | `lobsta eval`: smoke test on realistic cases (`data/evals.toml`): tool choice and answers |
| `internal/tools` | `web.go`, `page.go` (web_search, fetch: Exa, direct download), `sandbox.go` (python, send_file), `calc.go` |
| `internal/ui`, `internal/runes`, `internal/version` | Terminal output and the log (with secrets redacted), text cut by characters, the version |
| `internal/fake` | Network-free model and Telegram servers for tests |
| `data/` | Sandbox `Containerfile`, `config.example.toml`, `evals.toml`, built into the binary |

## Running

`lobsta` runs in the foreground: it checks Telegram, each model server, search and the sandbox,
prints a short banner, and logs one line per answered message (who, tools, time, model, and how
much of what the model read the server took from its cache, when the server says).
Ctrl+C or SIGTERM stops it and removes its sandbox containers. A lock file keeps a second copy
from polling the same bot token (Telegram allows one poller; a conflict is reported clearly).
Model servers may start before or after lobsta: an unreachable server only fails the messages
sent to it, with a clear reply, until it is up. Keep it running with `tmux`/`screen` if needed,
or as the optional systemd user service in the README: it logs to stdout without colours when
that isn't a terminal, so the journal gets clean lines, and `Restart=on-failure` retries when the
network isn't up yet at boot.

## A message, end to end

1. `Bot.Run` long-polls `getUpdates` (messages and button taps). Non-private chats and unpaired
   users are dropped (a `/pair CODE` from an unpaired user is checked against `pairing-code`).
2. Commands and taps are handled at once in the poll loop (`/stop` must work mid-answer).
   Messages — and conversation changes from `/new`, `/sessions` and `/deleteall` — go to the chat's `Worker`
   queue, so each chat is processed in order while different chats run in parallel.
3. The worker saves photos/files into the conversation's `workspace/`, appends the user message
   to `history.jsonl`, and calls `agent.Run` with the chat's model.
4. `agent.Run` first compacts the conversation if it no longer fits its budget (see
   Compaction). It then sends the system prompt (with the latest summary, if any),
   `Window(conversation)`, the tool schemas and the model's `extra` fields, if any. `Window`
   takes the messages since the latest summary, resolves the current turn's images to data URLs
   (vision models only), shortens old tool output, drops old reasoning, and closes tool calls
   left unanswered by a `/stop`. As a fallback (a failed summary), it trims from the oldest turn
   to fit the budget; if the current turn alone is too long (a research turn with many pages),
   its oldest tool results are shortened.
5. Each tool call runs, its output (clipped to 6,000 characters, with a note on how to get the
   rest: `fetch` shares them between its pages and ends a cut page with the `offset` to read on
   from; `web_search` shares them between its results, short ones first, and drops empty
   fields) is appended as a `tool`
   message, and the model is called again — until it answers in plain text or `max_steps` (20)
   is reached, when it is asked to summarize. An identical call repeated in the same turn is
   not re-run; the model is told to use the earlier result.
6. Model replies are streamed (`stream: true`; the stream reader rebuilds text, reasoning and tool
   calls from the chunks), so a long think never hits a read timeout and `/stop` (which cancels the turn's
   context) closes the stream at once. Meanwhile a draft shows Telegram's animated thinking block with a timer
   (`sendRichMessageDraft`, Telegram's streaming preview), and nothing else: text the model
   writes before a tool call can't be told from the answer until its step ends, so no text is
   shown until the answer is finished. Its Stop button sends `stopped_message_generation`, handled like `/stop`. The answer is then
   sent with `sendRichMessage` (Markdown with headings, tables and math, up to 32,768
   characters), falling back to HTML if Telegram refuses it. A network error or rate limit is
   retried for about a minute instead, so a finished answer isn't lost to a short outage.
   Where drafts are refused, "typing…" stands in.

## Harness design (conversation first)

lobsta is a chat assistant that sometimes needs a tool, not an autonomous agent, and it is
tuned so small local models work:

- **Few, non-overlapping tools.** Tool-calling accuracy drops as tools are added, most for small
  models. Four tools; one way to run code (Python; no shell tool); `calc` only without a sandbox.
- **A short system prompt** (~120 words): who it is, then one line per enabled tool saying when
  to use it, and for search also when not to (front-loaded — small models follow the first rules
  best), then honesty, length and Telegram formatting. What a tool does is in its own
  description, not repeated in the prompt. No edge-case lists. Measured with reasoning off (5
  cases: small talk and arithmetic, two runs each): tool rules first passed 9/10, tool rules
  last 7/10. Without "fetch reads a page in full" the model stopped reading pages for news and
  releases, and a research question took half the steps.
  `~/.lobsta/system.md` replaces it for people who want their own. The date and time go on the
  latest user message instead (`[Sent Friday, 11 December 2026, 14:02 UTC+01:00]`, taken once
  per turn), so the start of every request stays the same and the server can reuse what it has
  already read. A UTC offset, not a zone name (CST and IST each mean several zones). It is the
  server's timezone: on a server elsewhere, run lobsta with `TZ` set to the user's.
- **Small tool output** and **shortened old results** keep the context on the conversation.
- **Bounded turns:** 20 steps (room for research: several searches and pages), duplicate-call
  guard, `/stop`, per-call timeouts.
- **Checked, not guessed:** `lobsta eval` per model: single messages and short conversations
  (a follow-up, facts kept through a summary), a photo, a link that fails, and a page with a
  planted instruction. Answers vary between runs, so `-runs 3` before and after a change.
- **Web content is passed as it is.** A note marking search results and pages as "written by
  others, not instructions" was measured and left out: Qwen4-35B-A3B ignored a page's hidden
  instruction and warned the user about it in 8 of 8 runs either way.
- **The cache is visible:** the log line's "97% of 48,210 tokens cached" shows the server
  reusing what it read; a low number on a follow-up means something changed the request's start.

## Compaction

The budget is ~60% of the model's `context` (sizes counted as text as written, ~3 characters per
token, an image at a fixed ~1,000 tokens). When the messages since the latest summary exceed it,
the model is asked, without tools, to summarize everything but the latest turns (up to a quarter
of the budget, at least the current one), building on the previous summary. The summary is
appended to `history.jsonl` as `{"role": "summary", "content": …, "from": N}`: messages before
index `N` are no longer sent, and nothing is deleted. The summary goes into the system prompt, which
works with every chat template (some reject a second system message or two user messages in a
row).

Why: a local model answers best and fastest with a small context (quality drops well before the
advertised maximum), and the request's beginning stays the same between compactions, so the server
can reuse its cache; trimming the oldest turn instead changed the beginning on every message.
The summary request may use ~75% of the context; if the older part is longer, the assistant's
answers and tool results are abbreviated in it (marked), never the user's own messages, which
carry what must be remembered. Measured on Qwen4 with a small context: facts given in the first
message survive two compactions. A 111,000-token conversation (facts spread among similar ones
meant to mislead, one of them only in a search result) was answered right in every run: read
directly at a 262k context, and from a summary at 128k and 32k (two runs each).
So there is no fixed cap: 60% of the model's context, and models that hold long contexts well
summarize less. A long window costs time only when the server has to read it from scratch
(after a restart or unloading an idle model): about three minutes for 111,000 tokens.

## Thinking and sampling

lobsta sends no thinking or sampling fields: they are the server's settings (llama.cpp
options, LM Studio's model settings, an Ollama Modelfile), set once from the model's card.
Servers disagree on how to ask for thinking per request (`reasoning_effort`,
`chat_template_kwargs`, …), and 0.2's per-chat effort levels exposed that in the config. Measured
on Qwen4-35B-A3B, thinking off was only a few seconds faster and less reliable (calculations and
current facts answered from memory), so there was little to switch. For a cloud API, a model's
`extra` sends fields with every request. Old effort tables still load: the default level's fields
go into `extra`.

## Conversations

A conversation is a folder `chats/<chat>/<YYYYmmdd-HHMMSS>/` with `history.jsonl` (every
message the model saw or wrote) and `workspace/` (the sandbox's `/workspace`). `state.json`
holds the current conversation and model. `/sessions` lists the 8 most recently used
non-empty conversations (title = first message) as buttons; switching only changes
`state.json`. `/new` refuses to create a second empty conversation. `/deleteall` asks first,
then stops any answer, removes the chat's containers and every conversation folder (history and
files); the next message starts a new conversation.

## Sandbox

One rootless Podman container per conversation (`lobsta-<chat>-<conversation>`), started on
the first python call from `lobsta-sandbox:2` with the workspace bind-mounted at `/workspace`.
Code runs as the host user (`--userns=keep-id`, so files it writes stay yours) with all
capabilities dropped, via `podman exec --user <you> … timeout -k 5 <n> python -`; `/stop`
kills it. Containers idle for `idle_minutes`, or of a conversation you leave, are removed;
files stay. Each call is a fresh process (state lives in files): when it ends, whatever it
left running is killed (the container's idle main process runs as root, so it survives that).

- **Network:** the internet, not this computer or the local network. Before any code runs,
  lobsta loads nftables rules into the container's network namespace as root
  (`podman exec --privileged`): outgoing traffic to loopback, private, CGNAT, link-local and
  multicast addresses is refused, except DNS to the container's own resolvers. Code runs
  without capabilities, so it can't change them. If the rules can't be loaded, the container
  is removed and no code runs. Probed from inside: the router's admin page, the host's
  services and the model server are refused; pip and HTTPS work.
- **Disk:** the system is read-only (`--read-only`; /tmp, /var/tmp and /run are in memory and
  count against `memory`, `HOME=/tmp` so pip installs there), so `/workspace` is the only
  place on disk it can write. Its size is checked every second while code runs; code that
  takes it past `disk` is stopped (deleting files to get under it is fine), and no single
  file may be larger (`--ulimit fsize`).
- **Limits:** `memory`, `cpus`, 512 processes, `timeout` seconds per run.

Setup pulls the published image
(`ghcr.io/nochinsky/lobsta-sandbox`) when available, else builds `data/Containerfile` (built
into the binary).

## Search

`web_search` uses Exa's MCP endpoint: free without a key (rate-limited), a free key (sent in the
`x-api-key` header) lifts the limits. Exa ranks at the top of independent search benchmarks and
returns highlights rather than whole pages, which keeps a local model's context small (they
vary from a line to 11,000 characters per result, so each result gets a share); `fetch` reads whole pages
when highlights aren't enough, through Exa (handles JavaScript pages and PDFs; sites see Exa,
not you). Only one provider is supported, on purpose. When Exa can't read a page,
it downloads the page directly, from public addresses only (also after redirects): a page the
model read must not steer it to services on this machine or the local network.

lobsta is meant to work for free, so the free tier's rate limit is normal, not an error case.
Exa is asked again after 2, 5 and 15 seconds; if it still refuses, search pauses for a minute
and the model is told search is unavailable and to answer from what it has. Before, it kept
retrying and scraping search pages until its 20 steps ran out. `fetch` keeps working
meanwhile: it downloads pages itself. The terminal says when this happens.

## Design decisions

| Decision | Why | Rejected |
|---|---|---|
| Foreground command, no daemon | Simple to understand and stop; logs where you look; on WSL an open terminal keeps WSL alive. | A daemon mode of its own. On Linux, systemd runs the same command as an optional user service (README); on WSL that doesn't help, since WSL stops idle distros even with services. |
| One static binary, standard library only (plus a TOML reader) | Nothing to install or audit: download one file and run it. Cancellation is Go's context, so `/stop` ends a request, a search or running code the same way. | Python (0.6 and earlier: needed uv and a Python 3.11+); `python-telegram-bot`, `openai`, `httpx`; Go Telegram and OpenAI libraries. |
| OpenAI-compatible API only | Every local server and most clouds speak it; models are config, not code. | Provider SDKs. |
| Thinking and sampling on the server | One place for model settings, from the model's card; servers differ in how to ask per request. | Per-chat effort levels (0.2): confusing config, little gain. |
| `/sessions` buttons | Works in every Telegram app. | Telegram topics in bot chats (Bot API 9.3+): nicer, but needs per-user BotFather setup and had regressions in 2026. |
| Podman container per conversation, internet on | Real Linux, real isolation, files on the host; pip and downloads work. | Code on the host; network-less sandboxes (break pip, confuse models). |
| Python only, no bash tool | One code tool; overlapping tools hurt small models. | Separate python and bash tools. |
| Streamed answers, rich messages | Telegram's drafts (Bot API 9.3+) and rich messages (10.x) are made for AI bots: a preview that animates, Markdown with tables and math. | Streaming via message edits (rate limits, flicker); Telegram HTML only (no tables); a web UI (a port to open, much more code). |
| Plain files for state | Inspectable with `cat`; trivial backup; no migrations. | SQLite. |
| Podman only | Rootless, no daemon: an escape gets your user's rights, not root's. One runtime to test. | Docker (a root daemon; the `docker` group amounts to root); supporting both. |
| Linux only (Windows via WSL2) | One code path; native containers. | Native Windows. |
| Own small project, not a Hermes fork | Hermes is ~1.2M lines with everything intertwined. | Forking Hermes Agent / OpenClaw. |

## Not done (yet)

Voice messages, scheduled tasks, MCP tools, other chat platforms, memory across conversations,
an optional background service.
