# Configuration

Everything lobsta keeps is in one folder, `~/.lobsta` (set `LOBSTA_HOME` to use another).

| File | Contents |
|---|---|
| `config.toml` | Settings: models, search, sandbox |
| `telegram-token` | The bot token. Private |
| `exa-key` | Exa API key, if you added one. Private |
| `allowed-users` | Telegram accounts allowed to use the bot (written by pairing) |
| `system.md` | Optional: your own system prompt, replacing the built-in one |
| `chats/` | Conversations, one folder each, with the files sent and made in them |
| `update-check` | When lobsta last asked GitHub for its latest version, and the answer |

`lobsta setup` writes `config.toml`; `lobsta config` opens it in an editor and checks it.
Restart lobsta after a change. An annotated example with every option:
[`config.example.toml`](../lobsta/data/config.example.toml).

The model is told the date and time in the computer's timezone. If lobsta runs somewhere other
than where you are (a server), set yours when starting it: `TZ=Europe/Berlin lobsta`.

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
| `provider` | `"exa"` | `exa` or `none` (no web search) |
| `exa_api_key` | the `exa-key` file | Optional. Without it Exa's free tier is used, which is rate-limited. `lobsta setup` → "add an Exa key" saves one |

Keys can also be given as `…_file` or `…_env`, like model API keys.

## Sandbox

Python runs in a rootless Podman container per conversation, with internet access but not
the local network.

| Setting | Default | |
|---|---|---|
| `enabled` | `true` | `false`: no Python; a calculator instead |
| `image` | `"lobsta-sandbox:2"` | Built or downloaded by `lobsta sandbox build` |
| `memory` | `"2g"` | Memory limit (includes `/tmp`, where pip installs packages) |
| `disk` | `"5g"` | Size limit of the conversation's files (the rest of the system is read-only) |
| `cpus` | `2` | CPU limit |
| `timeout` | `120` | Seconds per Python run |
| `idle_minutes` | `15` | Remove unused containers after this long (files stay) |

## Agent

| Setting | Default | |
|---|---|---|
| `max_steps` | `20` | Model calls per message (each search or Python run is one) before it must answer |
