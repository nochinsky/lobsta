# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Pi, …) working on lobsta.

## What this is

A self-hosted Telegram assistant for OpenAI-compatible models, run as a foreground command
(`lobsta`), with web search and a rootless Podman Python sandbox per conversation. Read
`README.md` and `docs/architecture.md` first.

## Commands

```sh
python3 -m unittest discover -s tests -t .   # unit tests; must pass, no network
python3 -m lobsta doctor                     # config, models, Telegram, search, sandbox
python3 -m lobsta eval [--model NAME]        # end to end against the user's real config (no Telegram)
python3 -m lobsta                            # run the bot (foreground)
```

Linux only (Windows users run it in WSL2). On the maintainer's PC the checkout is on Windows
(`C:\Users\…\Desktop\lobsta`) and runs inside WSL from `/mnt/c/…`; `~/.local/bin/lobsta` in WSL
is a launcher for that checkout. From Windows: `wsl -d Ubuntu -- bash -lc "lobsta …"`.

## Rules

- **Standard library only.** No third-party imports in `lobsta/`. Python 3.11+ (`tomllib`).
- **Keep it small and simple.** Prefer deleting code to adding options. The user wants few,
  understandable Telegram commands and CLI subcommands; new ones need a clear need.
- **Never run model-generated code on the host.** Code execution goes through
  `tools/sandbox.py` (rootless Podman; Docker is not supported). Tools must not reach outside
  the conversation's workspace. The sandbox has internet on purpose; don't add an option to
  disable it.
- **Tools and prompt are measured.** Keep the tool set minimal and non-overlapping. Any change
  to a tool description or the system prompt needs `lobsta eval` before and after (it's a smoke
  test: run it twice when a result looks off), and a new behaviour needs a case in
  `lobsta/data/evals.toml`. Thinking and sampling belong to the server, not to lobsta.
- **Secrets:** never print, log, commit or paste `~/.lobsta/telegram-token`, API keys or
  `allowed-users`. Log lines go through the redaction filter; never log message text.
- **State is plain files** under `LOBSTA_HOME`. Changing a file format needs backward-compatible
  reading of the old one (see `[models.X.thinking]` in `config.py`).
- **Tests:** add a unit test for logic changes (`tests/`). Network-free fakes: the OpenAI server
  in `tests/test_agent_loop.py`, Telegram in `tests/test_bot.py`. Tests must not touch `~/.lobsta`.
- **Releases:** bump `lobsta/__init__.py` and `pyproject.toml` together, add a `CHANGELOG.md`
  entry, tag `vX.Y.Z`. A Containerfile change needs a new image tag in `tools/sandbox.py`
  (`DEFAULT_IMAGE`, `PUBLISHED_IMAGE`) and in the release workflow.
- Commits: no secrets, no personal paths in tracked files.
