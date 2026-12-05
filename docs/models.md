# Models and servers

lobsta works with any server that offers the OpenAI-compatible API (`/v1/chat/completions`).
That includes every common local server:

| Server | Usual address |
|---|---|
| llama.cpp (`llama-server`) | `http://127.0.0.1:8080/v1` |
| vLLM | `http://127.0.0.1:8000/v1` |
| SGLang | `http://127.0.0.1:30000/v1` |
| LM Studio | `http://127.0.0.1:1234/v1` |
| Ollama | `http://127.0.0.1:11434/v1` |
| OpenAI, OpenRouter and other cloud APIs | the provider's URL, with an API key |

The model must support tool calling (most recent models do) to search and run Python.

## Add a model

Run `lobsta setup` and choose **add a model**. It finds servers running on this computer, lists
their models and asks a few questions. Restart lobsta afterwards. In Telegram, `/model` switches
between models; the first one in the configuration is the default.

Each model is a section in `~/.lobsta/config.toml`:

```toml
[models.qwen]
base_url = "http://127.0.0.1:8080/v1"
model = "qwen4-35b"        # the model's name on the server (lobsta doctor lists them)
context = 262144           # context length in tokens, as the server runs it
vision = true              # the model can read images
```

**Context length.** Set `context` to the context size the server really uses (llama.cpp:
`--ctx-size`). lobsta keeps each conversation within about 60% of it, leaving room for the
answer. When a conversation gets longer, the oldest messages are left out.

**API keys.** For a server that needs one, add `api_key = "…"`, or keep the key in a file
(`api_key_file = "path"`) or an environment variable (`api_key_env = "NAME"`).

## Effort

Many models can think before they answer. `/effort` in Telegram sets how much: more effort gives
better answers to hard questions but takes longer; `off` is fastest.

Servers ask for this in different ways, so each model lists its effort levels and what to send
for each one. `lobsta setup` fills this in. The usual cases:

```toml
# llama.cpp, vLLM, SGLang with Qwen-style models
default_effort = "on"
[models.qwen.effort]
off = { chat_template_kwargs = { enable_thinking = false } }
on = { chat_template_kwargs = { enable_thinking = true } }

# OpenAI, OpenRouter, Ollama, LM Studio
default_effort = "medium"
[models.gpt.effort]
low = { reasoning_effort = "low" }
medium = { reasoning_effort = "medium" }
high = { reasoning_effort = "high" }
```

If your model's chat template accepts more levels, list them, for example
`high = { chat_template_kwargs = { reasoning_effort = "high" } }`. Test each level with
`lobsta eval --effort LEVEL`: a level the server doesn't understand shows up as failures.

## Test a model

`lobsta eval` sends a set of everyday requests (small talk, translation, calculations, current
events, research, charts, files) and checks that the model uses the right tool, or none, and gets
the answer right. It takes a few minutes and doesn't touch your conversations.

```sh
lobsta eval                              # default model and effort
lobsta eval --model qwen --effort off    # a specific model and effort
lobsta eval --only research,chart        # some cases only
```

The cases are in [`lobsta/data/evals.toml`](../lobsta/data/evals.toml); add your own.

For reference, Qwen4-35B-A3B on llama.cpp passes all 14 at effort `high`, in about 11 seconds
per case. At `off` it is a little faster but sometimes answers calculations or current facts
from memory, so `high` is the better default.

## Troubleshooting

`lobsta doctor` checks every model and says what is wrong. Common cases:

- **"Can't reach the model server."** Start the server, or check `base_url`. With lobsta in WSL
  and the server on Windows, see [Windows](windows.md).
- **The model never searches or calculates.** The server is not passing tools to it. Check that
  the model supports tool calling and that the server uses its chat template (older llama.cpp
  builds need `--jinja`).
- **Empty or cut-off answers.** Try a lower `/effort`, or check that `context` matches the server.
