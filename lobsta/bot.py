"""The Telegram bot: one long-polling loop, one worker thread per chat.

Only paired users in private chats are answered; other senders are ignored. Commands and button
taps are handled at once (so /stop works mid-answer); messages are queued per chat, in order.
"""
from __future__ import annotations

import logging
import queue
import random
import threading
import time
from collections import Counter

from lobsta import __version__, agent, llm, tools as toolbox, update as release
from lobsta.access import Access
from lobsta.config import Config
from lobsta.store import Chat
from lobsta.telegram import Telegram, TelegramError
from lobsta.tools import sandbox

log = logging.getLogger("lobsta")

COMMANDS = [("new", "New conversation"), ("sessions", "Earlier conversations"), ("model", "Switch model"),
            ("stop", "Stop the answer"), ("status", "Status"), ("deleteall", "Delete all conversations"),
            ("help", "Help")]

HELP = """lobsta {version}

Send text, photos or files.{extra}

/new – new conversation
/sessions – continue an earlier one
/model – switch model
/stop – stop the current answer
/status – what's going on
/deleteall – delete all conversations and their files"""


class Draft(threading.Thread):
    """While lobsta works: Telegram's animated thinking block with a timer, as a streaming
    preview (sendRichMessageDraft) with a Stop button. Nothing of the answer is shown until it is
    finished: text the model writes before a tool call can't be told from the answer until the
    step ends. A draft lasts 30 s, so it is resent as the clock moves. If Telegram refuses
    drafts, falls back to "typing…"."""
    TICK = 2.0

    def __init__(self, tg, chat_id: int):
        super().__init__(daemon=True, name=f"draft-{chat_id}")
        self.tg, self.chat_id = tg, chat_id
        self.id = random.randint(1, 2**31 - 1)
        self.started = time.monotonic()
        self.works, self.shown = True, False
        self.done = threading.Event()

    def markdown(self) -> str:
        seconds = int(time.monotonic() - self.started)
        clock = f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"
        return f"<tg-thinking>Thinking · {clock}</tg-thinking>"

    def run(self):
        while not self.done.is_set():
            if not self.works:
                self.tg.quiet("sendChatAction", chat_id=self.chat_id, action="typing")
                self.done.wait(4.5)
                continue
            try:
                self.tg.call("sendRichMessageDraft", chat_id=self.chat_id, draft_id=self.id,
                             rich_message={"markdown": self.markdown()}, can_stop=True)
                self.shown = True
            except TelegramError as e:
                if e.retry_after:
                    self.done.wait(e.retry_after)
                elif not self.shown:   # a later failure passes: the next tick tries again
                    log.info("Telegram refused a streaming preview (%s); showing typing… instead", e)
                    self.works = False
                    continue
            self.done.wait(self.TICK)

    def finish(self):
        """Before the answer is sent: no draft may arrive after it (it would linger for 30 s)."""
        self.done.set()
        if self.is_alive():
            self.join(timeout=10)


class Worker(threading.Thread):
    """Processes one chat's messages in order."""

    def __init__(self, bot: "Bot", chat_id: int, name: str):
        super().__init__(daemon=True, name=f"chat-{chat_id}")
        self.bot, self.chat_id, self.name = bot, chat_id, name
        self.chat = Chat(bot.config.home / "chats", chat_id)
        self.inbox: queue.Queue = queue.Queue()
        self.turn: toolbox.Turn | None = None
        self.request: list = []

    @property
    def busy(self) -> bool:
        return self.turn is not None

    def model(self):
        return self.bot.config.models.get(self.chat.state.get("model")) or self.bot.config.default_model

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
                if isinstance(item, tuple):   # ("new",), ("switch", id), ("delete all",): in order
                    self.change_conversation(*item)
                else:
                    self.handle(item)
            except Exception:
                log.exception("chat %s: unexpected error", self.chat_id)
                self.bot.tg.quiet("sendMessage", chat_id=self.chat_id, text="Internal error; see the terminal.")

    def change_conversation(self, action: str, conversation_id: str = ""):
        if action == "delete all":
            return self.delete_all()
        old = self.chat.conversation()
        if action == "new":
            if not old.messages:
                return self.bot.tg.send(self.chat_id, "This conversation is still empty — just write.")
            self.chat.new_conversation()
            self.bot.tg.send(self.chat_id, "New conversation.")
        else:
            conv = self.chat.switch(conversation_id)
            if not conv:
                return self.bot.tg.send(self.chat_id, "That conversation no longer exists.")
            last = next((m["content"] for m in reversed(conv.messages)
                         if m["role"] == "assistant" and isinstance(m.get("content"), str) and m["content"].strip()), "")
            preview = f"\n\nLast reply:\n{last[:300]}{'…' if len(last) > 300 else ''}" if last else ""
            self.bot.tg.send(self.chat_id, f"Back in “{summary_title(self.chat, conv.id)}”.{preview}")
        if self.bot.config.sandbox.enabled and old.id != self.chat.conversation().id:
            threading.Thread(target=sandbox.get(self.bot.config.sandbox).remove,
                             args=(f"{self.chat_id}-{old.id}",), daemon=True).start()

    def delete_all(self):
        """Every conversation of this chat, with its files and container. In the worker, so an
        answer that was being written has stopped first."""
        if self.bot.config.sandbox.enabled:   # before the files: the containers have them mounted
            box = sandbox.get(self.bot.config.sandbox)
            for key in [k for k in box.last_used if k.startswith(f"{self.chat_id}-")]:
                box.remove(key)
        n = len(self.chat.conversations(limit=10**9))
        for conversation_id in self.chat.conversation_ids():
            self.chat.delete(conversation_id)
        self.bot.tg.send(self.chat_id, f"Deleted {n} conversation{'s' if n != 1 else ''}. Your next message starts a new one.")

    def user_message(self, msg: dict) -> dict | None:
        """The stored user message; photos and files are saved into the workspace."""
        tg, conv = self.bot.tg, self.chat.conversation()
        text = (msg.get("text") or msg.get("caption") or "").strip()
        parts, notes = [], []
        if msg.get("photo"):
            path = agent.save_upload(conv, f"photo-{msg['message_id']}.jpg", tg.download(msg["photo"][-1]["file_id"]))
            parts.append({"type": "image_file", "path": f"workspace/{path.name}"})
        doc = msg.get("document") or msg.get("audio") or msg.get("video")
        if doc:
            try:
                path = agent.save_upload(conv, doc.get("file_name") or f"file-{msg['message_id']}", tg.download(doc["file_id"]))
                if (doc.get("mime_type") or "").startswith("image/"):
                    parts.append({"type": "image_file", "path": f"workspace/{path.name}"})
                else:
                    notes.append(f"[The user sent a file, saved as /workspace/{path.name} ({path.stat().st_size} bytes).]")
            except TelegramError as e:
                notes.append(f"[The user sent a file that could not be downloaded: {e} (bots get files up to 20 MB).]")
        if msg.get("voice"):
            notes.append("[The user sent a voice message; voice is not supported yet. Ask them to type.]")
        if not (text or parts or notes):
            return None
        body = "\n".join(filter(None, [text, *notes])) or "(see attachment)"
        return {"role": "user", "content": [{"type": "text", "text": body}, *parts]} if parts else {"role": "user", "content": body}

    def handle(self, msg: dict):
        tg = self.bot.tg
        user = self.user_message(msg)
        if not user:
            return tg.send(self.chat_id, "I can read text, photos and files.")
        conv = self.chat.conversation()
        conv.append(user)
        model = self.model()
        draft = Draft(tg, self.chat_id)
        first_new = len(conv.messages)

        turn = toolbox.Turn(chat_id=self.chat_id, workspace=conv.workspace, sandbox_key=f"{self.chat_id}-{conv.id}",
                            send_file=lambda path, caption: tg.send_file(self.chat_id, path, caption))
        self.turn = turn
        draft.start()
        begin = time.time()
        outcome, rich = "answered", True
        try:
            answer = agent.run(self.bot.config, model, conv, self.bot.tools, turn, self.request)
            reply = answer or "(empty answer — try again, or /new)"
        except llm.Cancelled:
            reply, outcome = "Stopped.", "stopped"
        except llm.Unreachable:
            reply, outcome, rich = (f"Can't reach the model server for {model.name} ({model.base_url}). Is it running? "
                                    "Send your message again when it is."), "model server unreachable", False
        except llm.LLMError as e:
            reply, outcome, rich = f"Model error ({model.name}): {self.bot.redact(str(e))[:500]}", "model error", False
            log.warning("model error: %s", e)
        finally:
            draft.finish()
            self.turn, self.request = None, []
        if rich:
            tg.send_rich(self.chat_id, reply)
        else:
            tg.send(self.chat_id, reply)
        used = Counter(c["function"]["name"] for m in conv.messages[first_new:] for c in m.get("tool_calls") or [])
        tools = ", ".join(f"{name}{f' ×{n}' if n > 1 else ''}" for name, n in used.items()) + " · " if used else ""
        cache = f", {turn.cached_tokens * 100 // turn.prompt_tokens}% of {turn.prompt_tokens:,} tokens cached" \
            if turn.prompt_tokens else ""
        log.info("%s › %s%s in %.0fs (%s%s)", self.name, tools, outcome, time.time() - begin, model.name, cache)


def summary_title(chat: Chat, conversation_id: str) -> str:
    for s in chat.conversations(limit=1000):
        if s.id == conversation_id:
            return s.title[:60]
    return conversation_id


def when(conversation_id: str) -> str:
    """'Dec 5, 14:02' from a conversation id (YYYYmmdd-HHMMSS)."""
    t = time.strptime(conversation_id, "%Y%m%d-%H%M%S")
    return f"{time.strftime('%b', t)} {t.tm_mday}, {time.strftime('%H:%M', t)}"


class Bot:
    def __init__(self, config: Config, sandbox_ok: bool = True):
        self.config = config
        self.tg = Telegram(config.telegram_token)
        self.tools = toolbox.build(config, sandbox_ok)
        self.access = Access(config.home)
        self.workers: dict[int, Worker] = {}
        self.secrets = config.secrets()

    def redact(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "<redacted>")
        return text

    def worker(self, chat_id: int, name: str = "") -> Worker:
        w = self.workers.get(chat_id)
        if not w:
            w = self.workers[chat_id] = Worker(self, chat_id, name or str(chat_id))
            w.start()
        return w

    def help(self) -> str:
        can = [text for tool, text in [("web_search", "search the web"),
                                       ("python", "run Python for exact maths, files and charts")]
               if tool in self.tools]
        return HELP.format(version=__version__, extra=f" I can {' and '.join(can)}." if can else "")

    def buttons(self, chat_id: int, text: str, rows: list[list[tuple[str, str]]]):
        keyboard = [[{"text": label[:64], "callback_data": data[:64]} for label, data in row] for row in rows]
        return self.tg.call("sendMessage", chat_id=chat_id, text=text, reply_markup={"inline_keyboard": keyboard})

    # ---- commands ----
    def command(self, msg: dict, text: str, w: Worker):
        chat_id = msg["chat"]["id"]
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
        if cmd in ("/start", "/help"):
            return self.tg.send(chat_id, self.help())
        if cmd == "/new":
            w.stop()
            return w.inbox.put(("new",))
        if cmd == "/stop":
            return self.tg.send(chat_id, "Stopping…" if w.stop() else "Nothing is running.")
        if cmd == "/sessions":
            current = w.chat.conversation().id
            items = w.chat.conversations()
            if not items:
                return self.tg.send(chat_id, "No earlier conversations yet.")
            rows = [[(f"{when(s.id)} · {s.title[:40]}{' (current)' if s.id == current else ''}", f"s:{s.id}")] for s in items]
            return self.buttons(chat_id, "Your conversations (newest first). Tap one to continue it:", rows)
        if cmd == "/deleteall":
            n = len(w.chat.conversations(limit=10**9))
            if not n:
                return self.tg.send(chat_id, "There are no conversations to delete.")
            return self.buttons(chat_id, f"Delete all {n} conversation{'s' if n != 1 else ''} and their files? "
                                         "This can't be undone.", [[("Delete all", "D"), ("Keep", "k")]])
        if cmd == "/model":
            current = w.model().name
            names = list(self.config.models)
            rows = [[(f"{n}{' (current)' if n == current else ''}", f"m:{i}")] for i, n in enumerate(names)]
            return self.buttons(chat_id, f"Model: {current}. Switch to:", rows)
        if cmd == "/status":
            return self.tg.send(chat_id, self.status(w))
        if cmd == "/pair":
            if arg.lower() == "new":
                code = self.access.new_code()
                return self.tg.send(chat_id, f"One-time code for another account: `{code}`\nSend `/pair {code}` from that account.")
            return self.tg.send(chat_id, "This account is already paired.")
        return self.tg.send(chat_id, self.help())

    def status(self, w: Worker) -> str:
        from lobsta.llm import list_models
        model, conv = w.model(), w.chat.conversation()
        try:
            server = "reachable" if model.model in list_models(model.base_url, model.api_key, timeout=4) else \
                "reachable, but it doesn't list this model"
        except Exception:
            server = "not reachable"
        files = sum(1 for p in conv.workspace.rglob("*") if p.is_file())
        title = summary_title(w.chat, conv.id) if conv.messages else "new"
        return "\n".join([
            f"lobsta {__version__}",
            f"Model: **{model.name}**",
            f"Server: {server} ({model.base_url})",
            f"Conversation: {title} · {len(conv.messages)} messages · {files} files",
            f"Tools: {', '.join(self.tools)}",
            "Working on a reply." if w.busy else "Idle.",
            *([f"Update: lobsta {newer} is out. On your computer: stop lobsta, run `{release.COMMAND}`, start it again."]
              if (newer := release.available(self.config.home, cached=True)) else []),
        ])

    def callback(self, cb: dict, w: Worker):
        chat_id, data = cb["message"]["chat"]["id"], cb.get("data", "")
        kind, _, value = data.partition(":")
        note = ""
        if kind == "s":
            w.stop()
            w.inbox.put(("switch", value))
        elif kind == "D":
            w.stop()
            w.inbox.put(("delete all",))
        elif kind == "m":
            names = list(self.config.models)
            if value.isdigit() and int(value) < len(names):
                w.chat.state["model"] = names[int(value)]
                w.chat.save()
                note = f"Model: {names[int(value)]}"
        self.tg.quiet("answerCallbackQuery", callback_query_id=cb["id"], **({"text": note} if note else {}))
        if note:   # replace the buttons with the choice
            self.tg.quiet("editMessageText", chat_id=chat_id, message_id=cb["message"]["message_id"], text=note)
        elif kind in ("s", "D", "k"):
            self.tg.quiet("deleteMessage", chat_id=chat_id, message_id=cb["message"]["message_id"])

    # ---- updates ----
    def update(self, update: dict, allowed: set[str]):
        if stopped := update.get("stopped_message_generation"):   # the Stop button on a streaming answer
            chat_id = (stopped.get("chat") or {}).get("id")
            if str(chat_id) in allowed and chat_id in self.workers:   # private chats: chat id = user id
                self.workers[chat_id].stop()
            return
        cb = update.get("callback_query")
        msg = update.get("message") or (cb or {}).get("message")
        sender = (cb or update.get("message") or {}).get("from")
        if not msg or not sender:
            return
        chat_id, user_id = msg["chat"]["id"], str(sender["id"])
        if msg["chat"].get("type") != "private":
            return
        text = (update.get("message") or {}).get("text", "").strip()
        if user_id not in allowed:
            if text.lower().startswith("/pair"):
                result = self.access.pair(user_id, text.partition(" ")[2])
                log.info("pairing attempt by Telegram user %s: %s", user_id, result)
                if result == "paired":
                    self.tg.send(chat_id, "Paired.\n\n" + self.help())
            else:
                log.info("ignored a message from unpaired Telegram user %s", user_id)
            return
        w = self.worker(chat_id, sender.get("first_name") or sender.get("username") or user_id)
        if cb:
            self.callback(cb, w)
        elif text.startswith("/"):
            self.command(msg, text, w)
        else:
            w.inbox.put(msg)

    def janitor(self):
        box = sandbox.get(self.config.sandbox)
        while True:
            time.sleep(60)
            try:
                box.remove_idle()
            except Exception:
                log.exception("sandbox cleanup failed")

    def check_for_updates(self):
        """Once a day, for /status and the log (lobsta can run for weeks)."""
        while True:
            if newer := release.available(self.config.home):
                log.info("lobsta %s is out: stop lobsta, run  %s, start it again", newer, release.COMMAND)
            time.sleep(release.DAY)

    def run(self):
        self.tg.quiet("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
        threading.Thread(target=self.check_for_updates, daemon=True).start()
        if "python" in self.tools:
            threading.Thread(target=self.janitor, daemon=True).start()
        offset, backoff = 0, 1
        while True:
            try:
                updates = self.tg.call("getUpdates", _timeout=70, timeout=50, offset=offset,
                                       allowed_updates=["message", "callback_query", "stopped_message_generation"])
                backoff = 1
            except TelegramError as e:
                if "conflict" in str(e).lower():
                    raise SystemExit("Another program is using this bot token right now (another lobsta?). "
                                     "Stop it, then start lobsta again.") from None
                log.warning("Telegram: %s (retrying)", self.redact(str(e)))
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
