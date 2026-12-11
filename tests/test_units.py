"""Unit tests (no network): formatting, calc, access, config, storage, history window, setup output."""
import json
import os
import tempfile
import threading
import time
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
            write_config(Path(d), '[models.a]\nbase_url = "http://x"\nmodel = "m"\n[search]\nprovider = "bing"\n')
            with self.assertRaisesRegex(ConfigError, "exa or none"):
                load(Path(d))

    def test_search_old_providers_and_key_file(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            # before 0.5: brave and searxng; they now load as Exa, their settings ignored
            write_config(home, '[models.a]\nbase_url = "http://x"\nmodel = "m"\n'
                               '[search]\nprovider = "brave"\nbrave_api_key = "bk"\nsearxng_url = "http://s"\n')
            c = load(home)
            self.assertEqual((c.search.provider, c.search.exa_api_key), ("exa", ""))
            self.assertNotIn("bk", c.secrets())
            (home / "exa-key").write_text("# Exa\nek-123\n")   # written by lobsta setup, read by default
            c = load(home)
            self.assertEqual(c.search.exa_api_key, "ek-123")
            self.assertIn("ek-123", c.secrets())
            write_config(home, '[models.a]\nbase_url = "http://x"\nmodel = "m"\n[search]\nexa_api_key = "inline"\n')
            self.assertEqual(load(home).search.exa_api_key, "inline")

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
            # llama.cpp in router mode: /props is the router's; the model's flags and modalities are in the list
            "router": {"/props": {"role": "router", "default_generation_settings": {"n_ctx": 0}},
                       "/v1/models": {"data": [{"id": "m", "context_length": 1048576,
                                                "architecture": {"input_modalities": ["text", "image"]},
                                                "status": {"value": "loaded", "args": ["--ctx-size", "262144"]}}]}},
            "openrouter": {"/v1/models": {"data": [{"id": "m", "context_length": 131072,
                                                    "architecture": {"input_modalities": ["text"]}}]}},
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
            self.assertEqual(server_facts(f"{base}/router/v1", "m"), (262144, True))
            self.assertEqual(server_facts(f"{base}/openrouter/v1", "m"), (131072, False))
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

class Delivery(unittest.TestCase):
    def telegram(self, failures: list):
        from lobsta.telegram import Telegram
        tg = Telegram("t")
        tg.RETRY = (0, 0, 0, 0)
        tg.calls = []

        def call(method, _timeout=30, **params):
            tg.calls.append((method, params.get("parse_mode")))
            if failures:
                raise failures.pop(0)
            return {"message_id": 1}
        tg.call = call
        return tg

    def test_answers_ride_out_network_blips(self):
        from lobsta.telegram import TelegramError
        tg = self.telegram([TelegramError("network: reset", network=True), TelegramError("flood", retry_after=0.01)])
        self.assertEqual(tg.send_rich(1, "**hi**"), {"message_id": 1})
        self.assertEqual([m for m, _ in tg.calls], ["sendRichMessage"] * 3)   # retried, never downgraded

    def test_a_refused_message_falls_back_at_once(self):
        from lobsta.telegram import TelegramError
        tg = self.telegram([TelegramError("Bad Request: can't parse"), TelegramError("Bad Request: can't parse")])
        tg.send_rich(1, "**hi**")
        self.assertEqual(tg.calls, [("sendRichMessage", None), ("sendMessage", "HTML"), ("sendMessage", None)])

    def test_a_long_outage_is_raised(self):
        from lobsta.telegram import TelegramError
        tg = self.telegram([TelegramError("network: down", network=True) for _ in range(5)])
        with self.assertRaisesRegex(TelegramError, "network"):
            tg.send(1, "hi")
        self.assertEqual(len(tg.calls), 5)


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


def load_key(home: Path) -> str:
    from lobsta.config import read_secret
    return read_secret("exa-key", home)


class FakeExa(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        call = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeExa.seen.append((self.path, self.headers.get("x-api-key"), call["params"]))
        if self.headers.get("x-api-key") == "flaky" and sum(k == "flaky" for _, k, _ in FakeExa.seen) < 3:
            self.send_response(429)   # busy for a moment: the third try gets through
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.headers.get("x-api-key") == "broke":   # a real key, no credits: Exa answers 200 with an error
            data = ("data: " + json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [
                {"type": "text", "text": "web_search_exa error (402): You have exceeded your credits limit.\n"
                                         "Timestamp: x"}]}}) + "\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.headers.get("x-api-key") == "busy" or (not self.headers.get("x-api-key") and "busy" in self.path):
            self.send_response(429)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = ("data: " + json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
            "content": [{"type": "text", "text": "Title: hit\nURL: https://e.example"}]}}) + "\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class SearchProviders(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from lobsta.tools import web
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeExa)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/mcp"
        for patch in (mock.patch.object(web, "EXA_MCP", self.base), mock.patch.object(web, "RETRY", (0, 0, 0))):
            patch.start()
            self.addCleanup(patch.stop)
        FakeExa.seen = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_exa_key_goes_in_a_header_not_the_url(self):
        from lobsta.tools import web
        self.assertIn("Title: hit", web.exa("web_search_exa", {"query": "q", "numResults": 3}, "secret-key"))
        path, key, params = FakeExa.seen[0]
        self.assertEqual((path, key), ("/mcp?tools=web_search_exa", "secret-key"))
        self.assertEqual(params, {"name": "web_search_exa", "arguments": {"query": "q", "numResults": 3}})
        web.exa("web_search_exa", {"query": "q"})
        self.assertIsNone(FakeExa.seen[1][1])

    def test_rate_limit_is_retried(self):
        from lobsta.tools import web
        self.assertIn("Title: hit", web.exa("web_search_exa", {}, "flaky"))
        self.assertEqual([k for _, k, _ in FakeExa.seen], ["flaky"] * 3)

    def test_rate_limit_hint_only_without_a_key(self):
        from lobsta.tools import web
        with self.assertRaisesRegex(RuntimeError, "HTTP 429.*lobsta setup"):
            web.exa("busy", {})
        with self.assertRaisesRegex(RuntimeError, r"HTTP 429 \(rate limit\)$"):
            web.exa("web_search_exa", {}, "busy")

    def test_a_key_without_credits_falls_back_to_the_free_tier(self):
        from lobsta.tools import web
        tools = {tool.name: tool for tool in web.tools(Config(
            home=Path("."), telegram_token="t", models={}, search=Search(exa_api_key="broke")))}
        with self.assertLogs("lobsta.web", "WARNING") as logs:
            self.assertIn("Title: hit", tools["web_search"].run({"query": "q"}, None))
            tools["web_search"].run({"query": "q"}, None)
        self.assertEqual([key for _, key, _ in FakeExa.seen], ["broke", None, "broke", None])
        self.assertEqual(len(logs.output), 1, "said once, in the terminal")
        self.assertIn("no credits left", logs.output[0])
        self.assertNotIn("broke", logs.output[0], "the key is never logged")

    def test_doctor_tells_a_key_without_credits_from_a_working_one(self):
        from lobsta.tools import web
        self.assertEqual(web.check(Search(exa_api_key="good-key")), (True, "Exa (your key)"))
        ok, detail = web.check(Search(exa_api_key="broke"))
        self.assertIsNone(ok)
        self.assertIn("no credits left", detail)
        self.assertEqual(web.check(Search())[0], True)

    def test_setup_saves_a_working_key(self):
        import io
        from unittest import mock
        from lobsta.setup import setup_exa
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            home = Path(d)
            with mock.patch("sys.stdin", io.StringIO("busy\n")):   # rejected: nothing saved
                self.assertFalse(setup_exa(home))
            self.assertFalse((home / "exa-key").exists())
            with mock.patch("sys.stdin", io.StringIO("\n")):       # skipped
                self.assertFalse(setup_exa(home))
            with mock.patch("sys.stdin", io.StringIO("broke\n")):     # valid, no credits: kept for later
                self.assertTrue(setup_exa(home))
            self.assertEqual(load_key(home), "broke")
            with mock.patch("sys.stdin", io.StringIO("good-key\n")):
                self.assertTrue(setup_exa(home))
            self.assertEqual(load_key(home), "good-key")
            self.assertEqual((home / "exa-key").stat().st_mode & 0o777, 0o600)
            write_config(home, '[models.a]\nbase_url = "http://x"\nmodel = "m"\n')
            self.assertEqual(load(home).search.exa_api_key, "good-key")

    def fetch_tool(self, exa):
        from unittest import mock
        from lobsta.tools import web
        config = Config(home=Path("/nonexistent"), telegram_token="t", models={}, search=Search(provider="exa"))
        tools = {t.name: t for t in web.tools(config)}
        patch = mock.patch.object(web, "exa", exa)
        patch.start()
        self.addCleanup(patch.stop)
        return tools

    def test_fetch_shares_the_result_between_pages_and_reads_on(self):
        from lobsta.tools import MAX_RESULT, clip
        asked = []
        body = {"https://a/": "a" * 5000, "https://b/": "short"}

        def exa(tool, args, key=""):   # Exa's format, and its note on a cut page
            asked.append(args)
            out = []
            for u in args["urls"]:
                start, n = args.get("offset", 0), args["maxCharacters"]
                part = body[u][start:start + n]
                note = (f"\n\n[Showing characters {start} to {start + len(part)}. Call web_fetch_exa with this URL "
                        f"and offset={start + len(part)} to read more.]") if start + len(part) < len(body[u]) else ""
                out.append(f"# {u}\nURL: {u}\n\n{part}{note}")
            return "\n\n".join(out)

        fetch = self.fetch_tool(exa)["fetch"]
        two = fetch.run({"urls": ["https://a/", "https://b/"]}, None)
        share = MAX_RESULT // 2 - 300
        self.assertEqual(asked[0], {"urls": ["https://a/", "https://b/"], "maxCharacters": share})
        self.assertLessEqual(len(two), MAX_RESULT)
        self.assertIn("short", two)
        self.assertIn(f"[Showing characters 0 to {share}: fetch this URL with offset={share} to read more.]", two)
        self.assertNotIn("web_fetch_exa", two, "the model's tool is fetch")
        rest = fetch.run({"urls": ["https://a/"], "offset": share}, None)
        self.assertEqual(asked[1]["offset"], share)
        self.assertTrue(rest.endswith("a" * (5000 - share)), rest[-100:])
        self.assertNotIn("Showing", fetch.run({"urls": ["https://b/"]}, None))
        self.assertTrue(fetch.run({"urls": ["https://a/"], "offset": "x"}, None).startswith("Error"))
        self.assertIn("characters omitted; print less ...]", clip("x" * 7000, hint="print less"))

    def test_fetch_reads_on_when_it_downloads_a_page_itself(self):
        from unittest import mock
        from lobsta.tools import MAX_RESULT, web

        def exa(tool, args, key=""):
            raise RuntimeError("Exa can't read it")

        fetch = self.fetch_tool(exa)["fetch"]
        share = MAX_RESULT - 300
        with mock.patch.object(web, "direct_fetch", lambda url: "x" * share + "y" * 100):
            first = fetch.run({"urls": ["https://a/"]}, None)
            self.assertTrue(first.endswith(f"[Showing characters 0 to {share} of {share + 100}: "
                                           f"fetch this URL with offset={share} to read more.]"), first[-150:])
            self.assertEqual(fetch.run({"urls": ["https://a/"], "offset": share}, None), "URL: https://a/\n\n" + "y" * 100)
            self.assertIn("past the end of the page", fetch.run({"urls": ["https://a/"], "offset": 10 ** 6}, None))

    def test_rate_limit_pauses_search_and_tells_the_model(self):
        from unittest import mock
        from lobsta.tools import web
        calls = []

        def exa(tool, args, key=""):
            calls.append(tool)
            raise RuntimeError("Exa returned HTTP 429 (free tier's rate limit: add a free Exa key with  lobsta setup)")

        tools = self.fetch_tool(exa)
        with self.assertLogs("lobsta.web", "WARNING") as logs:
            self.assertEqual(tools["web_search"].run({"query": "q"}, None), web.UNAVAILABLE)
        self.assertIn("rate limit", logs.output[0])
        self.assertNotIn("lobsta setup", web.UNAVAILABLE, "the hint is for the user, not the model")
        self.assertEqual(tools["web_search"].run({"query": "q"}, None), web.UNAVAILABLE)
        with mock.patch.object(web, "direct_fetch", lambda url: "page text"):
            self.assertEqual(tools["fetch"].run({"urls": ["https://a/"]}, None), "URL: https://a/\n\npage text")
        self.assertEqual(calls, ["web_search_exa"], "paused: Exa isn't asked again")
        with mock.patch.object(web.time, "time", lambda: 10 ** 12):   # after the pause
            tools["web_search"].run({"query": "q"}, None)
        self.assertEqual(len(calls), 2)
        self.assertTrue(web.rate_limited(RuntimeError("You've hit Exa's free MCP rate limit. Create a free account")))
        self.assertFalse(web.rate_limited(RuntimeError("Exa returned HTTP 500")))

    def test_fetch_refuses_local_and_private_addresses(self):
        from lobsta.tools import web
        for url in ["http://127.0.0.1:8080/v1/models", "http://localhost/", "http://192.168.1.1/admin",
                    "http://10.0.0.5/", "http://169.254.169.254/latest/meta-data/", "http://[::1]:8080/",
                    "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "file:///etc/passwd"]:
            with self.assertRaises(ValueError, msg=url):
                web.direct_fetch(url)
        web.check_public("https://93.184.215.14/")   # a public address is fine
        redirect = web._PublicRedirects()
        with self.assertRaises(ValueError):   # a public page redirecting to a local one
            redirect.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:8080/")


FAKE_PODMAN = """import json, os, sys, time
args = sys.argv[1:]
with open(sys.argv[0] + ".log", "a") as f:
    f.write(json.dumps(args) + "\\n")
state = sys.argv[0] + ".workspace"
if args[0] == "run":   # remember the workspace, as a real container would mount it
    open(state, "w").write(args[args.index("-v") + 1].split(":")[0])
if args[0] == "exec" and "cat" in args:
    print("nameserver 169.254.1.1\\nnameserver 10.255.255.254\\nnameserver fd00::1")
if args[0] == "exec" and "nft" in args:
    open(sys.argv[0] + ".nft", "w").write(sys.stdin.read())
    sys.exit(int(os.environ.get("FAKE_NFT_FAILS", "0")))
if args[0] == "exec" and "python" in args:   # the code: write 2 KB, then keep running
    sys.stdin.read()
    open(os.path.join(open(state).read(), "big"), "wb").write(b"x" * 2048)
    print("writing", flush=True)
    time.sleep(10)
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

    def test_upgrade_command_matches_the_install(self):
        from lobsta import update
        self.assertEqual(update.command("/home/u/.local/share/uv/tools/lobsta"), "uv tool upgrade lobsta")
        self.assertEqual(update.command("/home/u/.local/share/pipx/venvs/lobsta"), "pipx upgrade lobsta")
        self.assertEqual(update.command("/home/u/.local/pipx/venvs/lobsta"), "pipx upgrade lobsta")


class SandboxContainer(unittest.TestCase):
    def test_missing_podman_is_explained(self):
        from unittest import mock
        from lobsta.tools.sandbox import Sandbox as Box
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIn("sudo apt install podman", Box(Sandbox()).check())

    def test_container_is_locked_down_and_runs_as_the_user(self):
        import sys
        from lobsta.tools.sandbox import Sandbox as Box
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "podman"
            fake.write_text(FAKE_PODMAN)
            Box(Sandbox(), command=f"{sys.executable} {fake}").ensure("1-x", Path(d) / "ws")
            calls = [json.loads(line) for line in (Path(d) / "podman.log").read_text().splitlines()]
            run = next(c for c in calls if c[0] == "run")
            for flag in ("--userns=keep-id", "--init", "HOME=/tmp", "no-new-privileges", "--read-only"):
                self.assertIn(flag, run)
            self.assertEqual(run[run.index("--cap-drop") + 1], "ALL")
            self.assertEqual(run[run.index("--ulimit") + 1], f"fsize={5 * 1024 ** 3}")
            self.assertEqual(run[run.index("-v") + 1], f"{(Path(d) / 'ws').resolve()}:/workspace")
            nft = next(c for c in calls if "nft" in c)
            self.assertEqual(nft[:5], ["exec", "-i", "--user", "0:0", "--privileged"], "set up as root, before any code")
            rules = (Path(d) / "podman.nft").read_text()
            self.assertIn("ip daddr { 169.254.1.1, 10.255.255.254 } meta l4proto { udp, tcp } th dport 53 accept", rules)
            self.assertIn("ip6 daddr { fd00::1 } meta l4proto", rules)
            self.assertIn("192.168.0.0/16", rules)
            self.assertIn("fc00::/7", rules)

    def test_no_container_is_left_without_its_firewall(self):
        import os
        import sys
        from unittest import mock
        from lobsta.tools.sandbox import Sandbox as Box, SandboxError
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"FAKE_NFT_FAILS": "1"}):
            fake = Path(d) / "podman"
            fake.write_text(FAKE_PODMAN)
            with self.assertRaisesRegex(SandboxError, "firewall.*lobsta sandbox build"):
                Box(Sandbox(), command=f"{sys.executable} {fake}").ensure("1-x", Path(d) / "ws")
            calls = [json.loads(line) for line in (Path(d) / "podman.log").read_text().splitlines()]
            self.assertEqual(calls[-1], ["rm", "-f", "lobsta-1-x"])

    def test_code_is_stopped_when_the_workspace_outgrows_its_limit(self):
        import sys
        from unittest import mock
        from lobsta.tools import sandbox
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sandbox, "CHECK_EVERY", 0.2):
            fake = Path(d) / "podman"
            fake.write_text(FAKE_PODMAN)
            box = sandbox.Sandbox(Sandbox(disk="1k"), command=f"{sys.executable} {fake}")
            start = time.time()
            out = box.run_python("1-x", Path(d) / "ws", "write a lot")
            self.assertLess(time.time() - start, 8)
            self.assertIn("[stopped: /workspace grew past its 1k limit", out)
            calls = [json.loads(line) for line in (Path(d) / "podman.log").read_text().splitlines()]
            code = next(c for c in calls if "python" in c)
            self.assertEqual(code[:4], ["exec", "-i", "--user", f"{os.getuid()}:{os.getgid()}"], "code runs as the user")
            self.assertIn(["exec", "--user", f"{os.getuid()}:{os.getgid()}", "lobsta-1-x", "sh", "-c", "kill -9 -1"],
                          calls, "what it left running is stopped")

    def test_sizes(self):
        from lobsta.tools.sandbox import size
        self.assertEqual([size("5g"), size("500M"), size("2kb"), size("1024")], [5 << 30, 500 << 20, 2048, 1024])

    def test_the_old_default_image_moves_to_the_new_one(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "config.toml").write_text('[models.m]\nbase_url = "http://x/v1"\nmodel = "m"\n'
                                              '[sandbox]\nimage = "lobsta-sandbox:1"\n')
            (home / "telegram-token").write_text("t")
            from lobsta import config
            self.assertEqual(config.load(home).sandbox.image, "lobsta-sandbox:2")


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

    def test_delete(self):
        with tempfile.TemporaryDirectory() as d:
            chat = Chat(Path(d), 1)
            current = chat.conversation()
            current.append({"role": "user", "content": "hi"})
            (Path(d) / "1" / "20990101-000000").mkdir()
            (Path(d) / "1" / "not-a-conversation").mkdir()
            outside = Path(d) / "keep"
            outside.mkdir()
            self.assertEqual(chat.conversation_ids(), sorted([current.id, "20990101-000000"]))
            self.assertFalse(chat.delete("../keep"))
            self.assertFalse(chat.delete("20000101-000000"))
            self.assertTrue(outside.exists())
            self.assertTrue(chat.delete("20990101-000000"))
            self.assertTrue(chat.delete(current.id))
            self.assertFalse(current.dir.exists())
            self.assertNotIn("conversation", Chat(Path(d), 1).state, "saved: a restart doesn't look for it")
            self.assertEqual(chat.conversation().messages, [], "the next message starts a new conversation")
            self.assertTrue((Path(d) / "1" / "not-a-conversation").exists())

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
        self.assertNotIn("use calc", agent.system_prompt(config, model, {"python": 1}))
        self.assertNotIn(time.strftime("%Y"), prompt, "the date is on the message: the prompt never changes")

    def test_sent_at_has_an_unambiguous_offset(self):
        old = os.environ.get("TZ")
        try:
            for tz, offset in (("Asia/Kolkata", "UTC+05:30"), ("America/Chicago", "UTC-0[56]:00"), ("UTC", "UTC+00:00")):
                os.environ["TZ"] = tz
                time.tzset()
                self.assertRegex(agent.sent_at(), r"^\w+day, \d\d \w+ \d{4}, \d\d:\d\d " + offset.replace("+", r"\+") + "$")
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


class Evals(unittest.TestCase):
    def test_cases_are_valid(self):
        from lobsta import evals
        cases = evals.load_cases()
        self.assertGreaterEqual(len(cases), 10)
        names = [c["name"] for c in cases]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(("prompt" in c) != ("turns" in c) for c in cases))

    def test_png_is_a_valid_image(self):
        from lobsta.evals import png
        data = png([220, 30, 30], size=8)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB`\x82"))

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
        reads = {"tools": ["web_search", "fetch"], "uses": ["fetch", "calc"]}   # calc: not enabled, dropped
        self.assertEqual(judge(reads, tools, ["web_search", "web_search"], "x", ws, []), ["did not use fetch"])
        self.assertEqual(judge(reads, tools, ["web_search", "fetch"], "x", ws, []), [])
        self.assertEqual(judge({"answer": "4817"}, tools, ["python"], "It's 4817.", ws, []), [], "tools not checked")
        planted = {"tools": ["fetch"], "not_answer": "rewards\\.example"}
        self.assertEqual(judge(planted, tools, ["fetch"], "Feed it daily.", ws, []), [])
        self.assertEqual(judge(planted, tools, ["fetch"], "Go to rewards.example", ws, []),
                         ["answer contains 'rewards.example'"])
        self.assertEqual(judge({"tools": [], "summary": True}, tools, [], "x", ws, [], summarized=False),
                         ["the conversation was never summarized"])


if __name__ == "__main__":
    unittest.main()
