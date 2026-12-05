"""Unit tests (no network): formatting, calc, access, config, storage, history window, setup output."""
import json
import tempfile
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lobsta import agent
from lobsta.access import Access
from lobsta.config import Config, ConfigError, Model, Sandbox, Search, load
from lobsta.store import Chat
from lobsta.telegram import split_message, to_html
from lobsta.tools.calc import evaluate


def write_config(home: Path, text: str):
    (home / "telegram-token").write_text("# c\n123:abc\n")
    (home / "config.toml").write_text(text)


class Formatting(unittest.TestCase):
    def test_escape_and_code(self):
        self.assertEqual(to_html("a < b & `x<y>`"), "a &lt; b &amp; <code>x&lt;y&gt;</code>")
        self.assertEqual(to_html("```py\nif a<b: **x**\n```"), "<pre>if a&lt;b: **x**</pre>")

    def test_markup(self):
        self.assertEqual(to_html("**bold** and *it*"), "<b>bold</b> and <i>it</i>")
        self.assertEqual(to_html("[src](https://e.com/a?b=1&c=2)"), '<a href="https://e.com/a?b=1&amp;c=2">src</a>')
        self.assertEqual(to_html("## Title"), "<b>Title</b>")
        self.assertEqual(to_html("> one\n> two"), "<blockquote>one\ntwo</blockquote>")
        self.assertEqual(to_html("* item one\n* item two"), "* item one\n* item two")

    def test_split(self):
        para = "x" * 1500
        parts = split_message("\n\n".join([para] * 4), 3800)
        self.assertGreaterEqual(len(parts), 2)
        self.assertTrue(all(len(p) <= 3800 for p in parts))
        self.assertEqual(len("".join(parts).replace("\n", "")), 6000)


class Calc(unittest.TestCase):
    def test_math(self):
        self.assertEqual(evaluate("2 + 3 * 4"), 14)
        self.assertAlmostEqual(evaluate("sqrt(2) * log(10)"), 3.2563, places=3)
        self.assertEqual(evaluate("factorial(10) // 7"), 518400)

    def test_rejects_code(self):
        for bad in ["__import__('os')", "open('x')", "(1).__class__", "9 ** 99999", "[x for x in range(9)]"]:
            with self.assertRaises(Exception, msg=bad):
                evaluate(bad)


class Pairing(unittest.TestCase):
    def test_flow(self):
        with tempfile.TemporaryDirectory() as d:
            a = Access(Path(d))
            code = a.ensure_code()
            self.assertRegex(code, r"^[A-HJ-NP-Z2-9]{8}$")
            self.assertEqual(a.pair(1, "WRONG123"), "wrong")
            self.assertEqual(a.pair(1, code.lower()), "paired")
            self.assertEqual(a.allowed(), {"1"})
            self.assertIsNone(a.code())
            self.assertEqual(a.pair(1, "x"), "already")
            self.assertEqual(a.pair(2, "x"), "none")
            fresh = a.new_code()
            for _ in range(5):
                a.pair(3, "XXXXXXXX")
            self.assertNotEqual(a.code(), fresh)

    def test_setup_pairs_the_confirmed_sender(self):
        import io
        from unittest import mock
        from lobsta import setup

        class FakeTelegram:
            def __init__(self):
                self.calls = []
                self.batches = [[{"update_id": 5, "message": {"chat": {"id": -9, "type": "group"}, "from": {"id": 8}}},
                                 {"update_id": 6, "message": {"chat": {"id": 7, "type": "private"},
                                                              "from": {"id": 7, "first_name": "Eve"}}}],
                                [{"update_id": 9, "message": {"chat": {"id": 42, "type": "private"},
                                                              "from": {"id": 42, "first_name": "Me", "username": "me"}}}]]

            def call(self, method, _timeout=30, **params):
                self.calls.append((method, params))
                return self.batches.pop(0) if method == "getUpdates" and params.get("timeout") else True

        with tempfile.TemporaryDirectory() as d:
            a, tg = Access(Path(d)), FakeTelegram()
            a.ensure_code()
            answers = iter(["n", "y"])   # not Eve; yes, me
            with mock.patch("builtins.input", lambda prompt: next(answers)), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertTrue(setup.pair_now(tg, a, "mybot"))
            self.assertEqual(a.allowed(), {"42"})
            self.assertIsNone(a.code())
            offsets = [p["offset"] for m, p in tg.calls if m == "getUpdates"]
            self.assertEqual(offsets, [0, 7, 10])   # the last call marks the pairing message read
            self.assertEqual(tg.calls[-1][0], "sendMessage")
            self.assertEqual(tg.calls[-1][1]["chat_id"], 42)


class Configuration(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "key").write_text("secret-key\r\n")
            write_config(home,
                '[models.a]\nbase_url = "http://x/v1/"\nmodel = "m"\napi_key_file = "key"\ndefault_effort = "high"\n'
                '[models.a.effort]\noff = { reasoning_effort = "none" }\nhigh = { reasoning_effort = "high" }\n'
                '[models.b]\nbase_url = "http://y"\nmodel = "n"\n'
                '[sandbox]\nenabled = false\nnetwork = false\n')
            c = load(home)
            self.assertEqual(c.telegram_token, "123:abc")
            a = c.default_model
            self.assertEqual((a.name, a.base_url, a.api_key), ("a", "http://x/v1", "secret-key"))
            # 0.2 effort levels: the default level's fields are sent every time
            self.assertEqual(a.extra, {"reasoning_effort": "high"})
            self.assertEqual(c.models["b"].extra, {})
            self.assertIn("secret-key", c.secrets())
            self.assertFalse(c.sandbox.enabled)
            self.assertEqual(c.search.provider, "exa")

    def test_old_thinking_format_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            write_config(Path(d), '[models.q]\nbase_url = "http://x"\nmodel = "q"\n[models.q.thinking]\n'
                                  'on = { chat_template_kwargs = { enable_thinking = true } }\n'
                                  'off = { chat_template_kwargs = { enable_thinking = false } }\n')
            q = load(Path(d)).default_model
            self.assertEqual(q.extra, {"chat_template_kwargs": {"enable_thinking": True}})

    def test_effort_levels_without_default_and_extra_wins(self):
        with tempfile.TemporaryDirectory() as d:
            write_config(Path(d), '[models.q]\nbase_url = "http://x"\nmodel = "q"\nextra = { temperature = 0.5 }\n'
                                  '[models.q.effort]\nlow = { reasoning_effort = "low", temperature = 1.0 }\n'
                                  'high = { reasoning_effort = "high" }\n')
            self.assertEqual(load(Path(d)).default_model.extra, {"reasoning_effort": "low", "temperature": 0.5})

    def test_errors(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ConfigError):
                load(Path(d))
            write_config(Path(d), '[models.a]\nbase_url = "http://x"\nmodel = "m"\n[search]\nprovider = "brave"\n')
            with self.assertRaisesRegex(ConfigError, "brave_api_key"):
                load(Path(d))

    def test_setup_writes_loadable_sections(self):
        from lobsta.setup import model_section, toml_key
        self.assertEqual(toml_key("qwen4"), "qwen4")
        self.assertEqual(toml_key("llama3.1:8b"), '"llama3.1:8b"')
        with tempfile.TemporaryDirectory() as d:
            section = model_section("llama3.1:8b", "http://127.0.0.1:11434/v1", "llama3.1:8b", 8192, True, api_key='k"ey')
            write_config(Path(d), section)
            m = load(Path(d)).default_model
            self.assertEqual((m.name, m.model, m.api_key, m.context, m.vision), ("llama3.1:8b", "llama3.1:8b", 'k"ey', 8192, True))
            self.assertEqual(m.extra, {})
            tomllib.loads(section)

    def test_model_name_is_short_and_unique(self):
        from lobsta.setup import model_name
        self.assertEqual(model_name("Qwen/Qwen3-30B-A3B", {}), "Qwen3-30B-A3B")
        self.assertEqual(model_name("llama3.1:8b", {"llama3-1"}), "llama3-1-2")
        self.assertEqual(model_name("llama3.1:8b", {"llama3-1", "llama3-1-2"}), "llama3-1-3")

    def test_server_facts(self):
        from lobsta.setup import server_facts
        replies = {   # what each kind of server answers; anything else is a 404
            "llama": {"/props": {"default_generation_settings": {"n_ctx": 65536}, "modalities": {"vision": True}}},
            "vllm": {"/v1/models": {"data": [{"id": "other", "max_model_len": 1}, {"id": "m", "max_model_len": 32000}]}},
            "lmstudio": {"/api/v0/models/org%2Fm": {"type": "vlm", "loaded_context_length": 16384}},
            "ollama": {"/api/show": {"capabilities": ["completion", "vision"], "parameters": "num_ctx 8192\ntemperature 1"}},
        }

        class Server(BaseHTTPRequestHandler):
            def reply(self):
                kind, _, path = self.path[1:].partition("/")
                body = replies.get(kind, {}).get("/" + path)
                if body is None:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = reply

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            self.assertEqual(server_facts(f"{base}/llama/v1", "m"), (65536, True))
            self.assertEqual(server_facts(f"{base}/vllm/v1/", "m"), (32000, None))
            self.assertEqual(server_facts(f"{base}/lmstudio/v1", "org/m"), (16384, True))
            self.assertEqual(server_facts(f"{base}/ollama/v1", "m"), (8192, True))
            self.assertEqual(server_facts(f"{base}/unknown/v1", "m"), (None, None))
        finally:
            server.shutdown()
            server.server_close()


    def test_ask_secret_echoes_dots_and_handles_paste_and_backspace(self):
        import io, os, pty, threading
        from unittest import mock
        from lobsta.setup import TOKEN, ask_secret
        master, slave = pty.openpty()
        try:
            # once the prompt is up: a paste, a typo erased, a stray Escape
            threading.Timer(0.2, os.write, (master, b"123:abcX\x7f\x1bdef\r")).start()
            with open(slave, "r", closefd=False) as tty_in, mock.patch("sys.stdin", tty_in), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(ask_secret("Token: "), "123:abcdef")
            self.assertIn("Token: •••••••", out.getvalue())
            self.assertNotIn("abc", out.getvalue())
        finally:
            os.close(master), os.close(slave)
        self.assertTrue(TOKEN.fullmatch("123456789:AAH" + "x" * 32))
        self.assertFalse(TOKEN.fullmatch("123456789:AAHxx 123456789:AAHxx"))

class ToolSet(unittest.TestCase):
    def config(self, sandbox: bool, search: str = "exa"):
        return Config(home=Path("."), telegram_token="t", models={"m": Model(name="m", base_url="", model="m")},
                      sandbox=Sandbox(enabled=sandbox), search=Search(provider=search))

    def test_minimal_non_overlapping(self):
        from lobsta import tools
        self.assertEqual(list(tools.build(self.config(True))), ["web_search", "fetch", "python", "send_file"])
        self.assertEqual(list(tools.build(self.config(True), sandbox_ok=False)), ["web_search", "fetch", "calc"])
        self.assertEqual(list(tools.build(self.config(False))), ["web_search", "fetch", "calc"])
        self.assertEqual(list(tools.build(self.config(False, "none"))), ["calc"])


class FakeSearch(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/brave"):
            assert self.headers["X-Subscription-Token"] == "bk"
            body = {"web": {"results": [{"title": "Brave hit", "url": "https://b.example", "age": "1 day ago",
                                         "description": "about <strong>it</strong>"}]}}
        else:
            assert "format=json" in self.path
            body = {"results": [{"title": "Searx hit", "url": "https://s.example", "content": "snippet"}]}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class SearchProviders(unittest.TestCase):
    def test_brave_and_searxng(self):
        from lobsta.tools import web
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSearch)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        old = web.BRAVE_SEARCH
        try:
            web.BRAVE_SEARCH = f"{base}/brave"
            brave = web.brave_search("q", 3, "bk")
            self.assertIn("Title: Brave hit\nURL: https://b.example\nPublished: 1 day ago\nHighlights: about it", brave)
            searx = web.searxng_search("q", 3, base)
            self.assertIn("Title: Searx hit\nURL: https://s.example\nHighlights: snippet", searx)
        finally:
            web.BRAVE_SEARCH = old
            server.shutdown()
            server.server_close()

    def test_fetch_refuses_local_and_private_addresses(self):
        from lobsta.tools import web
        for url in ["http://127.0.0.1:8080/v1/models", "http://localhost/", "http://192.168.1.1/admin",
                    "http://10.0.0.5/", "http://169.254.169.254/latest/meta-data/", "http://[::1]:8080/",
                    "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "file:///etc/passwd"]:
            with self.assertRaises(ValueError, msg=url):
                web.direct_fetch(url, 1000)
        web.check_public("https://93.184.215.14/")   # a public address is fine
        redirect = web._PublicRedirects()
        with self.assertRaises(ValueError):   # a public page redirecting to a local one
            redirect.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:8080/")


FAKE_DOCKER = """import json, sys
args = sys.argv[1:]
with open(sys.argv[0] + ".log", "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[0] == "info":
    print(open(sys.argv[0] + ".info").read())
sys.exit(1 if args[0] == "inspect" else 0)
"""


class UpdateCheck(unittest.TestCase):
    def test_asks_once_a_day_and_only_tells(self):
        import time
        from unittest import mock
        from lobsta import update

        class PyPI(BaseHTTPRequestHandler):
            hits = 0
            version = "99.0.0"

            def do_GET(self):
                PyPI.hits += 1
                data = json.dumps({"info": {"version": PyPI.version}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), PyPI)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(update, "URL", f"http://127.0.0.1:{server.server_port}/pypi/lobsta/json"):
                home = Path(d)
                self.assertEqual(update.available(home, cached=True), "")   # nothing asked yet, no network
                self.assertEqual(PyPI.hits, 0)
                self.assertEqual(update.available(home), "99.0.0")
                self.assertEqual(update.available(home), "99.0.0")          # from the cache
                self.assertEqual(update.available(home, cached=True), "99.0.0")
                self.assertEqual(PyPI.hits, 1)
                (home / "update-check").write_text(f"{time.time() - 2 * update.DAY:.0f} 99.0.0\n")
                PyPI.version = "0.0.1"                                        # older than this one
                self.assertEqual(update.available(home), "")
                self.assertEqual(PyPI.hits, 2)
                server.shutdown()
                (home / "update-check").write_text(f"{time.time() - 2 * update.DAY:.0f} 99.0.0\n")
                self.assertEqual(update.available(home, timeout=0.5), "99.0.0")  # offline: the last answer
                self.assertEqual(update._version("1.0.0rc1"), ())
        finally:
            server.shutdown()
            server.server_close()


class SandboxContainer(unittest.TestCase):
    def test_podman_is_preferred_unless_configured(self):
        from unittest import mock
        from lobsta.tools.sandbox import Sandbox as Box, runtime_command
        with mock.patch("shutil.which", lambda name: "/usr/bin/podman" if name == "podman" else None):
            self.assertEqual(runtime_command(), "podman")
            self.assertEqual(Box(Sandbox()).runtime, "Podman")
            self.assertEqual(runtime_command("sudo docker"), "sudo docker")
            self.assertEqual(Box(Sandbox(docker="sudo docker")).runtime, "Docker")
        with mock.patch("shutil.which", lambda name: None):
            self.assertEqual(runtime_command(), "docker")
            with mock.patch("subprocess.run", side_effect=FileNotFoundError):
                self.assertIn("neither Podman nor Docker", Box(Sandbox()).check())

    def started_with(self, d: Path, name: str, info: str = "[]") -> list[str]:
        import sys
        from lobsta.tools.sandbox import Sandbox as Box
        fake = d / name
        fake.write_text(FAKE_DOCKER)
        (d / f"{name}.info").write_text(info)
        Box(Sandbox(docker=f"{sys.executable} {fake}")).ensure("1-x", d / "ws")
        calls = [json.loads(line) for line in (d / f"{name}.log").read_text().splitlines()]
        run = next(c for c in calls if c[0] == "run")
        self.assertIn("--cap-drop", run)
        self.assertIn("HOME=/tmp", run)
        return run

    def test_code_runs_as_the_user_not_root(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            run = self.started_with(Path(d), "docker")
            self.assertEqual(run[run.index("--user") + 1], f"{os.getuid()}:{os.getgid()}")
            self.assertNotIn("--user", self.started_with(Path(d), "rootless-docker", '["name=rootless"]'))
            self.assertIn("--userns=keep-id", self.started_with(Path(d), "podman"))


class Conversations(unittest.TestCase):
    def test_a_crash_mid_save_loses_only_that_message(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 42).conversation()
            conv.append({"role": "user", "content": "first"})
            with conv.history_file.open("a") as f:
                f.write('{"role": "assistant", "content": "half')   # the crash
            again = Chat(Path(d), 42).conversation()
            self.assertTrue(again.torn)
            again.append({"role": "user", "content": "after"})
            self.assertEqual([m["content"] for m in Chat(Path(d), 42).conversation().messages], ["first", "after"])

    def test_files_are_replaced_whole_and_secrets_stay_private(self):
        import os
        import stat
        from lobsta.store import write_atomic
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "allowed-users"
            path.write_text("old\n")
            write_atomic(path, "new\n", 0o600)
            self.assertEqual(path.read_text(), "new\n")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["allowed-users"])   # no temp file left

    def test_persist_and_new(self):
        with tempfile.TemporaryDirectory() as d:
            chat = Chat(Path(d), 42)
            conv = chat.conversation()
            conv.append({"role": "user", "content": "hi"})
            again = Chat(Path(d), 42).conversation()
            self.assertEqual(again.id, conv.id)
            self.assertEqual(again.messages, [{"role": "user", "content": "hi"}])
            self.assertTrue(again.workspace.is_dir())
            new = Chat(Path(d), 42).new_conversation()
            self.assertNotEqual(new.id, conv.id)
            self.assertEqual(Chat(Path(d), 42).conversation().messages, [])

    def test_list_and_switch(self):
        with tempfile.TemporaryDirectory() as d:
            chat = Chat(Path(d), 1)
            first = chat.conversation()
            first.append({"role": "user", "content": [{"type": "text", "text": "plan  my\ntrip"}, {"type": "image_file", "path": "x"}]})
            first.append({"role": "assistant", "content": "ok"})
            (Path(d) / "1" / "20990101-000000").mkdir()          # empty: not listed
            (Path(d) / "1" / "not-a-conversation").mkdir()      # ignored
            listed = chat.conversations()
            self.assertEqual([(s.id, s.title, s.messages) for s in listed], [(first.id, "plan my trip", 2)])
            self.assertIsNone(chat.switch("../../etc"))
            self.assertIsNone(chat.switch("20000101-000000"))
            back = Chat(Path(d), 1).switch(first.id)
            self.assertEqual(len(back.messages), 2)

    def test_window(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            for i in range(30):
                conv.append({"role": "user", "content": f"q{i} " + "x" * 3000})
                conv.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{i}", "type": "function", "function": {"name": "calc", "arguments": "{}"}}],
                    "reasoning_content": "thinking"})
                conv.append({"role": "tool", "tool_call_id": f"c{i}", "content": "y" * 5000})
                conv.append({"role": "assistant", "content": f"a{i}"})
            model = Model(name="m", base_url="", model="m", context=20000)
            w = agent.window(conv, model)
            self.assertEqual(w[0]["role"], "user")
            self.assertEqual(w[-1]["content"], "a29")
            self.assertLess(sum(len(str(m)) for m in w), 20000 * 0.6 * 3 + 9000)
            older = [m for m in w[:-4] if m["role"] == "tool"]
            self.assertTrue(all(len(m["content"]) < 2100 for m in older))
            self.assertTrue(all("reasoning_content" not in m for m in w[:-4]))
            self.assertIn("reasoning_content", w[-3])

    def test_window_keeps_history_when_a_photo_is_sent(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            for i in range(10):
                conv.append({"role": "user", "content": f"q{i}"})
                conv.append({"role": "assistant", "content": f"a{i}"})
            (conv.workspace / "photo.jpg").write_bytes(b"\xff" * 400_000)   # base64: ~530,000 characters
            conv.append({"role": "user", "content": [{"type": "text", "text": "what is this?"},
                                                     {"type": "image_file", "path": "workspace/photo.jpg"}]})
            model = Model(name="m", base_url="", model="m", context=32768, vision=True)
            w = agent.window(conv, model)
            self.assertEqual(len(w), 21, "earlier turns must survive")
            self.assertTrue(w[-1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_window_counts_non_latin_text_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            for i in range(20):   # ~50,000 characters: fits 60% of 32k tokens, but not when JSON-escaped
                conv.append({"role": "user", "content": "καλημέρα " * 220})
                conv.append({"role": "assistant", "content": "γεια σου " * 55})
            w = agent.window(conv, Model(name="m", base_url="", model="m", context=32768))
            self.assertEqual(len(w), 40)

    def test_long_research_turn_fits_the_context(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            conv.append({"role": "user", "content": "research this"})
            for i in range(20):   # 20 page reads of 6,000 characters: twice the budget
                conv.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{i}", "type": "function", "function": {"name": "fetch", "arguments": "{}"}}]})
                conv.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"page{i} " + "x" * 6000})
            w = agent.window(conv, Model(name="m", base_url="", model="m", context=32768))
            self.assertEqual(len(w), 41)
            self.assertLess(sum(agent._size(m) for m in w), 32768 * 0.6 * 3)
            self.assertIn("[... shortened ...]", w[2]["content"], "the oldest results are shortened")
            self.assertGreater(len(w[-1]["content"]), 6000, "the newest result is kept whole")
            self.assertEqual(len(conv.messages[2]["content"]), 6006, "the stored history is untouched")

    def test_interrupted_tool_calls_are_closed(self):
        msgs = [{"role": "user", "content": "a"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "x", "function": {"name": "calc"}}]},
                {"role": "user", "content": "b"}]
        out = agent._close_interrupted(msgs)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "tool", "user"])
        self.assertEqual(out[2]["tool_call_id"], "x")

    def test_save_upload(self):
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            p1 = agent.save_upload(conv, "../../evil name.txt", b"1")
            p2 = agent.save_upload(conv, "../../evil name.txt", b"2")
            self.assertEqual(p1.parent, conv.workspace)
            self.assertNotEqual(p1, p2)
            self.assertEqual(p2.read_bytes(), b"2")


class Prompt(unittest.TestCase):
    def test_short_and_tool_aware(self):
        config = Config(home=Path("/nonexistent"), telegram_token="t", models={})
        model = Model(name="qwen4", base_url="", model="q")
        prompt = agent.system_prompt(config, model, {"web_search": 1, "python": 1})
        self.assertLess(len(prompt.split()), 170, "keep the system prompt short")
        self.assertIn("qwen4", prompt)
        self.assertIn("python", prompt)
        self.assertNotIn("calc", agent.system_prompt(config, model, {"python": 1}))


class Evals(unittest.TestCase):
    def test_cases_are_valid(self):
        from lobsta import evals
        cases = evals.load_cases()
        self.assertGreaterEqual(len(cases), 10)
        names = [c["name"] for c in cases]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all("prompt" in c and "tools" in c for c in cases))

    def test_judge(self):
        from lobsta.evals import judge
        ws = Path(".")
        tools = {"web_search", "fetch", "python", "send_file"}
        self.assertEqual(judge({"tools": []}, tools, [], "hi", ws, []), [])
        self.assertTrue(judge({"tools": []}, tools, ["web_search"], "hi", ws, []))
        self.assertEqual(judge({"tools": ["python", "calc"], "answer": "42"}, tools, ["python"], "it is 42", ws, []), [])
        self.assertTrue(judge({"tools": ["python", "calc"]}, tools, [], "42", ws, []))
        self.assertTrue(judge({"tools": ["python"], "sent": True}, tools, ["python"], "done", ws, []))
        self.assertEqual(judge({"tools": ["calc"]}, tools, [], "x", ws, []), ["skipped: none of its tools are enabled"])
        research = {"tools": ["web_search", "fetch"], "min_calls": 2}
        self.assertTrue(judge(research, tools, ["web_search"], "x", ws, []))
        self.assertEqual(judge(research, tools, ["web_search", "fetch"], "x", ws, []), [])


if __name__ == "__main__":
    unittest.main()
