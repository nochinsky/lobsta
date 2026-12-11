"""The Telegram bot end to end with a fake Telegram client and a fake model server."""
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from lobsta.bot import Bot, when
from lobsta.config import Config, Model, Sandbox, Search
from tests.test_agent_loop import FakeModel

USER, STRANGER = 111, 222


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeTelegram:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.rich: list[str] = []
        self.calls: list[tuple[str, dict]] = []

    def send(self, chat_id, text):
        self.sent.append((chat_id, text))

    def send_rich(self, chat_id, markdown):
        self.rich.append(markdown)
        self.sent.append((chat_id, markdown))

    def call(self, method, _timeout=30, **params):
        self.calls.append((method, params))
        return {"message_id": len(self.calls), "username": "testbot"}

    quiet = call

    def download(self, file_id, max_bytes=0):
        return b"\xff\xd8fake-jpeg"

    def send_file(self, chat_id, path, caption=""):
        self.sent.append((chat_id, f"[file {path.name}]"))

    def keyboards(self) -> list[list[str]]:
        """callback_data of every button message sent, in order."""
        return [[b["callback_data"] for row in p["reply_markup"]["inline_keyboard"] for b in row]
                for m, p in self.calls if m == "sendMessage" and "reply_markup" in p]

    def wait_for(self, predicate, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if any(predicate(text) for _, text in self.sent):
                return True
            time.sleep(0.05)
        return False


def message(user, text=None, **extra):
    return {"update_id": 1, "message": {"message_id": 5, "from": {"id": user, "first_name": "Ana"},
                                        "chat": {"id": user, "type": "private"},
                                        **({"text": text} if text is not None else {}), **extra}}


def tap(user, data):
    return {"update_id": 2, "callback_query": {"id": "cb", "data": data, "from": {"id": user},
                                               "message": {"message_id": 9, "chat": {"id": user, "type": "private"}}}}


class BotFlow(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name)
        fake = Model(name="fake", base_url=f"http://127.0.0.1:{self.server.server_port}/v1", model="fake-1")
        down = Model(name="down", base_url=f"http://127.0.0.1:{closed_port()}/v1", model="x", timeout=5)
        self.config = Config(home=home, telegram_token="123:secret", models={"fake": fake, "down": down},
                             sandbox=Sandbox(enabled=False), search=Search(provider="none"))
        self.bot = Bot(self.config)
        self.tg = self.bot.tg = FakeTelegram()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def deliver(self, update):
        self.bot.update(update, self.bot.access.allowed())

    def pair(self):
        self.deliver(message(USER, f"/pair {self.bot.access.ensure_code()}"))

    def ask(self, text="what is 6*7?"):
        self.deliver(message(USER, text))
        self.assertTrue(self.tg.wait_for(lambda t: t == "The answer is 42."), self.tg.sent)

    def test_strangers_are_ignored_and_pairing_works(self):
        code = self.bot.access.ensure_code()
        self.deliver(message(STRANGER, "hello"))
        self.deliver(message(STRANGER, "/pair WRONGCOD"))
        self.deliver(tap(STRANGER, "m:1"))
        self.assertEqual(self.tg.sent, [])
        self.deliver(message(USER, f"/pair {code}"))
        self.assertTrue(self.tg.sent[0][1].startswith("Paired."))
        self.assertEqual(self.bot.access.allowed(), {str(USER)})

    def test_groups_are_ignored(self):
        self.pair()
        before = len(self.tg.sent)
        update = message(USER, "hi")
        update["message"]["chat"]["type"] = "group"
        self.deliver(update)
        self.assertEqual(len(self.tg.sent), before)

    def test_question_is_answered_with_a_tool(self):
        self.pair()
        with self.assertLogs("lobsta", "INFO") as logs:
            self.ask()
            end = time.time() + 10   # the turn is logged just after the answer is sent
            while not any(" › " in line for line in logs.output) and time.time() < end:
                time.sleep(0.05)
        self.assertIn("Ana › calc · answered in", next((line for line in logs.output if " › " in line), logs.output))
        conv = self.bot.workers[USER].chat.conversation()
        self.assertEqual([m["role"] for m in conv.messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(self.tg.rich, ["The answer is 42."])   # a rich message: Telegram renders its Markdown
        drafts = [p for m, p in self.tg.calls if m == "sendRichMessageDraft"]
        self.assertTrue(drafts and all(p["can_stop"] for p in drafts))
        self.assertIn("Thinking", drafts[0]["rich_message"]["markdown"])

    def test_a_message_that_has_to_wait_is_answered_next(self):
        from lobsta import tools as toolbox
        self.pair()
        w = self.bot.worker(USER)
        w.turn = toolbox.Turn(chat_id=USER, workspace=Path(self.tmp.name), sandbox_key="k", send_file=None)
        self.deliver(message(USER, "first"))
        self.deliver(message(USER, "second"))
        w.turn = None
        self.assertTrue(self.tg.wait_for(lambda t: t == "The answer is 42." and len(self.tg.rich) == 2), self.tg.sent)
        self.assertNotIn("setMessageReaction", [m for m, _ in self.tg.calls])   # no emoji

    def test_stop_button_on_the_draft(self):
        from lobsta import tools as toolbox
        self.pair()
        w = self.bot.worker(USER)
        w.turn = toolbox.Turn(chat_id=USER, workspace=Path(self.tmp.name), sandbox_key="k", send_file=None)
        self.deliver({"update_id": 3, "stopped_message_generation": {"chat": {"id": STRANGER}, "draft_id": 1}})
        self.assertFalse(w.turn.cancelled.is_set())
        self.deliver({"update_id": 4, "stopped_message_generation": {"chat": {"id": USER}, "draft_id": 1}})
        self.assertTrue(w.turn.cancelled.is_set())
        w.turn = None

    def test_draft_falls_back_to_typing(self):
        from lobsta.bot import Draft
        from lobsta.telegram import TelegramError

        class NoDrafts(FakeTelegram):
            def call(self, method, _timeout=30, **params):
                if method == "sendRichMessageDraft":
                    raise TelegramError("Not Found: method not found")
                return super().call(method, **params)
            quiet = call

        tg = NoDrafts()
        draft = Draft(tg, USER)
        draft.start()
        end = time.time() + 5
        while draft.works and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(draft.works)
        draft.finish()
        self.assertIn("sendChatAction", [m for m, _ in tg.calls])
        self.assertNotIn("sendMessage", [m for m, _ in tg.calls])

    def test_draft_shows_only_thinking(self):
        from lobsta.bot import Draft
        draft = Draft(FakeTelegram(), USER)
        self.assertEqual(draft.markdown(), "<tg-thinking>Thinking · 0s</tg-thinking>")
        draft.started -= 75
        self.assertEqual(draft.markdown(), "<tg-thinking>Thinking · 1m 15s</tg-thinking>")
        self.assertFalse(hasattr(draft, "stream"), "the answer is not shown while it is written")

    def test_model_buttons(self):
        self.pair()
        self.deliver(message(USER, "/model"))
        self.assertEqual(self.tg.keyboards(), [["m:0", "m:1"]])
        self.deliver(tap(USER, "m:9"))
        self.assertEqual(self.bot.workers[USER].model().name, "fake")
        self.deliver(tap(USER, "m:1"))
        self.assertEqual(self.bot.workers[USER].model().name, "down")

    def test_unreachable_model_is_explained(self):
        self.pair()
        self.deliver(tap(USER, "m:1"))
        self.deliver(message(USER, "hello?"))
        self.assertTrue(self.tg.wait_for(lambda t: t.startswith("Can't reach the model server for down")), self.tg.sent)

    def test_sessions(self):
        self.pair()
        self.deliver(message(USER, "/sessions"))
        self.assertEqual(self.tg.sent[-1][1], "No earlier conversations yet.")
        self.ask("first topic")
        first = self.bot.workers[USER].chat.conversation().id
        self.deliver(message(USER, "/new"))
        self.assertTrue(self.tg.wait_for(lambda t: t == "New conversation."))
        self.deliver(message(USER, "/new"))
        self.assertTrue(self.tg.wait_for(lambda t: t.startswith("This conversation is still empty")))
        self.deliver(message(USER, "/sessions"))
        self.assertEqual(self.tg.keyboards()[-1], [f"s:{first}"])
        self.deliver(tap(USER, f"s:{first}"))
        self.assertTrue(self.tg.wait_for(lambda t: t.startswith("Back in “first topic”")), self.tg.sent)
        self.assertEqual(self.bot.workers[USER].chat.conversation().id, first)
        self.assertIn("The answer is 42.", self.tg.sent[-1][1])

    def test_delete_all_conversations(self):
        self.pair()
        self.deliver(message(USER, "/deleteall"))
        self.assertEqual(self.tg.sent[-1][1], "There are no conversations to delete.")
        answers = lambda: sum(1 for _, t in self.tg.sent if t == "The answer is 42.")
        self.deliver(message(USER, "first topic"))
        self.assertTrue(self.tg.wait_for(lambda t: answers() == 1))
        chat = self.bot.workers[USER].chat
        first = chat.conversation()
        (first.workspace / "notes.txt").write_text("x")
        self.deliver(message(USER, "/new"))
        self.deliver(message(USER, "second topic"))
        self.assertTrue(self.tg.wait_for(lambda t: answers() == 2))
        self.assertEqual(len(chat.conversation_ids()), 2)

        self.deliver(message(USER, "/deleteall"))   # asks first
        self.assertIn("Delete all 2 conversations and their files?", self.tg.calls[-1][1]["text"])
        self.assertEqual(self.tg.keyboards()[-1], ["D", "k"])
        self.deliver(tap(USER, "k"))
        self.assertEqual(self.tg.calls[-1][0], "deleteMessage")
        self.assertEqual(len(chat.conversation_ids()), 2)

        self.deliver(tap(USER, "D"))
        self.assertTrue(self.tg.wait_for(lambda t: t == "Deleted 2 conversations. Your next message starts a new one."),
                        self.tg.sent)
        self.assertFalse(first.dir.exists())
        self.assertEqual(chat.conversation_ids(), [])
        self.deliver(message(USER, "/sessions"))
        self.assertEqual(self.tg.sent[-1][1], "No earlier conversations yet.")
        self.deliver(message(USER, "third topic"))   # carries on in a new conversation
        self.assertTrue(self.tg.wait_for(lambda t: answers() == 3))
        self.assertEqual(chat.conversation().messages[0]["content"], "third topic")

    def test_status_and_help(self):
        self.pair()
        self.deliver(message(USER, "/status"))
        status = self.tg.sent[-1][1]
        self.assertIn("Model: **fake**", status)
        self.assertIn("Server: reachable", status)
        self.deliver(message(USER, "/help"))
        for cmd in ("/new", "/sessions", "/model", "/stop", "/status", "/deleteall"):
            self.assertIn(cmd, self.tg.sent[-1][1])

    def test_photo_is_saved_and_passed_on(self):
        self.pair()
        self.deliver(message(USER, caption="what is 6*7?", photo=[{"file_id": "a"}, {"file_id": "b"}]))
        self.assertTrue(self.tg.wait_for(lambda t: t == "The answer is 42."))
        conv = self.bot.workers[USER].chat.conversation()
        parts = conv.messages[0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "what is 6*7?"})
        self.assertEqual(parts[1], {"type": "image_file", "path": "workspace/photo-5.jpg"})
        self.assertTrue((conv.workspace / "photo-5.jpg").exists())

    def test_helpers(self):
        self.assertEqual(when("20261205-140205"), "Dec 5, 14:02")
        self.assertEqual(self.bot.redact("token 123:secret here"), "token <redacted> here")


if __name__ == "__main__":
    unittest.main()
