"""calc: exact arithmetic without a sandbox (safe expression evaluator, no code execution)."""
from __future__ import annotations

import ast
import math
import operator

from lobsta.tools import Tool

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_NAMES = {k: getattr(math, k) for k in (
    "pi", "e", "tau", "inf", "sqrt", "cbrt", "exp", "log", "log2", "log10", "sin", "cos", "tan", "asin",
    "acos", "atan", "atan2", "sinh", "cosh", "tanh", "degrees", "radians", "floor", "ceil", "factorial",
    "comb", "perm", "gcd", "lcm", "hypot", "fsum") if hasattr(math, k)}
_NAMES.update(abs=abs, round=round, min=min, max=max, sum=sum)


def evaluate(expression: str):
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 10_000:
                raise ValueError("exponent too large")
            return _OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Name) and node.id in _NAMES:
            return _NAMES[node.id]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [ev(x) for x in node.elts]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _NAMES and not node.keywords:
            if node.func.id == "factorial" and ev(node.args[0]) > 5000:
                raise ValueError("argument too large")
            return _NAMES[node.func.id](*(ev(a) for a in node.args))
        raise ValueError(f"not allowed: {ast.dump(node)[:60]}")
    if len(expression) > 2000:
        raise ValueError("expression too long")
    return ev(ast.parse(expression, mode="eval"))


TOOL = Tool(
    name="calc",
    description="Evaluate an arithmetic expression exactly, e.g. '17.5 * 1.24 / 3' or 'sqrt(2) * log(10)'. "
                "Supports + - * / // % **, parentheses and common math functions. Use it for any arithmetic.",
    parameters={"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]},
    run=lambda args, turn: repr(evaluate(str(args.get("expression", "")))),
    label=lambda args: f"🧮 {str(args.get('expression', ''))[:80]}",
)
