"""Live end-to-end check with your real configuration (model server, search, sandbox), without
Telegram. Conversations go to a throwaway folder; your chats are not touched.

    python scripts/live_check.py [--model NAME] [--thinking]
"""
import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lobsta import agent, config as cfgmod, tools as toolbox  # noqa: E402
from lobsta.store import Chat  # noqa: E402
from lobsta.tools import sandbox  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--model")
parser.add_argument("--thinking", action="store_true")
args = parser.parse_args()

config = cfgmod.load()
model = config.models[args.model] if args.model else config.default_model
tools = toolbox.build(config)
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}{' — ' + detail if detail else ''}", flush=True)


with tempfile.TemporaryDirectory() as tmp:
    chat = Chat(Path(tmp), 1)
    sent = []

    def ask(text):
        conv = chat.conversation()
        conv.append({"role": "user", "content": text})
        turn = toolbox.Turn(chat_id=1, workspace=conv.workspace, sandbox_key=f"check-{conv.id}",
                            send_file=lambda p, c: sent.append(p.name))
        used = []
        t = time.time()
        answer = agent.run(config, model, conv, tools, turn, args.thinking, [], used.append)
        return answer, used, f"{time.time() - t:.0f}s", conv

    print(f"model {model.name} ({model.model}), thinking {'on' if args.thinking else 'off'}, tools: {', '.join(tools)}\n")
    answer, used, secs, _ = ask("What is 1234 * 5678? Use the calc tool and give just the number.")
    check("calc", "7006652" in answer.replace(",", "").replace(" ", "") and any(u.startswith("🧮") for u in used), f"{answer[:60]!r} {secs}")

    if "web_search" in tools:
        answer, used, secs, _ = ask("What is the latest stable version of Node.js? Search the web and give the version with a source link.")
        check("web search", any(u.startswith("🔎") for u in used) and "http" in answer, f"{len(used)} tool calls, {secs}")

    if "python" in tools:
        answer, used, secs, conv = ask(
            "Use the python tool: compute the first 20 Fibonacci numbers starting 1, 1; write the 20th to fib.txt; "
            "save a line chart of them as fib.png; then send fib.png to me with send_file.")
        fib = conv.workspace / "fib.txt"
        check("python sandbox writes files", fib.exists() and "6765" in fib.read_text(), f"{secs}, tools: {' | '.join(used)[:120]}")
        check("send_file", "fib.png" in sent, ", ".join(sent))
        answer, used, secs, conv = ask("With bash, run `cat fib.txt && uname -s` and tell me the output.")
        check("bash sees the same workspace", "6765" in answer and "Linux" in answer, f"{answer[:80]!r} {secs}")
        sandbox.get(config.sandbox).remove(f"check-{conv.id}")

failed = results.count(False)
print(f"\n{'all checks passed' if not failed else f'{failed} check(s) failed'}")
sys.exit(1 if failed else 0)
