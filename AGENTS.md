# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Pi, …) working on lobsta.

## What this is

A self-hosted Telegram assistant for OpenAI-compatible models, with web search and a Docker
sandbox per conversation. Read `README.md` and `docs/architecture.md` first.

## Commands

```sh
python -m unittest discover -s tests -t .   # unit tests; must pass, no network
python scripts/live_check.py [--thinking]   # end to end against the user's real config
python -m lobsta doctor                     # config, models, Telegram, search, sandbox
python -m lobsta start | stop | status      # background bot
```

## Rules

- **Standard library only.** No third-party imports in `lobsta/`. Python 3.11+ (`tomllib`).
- **Keep it small.** Prefer deleting code to adding options. New features need a clear user need.
- **Never run model-generated code on the host.** Code execution goes through
  `tools/sandbox.py` (Docker). Tools must not reach outside the conversation's workspace.
- **Secrets:** never print, log, commit or paste `~/.lobsta/telegram-token`, API keys or
  `allowed-users`. Log messages go through the redaction filter; don't log message text.
- **State is plain files** under `LOBSTA_HOME`. Changing a file format needs backward-compatible
  reading of the old one.
- **Tests:** add a unit test for logic changes (`tests/`); network-free tests use the fake
  OpenAI server in `tests/test_agent_loop.py`. Tests must not touch `~/.lobsta`.
- **Cross-platform:** Windows and Linux/macOS. Subprocesses use `CREATE_NO_WINDOW` on Windows;
  paths go through `pathlib`.
- Commits: no secrets, no personal paths in tracked files.
