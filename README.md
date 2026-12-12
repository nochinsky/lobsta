# lobsta

A private AI assistant on Telegram, running on your own model.

lobsta connects a Telegram bot to a model on your computer (llama.cpp, vLLM, SGLang, LM Studio,
Ollama) or to an OpenAI-compatible cloud API. Message it from anywhere: it answers with your
model, searches the web, reads pages, and runs Python for exact calculations, files and charts.

- **Private.** Your model on your machine. Nothing is opened to the internet, and only your
  Telegram account can use the bot.
- **Simple.** One command runs it; Ctrl+C stops it. Settings and conversations are plain files.
- **Checked.** `lobsta eval` shows that your model works with it, in a few minutes.

## Requirements

- Linux, or Windows with WSL2 ([guide](https://github.com/nochinsky/lobsta/blob/main/docs/windows.md))
- A model server ([how to start and connect one](https://github.com/nochinsky/lobsta/blob/main/docs/models.md))
- Podman, to run Python (optional: without it, lobsta uses a simple calculator)

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh
```

It installs Podman if it's missing (with `sudo`), then lobsta, a single file in
`~/.local/bin`, then starts setup. Read it first if you like: the same URL without `| sh`. By
hand, the same is installing Podman with your package manager (`sudo pacman -S podman`,
`sudo apt install podman`, …), downloading `lobsta-linux-amd64` (or `-arm64`) from the
[latest release](https://github.com/nochinsky/lobsta/releases/latest), checking it against
`SHA256SUMS`, saving it as `~/.local/bin/lobsta` and making it executable, then running
`lobsta`. From source, with Go: `go install github.com/nochinsky/lobsta@latest`.

Setup walks you through:

1. **Telegram.** Create a bot with [@BotFather](https://t.me/BotFather) (command `/newbot`) and
   paste its token. Then press Start in the bot's chat: lobsta asks whether that's you, and from
   then on only your account can use the bot.
2. **Model.** Pick one of the model servers running on your computer, or type the address of one
   ([details](https://github.com/nochinsky/lobsta/blob/main/docs/models.md)). lobsta asks the
   server for the context length and whether the model reads images.
3. **Web search.** lobsta searches with [Exa](https://exa.ai). It works without a key, but the
   free tier is rate-limited; paste a free key from Exa to avoid that, or press Enter to skip.
4. **Python sandbox.** lobsta downloads it (~1 GB, once) if Podman is installed.

lobsta runs while its terminal window is open. To keep it running after closing the window,
start it in `tmux`.

### Start it with your computer (optional)

If you'd rather have lobsta run in the background whenever you're logged in, make it a systemd
user service (once it's set up):

```sh
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/lobsta.service <<'EOF'
[Unit]
Description=lobsta, a Telegram assistant

[Service]
ExecStart=%h/.local/bin/lobsta
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF
systemctl --user enable --now lobsta
```

(`ExecStart` is where `command -v lobsta` says it is.) Its messages: `journalctl --user -u lobsta -f`.
Stop it with `systemctl --user stop lobsta`; `disable` instead of `stop` also keeps it from
starting next time. To keep it running while you're logged out too: `loginctl enable-linger`.
On WSL, keep using a terminal window ([why](https://github.com/nochinsky/lobsta/blob/main/docs/windows.md#keep-it-running)).

## Use

Write to the bot as you would to any assistant: answers come with headings, tables and math.
Keep your Telegram app up to date to see them that way. While it works you see "Thinking" and a
timer, then the whole answer. A message sent meanwhile is answered next. You can send photos and
files too.
Research questions ("compare…", "find out…") take a minute or two: it searches several sources
and cites them.

| In Telegram | |
|---|---|
| `/new` | Start a new conversation |
| `/sessions` | Continue an earlier conversation |
| `/model` | Switch model |
| `/stop` | Stop the current answer (or tap Stop under it) |
| `/status` | Model, server and conversation |
| `/deleteall` | Delete all conversations and their files (asks first) |

| On your computer | |
|---|---|
| `lobsta` | Run the bot |
| `lobsta setup` | Add a model or an Exa key, or start over |
| `lobsta doctor` | Check everything and explain how to fix problems |
| `lobsta eval` | Check that a model works with lobsta |
| `lobsta config` | Edit the settings |

## Update

lobsta checks for a new version once a day and says so when it starts, in `lobsta doctor`
and in `/status`. It never updates itself; to update, run the installer again:

```sh
curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh
```

It replaces the lobsta file and keeps everything else. Versions up to 0.6 were a Python
package (installed with uv or pipx); the installer removes that and keeps its settings and
conversations, which lobsta reads as they are.

Then stop lobsta (Ctrl+C) and start it again, or `systemctl --user restart lobsta` if it runs
as a service. Your settings and conversations are kept. If
lobsta then says the sandbox image is missing, run `lobsta sandbox build`. What changed is in
the [changelog](https://github.com/nochinsky/lobsta/blob/main/CHANGELOG.md).

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/uninstall.sh | sh
```

It removes lobsta, its service if you made one, its sandbox containers and image, then asks
before deleting `~/.lobsta`
(settings, bot token, paired accounts, conversations). Podman stays installed. The
Telegram bot itself stays too: delete it with `/deletebot` to @BotFather.

## Documentation

- [Models and servers](https://github.com/nochinsky/lobsta/blob/main/docs/models.md): start a
  server, connect it, check it
- [Configuration](https://github.com/nochinsky/lobsta/blob/main/docs/configuration.md): every setting
- [Windows (WSL2)](https://github.com/nochinsky/lobsta/blob/main/docs/windows.md)
- [Privacy and security](https://github.com/nochinsky/lobsta/blob/main/docs/privacy.md)
- [How it works](https://github.com/nochinsky/lobsta/blob/main/docs/architecture.md), for developers
- [Changelog](https://github.com/nochinsky/lobsta/blob/main/CHANGELOG.md)

## License

MIT. Inspired by [Hermes Agent](https://github.com/NousResearch/hermes-agent) and
[Pi](https://pi.dev); no code copied.
