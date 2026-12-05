"""The Telegram bot: one long-polling loop, one worker thread per chat.

Only paired users in private chats are answered; other senders are ignored and logged.
Commands are handled immediately; messages are queued per chat and processed in order.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from lobsta import agent, llm, tools as toolbox, __version__
from lobsta.access import Access
from lobsta.config import Config
from lobsta.store import Chat
from lobsta.telegram import Telegram, TelegramError
from lobsta.tools import sandbox

log = logging.getLogger("lobsta")

HELP = """🦞 lobsta {version}

Just send text, photos or files. I can search the web{sandbox_note}.

/new – start a fresh conversation (new folder)
/stop – stop the current answer
/model – show or switch the model
/think on|off – reasoning (better) or fast
/files – files in this conversation's folder
/status – what is running"""

COMMANDS = [("new", "Fresh conversation"), ("stop", "Stop the current answer"), ("model", "Show or switch model"),
            ("think", "Reasoning on or off"), ("files", "Files in this conversation"), ("status", "Status"),
            ("help", "Help")]


class Worker(threading.Thread):
    """Processes one chat's messages in order."""

    def __init__(self, bot: "Bot", chat_id: int):
        super().__init__(daemon=True, name=f"chat-{chat_id}")
        self.bot, self.chat_id = bot, chat_id
        self.chat = Chat(bot.config.home / "chats", chat_id)
        self.inbox: queue.Queue = queue.Queue()
        self.turn: toolbox.Turn | None = None
        self.request: list = []

    @property
    def busy(self) -> bool:
        return self.turn is not None

    def model(self):
        models = self.bot.config.models
        return models.get(self.chat.state.get("model")) or self.bot.config.default_model

    def thinking(self) -> bool:
        return self.chat.state.get("thinking", self.bot.config.default_thinking)

    def stop(self) -> bool:
        turn = self.turn
        if not turn:
            return False
        turn.cancelled.set()
        for fn in turn.on_cancel:
            threading.Thread(target=fn, daemon=True).start()
        for r in self.request:
            r.cancel()
        return True

    def run(self):
        while True:
            item = self.inbox.get()
            try:
                if item == "new":
                    self.new_conversation()
                else:
                    self.handle(item)
            except Exception:
                log.exception("chat %s: unexpected error", self.chat_id)
                self.bot.tg.quiet("sendMessage", chat_id=self.chat_id, text="⚠️ Internal error; see the log.")

    def new_conversation(self):
        old = self.chat.conversation()
        if self.bot.config.sandbox.enabled:
            threading.Thread(target=sandbox.get(self.bot.config.sandbox).remove, args=(f"{self.chat_id}-{old.id}",),
                             daemon=True).start()
        conv = self.chat.new_conversation()
        self.bot.tg.send(self.chat_id, f"New conversation `{conv.id}`.")

    def user_message(self, msg: dict) -> dict | None:
        """Build the stored user message; saves photos and files into the workspace."""
        tg, conv = self.bot.tg, self.chat.conversation()
        text = (msg.get("text") or msg.get("caption") or "").strip()
        parts, notes = [], []
        if msg.get("photo"):
            best = msg["photo"][-1]
            path = agent.save_upload(conv, f"photo-{msg['message_id']}.jpg", tg.download(best["file_id"]))
            parts.append({"type": "image_file", "path": f"workspace/{path.name}"})
        doc = msg.get("document") or msg.get("audio") or msg.get("video")
        if doc:
            try:
                name = doc.get("file_name") or f"file-{msg['message_id']}"
                path = agent.save_upload(conv, name, tg.download(doc["file_id"]))
                if (doc.get("mime_type") or "").startswith("image/"):
                    parts.append({"type": "image_file", "path": f"workspace/{path.name}"})
                else:
                    notes.append(f"[The user sent a file, saved as /workspace/{path.name} ({path.stat().st_size} bytes).]")
            except TelegramError as e:
                notes.append(f"[The user sent a file that could not be downloaded: {e} (Telegram bots get files up to 20 MB).]")
        if msg.get("voice"):
            notes.append("[The user sent a voice message; voice is not supported yet. Ask them to type.]")
        if not (text or parts or notes):
            return None
        body = "\n".join(filter(None, [text, *notes])) or "(see attachment)"
        if parts:
            return {"role": "user", "content": [{"type": "text", "text": body}, *parts]}
        return {"role": "user", "content": body}

    def handle(self, msg: dict):
        tg, cfg = self.bot.tg, self.bot.config
        user = self.user_message(msg)
        if not user:
            tg.send(self.chat_id, "I can read text, photos and files.")
            return
        conv = self.chat.conversation()
        conv.append(user)
        model = self.model()
        status_id = None

        def status(line: str):
            nonlocal status_id
            if status_id:
                tg.quiet("editMessageText", chat_id=self.chat_id, message_id=status_id, text=line[:200])
            else:
                sent = tg.quiet("sendMessage", chat_id=self.chat_id, text=line[:200], disable_notification=True)
                status_id = sent and sent["message_id"]

        turn = toolbox.Turn(chat_id=self.chat_id, workspace=conv.workspace, sandbox_key=f"{self.chat_id}-{conv.id}",
                            send_file=lambda path, caption: tg.send_file(self.chat_id, path, caption))
        self.turn = turn
        done = threading.Event()

        def typing():
            while not done.wait(4.5):
                tg.quiet("sendChatAction", chat_id=self.chat_id, action="typing")

        tg.quiet("sendChatAction", chat_id=self.chat_id, action="typing")
        threading.Thread(target=typing, daemon=True).start()
        begin = time.time()
        try:
            answer = agent.run(cfg, model, conv, self.bot.tools, turn, self.thinking(), self.request, status)
            log.info("chat %s: answered in %.0fs on %s", self.chat_id, time.time() - begin, model.name)
            reply = answer or "(empty answer — try again, /think off, or /new)"
        except llm.Cancelled:
            reply = "Stopped."
        except llm.LLMError as e:
            log.warning("chat %s: model error: %s", self.chat_id, e)
            reply = f"⚠️ Model error ({model.name}): {self.bot.redact(str(e))[:500]}"
        finally:
            done.set()
            self.turn, self.request = None, []
        if status_id:
            tg.quiet("deleteMessage", chat_id=self.chat_id, message_id=status_id)
        tg.send(self.chat_id, reply)


class Bot:
    def __init__(self, config: Config):
        self.config = config
        self.tg = Telegram(config.telegram_token)
        self.tools = toolbox.build(config)
        self.access = Access(config.home)
        self.workers: dict[int, Worker] = {}
        self.secrets = config.secrets()

    def redact(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "<redacted>")
        return text

    def worker(self, chat_id: int) -> Worker:
        w = self.workers.get(chat_id)
        if not w:
            w = self.workers[chat_id] = Worker(self, chat_id)
            w.start()
        return w

    def help(self) -> str:
        note = ", run Python and shell commands in a sandbox, and send you files" if "python" in self.tools else ""
        return HELP.format(version=__version__, sandbox_note=note)

    def command(self, msg: dict, text: str):
        chat_id = msg["chat"]["id"]
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
        w = self.worker(chat_id)
        if cmd in ("/start", "/help"):
            return self.tg.send(chat_id, self.help())
        if cmd == "/stop":
            return self.tg.send(chat_id, "Stopping…" if w.stop() else "Nothing is running.")
        if cmd == "/new":
            w.stop()
            return w.inbox.put("new")
        if cmd == "/think":
            on = arg.lower() not in ("off", "0", "no", "false")
            w.chat.state["thinking"] = on
            w.chat.save()
            return self.tg.send(chat_id, "Reasoning on." if on else "Reasoning off (fast).")
        if cmd == "/model":
            if arg:
                if arg not in self.config.models:
                    return self.tg.send(chat_id, f"No model `{arg}`. Send /model for the list.")
                w.chat.state["model"] = arg
                w.chat.save()
                return self.tg.send(chat_id, f"Model: **{arg}**.")
            current = w.model().name
            lines = [f"{'▶' if n == current else '•'} `{n}` – {m.model} @ {m.base_url}" for n, m in self.config.models.items()]
            return self.tg.send(chat_id, "Models (switch with /model NAME):\n" + "\n".join(lines))
        if cmd == "/files":
            ws = w.chat.conversation().workspace
            files = sorted(p for p in ws.rglob("*") if p.is_file())
            if not files:
                return self.tg.send(chat_id, "No files in this conversation yet.")
            listing = "\n".join(f"`{p.relative_to(ws).as_posix()}` ({p.stat().st_size:,} B)" for p in files[:40])
            more = f"\n… and {len(files) - 40} more" if len(files) > 40 else ""
            return self.tg.send(chat_id, f"/workspace:\n{listing}{more}")
        if cmd == "/status":
            conv = w.chat.conversation()
            return self.tg.send(chat_id, "\n".join([
                f"Model: **{w.model().name}** · reasoning {'on' if w.thinking() else 'off'}",
                f"Conversation: `{conv.id}` ({len(conv.messages)} messages)",
                f"Tools: {', '.join(self.tools)}",
                "Working on a reply." if w.busy else "Idle.",
            ]))
        if cmd == "/pair":
            if arg.lower() == "new":
                code = self.access.new_code()
                return self.tg.send(chat_id, f"One-time code for another account: `{code}`\nSend `/pair {code}` from that account.")
            return self.tg.send(chat_id, "This account is already paired.")
        return self.tg.send(chat_id, self.help())

    def update(self, update: dict, allowed: set[str]):
        msg = update.get("message")
        if not msg or "from" not in msg:
            return
        chat_id, user_id = msg["chat"]["id"], str(msg["from"]["id"])
        if msg["chat"].get("type") != "private":
            log.info("ignored %s chat", msg["chat"].get("type"))
            return
        text = (msg.get("text") or "").strip()
        if user_id not in allowed:
            if text.lower().startswith("/pair"):
                result = self.access.pair(user_id, text.partition(" ")[2])
                log.info("pairing attempt by user id %s: %s", user_id, result)
                if result == "paired":
                    self.tg.send(chat_id, "Paired. 🦞\n\n" + self.help())
            else:
                log.info("ignored message from unpaired user id %s", user_id)
            return
        if text.startswith("/"):
            self.command(msg, text)
        else:
            self.worker(chat_id).inbox.put(msg)

    def janitor(self):
        box = sandbox.get(self.config.sandbox)
        while True:
            time.sleep(60)
            try:
                box.remove_idle()
            except Exception:
                log.exception("sandbox cleanup failed")

    def run(self):
        me = self.tg.call("getMe")
        log.info("lobsta %s started as @%s; models: %s; tools: %s", __version__, me["username"],
                 ", ".join(self.config.models), ", ".join(self.tools))
        if code := self.access.ensure_code():
            log.info('not paired yet: send "/pair %s" to @%s', code, me["username"])
        self.tg.quiet("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
        if self.config.sandbox.enabled:
            threading.Thread(target=self.janitor, daemon=True).start()
        offset, backoff = 0, 1
        while True:
            try:
                updates = self.tg.call("getUpdates", _timeout=70, timeout=50, offset=offset, allowed_updates=["message"])
                backoff = 1
            except TelegramError as e:
                log.warning("poll error: %s", self.redact(str(e)))
                time.sleep(e.retry_after or backoff)
                backoff = min(backoff * 2, 60)
                continue
            allowed = self.access.allowed()
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.update(update, allowed)
                except Exception:
                    log.exception("update failed")
