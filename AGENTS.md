# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Pi, …) working on lobsta.

## What this is

A self-hosted Telegram assistant for OpenAI-compatible models, with web search and a Docker
sandbox per conversation. Read `README.md` and `docs/architecture.md` first.

## Commands

```sh
python3 -m unittest discover -s tests -t .   # unit tests; must pass, no network
python3 -m lobsta eval [--thinking]          # end to end against the user's real config
python3 -m lobsta doctor                     # config, models, Telegram, search, sandbox
python3 -m lobsta status | restart           # the systemd user service
```

Linux only (Windows users run it in WSL2). On the maintainer's PC the checkout is on Windows at
`C:\Users\…\Desktop\lobsta` and runs inside WSL from `/mnt/c/…`: run commands with
`wsl -d Ubuntu --cd /mnt/c/<path> -- python3 -m …`; after code changes, `lobsta restart`.

## Rules

- **Standard library only.** No third-party imports in `lobsta/`. Python 3.11+ (`tomllib`).
- **Keep it small.** Prefer deleting code to adding options. New features need a clear user need.
- **Never run model-generated code on the host.** Code execution goes through
  `tools/sandbox.py` (Docker). Tools must not reach outside the conversation's workspace.
- **Keep the tool set minimal and non-overlapping** (small models choose worse with more tools).
  A new tool or prompt change needs an `evals.toml` case and a `lobsta eval` run before/after.
- **Secrets:** never print, log, commit or paste `~/.lobsta/telegram-token`, API keys or
  `allowed-users`. Log messages go through the redaction filter; don't log message text.
- **State is plain files** under `LOBSTA_HOME`. Changing a file format needs backward-compatible
  reading of the old one.
- **Tests:** add a unit test for logic changes (`tests/`); network-free tests use the fake
  OpenAI server in `tests/test_agent_loop.py`. Tests must not touch `~/.lobsta`.
- **Platform:** Linux (systemd, Docker); macOS for `lobsta run`. No Windows-specific code.
- Commits: no secrets, no personal paths in tracked files.
