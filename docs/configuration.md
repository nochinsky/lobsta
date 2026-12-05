# Configuration

Everything lobsta keeps is in one folder, `~/.lobsta` (set `LOBSTA_HOME` to use another).

| File | Contents |
|---|---|
| `config.toml` | Settings: models, search, sandbox |
| `telegram-token` | The bot token. Private |
| `allowed-users` | Telegram accounts allowed to use the bot (written by pairing) |
| `system.md` | Optional: your own system prompt, replacing the built-in one |
| `chats/` | Conversations, one folder each, with the files sent and made in them |
| `update-check` | When lobsta last asked PyPI for its latest version, and the answer |

`lobsta setup` writes `config.toml`; `lobsta config` opens it in an editor and checks it.
Restart lobsta after a change. An annotated example with every option:
[`config.example.toml`](../lobsta/data/config.example.toml).

## Models

One `[models.NAME]` section per model; see [Models and servers](models.md).

| Setting | Default | |
|---|---|---|
| `base_url` | | Server address, ending in `/v1` |
| `model` | | The model's name on the server |
| `context` | `32768` | Context length in tokens. Conversations are compacted at about 60% of it |
| `vision` | `false` | The model can read images |
| `api_key`, `api_key_file`, `api_key_env` | | API key, if the server needs one |
| `timeout` | `900` | Seconds to wait for an answer (includes loading the model) |
| `extra` | | Request fields sent every time, e.g. `{ reasoning_effort = "high" }` for a cloud API. Thinking and sampling are best set on the server |

## Search

| Setting | Default | |
|---|---|---|
| `provider` | `"exa"` | `exa` (free, no key), `brave`, `searxng` or `none` |
| `exa_api_key` | | Optional, for higher Exa limits |
| `brave_api_key` | | Needed for `brave` ([Brave Search API](https://brave.com/search/api/)) |
| `searxng_url` | | Your SearXNG instance, with JSON output enabled |

Keys can also be given as `…_file` or `…_env`, like model API keys.

## Sandbox

Python runs in a Docker container per conversation, with internet access.

| Setting | Default | |
|---|---|---|
| `enabled` | `true` | `false`: no Python; a calculator instead |
| `docker` | Podman if installed, else Docker | How to run containers, e.g. `"podman"` or `"sudo docker"`. Podman runs rootless, without a daemon |
| `image` | `"lobsta-sandbox:1"` | Built or downloaded by `lobsta sandbox build` |
| `memory` | `"2g"` | Memory limit |
| `cpus` | `2` | CPU limit |
| `timeout` | `120` | Seconds per Python run |
| `idle_minutes` | `15` | Remove unused containers after this long (files stay) |

## Agent

| Setting | Default | |
|---|---|---|
| `max_steps` | `20` | Model calls per message (each search or Python run is one) before it must answer |
