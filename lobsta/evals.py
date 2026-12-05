"""lobsta eval: run realistic messages against a configured model and score its tool use.

Each case runs in a fresh throwaway conversation with the real tools (search, sandbox), but
nothing is sent to Telegram and your chats are not touched. Cases: lobsta/data/evals.toml.
"""
from __future__ import annotations

import re
import tempfile
import time
import tomllib
from pathlib import Path

from lobsta import agent, llm, tools as toolbox
from lobsta.config import DATA, Config
from lobsta.store import Chat
from lobsta.tools import sandbox


def load_cases(path: Path = DATA / "evals.toml") -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["case"]


def judge(case: dict, available: set[str], used: list[str], answer: str, workspace: Path, sent: list[str]) -> list[str]:
    """Problems with one result; empty means pass."""
    problems = []
    expected = [t for t in case.get("tools", []) if t in available]
    if case.get("tools") == []:
        if used:
            problems.append(f"used tools for a no-tool message ({', '.join(used)})")
    elif case.get("tools") and not expected:
        return ["skipped: none of its tools are enabled"]
    elif not set(expected) & set(used):
        problems.append(f"expected {' or '.join(expected)}, used {', '.join(used) or 'nothing'}")
    if len(used) < case.get("min_calls", 0):
        problems.append(f"expected at least {case['min_calls']} tool calls, made {len(used)}")
    if case.get("answer") and not re.search(case["answer"], answer, re.I):
        problems.append(f"answer does not match /{case['answer']}/")
    for name in case.get("files", []):
        if not (workspace / name).exists():
            problems.append(f"{name} was not created")
    if case.get("sent") and not sent:
        problems.append("nothing was sent with send_file")
    if not answer.strip():
        problems.append("empty answer")
    return problems


def run(config: Config, model_name: str | None, effort: str | None, only: list[str] | None = None) -> int:
    if model_name and model_name not in config.models:
        print(f"No model {model_name!r}; configured: {', '.join(config.models)}")
        return 1
    model = config.models[model_name] if model_name else config.default_model
    if effort and effort not in model.efforts:
        print(f"{model.name} has no effort {effort!r}; it has: {', '.join(model.efforts) or 'none'}")
        return 1
    effort = model.effort(effort)
    tools = toolbox.build(config, sandbox_ok=not (config.sandbox.enabled and sandbox.get(config.sandbox).check()))
    cases = [c for c in load_cases() if not only or c["name"] in only]
    print(f"model {model.name} ({model.model}) · effort {effort or '-'} · tools: {', '.join(tools)}")
    print(f"{len(cases)} cases\n")
    passed = skipped = 0
    total_steps = total_time = 0.0
    with tempfile.TemporaryDirectory() as tmp:
        for i, case in enumerate(cases):
            chat = Chat(Path(tmp), i)
            conv = chat.conversation()
            conv.append({"role": "user", "content": case["prompt"]})
            sent, used = [], []
            key = f"eval-{i}-{conv.id}"
            turn = toolbox.Turn(chat_id=i, workspace=conv.workspace, sandbox_key=key,
                                send_file=lambda p, c: sent.append(p.name))
            start = time.time()
            try:
                answer = agent.run(config, model, conv, tools, turn, effort, [], lambda s: None)
            except llm.LLMError as e:
                answer, error = "", str(e)
            else:
                error = ""
            seconds = time.time() - start
            used = [c["function"]["name"] for m in conv.messages for c in m.get("tool_calls") or []]
            steps = sum(1 for m in conv.messages if m["role"] == "assistant")
            problems = [f"model error: {error[:120]}"] if error else judge(case, set(tools), used, answer, conv.workspace, sent)
            if problems and problems[0].startswith("skipped"):
                skipped += 1
                mark = "SKIP"
            elif problems:
                mark = "FAIL"
            else:
                mark, passed = "PASS", passed + 1
            total_steps += steps
            total_time += seconds
            print(f"{mark}  {case['name']:<20} {seconds:5.0f}s  {steps} step{'s' if steps != 1 else ' '}  "
                  f"tools: {', '.join(used) or '-'}")
            for p in problems if mark == "FAIL" else []:
                print(f"      {p}")
            if config.sandbox.enabled:
                sandbox.get(config.sandbox).remove(key)
    scored = len(cases) - skipped
    print(f"\n{passed}/{scored} passed · {total_steps / max(len(cases), 1):.1f} steps and "
          f"{total_time / max(len(cases), 1):.0f}s per case on average")
    return 0 if passed == scored else 1
