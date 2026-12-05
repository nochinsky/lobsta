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
`--ctx-size`). When a conversation reaches about 60% of it, lobsta compacts it: the model writes
a summary of the older part, and the latest turns stay word for word. The full conversation stays
on disk. Models answer best with a smaller context, so you can set `context` lower than the
server's to compact sooner.

**API keys.** For a server that needs one, add `api_key = "…"`, or keep the key in a file
(`api_key_file = "path"`) or an environment variable (`api_key_env = "NAME"`).

## Thinking and sampling

lobsta sends only the conversation. Whether the model thinks before answering, and sampling
settings such as temperature, are set on the server, where the model runs. Use the values from
the model's card:

- **llama.cpp:** `llama-server` options, e.g. `--temp 1.0 --top-p 0.95 --top-k 20`. Thinking
  models think by default.
- **LM Studio:** the model's settings in the app.
- **Ollama:** the model's Modelfile, e.g. `PARAMETER temperature 1.0`.
- **vLLM, SGLang:** the model's `generation_config.json`, or the server's options.

Thinking makes answers better, especially for calculations and current facts, and costs only a
few seconds. Keep it on.

For a cloud API, where you can't change the server, send the fields yourself:
`extra = { reasoning_effort = "high" }`.

## Check a model

`lobsta eval` checks that a model works with lobsta. It sends 14 everyday requests (small talk,
translation, calculations, current events, research, charts, files) and checks that the model
uses the right tool, or none, and gets the answer. It takes a few minutes and doesn't touch your
conversations. It is a quick check that everything works, not a measure of how smart the model is:
a single failure can be chance, so run it again before worrying.

```sh
lobsta eval                         # the default model
lobsta eval --model qwen            # another model
lobsta eval --only research,chart   # some cases only
```

The cases are in [`lobsta/data/evals.toml`](../lobsta/data/evals.toml); add your own. For
reference, Qwen4-35B-A3B on llama.cpp passes all 14, in about 11 seconds per case.

## Troubleshooting

`lobsta doctor` checks every model and says what is wrong. Common cases:

- **"Can't reach the model server."** Start the server, or check `base_url`. With lobsta in WSL
  and the server on Windows, see [Windows](windows.md).
- **The model never searches or calculates.** The server is not passing tools to it. Check that
  the model supports tool calling and that the server uses its chat template (older llama.cpp
  builds need `--jinja`).
- **Empty or cut-off answers.** Check that `context` matches the server, or start a `/new`
  conversation.
