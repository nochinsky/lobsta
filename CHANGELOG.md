# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org/); before 1.0,
minor versions may change the config format (old formats keep loading where possible).

## 0.7.0 — 2026-12-12

### Changed
- **lobsta is one file now.** It was rewritten in Go: a single static binary, with no Python
  or uv to install. The installer downloads it from the GitHub release (checked against its
  `SHA256SUMS`) into `~/.local/bin`; running the installer again updates it. Settings,
  conversations, paired accounts and the sandbox image are kept and read as they are; the
  installer removes the earlier Python package (uv or pipx). Commands, Telegram behaviour,
  tools, the system prompt and the config file are unchanged.
- The daily update check asks GitHub's latest release instead of PyPI, and the update command
  it shows is the installer.
- `/stop` ends a model request, a search or running Python the same way (the turn's context),
  and stops the sandbox's code once instead of up to three times.
- A Telegram server error (HTTP 5xx) is retried like a network blip, instead of failing the
  answer.
- `fetch`'s direct download checks the address it actually connects to, so a name that
  resolves to a local address after the check is refused too.
- The "Podman is not installed" hint names this system's package manager (pacman, dnf, zypper
  or apt).
- `calc` works out powers with a whole exponent exactly before rounding, like Python's `pow`
  (compound interest came out a few digits off at the end); its errors are plain sentences,
  without Python's exception names. Complex numbers are refused.

## 0.6.5 — 2026-12-11

### Added
- **Optional: start lobsta with your computer.** The README shows how to run it as a systemd
  user service, with its log in the journal. lobsta itself is unchanged: still a foreground
  command. The uninstaller stops and removes that service if you made one.

### Changed
- README: installing by hand names Podman for any distribution, not only apt; updating explains
  `--no-cache` for when uv doesn't see a version that was just released.
- "Already running" says it may be running as a service, not only in another terminal.

## 0.6.4 — 2026-12-11

### Changed
- **The model can read a long page to the end.** `fetch` takes an `offset`, and a cut page ends
  with the one to read on from. Before, only a page's first ~6,000 characters could be read
  (Exa's own note named a tool the model doesn't have). New eval case: the end of a long page.
- **Search copes with Exa's free-tier rate limit.** Exa is asked again after 2, 5 and 15
  seconds; if it still refuses, search pauses for a minute and the model is told to answer from
  what it has. Before, it kept retrying and scraping search pages until its 20 steps ran out.
  Reading pages keeps working meanwhile.

## 0.6.3 — 2026-12-11

### Added
- **`/deleteall` deletes all your conversations and their files.** It asks first, then stops
  any answer being written, removes the chat's sandbox containers and every conversation, and
  your next message starts a new one. Your model choice stays. Telegram keeps its own copy of
  the chat: clear that in the Telegram app.

## 0.6.2 — 2026-12-11

### Changed
- **The model gets the date and time with your message, in an unambiguous form:**
  `[Sent Friday, 11 December 2026, 14:32 UTC+02:00]` instead of the date in the system prompt
  and `[Sent at 14:32 CET]`. Zone names like CST and IST each mean several zones; an offset
  doesn't. It is the computer's timezone: if lobsta runs elsewhere (a server), start it with
  `TZ` set to yours, e.g. `TZ=Europe/Berlin lobsta`. A custom `system.md` using `{date}` keeps
  working.
- **A shorter system prompt** (~120 words, was ~150). Each tool line now says only when to use
  the tool; what it does is in the tool's own description, no longer said twice. Search also
  says when not to: explanations, writing and advice come from what the model knows.
  Calculations go through Python without "never in your head", which made the model
  double-check things it was given. Measured with `lobsta eval --runs 3` on Qwen4-35B: 71 of 72
  runs passed, against 67 of 69 before.
- **Every search result gets its share of the space.** Results were cut as one block, so a long
  first result could leave the ones after it with a quarter of their text. Short results are now
  kept whole and the rest share the remaining space, empty "N/A" fields are dropped, and a cut
  result says that fetching the URL reads more of it.
- **lobsta installs with [uv](https://docs.astral.sh/uv/) instead of pipx.** uv brings its own
  Python when the system's is older than 3.11, so the installer now works on Ubuntu 22.04,
  Debian 11 and other systems where it used to stop. Running the installer again moves an
  existing pipx install to uv; `pipx upgrade lobsta` keeps working for those who don't. Update
  with `uv tool upgrade lobsta`.

### Added
- `lobsta eval`: a `date` case (the model knows what day it is), and `uses = [...]` for tools
  that must all be used: the research case now has to read pages, not only search highlights.
  24 cases.

## 0.6.1 — 2026-12-07

### Fixed
- `lobsta doctor` said "Exa (your key)" even when the key had no credits left, because lobsta
  quietly falls back to Exa's free tier then. It now says so, and so does the terminal, once,
  the first time a search falls back.

## 0.6.0 — 2026-12-07

After updating, run `lobsta sandbox build` once: Python needs the new sandbox image
(`lobsta-sandbox:2`). The old one can go: `podman rmi lobsta-sandbox:1`.

### Security
- The Python sandbox can no longer reach your computer or your local network. It could open
  your router's admin page, and any other device on your network with a web page. A firewall
  inside the container, set up before any code runs and out of the code's reach, now refuses
  local, private and link-local addresses. The internet works as before (pip, downloads, APIs).
- The sandbox could fill your disk: what the code wrote, inside the container or in the
  conversation's files, had no limit. The container's system is now read-only (temporary
  files are in memory), and a conversation's files are limited to 5 GB: code that goes past
  that is stopped. Change it with `disk` under `[sandbox]`.
- Processes that code started in the background kept running (and could keep writing) after
  its run. They are now stopped when the run ends.

## 0.5.10 — 2026-12-07

### Added
- The terminal's line for each answer says how much of what the model read the server took
  from its cache, e.g. "(qwen4-35b, 92% of 1,980 tokens cached)": the server reusing its work
  keeps follow-ups fast. llama.cpp, vLLM and others report it; nothing is shown otherwise.
- `lobsta eval` checks more of real use: short conversations (a follow-up; facts kept through a
  summary), a photo (vision models), a link that can't be read (the model must say so) and a
  page with a hidden instruction for AI assistants (the model must answer, not obey). 23 cases.
- `lobsta eval --runs 3` runs each case several times: answers vary between runs, and "2/3"
  tells a shaky case from a solid one.

## 0.5.9 — 2026-12-07

### Changed
- While lobsta works, Telegram shows only "Thinking" and a timer, then the whole answer. Text
  the model wrote before using a tool (often a bold line like "Nice — first results…") flashed
  in the preview and vanished, because it can't be told from the answer until the step ends.
  A stopped answer now always says "Stopped.".

## 0.5.8 — 2026-12-07

### Fixed
- `/stop` (or the Stop button) while the model was thinking or writing sent "(empty answer)"
  or a half-written answer as if it were finished: a stopped reply now ends as "Stopped.", or
  as the text so far marked "(stopped)".
- `fetch` lost text without saying so: results are cut to 6,000 characters, but it asked for
  8,000 per page, so one page lost its middle and with several, whole pages vanished. The
  pages now share the 6,000, and the model is told which pages were cut and how to read more
  of one. Its `max_chars` parameter is gone.

### Changed
- The model knows the time: the latest message carries when it was sent
  (`[Sent at 14:02 CET]`). It stays out of the system prompt, so the server can keep reusing
  what it has already read.
- Python output too long to return says how to see the rest.

## 0.5.7 — 2026-12-07

### Changed
- **Plain and quiet.** While lobsta works, Telegram shows just "Thinking" and a timer until the
  answer starts: no list of steps, no line of the model's thinking.
- No emoji from lobsta, in Telegram or the terminal. A message sent while lobsta is answering
  no longer gets a reaction (reactions can only be emoji); it is still answered next.
- The terminal (startup, `lobsta doctor`, `lobsta setup`) lists checks in aligned columns
  marked ok, warn or fail, coloured in a terminal (`NO_COLOR` turns colour off). The log line
  for each answer names the tools used: `python ×2, web_search`.

## 0.5.6 — 2026-12-07

### Changed
- Python steps in the progress list say just "🐍 Python" (repeats as "×2", "×3"): a line of
  code said little at a glance. The line the model is thinking, shown below, says why.

## 0.5.5 — 2026-12-07

### Fixed
- Python steps in the progress list were labelled with the code's first line, nearly always
  an `import`, so different runs looked the same ("🐍 import subprocess" twice). The label is
  now the code's first comment or statement, imports skipped. The same step repeated in a row
  is shown once, with "×2".

## 0.5.4 — 2026-12-06

### Fixed
- Stopping a summary (`/stop`, or the Stop button) took effect only once the summary was
  written: cancelling now interrupts a model request at once, also while nothing is streamed.
- When summarizing, the latest turns kept word for word were measured with the model's earlier
  thinking, which is never sent again: with a model that thinks a lot, fewer turns were kept
  than fit.

## 0.5.3 — 2026-12-06

### Fixed
- An answer could be lost when the network dropped just as it was being sent (Telegram's
  rate limit too): sending now retries for about a minute. A message Telegram refuses still
  falls back to plain formatting at once.
- A message sent while lobsta was still working on the previous one got no sign that it had
  arrived. It now gets a 👀 reaction, and is answered right after the current reply.

## 0.5.2 — 2026-12-06

### Changed
- **You see what lobsta is doing while it works.** Instead of a still "Thinking…", the preview
  shows the steps taken so far (searches, pages, Python), Telegram's animated thinking block
  with the current activity and a timer, and the line the model is thinking right now.
- Exa's rate limit (HTTP 429) is retried twice, after 2 and 5 seconds, before a search fails.

## 0.5.1 — 2026-12-06

### Fixed
- An Exa key whose account has no credits (Exa's HTTP 402) was rejected in setup as not working,
  and setup kept asking for it. Setup now says the key is valid but the account has no credits,
  and saves it; until the account has credits, searches fall back to Exa's free tier.
- Setup now reads the context length and image support from llama.cpp in router mode (several
  models behind one server; the model's own `--ctx-size`) and from OpenRouter-style model lists.

## 0.5.0 — 2026-12-06

### Changed
- **Web search is Exa only.** Brave and SearXNG are gone: Exa scores at the top of independent
  search benchmarks, Brave no longer has a free tier, and SearXNG is often blocked by the
  engines it queries (and then reports "no results"). Configs that name them now use Exa.
- Setup asks for an optional Exa key (step 3/4), checks it with one search and saves it as
  `exa-key`. Without one, Exa's free tier is used, which is rate-limited. Already set up:
  `lobsta setup` → "add an Exa key".
- The Exa key is sent in a header instead of the URL.

## 0.4.0 — 2026-12-06

### Fixed
- After a crash while a message was being saved, the next message was lost too (it was
  appended to the half-written line). It now starts on a new line.
- `allowed-users`, `state.json`, the token and `config.toml` are written whole (temporary file,
  then rename): a crash can no longer leave them half-written, e.g. unpairing you.

### Added
- **Answers appear as they're written**, in Telegram's streaming preview: "Thinking…" while the
  model thinks, the tool it uses, then the text. A Stop button under it does what `/stop` does.
- **Rich messages:** answers can have headings, tables and math (LaTeX), and be up to 32,768
  characters in one message (was 4,096). Needs an up-to-date Telegram app; if Telegram refuses
  one, the answer is sent the old way.
- **Install and uninstall scripts:** `curl -fsSL …/install.sh | sh` installs what's missing
  (Python 3.11+, pipx, Podman; apt, dnf, pacman or zypper), then lobsta, then starts setup;
  run again, it updates. `uninstall.sh` removes lobsta, its containers and images, and asks
  before deleting `~/.lobsta`.
- **Update check:** once a day lobsta asks PyPI for the latest version and, if it's newer,
  says so when it starts, in `lobsta doctor` and in `/status`. It never updates itself.

### Changed
- **Podman only; Docker is no longer supported.** The sandbox runs in rootless Podman: no
  daemon running as root, and code that escaped a container would only have your user's
  rights (Docker's `docker` group amounts to root). `sandbox.docker` in `config.toml` is
  ignored. To move: `sudo apt install podman`, then `lobsta sandbox build` (Podman keeps its
  own images); `docker rmi lobsta-sandbox:1` frees the old image. The sandbox `Dockerfile` is
  now `Containerfile` (same image).
- **Answers fit the question:** short for simple questions, thorough and structured for complex
  ones (the prompt asked for "concise"). New eval case `table`.
- **Simpler `lobsta setup`:** three steps, and fewer questions.
  - Telegram: after the token, press Start in the bot's chat and confirm it's you. That pairs
    your account; no code to copy (the code still works if you skip this).
  - Model: pick a server from a numbered list (or "another address"). The context length and
    whether the model reads images are read from the server (llama.cpp, vLLM, SGLang, LM Studio,
    Ollama) and asked only when it doesn't say. The model's name in Telegram comes from its id
    (unique; rename it with `lobsta config`). One model per run: `lobsta setup` → add a model.
  - Web search is no longer asked: Exa, free and keyless. Brave or SearXNG: `lobsta config`.
  - The sandbox image is downloaded last, after the settings are saved; Ctrl+C skips it.

## 0.3.1 — 2026-12-05

### Fixed
- `lobsta setup`: pasting the Telegram token (or an API key) looked like it did nothing,
  because the prompt showed no characters at all. Secret prompts now show a `•` per character.
  A token that doesn't look like one, or that Telegram rejects, is asked for again instead of
  ending setup (text with spaces no longer crashes it).

## 0.3.0 — 2026-12-05

### Added
- **On PyPI:** install with `pipx install lobsta`, update with `pipx upgrade lobsta`. The
  sandbox image is published too, so setup downloads it instead of building it.
- Deeper research: up to 20 steps per message (was 8; research questions could hit the limit),
  and a `research` eval case (`min_calls`). A long research turn no longer overflows the
  context: its oldest page reads are shortened first. (A prompt line asking for more searches
  was measured and left out: the model already searches several times, and the line made it
  drop citations.)
- **Compaction.** When a conversation reaches ~60% of the model's `context`, the model
  summarizes the older part and the latest turns stay word for word (the summary is stored in
  the history; nothing is deleted). Long chats keep their beginning, the model works with a
  smaller context, and the server can reuse its cache between compactions. Before, the oldest
  messages were silently dropped, one more on every message.
- `lobsta setup` also finds SGLang servers (port 30000).

### Fixed
- Sending a photo no longer drops the earlier conversation from the model's context, and
  non-English conversations are no longer trimmed far too early.
- The Python sandbox runs as your user with no extra privileges: files it makes are yours, not
  root's.
- `fetch` reads public web pages only, not services on your computer or local network.

### Changed
- **Thinking and sampling are the server's settings.** Removed `/effort`, the effort levels in
  `config.toml` and the setup question: lobsta sends only the conversation (plus a model's
  `extra` fields, for cloud APIs). Thinking off was only a few seconds faster and less reliable.
  Old configs still load: the default effort level's fields are sent every time, as before.
- `lobsta eval` is described as what it is, a quick check that a model works with lobsta;
  `--effort` is gone.
- Documentation rewritten: a short README with install, update and uninstall, and pages for
  models (how to start each server and connect it, also from another computer), configuration,
  Windows and privacy (`docs/wsl.md` is now `docs/windows.md`, `docs/security.md` is
  `docs/privacy.md`).

## 0.2.0 — 2026-12-05

### Changed
- **lobsta is a foreground command.** `lobsta` runs the bot in the terminal (Ctrl+C stops) and
  runs setup first if needed. Removed the systemd service and `start`/`stop`/`restart`/`status`.
- Telegram commands: `/new`, `/sessions` (tap to continue an earlier conversation), `/model`
  and `/effort` (tap to switch), `/stop`, `/status`, `/help`. Removed `/think` and `/files`.
- Reasoning effort replaces the on/off switch: each model lists its levels as request fields
  (`[models.X.effort]`, `default_effort`). Old `[models.X.thinking]` configs still load.
- Shorter system prompt with tool rules first (measured with `lobsta eval`).
- The sandbox always has internet; the `network` option is gone (ignored if present).

### Added
- `lobsta setup` finds local model servers (llama.cpp, Ollama, LM Studio, vLLM), handles API
  keys, effort presets, several models, and WSL networking; re-running it adds a model.
- `lobsta doctor` explains fixes (WSL mirrored networking, Docker permissions, missing image).
- `lobsta config` opens the config in your editor and validates it.
- `lobsta eval --effort LEVEL`.
- Search providers: Brave Search API and SearXNG, besides Exa.
- Clear replies when a model server is unreachable; startup banner with every check.
- Setup pulls the published sandbox image when available, else builds it.

## 0.1.0 — 2026-12-05

First version: Telegram bot for OpenAI-compatible models with web search (Exa), a Python sandbox
per conversation, pairing codes, `lobsta eval`, and a systemd service.
