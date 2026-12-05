"""Unit tests (no network): formatting, calc, access, config, storage, history window."""
import tempfile
import unittest
from pathlib import Path

from lobsta import agent
from lobsta.access import Access
from lobsta.config import ConfigError, Model, load
from lobsta.store import Chat
from lobsta.telegram import split_message, to_html
from lobsta.tools.calc import evaluate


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


class Config(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "telegram-token").write_text("# c\n123:abc\n")
            (home / "key").write_text("secret-key\n")
            (home / "config.toml").write_text(
                '[models.a]\nbase_url = "http://x/v1/"\nmodel = "m"\napi_key_file = "key"\n'
                '[models.a.thinking]\non = { reasoning_effort = "high" }\n[models.b]\nbase_url = "http://y"\nmodel = "n"\n'
                '[sandbox]\nenabled = false\nunknown_key = 1\n')
            c = load(home)
            self.assertEqual(c.telegram_token, "123:abc")
            self.assertEqual(c.default_model.name, "a")
            self.assertEqual(c.default_model.base_url, "http://x/v1")
            self.assertEqual(c.default_model.thinking_on, {"reasoning_effort": "high"})
            self.assertIn("secret-key", c.secrets())
            self.assertFalse(c.sandbox.enabled)

    def test_missing(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ConfigError):
                load(Path(d))


class Conversations(unittest.TestCase):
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


class ToolSet(unittest.TestCase):
    def config(self, sandbox: bool, search: str = "exa"):
        from lobsta.config import Config, Sandbox
        return Config(home=Path("."), telegram_token="t", models={"m": Model(name="m", base_url="", model="m")},
                      sandbox=Sandbox(enabled=sandbox), search=search)

    def test_minimal_non_overlapping(self):
        from lobsta import tools
        self.assertEqual(list(tools.build(self.config(True))), ["web_search", "fetch", "python", "send_file"])
        self.assertEqual(list(tools.build(self.config(False))), ["web_search", "fetch", "calc"])
        self.assertEqual(list(tools.build(self.config(False, "none"))), ["calc"])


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


if __name__ == "__main__":
    unittest.main()
