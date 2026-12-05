"""The agent loop against a fake OpenAI-compatible server (no network, no real model)."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lobsta import agent, llm, tools as toolbox
from lobsta.config import Config, Model, Sandbox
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
        data = json.dumps({"choices": [{"message": msg}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class AgentLoop(unittest.TestCase):
    def test_tool_round_trip(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                model = Model(name="fake", base_url=f"http://127.0.0.1:{server.server_port}/v1", model="fake-1",
                              api_key="k", thinking_on={"chat_template_kwargs": {"enable_thinking": True}})
                config = Config(home=Path(d), telegram_token="t", models={"fake": model},
                                sandbox=Sandbox(enabled=False), search="none")
                tools = toolbox.build(config)
                self.assertEqual(list(tools), ["calc"])
                conv = Chat(Path(d) / "chats", 1).conversation()
                conv.append({"role": "user", "content": "what is 6*7?"})
                turn = toolbox.Turn(chat_id=1, workspace=conv.workspace, sandbox_key="1")
                statuses = []
                answer = agent.run(config, model, conv, tools, turn, True, [], statuses.append)
                self.assertEqual(answer, "The answer is 42.")
                self.assertEqual(statuses, ["🧮 6*7"])
                first = FakeModel.requests[0]
                self.assertEqual(first["auth"], "Bearer k")
                self.assertEqual(first["body"]["model"], "fake-1")
                self.assertTrue(first["body"]["chat_template_kwargs"]["enable_thinking"])
                self.assertEqual(first["body"]["messages"][0]["role"], "system")
                self.assertEqual([m["role"] for m in conv.messages], ["user", "assistant", "tool", "assistant"])
        finally:
            server.shutdown()
            server.server_close()

    def test_cancel(self):
        turn = toolbox.Turn(chat_id=1, workspace=Path("."), sandbox_key="1")
        turn.cancelled.set()
        with tempfile.TemporaryDirectory() as d:
            conv = Chat(Path(d), 1).conversation()
            model = Model(name="x", base_url="http://127.0.0.1:9", model="x")
            config = Config(home=Path(d), telegram_token="t", models={"x": model}, sandbox=Sandbox(enabled=False))
            with self.assertRaises(llm.Cancelled):
                agent.run(config, model, conv, {}, turn, False, [], lambda s: None)


if __name__ == "__main__":
    unittest.main()
