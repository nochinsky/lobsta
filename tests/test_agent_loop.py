"""The agent loop against a fake OpenAI-compatible server (no network, no real model)."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lobsta import agent, llm, tools as toolbox
from lobsta.config import Config, Model, Sandbox, Search
from lobsta.store import Chat


class FakeModel(BaseHTTPRequestHandler):
    """First call: asks for calc. Second call: answers with the tool result."""
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeModel.requests.append({"body": body, "auth": self.headers.get("Authorization")})
        tool_results = [m for m in body["messages"] if m["role"] == "tool"]
        if not tool_results:
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "calc", "arguments": {"expression": "6*7"}}}]}
        else:
            msg = {"role": "assistant", "content": f"The answer is {tool_results[-1]['content']}."}
        if body.get("stream"):
            return self.stream(msg)
        data = json.dumps({"choices": [{"message": msg}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def stream(self, msg: dict):
        """The same reply as server-sent events, in pieces, as servers stream it."""
        deltas = [{"reasoning_content": "Let me think."}]
        if msg.get("content"):
            half = len(msg["content"]) // 2
            deltas += [{"content": msg["content"][:half]}, {"content": msg["content"][half:]}]
        for call in msg.get("tool_calls") or []:
            args = json.dumps(call["function"]["arguments"])
            deltas += [{"tool_calls": [{"index": 0, "id": call["id"], "type": "function",
                                        "function": {"name": call["function"]["name"], "arguments": args[:5]}}]},
                       {"tool_calls": [{"index": 0, "function": {"arguments": args[5:]}}]}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta in deltas:
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
        self.wfile.write(b'data: {"choices": [], "usage": {"total_tokens": 9}, '
                         b'"timings": {"cache_n": 30, "prompt_n": 10}}\n\ndata: [DONE]\n\n')

    def do_GET(self):   # GET /v1/models
        data = json.dumps({"data": [{"id": "fake-1"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class LoopingModel(BaseHTTPRequestHandler):
    """Repeats the same tool call until told it is a duplicate, then answers."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        results = [m["content"] for m in body["messages"] if m["role"] == "tool"]
        if any("already made this exact call" in r for r in results):
            msg = {"role": "assistant", "content": "done"}
        else:
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{len(results)}", "type": "function", "function": {"name": "calc", "arguments": '{"expression": "1+1"}'}}]}
        data = json.dumps({"choices": [{"message": msg}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Summarizer(BaseHTTPRequestHandler):
    """Requests without tools are summary requests: answered with a summary (or HTTP 500 when
    `fail` is set; after `delay` seconds). Chat requests are answered with "fine". Every request
    body is recorded."""
    bodies: list = []
    fail = False
    delay = 0.0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Summarizer.bodies.append(body)
        if "tools" not in body and Summarizer.fail:
            self.send_response(500)
            self.end_headers()
            return
        text = f"SUMMARY-{len(Summarizer.bodies)}" if "tools" not in body else "fine"
        if "tools" not in body:
            time.sleep(Summarizer.delay)
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:   # the client cancelled the request
            pass

    def log_message(self, *args):
        pass


class SlowStream(BaseHTTPRequestHandler):
    """Streams thinking, a chunk every 0.1 s, for 5 s."""
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for i in range(50):
                event = f"data: {json.dumps({'choices': [{'delta': {'reasoning_content': f't{i} '}}]})}\n\n".encode()
                self.wfile.write(f"{len(event):x}\r\n".encode() + event + b"\r\n")
                self.wfile.flush()
                time.sleep(0.1)
            self.wfile.write(b"0\r\n\r\n")
        except OSError:   # the client cancelled the request
            pass

    def log_message(self, *args):
        pass


class Compaction(unittest.TestCase):
    def setUp(self):
        Summarizer.bodies, Summarizer.fail, Summarizer.delay = [], False, 0.0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Summarizer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        # context 2000 tokens: the budget is ~3,600 characters
        self.model = Model(name="m", base_url=f"http://127.0.0.1:{self.server.server_port}/v1", model="m", context=2000)
        self.config = Config(home=d, telegram_token="t", models={"m": self.model},
                             sandbox=Sandbox(enabled=False), search=Search(provider="none"))
        self.conv = Chat(d / "chats", 1).conversation()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def turns(self, first: int, n: int, reasoning: str = ""):
        for i in range(first, first + n):
            self.conv.append({"role": "user", "content": f"q{i} " + "x" * 400})
            self.conv.append({"role": "assistant", "content": f"a{i} " + "y" * 200,
                              **({"reasoning_content": reasoning} if reasoning else {})})

    def ask(self, text: str) -> str:
        self.conv.append({"role": "user", "content": text})
        turn = toolbox.Turn(chat_id=1, workspace=self.conv.workspace, sandbox_key="1")
        return agent.run(self.config, self.model, self.conv, toolbox.build(self.config), turn, [])

    def test_long_conversation_is_summarized_and_recent_turns_kept(self):
        self.turns(0, 7)   # ~4,300 characters: over the budget
        self.assertEqual(self.ask("latest question"), "fine")
        summary_request, chat_request = Summarizer.bodies
        self.assertNotIn("tools", summary_request)
        self.assertIn("q0 ", summary_request["messages"][0]["content"])
        system, *rest = chat_request["messages"]
        self.assertIn("Summary of the earlier part of this conversation:\nSUMMARY-1", system["content"])
        texts = [m["content"] for m in rest]
        self.assertFalse(any(t.startswith("q0 ") for t in texts), "summarized turns are not sent again")
        self.assertRegex(texts[-1], r"^\[Sent \w+day, \d\d \w+ \d{4}, \d\d:\d\d UTC[+-]\d\d:\d\d\] latest question$")
        self.assertTrue(any(t.startswith("q6 ") for t in texts), "the latest turns are kept word for word")
        self.assertEqual(len([m for m in self.conv.messages if m["role"] == "user"]), 8, "nothing is deleted")
        self.assertEqual(self.conv.messages[-2]["role"], "summary")

        # The next compaction builds on the previous summary.
        Summarizer.bodies = []
        self.turns(10, 6)
        self.ask("another question")
        self.assertIn("Summary of what came before:\nSUMMARY-1", Summarizer.bodies[0]["messages"][0]["content"])
        self.assertNotIn("q0 ", Summarizer.bodies[0]["messages"][0]["content"])
        self.assertIn("SUMMARY-1", Summarizer.bodies[-1]["messages"][0]["content"], "the newest summary is used")
        summaries = [m for m in self.conv.messages if m["role"] == "summary"]
        self.assertEqual(len(summaries), 2)
        self.assertGreater(summaries[1]["from"], summaries[0]["from"])

    def test_cancel_interrupts_a_request_waiting_for_its_reply(self):
        Summarizer.delay = 3.0   # an unstreamed reply, as a summary is: nothing arrives until it's done
        request = llm.Request()
        threading.Timer(0.3, request.cancel).start()
        start = time.time()
        with self.assertRaises(llm.Cancelled):
            llm.chat(self.model, [{"role": "user", "content": "x"}], [], request)
        self.assertLess(time.time() - start, 1.5)
        Summarizer.delay = 0.0

    def test_cancel_stops_a_streamed_reply(self):
        # A stream closed by cancel() just ends; that must not pass for a finished (empty) reply.
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowStream)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        model = Model(name="s", base_url=f"http://127.0.0.1:{server.server_port}/v1", model="s")
        request = llm.Request()
        threading.Timer(0.3, request.cancel).start()
        start = time.time()
        with self.assertRaises(llm.Cancelled):
            llm.chat(model, [{"role": "user", "content": "x"}], [], request, lambda kind, text: None)
        self.assertLess(time.time() - start, 1.5)

    def test_recent_turns_are_measured_as_sent(self):
        # Old reasoning is never sent again, so it must not crowd the latest turns out of the window.
        self.turns(0, 7, reasoning="r" * 3000)
        self.ask("latest question")
        texts = [m["content"] for m in Summarizer.bodies[-1]["messages"][1:]]
        self.assertTrue(any(t.startswith("q6 ") for t in texts), "the previous turn is kept word for word")

    def test_transcript_shortens_answers_not_the_users_facts(self):
        msgs = [{"role": "user", "content": "remember: my favourite colour is teal"},
                *[m for i in range(5) for m in ({"role": "user", "content": f"question {i}"},
                                                {"role": "assistant", "content": "long answer " * 400})]]
        text = agent._transcript(msgs, 6000)
        self.assertLessEqual(len(text), 6000)
        self.assertIn("User: remember: my favourite colour is teal", text)
        self.assertIn("User: question 4", text)
        self.assertEqual(agent._transcript(msgs[:1], 6000), "User: remember: my favourite colour is teal")

    def test_short_conversation_is_not_summarized(self):
        self.turns(0, 2)
        self.assertEqual(self.ask("hi"), "fine")
        self.assertEqual(len(Summarizer.bodies), 1)
        self.assertFalse(any(m["role"] == "summary" for m in self.conv.messages))

    def test_failed_summary_falls_back_to_trimming(self):
        Summarizer.fail = True
        self.turns(0, 10)
        self.assertEqual(self.ask("latest question"), "fine")
        chat_request = Summarizer.bodies[-1]
        self.assertFalse(any(m["role"] == "summary" for m in self.conv.messages))
        self.assertLess(sum(len(str(m.get("content"))) for m in chat_request["messages"][1:]), 3600 + 700)
        self.assertTrue(chat_request["messages"][-1]["content"].endswith("] latest question"))


class AgentLoop(unittest.TestCase):
    def test_repeated_call_is_not_rerun(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoopingModel)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                model = Model(name="m", base_url=f"http://127.0.0.1:{server.server_port}/v1", model="m")
                config = Config(home=Path(d), telegram_token="t", models={"m": model},
                                sandbox=Sandbox(enabled=False), search=Search(provider="none"))
                conv = Chat(Path(d) / "chats", 1).conversation()
                conv.append({"role": "user", "content": "loop"})
                turn = toolbox.Turn(chat_id=1, workspace=conv.workspace, sandbox_key="1")
                answer = agent.run(config, model, conv, toolbox.build(config), turn, [])
                self.assertEqual(answer, "done")
                results = [m["content"] for m in conv.messages if m["role"] == "tool"]
                self.assertEqual(len(results), 2)
                self.assertTrue(results[1].startswith("Error: you already made this exact call"),
                                "the duplicate call must not run the tool again")
        finally:
            server.shutdown()
            server.server_close()

    def test_tool_round_trip(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                model = Model(name="fake", base_url=f"http://127.0.0.1:{server.server_port}/v1", model="fake-1",
                              api_key="k", extra={"chat_template_kwargs": {"enable_thinking": True}})
                config = Config(home=Path(d), telegram_token="t", models={"fake": model},
                                sandbox=Sandbox(enabled=False), search=Search(provider="none"))
                tools = toolbox.build(config)
                self.assertEqual(list(tools), ["calc"])
                conv = Chat(Path(d) / "chats", 1).conversation()
                conv.append({"role": "user", "content": "what is 6*7?"})
                turn = toolbox.Turn(chat_id=1, workspace=conv.workspace, sandbox_key="1")
                answer = agent.run(config, model, conv, tools, turn, [])
                self.assertEqual(answer, "The answer is 42.")
                self.assertEqual([m["content"] for m in conv.messages if m["role"] == "tool"], ["42"])
                first = FakeModel.requests[0]
                self.assertEqual(first["auth"], "Bearer k")
                self.assertEqual(first["body"]["model"], "fake-1")
                self.assertTrue(first["body"]["chat_template_kwargs"]["enable_thinking"])
                self.assertEqual(first["body"]["messages"][0]["role"], "system")
                self.assertEqual([m["role"] for m in conv.messages], ["user", "assistant", "tool", "assistant"])
                # the time it was sent, the same in every request of the turn; not stored
                asked = [r["body"]["messages"][1]["content"] for r in FakeModel.requests]
                self.assertRegex(asked[0], r"^\[Sent \w+day, \d\d \w+ \d{4}, \d\d:\d\d UTC[+-]\d\d:\d\d\] what is 6\*7\?$")
                self.assertEqual(asked[0], asked[1])
                self.assertEqual(conv.messages[0]["content"], "what is 6*7?")
        finally:
            server.shutdown()
            server.server_close()

    def test_streamed_round_trip(self):
        FakeModel.requests = []
        self.addCleanup(setattr, FakeModel, "requests", [])
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                conv = Chat(Path(d), 1).conversation()
                conv.append({"role": "user", "content": "what is 6*7?"})
                model = Model(name="x", base_url=f"http://127.0.0.1:{server.server_port}/v1", model="x")
                config = Config(home=Path(d), telegram_token="t", models={"x": model}, sandbox=Sandbox(enabled=False))
                tools = toolbox.build(config)
                turn = toolbox.Turn(chat_id=1, workspace=conv.workspace, sandbox_key="k", send_file=lambda p, c: None)
                seen = []
                answer = agent.run(config, model, conv, tools, turn, [], lambda k, t: seen.append((k, t)))
                self.assertEqual(answer, "The answer is 42.")
                self.assertEqual(json.loads(conv.messages[1]["tool_calls"][0]["function"]["arguments"]), {"expression": "6*7"})
                self.assertEqual(conv.messages[1]["reasoning_content"], "Let me think.")
                self.assertIn(("text", "The answer is 42."), seen)
                self.assertIn(("thinking", "Let me think."), seen)   # the thinking so far
                self.assertTrue(FakeModel.requests[-1]["body"]["stream"])
                self.assertEqual((turn.prompt_tokens, turn.cached_tokens), (80, 60), "two requests, from timings")
                self.assertNotIn("usage", conv.messages[1], "not stored in the history")
        finally:
            server.shutdown()
            server.server_close()

    def test_usage_from_llama_cpp_timings_or_standard_usage(self):
        self.assertEqual(llm.usage({"timings": {"cache_n": 90, "prompt_n": 10}}), {"prompt": 100, "cached": 90})
        self.assertEqual(llm.usage({"usage": {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 20}}}),
                         {"prompt": 50, "cached": 20})
        self.assertEqual(llm.usage({"usage": {"prompt_tokens": 50}}), {"prompt": 50, "cached": 0})
        self.assertEqual(llm.usage({"usage": {"total_tokens": 9}}), {})

    def test_stream_accumulates_and_reports_errors(self):
        stream = llm.Stream(lambda kind, text: None)
        for line in [b": keep-alive\n", b"data: not json\n",
                     b'data: {"choices": [{"delta": {"reasoning": "hm"}}]}\n',
                     b'data: {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "f", "arguments": {"x": 1}}}]}}]}\n',
                     b'data: {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "g", "arguments": "{}"}}]}}]}\n',
                     b"data: [DONE]\n"]:
            stream.line(line)
        message = stream.message()
        self.assertEqual([c["id"] for c in message["tool_calls"]], ["a", "b"])
        self.assertEqual(message["tool_calls"][1]["function"]["arguments"], '{"x": 1}')
        self.assertEqual((message["content"], message["reasoning_content"]), (None, "hm"))
        with self.assertRaises(llm.LLMError):
            stream.line(b'data: {"error": {"message": "context full"}}\n')

    def test_cancel(self):
        turn = toolbox.Turn(chat_id=1, workspace=Path("."), sandbox_key="1")
        turn.cancelled.set()
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            model = Model(name="x", base_url="http://127.0.0.1:9", model="x")
            config = Config(home=Path(d), telegram_token="t", models={"x": model}, sandbox=Sandbox(enabled=False))
            with self.assertRaises(llm.Cancelled):
                agent.run(config, model, conv, {}, turn, [])


if __name__ == "__main__":
    unittest.main()
