# lobsta

A private AI assistant on Telegram, running on your own model.

lobsta connects a Telegram bot to a model on your computer (llama.cpp, vLLM, SGLang, LM Studio,
Ollama) or to an OpenAI-compatible cloud API. Message it from anywhere: it answers with your
model, searches the web, reads pages, and runs Python for exact calculations, files and charts.

- **Private.** Your model on your machine. Nothing is opened to the internet, and only your
  Telegram account can use the bot.
- **Simple.** One command runs it; Ctrl+C stops it. Settings and conversations are plain files.
- **Tested.** `lobsta eval` checks how well your model handles everyday requests.

## Requirements

- Linux, or Windows with WSL2 ([guide](docs/windows.md))
- Python 3.11 or newer
- A model server ([supported servers](docs/models.md))
- Docker, to run Python (optional: without it, lobsta uses a simple calculator)

## Install

```sh
pipx install git+https://github.com/nochinsky/lobsta
lobsta setup
lobsta
```

`lobsta setup` asks for a Telegram bot token (create a bot with [@BotFather](https://t.me/BotFather),
command `/newbot`), finds the model servers running on your computer, and prepares the Python
sandbox. When lobsta starts, it shows a pairing code: send `/pair CODE` to your bot to connect
your Telegram account.

lobsta runs while its terminal is open. To close the terminal and keep it running, start it in
`tmux`.

## Use

Write to the bot as you would to any assistant. You can send photos and files too. Research
questions ("compare…", "find out…") take a minute or two: it searches several sources and
cites them.

| In Telegram | |
|---|---|
| `/new` | Start a new conversation |
| `/sessions` | Continue an earlier conversation |
| `/model` | Switch model |
| `/effort` | How much the model thinks before answering: higher is better but slower |
| `/stop` | Stop the current answer |
| `/status` | Model, server and conversation |

| On your computer | |
|---|---|
| `lobsta` | Run the bot |
| `lobsta setup` | Add a model, or start over |
| `lobsta doctor` | Check everything and explain how to fix problems |
| `lobsta eval` | Test a model on everyday requests |
| `lobsta config` | Edit the settings |

## Documentation

- [Models and servers](docs/models.md): adding models, effort levels, testing
- [Configuration](docs/configuration.md): every setting
- [Windows (WSL2)](docs/windows.md)
- [Privacy and security](docs/privacy.md)
- [How it works](docs/architecture.md), for developers
- [Changelog](CHANGELOG.md)

## License

MIT. Inspired by [Hermes Agent](https://github.com/NousResearch/hermes-agent) and
[Pi](https://pi.dev); no code copied.
