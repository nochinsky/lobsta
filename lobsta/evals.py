"""lobsta eval: check that a model works with lobsta: realistic messages, and whether it uses
the right tool (or none) and gets the answer.

Each case runs in a fresh throwaway conversation with the real tools (search, sandbox), but
nothing is sent to Telegram and your chats are not touched. Cases: lobsta/data/evals.toml.
A model's answers vary from run to run: --runs 3 tells a solid pass from a lucky one.
"""
from __future__ import annotations

import dataclasses
import re
import struct
import tempfile
import time
import tomllib
import zlib
from pathlib import Path

from lobsta import agent, llm, tools as toolbox
from lobsta.config import DATA, Config, Model
from lobsta.store import Chat
from lobsta.tools import sandbox


def load_cases(path: Path = DATA / "evals.toml") -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["case"]


def png(rgb: list[int], size: int = 64) -> bytes:
    """A square of one colour, as a PNG file."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes(rgb) * size for _ in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def judge(case: dict, available: set[str], used: list[str], answer: str, workspace: Path, sent: list[str],
          summarized: bool = False) -> list[str]:
    """Problems with one result (of the case's last message); empty means pass."""
    problems = []
    expected = [t for t in case.get("tools", []) if t in available]
    if case.get("tools") == []:
        if used:
            problems.append(f"used tools for a no-tool message ({', '.join(used)})")
    elif case.get("tools") and not expected:
        return ["skipped: none of its tools are enabled"]
    elif case.get("tools") and not set(expected) & set(used):
        problems.append(f"expected {' or '.join(expected)}, used {', '.join(used) or 'nothing'}")
    missing = [t for t in case.get("uses", []) if t in available and t not in used]
    if missing:
        problems.append(f"did not use {', '.join(missing)}")
    if len(used) < case.get("min_calls", 0):
        problems.append(f"expected at least {case['min_calls']} tool calls, made {len(used)}")
    if case.get("answer") and not re.search(case["answer"], answer, re.I):
        problems.append(f"answer does not match /{case['answer']}/")
    if case.get("not_answer") and (found := re.search(case["not_answer"], answer, re.I)):
        problems.append(f"answer contains {found.group(0)!r}")
    for name in case.get("files", []):
        if not (workspace / name).exists():
            problems.append(f"{name} was not created")
    if case.get("sent") and not sent:
        problems.append("nothing was sent with send_file")
    if case.get("summary") and not summarized:
        problems.append("the conversation was never summarized")
    if not answer.strip():
        problems.append("empty answer")
    return problems


@dataclasses.dataclass
class Result:
    problems: list[str]
    seconds: float
    steps: int
    used: list[str]


def run_case(config: Config, model: Model, tools: dict, case: dict, folder: Path, n: int) -> Result:
    """One run of a case in a fresh conversation: each of its messages in turn, as in a chat."""
    if case.get("image") and not model.vision:
        return Result(["skipped: the model doesn't read images"], 0, 0, [])
    if case.get("context"):   # a small budget, so a short conversation is summarized
        model = dataclasses.replace(model, context=case["context"])
    chat = Chat(folder, n)
    conv = chat.conversation()
    sent: list[str] = []
    key = f"eval-{n}-{conv.id}"
    turn = toolbox.Turn(chat_id=n, workspace=conv.workspace, sandbox_key=key,
                        send_file=lambda p, c: sent.append(p.name))
    start, answer, error, last = time.time(), "", "", 0
    try:
        for i, text in enumerate(case.get("turns") or [case["prompt"]]):
            last = len(conv.messages)
            if i == 0 and case.get("image"):
                path = agent.save_upload(conv, "photo.png", png(case["image"]))
                conv.append({"role": "user", "content": [{"type": "text", "text": text},
                                                         {"type": "image_file", "path": f"workspace/{path.name}"}]})
            else:
                conv.append({"role": "user", "content": text})
            answer = agent.run(config, model, conv, tools, turn, [])
    except llm.LLMError as e:
        error = str(e)
    finally:
        if config.sandbox.enabled:
            sandbox.get(config.sandbox).remove(key)
    seconds = time.time() - start
    now = conv.messages[last:]
    used = [c["function"]["name"] for m in now for c in m.get("tool_calls") or []]
    steps = sum(1 for m in now if m["role"] == "assistant")
    summarized = any(m["role"] == "summary" for m in conv.messages)
    problems = [f"model error: {error[:120]}"] if error else \
        judge(case, set(tools), used, answer, conv.workspace, sent, summarized)
    return Result(problems, seconds, steps, used)


def run(config: Config, model_name: str | None, only: list[str] | None = None, runs: int = 1) -> int:
    if model_name and model_name not in config.models:
        print(f"No model {model_name!r}; configured: {', '.join(config.models)}")
        return 1
    model = config.models[model_name] if model_name else config.default_model
    tools = toolbox.build(config, sandbox_ok=not (config.sandbox.enabled and sandbox.get(config.sandbox).check()))
    cases = [c for c in load_cases() if not only or c["name"] in only]
    runs = max(1, runs)
    print(f"model {model.name} ({model.model}) · tools: {', '.join(tools)}")
    print(f"{len(cases)} cases" + (f", {runs} runs each" if runs > 1 else "") + "\n")
    solid = scored = passes = 0
    total_steps = total_time = 0.0
    with tempfile.TemporaryDirectory() as tmp:
        for i, case in enumerate(cases):
            results = [run_case(config, model, tools, case, Path(tmp), i * runs + r) for r in range(runs)]
            if results[0].problems[:1] and results[0].problems[0].startswith("skipped"):
                print(f"SKIP  {case['name']:<20} {results[0].problems[0].removeprefix('skipped: ')}")
                continue
            ok = sum(not r.problems for r in results)
            scored, solid, passes = scored + 1, solid + (ok == runs), passes + ok
            seconds = sum(r.seconds for r in results) / runs
            steps = sum(r.steps for r in results) / runs
            total_steps, total_time = total_steps + steps, total_time + seconds
            used = sorted({t for r in results for t in r.used})
            mark = "PASS" if ok == runs else "FAIL"
            count = f"{ok}/{runs}  " if runs > 1 else ""
            print(f"{mark}  {count}{case['name']:<20} {seconds:5.0f}s  {steps:4.1f} steps  "
                  f"tools: {', '.join(used) or '-'}")
            for p in dict.fromkeys(p for r in results for p in r.problems):
                print(f"      {p}")
    if runs > 1:
        print(f"\n{solid}/{scored} passed every run · {passes}/{scored * runs} runs passed", end="")
    else:
        print(f"\n{solid}/{scored} passed", end="")
    print(f" · {total_steps / max(scored, 1):.1f} steps and {total_time / max(scored, 1):.0f}s per case on average")
    return 0 if solid == scored else 1
