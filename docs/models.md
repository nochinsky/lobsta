# Models and servers

lobsta doesn't run the model itself. A model server does, and lobsta talks to it through the
OpenAI-compatible API that every common server offers. Setting one up takes two steps:

1. [Start a server](#1-start-a-server) with your model.
2. [Connect lobsta to it](#2-connect-lobsta).

The model must support tool calling (most recent models do) to search and run Python.

## 1. Start a server

Pick one. Whichever you use, set two things on the server: the **context length** (how much
conversation the model can hold; 32768 tokens or more is good) and the **sampling settings**
from the model's card. The model's card on Hugging Face often gives the exact command for each
server.

### llama.cpp

```sh
llama-server -m path/to/model.gguf -c 65536 --jinja --port 8080
```

- `-c` is the context length. `--jinja` uses the model's own chat template, which tool calling
  needs (recent builds turn it on by default).
- To download a model from Hugging Face instead of using a file: `-hf user/repo` in place of `-m`.
- Sampling, from the model's card, e.g. `--temp 1.0 --top-p 0.95 --top-k 20`.

### Ollama

```sh
ollama pull MODEL
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
```

Ollama's default context can be small, and it silently cuts what doesn't fit, so set it
yourself: `OLLAMA_CONTEXT_LENGTH`, or the context length in the Ollama app's settings. The model
name is the one `ollama list` shows, e.g. `qwen3:8b`.

### LM Studio

1. Download and load a model. In the load settings, set the **context length**.
2. In the **Developer** tab, start the server (or run `lms server start`).

### vLLM

```sh
vllm serve MODEL --max-model-len 65536 \
  --enable-auto-tool-choice --tool-call-parser PARSER --reasoning-parser PARSER
```

vLLM needs to be told how the model writes tool calls and its thinking: the parser names depend
on the model family and are given on the model's card and in vLLM's documentation.

### SGLang

```sh
python -m sglang.launch_server --model-path MODEL --context-length 65536 \
  --tool-call-parser PARSER --reasoning-parser PARSER --port 30000
```

As with vLLM, the parser names depend on the model family.

### A cloud API

OpenAI, OpenRouter and other OpenAI-compatible providers work too: you need their API address
(e.g. `https://openrouter.ai/api/v1`) and an API key. Your messages then go to that provider.

## 2. Connect lobsta

With the server running, run `lobsta setup` and choose **add a model** (the first `lobsta` run
does this for you). It:

- lists the servers it finds on this computer at their usual addresses, or asks for the address
  (a cloud API, or a server elsewhere);
- asks for an API key if the server needs one;
- lists the server's models for you to choose;
- asks the server for the context length and whether the model reads images (llama.cpp, also in
  router mode, vLLM, SGLang, OpenRouter, LM Studio with the model loaded, Ollama), and asks you only what the server doesn't say.
  Check the line it prints: Ollama, for instance, only reports a context length set with
  `num_ctx`.

| Server | Usual address |
|---|---|
| llama.cpp | `http://127.0.0.1:8080/v1` |
| Ollama | `http://127.0.0.1:11434/v1` |
| LM Studio | `http://127.0.0.1:1234/v1` |
| vLLM | `http://127.0.0.1:8000/v1` |
| SGLang | `http://127.0.0.1:30000/v1` |

Restart lobsta afterwards, then run `lobsta doctor` to check the connection. In Telegram,
`/model` switches between models; the first one in the configuration is the default.

Each model is a section in `~/.lobsta/config.toml`, which you can also write or edit yourself
(`lobsta config`):

```toml
[models.qwen]
base_url = "http://127.0.0.1:8080/v1"
model = "qwen4-35b"        # the model's name on the server (lobsta doctor lists them)
context = 65536            # the context length the server uses
vision = true              # the model can read images
api_key_file = "llama-key" # only if the server needs a key
```

API keys can be given as `api_key = "…"`, as a file (`api_key_file`, relative to `~/.lobsta`),
or as an environment variable (`api_key_env = "NAME"`). Every setting:
[Configuration](configuration.md#models).

### A server on another computer

The model can run on another computer, such as a desktop with a big GPU, while lobsta runs on a
laptop or a small always-on machine on the same network:

1. Make the server listen on the network, not only on its own computer: llama.cpp, vLLM and
   SGLang `--host 0.0.0.0`; Ollama `OLLAMA_HOST=0.0.0.0`; LM Studio **Serve on Local Network**.
2. Give it an API key (llama.cpp, vLLM and SGLang: `--api-key KEY`), so other
   devices on the network can't use it. Put the same key in lobsta.
3. Use that computer's address in lobsta, e.g. `http://192.168.1.20:8080/v1`.

Don't open the server to the internet. lobsta doesn't need it: Telegram already reaches lobsta
from anywhere.

With lobsta in WSL and the server on the same Windows PC, see [Windows](windows.md).

## Context length

Set `context` to the context length the server really uses. When a conversation reaches about
60% of it, lobsta compacts it: the model writes a summary of the older part, and the latest turns
stay word for word. The full conversation stays on disk.

Models answer best with a smaller context, so you can set `context` lower than the server's to
compact sooner. Setting it higher than the server's makes long conversations fail.

## Thinking and sampling

lobsta sends only the conversation. Whether the model thinks before answering, and sampling
settings such as temperature, are set on the server, where the model runs. Use the values from
the model's card:

- **llama.cpp:** `llama-server` options, e.g. `--temp 1.0 --top-p 0.95 --top-k 20`. Thinking
  models think by default.
- **Ollama:** the model's Modelfile, e.g. `PARAMETER temperature 1.0`.
- **LM Studio:** the model's settings in the app.
- **vLLM, SGLang:** the model's `generation_config.json`, or the server's options.

Thinking makes answers better, especially for calculations and current facts. Keep it on, but
mind the effort: at the highest effort with no budget (llama.cpp `--reasoning-budget -1` with a
"high" or "xhigh" template), a simple question can think for minutes. If answers feel slow,
lower the effort or set a budget on the server. Telegram shows what the model is thinking
meanwhile.

For a cloud API, where you can't change the server, send the fields yourself:
`extra = { reasoning_effort = "high" }`.

## Check a model

`lobsta eval` checks that a model works with lobsta. It sends 23 everyday requests and short
conversations (small talk, translation, a table, calculations, current events, research, charts,
files, a follow-up, a photo, a long conversation that gets summarized, a link that fails, a page
that tries to give the model orders) and checks that the model uses the right tool, or none, and
gets the answer. It takes a few minutes (more with a lot of thinking) and doesn't touch your
conversations. It is a quick check that everything works, not a measure of how smart the model
is: answers vary between runs, so `--runs 3` tells a solid pass from a lucky one.

```sh
lobsta eval                         # the default model
lobsta eval --model qwen            # another model
lobsta eval --only research,chart   # some cases only
lobsta eval --runs 3                # each case three times
```

The cases are in [`lobsta/data/evals.toml`](../lobsta/data/evals.toml); add your own. For
reference, Qwen4-35B-A3B on llama.cpp with high thinking effort passes all 15, in about 48 seconds
per case.

## Troubleshooting

`lobsta doctor` checks every model and says what is wrong. Common cases:

- **"not reachable".** Start the server, or check `base_url`. With lobsta in WSL and the server
  on Windows, see [Windows](windows.md).
- **"the server rejected the API key".** Use the key the server was started with.
- **"the server doesn't list …".** `model` must be one of the names the server lists; doctor
  shows them.
- **The model never searches or calculates.** The server is not passing tools to it. Check that
  the model supports tool calling, and that the server uses its chat template (llama.cpp:
  `--jinja`) or the right tool-call parser (vLLM, SGLang).
- **Long conversations fail or answers are cut off.** `context` is larger than what the server
  uses: make them match, or start a `/new` conversation.
- **The first answer takes long.** The server is loading the model. lobsta waits up to
  `timeout` seconds (900 by default). If it happens after every break, the server unloads idle
  models (llama.cpp `--sleep-idle-seconds`, Ollama `OLLAMA_KEEP_ALIVE`): raise that time.
- **Every answer takes minutes.** The model thinks at a very high effort; see
  [Thinking and sampling](#thinking-and-sampling).
