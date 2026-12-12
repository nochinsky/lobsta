# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Pi, …) working on lobsta.

## What this is

A self-hosted Telegram assistant for OpenAI-compatible models, run as a foreground command
(`lobsta`), with web search and a rootless Podman Python sandbox per conversation. One static
Go binary. Read `README.md` and `docs/architecture.md` first.

## Commands

```sh
go test ./...                                   # unit tests; must pass, no network
go test -race ./...                             # as CI runs them
go vet ./... && gofmt -l .                      # CI fails on either
go run . doctor                                 # config, models, Telegram, search, sandbox
go run . eval [-model NAME] [-only A,B] [-runs 3]   # end to end, real config, no Telegram
go run .                                        # run the bot (foreground)
```

Linux only (Windows users run it in WSL2). The maintainer develops on Arch Linux; there the
`lobsta` command is the released version: run the checkout with `go run .`, not `lobsta`.

## Rules

- **Standard library only**, plus `github.com/BurntSushi/toml` (Go has no TOML reader). No
  other dependencies. Go version: `go.mod`.
- **Keep it small and simple.** Prefer deleting code to adding options. The user wants few,
  understandable Telegram commands and CLI subcommands; new ones need a clear need.
- **Never run model-generated code on the host.** Code execution goes through
  `internal/tools/sandbox.go` (rootless Podman; Docker is not supported). Tools must not reach
  outside the conversation's workspace. The sandbox has internet on purpose; don't add an option
  to disable it.
- **Tools and prompt are measured.** Keep the tool set minimal and non-overlapping. Any change
  to a tool description, a tool's output or the system prompt needs `lobsta eval` before and
  after (`-runs 3` for the cases it touches: answers vary between runs), and a new behaviour
  needs a case in `data/evals.toml`. Thinking and sampling belong to the server, not to lobsta.
- **Secrets:** never print, log, commit or paste `~/.lobsta/telegram-token`, API keys or
  `allowed-users`. Log lines go through `ui`'s redaction; never log message text.
- **State is plain files** under `LOBSTA_HOME`, the same formats the Python versions (0.6 and
  earlier) wrote. Changing a file format needs backward-compatible reading of the old one (see
  the old `[models.X.thinking]` table in `internal/config`).
- **Cancellation is a context.** `/stop` cancels the turn's context: model requests, Exa calls
  and sandbox code all end with it. Don't add another stop mechanism.
- **Tests:** add a unit test for logic changes. Network-free fakes: the OpenAI server and
  Telegram in `internal/fake`, Podman in `internal/tools/sandbox_test.go` (the test binary
  plays it). Tests must not touch `~/.lobsta`.
- **Releases:** bump `Version` in `internal/version/version.go`, add a `CHANGELOG.md` entry,
  tag `vX.Y.Z` (the release workflow checks they match, builds the binaries and publishes them).
  A Containerfile change needs a new image tag in `internal/config` (`DefaultImage`),
  `internal/tools/sandbox.go` (`PublishedImage`) and the release workflow.
- Commits: no secrets, no personal paths in tracked files.
