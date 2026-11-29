"""Type-check a chapter's Python samples offline (no API calls).

    python3 tools/check_samples.py PYTHON src/tutorials/01-*.md

Each ```python block is checked with mypy --strict, after a shared preamble of the
imports and names chapters assume (client, MODEL, Message, ...). A block that starts
with `# check: skip` is skipped; `# check: with N` prepends block N (1-based) of the
same chapter, for samples that build on an earlier one. The same directives can be given
invisibly as an HTML comment on the line before the fence: <!-- check: with 3 -->.
`stub NAME[:TYPE] ...` (after `with`, or alone as `check: stub NAME`) declares loosely typed
functions a sample calls but doesn't define, returning TYPE (default Any).
`standalone` checks a complete program without the shared preamble; `drop NAME` removes
one preamble definition for a block that defines NAME itself.
"""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

PREAMBLE = '''\
from __future__ import annotations
import json, sys, time, asyncio, subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
import anthropic
from anthropic.types import Message, MessageParam, ToolParam, ToolUseBlock, ToolResultBlockParam
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pydantic import BaseModel, Field
class ToolError(Exception): ...                                                  # chapter 9
def safe_path(repo: Path, relative: str) -> Path: raise NotImplementedError     # chapter 9
Tool = Any                                                                       # chapter 9 (a dataclass there)
Decision = Literal["allow", "ask", "deny"]                                       # chapter 15
Taint = Any                                                                      # chapter 16 (a dataclass there)
Case = Any                                                                       # chapter 8 (a dataclass there)
Variant = Any                                                                    # chapter 19
Sandbox = Any                                                                    # chapter 15
DockerSandbox = Any                                                              # chapter 15
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]: raise NotImplementedError  # chapter 8
def compare(before: dict[Any, bool], after: dict[Any, bool]) -> str: raise NotImplementedError  # chapter 8
import re as _re
SECRET = _re.compile(r"sk-[A-Za-z0-9_-]{16,}")                                    # chapter 12
TOOLS: dict[str, Any] = {}                                                       # chapter 9
SEARCH_CODE: ToolParam = {"name": "search_code", "input_schema": {"type": "object"}}  # chapter 10
def load_prompt(name: str) -> Any: raise NotImplementedError                     # chapter 3
@dataclass(frozen=True)
class Price:                                                                      # chapter 2
    input: float
    output: float
    cache_read: float
    cache_write: float
PRICES: dict[str, Price] = {}                                                     # chapter 2
def cost(model: str, usage: Any) -> float: raise NotImplementedError              # chapter 2
@dataclass
class Outcome:                                                                    # chapter 9
    status: Literal["done", "turn_limit", "time_limit", "budget", "refused", "truncated"]
    answer: str
    turns: int
    cost_usd: float
client = anthropic.Anthropic()
MODEL = "claude-opus-5-5"
SYSTEM = ""
prompt = ""
def call(request: dict[str, Any]) -> Message: raise NotImplementedError   # chapter 5
def text_of(response: Message) -> str: raise NotImplementedError          # chapter 6
'''


def blocks(md: str) -> list[str]:
    out = []
    for m in re.finditer(r"(?:<!-- (check: [^>]*?) -->\n)?```python\n(.*?)```", md, re.S):
        directive, body = m.group(1), m.group(2)
        out.append(f"# {directive}\n{body}" if directive else body)
    return out


def main() -> int:
    python, files = sys.argv[1], sys.argv[2:]
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for f in files:
            bs = blocks(Path(f).read_text())
            for i, b in enumerate(bs, 1):
                if b.startswith("# check: skip"):
                    continue
                pre = ""
                m = re.match(r"# check: with ([\d ,]+)", b)
                if m:
                    pre = "\n".join(bs[int(n) - 1] for n in re.findall(r"\d+", m[1]))
                s = re.search(r"stub ([\w :\[\],|]+)", b.splitlines()[0]) if b.startswith("# check:") else None
                if s:
                    for spec in s[1].split():
                        name, _, typ = spec.partition(":")
                        pre += f"\ndef {name}(*a: Any, **k: Any) -> {typ or 'Any'}: raise NotImplementedError"
                src = Path(tmp) / f"s{i}.py"
                first = b.splitlines()[0] if b.startswith("# check:") else ""
                standalone = "standalone" in first
                preamble = PREAMBLE
                for name in re.findall(r"drop (\w+)", first):          # the block defines it itself
                    preamble = "\n".join(l for l in preamble.splitlines() if not l.startswith(f"{name} ="))
                src.write_text(("" if standalone else preamble) + pre + "\n" + b)
                r = subprocess.run([python, "-m", "mypy", "--strict", "--no-error-summary",
                                    "--disable-error-code=no-redef", str(src)],
                                   capture_output=True, text=True)
                status = "ok" if r.returncode == 0 else "FAIL"
                print(f"{Path(f).name} block {i}: {status}")
                if r.returncode:
                    failed += 1
                    print(r.stdout.replace(str(src), f"block{i}"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
