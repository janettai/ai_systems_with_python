# A. Python for This Book

This book assumes you can read and write everyday Python. This appendix covers the parts it leans on hardest, which are also the parts many Python programmers have used least: **typing**, **concurrency with threads**, and **concurrency with `async`/`await`**. AI systems spend most of their time waiting on the network for a model, so how you wait, and how you run many waits at once, matters more here than in most Python code. And because the model is an untrusted component, the types and validation around it are where most of the guarantees in this book live.

Read the sections you need. Each one ends with the chapters that depend on it.

This page covers what the book's code needs. The pages after it, [A.1](a1-the-data-model.md) to A.10, go further: from intermediate Python to what's expected of a professional Python engineer, covering the data model, functions and decorators, generators, classes, advanced typing, error handling, `asyncio` internals, parallelism, performance, and project tooling and testing. A.1 has the full list.

## Setup: Python 3.14 and `uv`

The book uses Python 3.14 and [`uv`](https://docs.astral.sh/uv/) to manage the interpreter, the virtual environment and dependencies:

```console
$ uv init tern && cd tern          # creates pyproject.toml and a package skeleton
$ uv python pin 3.14               # writes .python-version
$ uv add "anthropic>=2" pydantic   # adds dependencies and locks them in uv.lock
$ uv add --dev pytest mypy         # development-only dependencies
$ uv run python -m tern            # runs inside the project's environment
$ uv run pytest
$ uv run mypy --strict src
```

`uv.lock` pins every transitive dependency to an exact version, so a teammate (or a CI machine, or you in six months) gets the same environment. Commit it.

Three things in 3.14 show up in this book:

- **Annotations are evaluated lazily** (PEP 649). A type hint can refer to a class defined later in the file without quotes or `from __future__ import annotations`.
- **Template strings** (PEP 750): `t"..."` literals that produce a `Template` object instead of a `str`. Chapter 16 uses them to keep untrusted text separate from instructions when building prompts.
- **The free-threaded build is officially supported** (PEP 779). It's a separate interpreter (`python3.14t`) without the global interpreter lock. The threading section below measures what that changes.

## Typing

Python's type hints don't change what the program does at run time. A function annotated `-> int` can still return a string. Hints are checked by a separate tool, a type checker such as `mypy`, before the program runs. The book's samples pass `mypy --strict`, and this section covers what that requires.

Why bother in a book about AI systems? Because the boundary between your code and the model is where wrong-shaped data enters. A tool call with a missing field, an answer that's `None` when you expected text, a response block of the wrong type: the type checker catches the code that forgot to handle these cases, and validation (Pydantic, below) catches the data.

### The basics

```python
def word_count(text: str, *, min_length: int = 1) -> int:
    return sum(1 for w in text.split() if len(w) >= min_length)

names: list[str] = ["read", "edit", "bash"]
limits: dict[str, int] = {"read": 100, "bash": 10}
pair: tuple[str, int] = ("read", 100)
maybe: str | None = None             # a union: either a str or None
```

Built-in collections are generic: `list[str]`, `dict[str, int]`, `set[int]`, `tuple[str, int]` (exactly two items) and `tuple[int, ...]` (any number). `X | Y` is a union. `X | None` is the most common union in this book, because API responses are full of optional fields.

For arguments, prefer the abstract types from `collections.abc`, which accept more callers: a function that only iterates should take `Iterable[str]`, not `list[str]`; one that only reads a mapping should take `Mapping[str, int]`.

### Narrowing

A type checker follows your control flow. After a check, it narrows the type:

```python
def first_line(text: str | None) -> str:
    if text is None:
        return ""
    return text.splitlines()[0] if text else ""    # here, text is str
```

This is how the book handles response content blocks. `response.content` is a list of a union of block types, and checking `.type` narrows each one:

```python
def text_of(response: Message) -> str:
    parts: list[str] = []
    for block in response.content:
        if block.type == "text":
            parts.append(block.text)       # narrowed to TextBlock: .text exists
    return "".join(parts)
```

Without the check, `block.text` is a type error, because a `ThinkingBlock` has no `.text`. That error is the type checker preventing a real bug (chapter 1, section 3).

`isinstance` narrows too, and `match` statements narrow on patterns:

```python
def describe(value: int | str | list[int]) -> str:
    match value:
        case int(n):
            return f"number {n}"
        case str(s):
            return f"text of length {len(s)}"
        case [first, *rest]:
            return f"list starting with {first}, {len(rest)} more"
        case _:
            return "empty list"
```

### `Literal`, enums and exhaustiveness

When a value can only be one of a few strings, say so:

```python
from typing import Literal, assert_never

Effort = Literal["low", "medium", "high", "xhigh", "max"]
StopReason = Literal["end_turn", "max_tokens", "refusal", "tool_use", "pause_turn"]

def should_retry(reason: StopReason) -> bool:
    match reason:
        case "end_turn" | "refusal":
            return False
        case "max_tokens" | "tool_use" | "pause_turn":
            return True
        case _:
            assert_never(reason)
```

`assert_never` makes the match **exhaustive**: if someone adds `"stop_sequence"` to `StopReason` and forgets to handle it, the type checker reports an error at `assert_never`, because `reason` could still be that string there. This is the Python equivalent of Rust's exhaustive `match`, and it's how a book about guarantees handles every `stop_reason`.

### Dataclasses, `TypedDict` and `Protocol`

Three ways to describe the shape of data, each for a different job:

```python
from dataclasses import dataclass, field
from typing import NotRequired, Protocol, TypedDict

@dataclass(frozen=True)
class Usage:
    """Your own value type: constructed by your code, immutable."""
    input_tokens: int
    output_tokens: int
    tags: tuple[str, ...] = ()

class ToolSpec(TypedDict):
    """The shape of a plain dict, such as JSON going to or from an API."""
    name: str
    description: str
    input_schema: dict[str, object]
    strict: NotRequired[bool]

class Tool(Protocol):
    """Anything with these methods counts, without inheriting from anything."""
    name: str
    def run(self, args: dict[str, object]) -> str: ...
```

- **`@dataclass`** is for your own objects. `frozen=True` makes instances immutable, which makes them safe to share between threads and tasks.
- **`TypedDict`** describes a `dict` with known keys. It's what the Anthropic SDK uses for request parameters (`MessageParam` is a `TypedDict`), so you can build requests as plain dicts and still have them checked.
- **`Protocol`** is structural typing: a class satisfies `Tool` if it has a `name` and a matching `run` method, whether or not it mentions `Tool`. Chapter 15's sandboxes and chapter 17's approvers are protocols, so tests can substitute fakes without inheritance.

### Generics

A function or class can be generic over a type. Since Python 3.12 there's direct syntax for type parameters:

```python
from collections.abc import Callable, Sequence

def first_or[T](items: Sequence[T], default: T) -> T:
    return items[0] if items else default

class Cache[K, V]:
    def __init__(self) -> None:
        self._data: dict[K, V] = {}
    def get_or_compute(self, key: K, compute: Callable[[], V]) -> V:
        if key not in self._data:
            self._data[key] = compute()
        return self._data[key]

type Handler = Callable[[str], str]     # a type alias
```

`first_or([1, 2], 0)` is an `int`; `first_or(["a"], "")` is a `str`. The checker infers `T` from the arguments. `Callable[[str], str]` is "a function taking a `str` and returning a `str`", and the `type` statement names it.

### `Any` and `object`

`Any` turns type checking off for a value: anything goes in, anything comes out. `object` is the opposite: anything goes in, but you can't do anything with it until you narrow it. For data from outside your program (parsed JSON, tool arguments from a model), use `object` or a validated model, never `Any`. `Any` lets a wrong-shaped value travel deep into your program before it fails; `object` forces the check at the boundary.

### Pydantic: validation at the boundary

Type hints check your code. They can't check data that arrives at run time, such as JSON from a model. **Pydantic** does that: you declare a model with type hints, and it validates (and converts) incoming data against them at run time.

```python
from pydantic import BaseModel, Field, ValidationError

class EditArgs(BaseModel):
    path: str = Field(description="File to edit, relative to the repository root")
    old: str = Field(description="Exact text to replace; must occur once")
    new: str

raw = '{"path": "src/app.py", "old": "x = 1", "new": "x = 2"}'
args = EditArgs.model_validate_json(raw)      # EditArgs(path='src/app.py', ...)

try:
    EditArgs.model_validate_json('{"path": "src/app.py"}')
except ValidationError as e:
    print(e.error_count(), "errors")           # 2 errors: old and new are missing

schema = EditArgs.model_json_schema()          # a JSON Schema for the same shape
```

That last line is why Pydantic appears throughout the book: one class gives you a JSON Schema to send to the model (as a tool's `input_schema` or a structured output format, chapters 4 and 10), static types for your code, and run-time validation of what comes back. Chapter 4 is about the gap between "valid" and "correct".

**Used in:** chapter 1 (narrowing content blocks), 4 (Pydantic and schemas), 9–10 (tool argument models), 15 and 17 (`Protocol` sandboxes and approvers), and everywhere samples are typed.

## Concurrency: why it matters here

A model call takes seconds. During those seconds your program is doing nothing but waiting for bytes from the network. If you need ten answers (ten documents to summarize, five sub-agents, three retrieval queries), doing them one after another wastes almost all of the wall-clock time.

Python has three ways to run things concurrently, and they suit different work:

| | Threads (`threading`, `concurrent.futures`) | `asyncio` | Processes (`multiprocessing`) |
|---|---|---|---|
| Good for | waiting on I/O; calling blocking libraries | waiting on lots of I/O at once | CPU-heavy work |
| Concurrency from | the OS switching threads | your code yielding at every `await` | separate interpreters |
| Cost per unit | an OS thread (memory, scheduling) | a small object | a whole process |
| Shared memory | yes: needs locks | yes, but one thread: fewer races | no: send data between them |

Most of this book is I/O-bound, so threads and `asyncio` are the tools. Here's the difference concurrency makes when each "call" is half a second of waiting (a `sleep` standing in for the network), measured on an Apple M5 laptop:

```console
sequential: 5.04 s
10 threads: 0.51 s
asyncio:    0.50 s
```

Ten waits of half a second take five seconds one after another, and half a second when they overlap. Threads and `asyncio` do equally well at waiting. They differ in how you write the code, how many waits you can afford to have in flight, and how cancellation works.

## Threads

### Starting threads, and the pool you should use instead

```python
import threading

def work(name: str) -> None:
    print(f"{name} running in {threading.current_thread().name}")

t = threading.Thread(target=work, args=("job-1",))
t.start()      # runs work() concurrently
t.join()       # waits for it to finish
```

You rarely start threads by hand. `concurrent.futures.ThreadPoolExecutor` keeps a pool of worker threads, hands them jobs, and gives you back the results and exceptions:

```python
from concurrent.futures import ThreadPoolExecutor, as_completed

def summarize(path: str) -> str:
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": f"Summarize:\n\n{Path(path).read_text()}"}],
    )
    return "".join(b.text for b in response.content if b.type == "text")

paths = ["a.py", "b.py", "c.py"]
with ThreadPoolExecutor(max_workers=8) as pool:
    futures = {pool.submit(summarize, p): p for p in paths}
    for future in as_completed(futures):           # in completion order
        path = futures[future]
        try:
            print(path, future.result()[:80])
        except anthropic.APIError as e:            # an exception in the worker is re-raised here
            print(path, "failed:", e)
```

`pool.map(f, items)` is the simpler form when you want results in input order and are happy for the first exception to propagate. `max_workers` is your concurrency limit: with 8 workers, at most 8 calls are in flight, which is also how you stay under a rate limit (chapter 5).

The synchronous `anthropic.Anthropic` client is safe to share between threads. Create one and pass it around; don't create one per thread or per call, because each client holds a pool of connections that's expensive to set up.

### The GIL, measured

CPython has a **global interpreter lock** (GIL): in the standard build, only one thread executes Python bytecode at a time. A thread releases the GIL while it waits on I/O (a network read, `time.sleep`), which is why threads work well for I/O-bound work like model calls. But for pure-Python computation, threads take turns instead of running in parallel.

Python 3.14 officially supports a **free-threaded** build without the GIL, installed separately as `python3.14t` (`uv python install 3.14t`). Here's a CPU-bound job (counting primes, 8 jobs) on the standard and free-threaded builds, same machine:

```python
import sys, time
from concurrent.futures import ThreadPoolExecutor

def count_primes(n: int) -> int:
    return sum(1 for k in range(2, n) if all(k % d for d in range(2, int(k**0.5) + 1)))

def run(workers: int, jobs: int = 8, n: int = 200_000) -> float:
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(count_primes, [n] * jobs))
    return time.perf_counter() - start

print(f"GIL enabled: {sys._is_gil_enabled()}")
for w in (1, 4, 8):
    print(f"{w} thread(s): {run(w):.2f} s")
```

```console
$ python3.14 gil.py                $ python3.14t gil.py
GIL enabled: True                  GIL enabled: False
1 thread(s): 1.13 s                1 thread(s): 1.21 s
4 thread(s): 1.15 s                4 thread(s): 0.35 s
8 thread(s): 1.15 s                8 thread(s): 0.35 s
```

With the GIL, four threads take exactly as long as one: they run in turn. Without it, four threads are 3.5 times faster. Eight threads are no faster than four, because this machine has four performance cores; the other six are slower efficiency cores. The free-threaded build is also slightly slower single-threaded (1.21 vs 1.13 s), the price of finer-grained locking inside the interpreter.

For this book the GIL rarely matters: model calls are I/O, and the GIL is released while waiting. It matters when you do CPU work in Python alongside the calls, such as scoring retrieval results over thousands of chunks (chapter 7), and then the free-threaded build or a process pool is the fix.

### Shared state needs locks

Threads share memory. When two threads update the same object, their steps can interleave and updates get lost. `self.value += 1` is three steps (read, add, write), and another thread can run between them:

```python
import threading

class Counter:
    def __init__(self) -> None:
        self.value = 0

    def add(self, n: int) -> None:
        for _ in range(n):
            self.value += 1        # read, add, write: three steps

def trial() -> int:
    c = Counter()
    threads = [threading.Thread(target=c.add, args=(200_000,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return c.value
```

Five trials on each build, expecting 800,000 each time:

```console
$ python3.14 race.py
expected 800000, got [800000, 800000, 800000, 800000, 800000]
$ python3.14t race.py
expected 800000, got [304952, 284444, 307217, 289623, 304291]
```

With the GIL, the bug happened not to show: the interpreter rarely switches threads in the middle of that statement. That's luck, not a guarantee, and nothing in the language promises it. Without the GIL, about 60% of the increments were lost. Code that was "fine" for years can break the day it runs on the free-threaded build. The fix is the same on both: protect shared state with a lock.

<!-- check: with 12 -->
```python
class SafeCounter:
    def __init__(self) -> None:
        self.value = 0
        self._lock = threading.Lock()

    def add(self, n: int) -> None:
        for _ in range(n):
            with self._lock:       # only one thread at a time inside
                self.value += 1
```

The book's rules for threads:

- **Share as little as possible.** Pass inputs to workers, get results back from futures. Don't have workers update shared structures.
- **When you must share, lock.** Use one `threading.Lock` per piece of shared state and hold it for as short a time as possible: never across a model call.
- **Use thread-safe building blocks.** `queue.Queue` for handing work between threads; `threading.Event` for "stop now" flags; immutable (frozen) dataclasses for shared configuration.

### Sending work between threads: `queue.Queue`

A `Queue` is a thread-safe FIFO. A bounded queue (`maxsize`) applies **backpressure**: producers block when it's full instead of piling up work in memory.

```python
import queue
import threading

jobs: queue.Queue[str | None] = queue.Queue(maxsize=100)

def worker() -> None:
    while (path := jobs.get()) is not None:      # None means "no more work"
        try:
            print("processing", path)
        finally:
            jobs.task_done()
    jobs.task_done()

workers = [threading.Thread(target=worker, daemon=True) for _ in range(4)]
for w in workers:
    w.start()
for p in ["a.py", "b.py", "c.py"]:
    jobs.put(p)              # blocks if 100 jobs are already waiting
for _ in workers:
    jobs.put(None)           # one stop signal per worker
jobs.join()                  # waits until every item is marked done
```

**Used in:** chapter 5 (concurrency limits and rate limits), 6 (parallel fan-out), 7 (CPU-bound scoring), 18 (background workers).

## `async` and `await`

Threads let the operating system switch between tasks at any moment. `asyncio` lets your code switch between tasks only at points it marks with `await`. Everything runs on one thread, in an **event loop** that juggles many tasks, each paused at an `await` until what it's waiting for is ready.

### Coroutines and the event loop

```python
import asyncio

async def fetch(name: str, delay: float) -> str:
    await asyncio.sleep(delay)        # pauses this coroutine; the loop runs others
    return f"{name} done"

async def main() -> None:
    result = await fetch("a", 0.1)    # run one and wait for it
    print(result)

asyncio.run(main())                   # start an event loop and run main() to completion
```

Calling an `async def` function doesn't run it. It returns a **coroutine** object, a paused computation. `await` runs it until it finishes, giving the event loop the chance to run other tasks whenever this one is waiting. If you call `fetch("a", 0.1)` and never await it, nothing happens (and Python warns that the coroutine was never awaited).

### Running things concurrently: tasks, `gather` and `TaskGroup`

`await` on its own runs things one after another. To overlap them, schedule them as **tasks**:

<!-- check: with 15 -->
```python
async def main() -> None:
    # gather: run all, return results in argument order
    results = await asyncio.gather(fetch("a", 0.3), fetch("b", 0.1), fetch("c", 0.2))
    print(results)                    # ['a done', 'b done', 'c done'] after ~0.3 s

    # TaskGroup: structured concurrency (preferred)
    async with asyncio.TaskGroup() as tg:
        ta = tg.create_task(fetch("a", 0.3))
        tb = tg.create_task(fetch("b", 0.1))
    print(ta.result(), tb.result())   # both finished when the block exits
```

Prefer `TaskGroup`. Its guarantee is **structure**: when the `async with` block exits, every task started in it has finished. If any task raises, the group cancels the others and raises all the failures together as an `ExceptionGroup`, which you handle with `except*`:

```python
async def might_fail(i: int) -> int:
    await asyncio.sleep(0.01 * i)
    if i == 2:
        raise ValueError(f"task {i} failed")
    return i

async def main() -> None:
    try:
        async with asyncio.TaskGroup() as tg:
            for i in range(5):
                tg.create_task(might_fail(i))
    except* ValueError as group:
        for e in group.exceptions:
            print("failed:", e)
```

With `gather`, a failure in one task leaves the others running unless you pass `return_exceptions=True` and check every result yourself. For agents that start sub-tasks (chapter 14), "nothing is left running when this function returns" is exactly the property you want.

### The async client

The SDK has an async client with the same methods, which you `await`:

```python
from anthropic import AsyncAnthropic

aclient = AsyncAnthropic()

async def ask(question: str) -> str:
    response = await aclient.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": question}],
    )
    return "".join(b.text for b in response.content if b.type == "text")

async def ask_all(questions: list[str]) -> list[str]:
    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(ask(q)) for q in questions]
    return [t.result() for t in tasks]
```

### Limiting concurrency: semaphores

Starting a thousand tasks at once means a thousand simultaneous requests, and an immediate rate-limit error (chapter 5). A **semaphore** caps how many run at once:

<!-- check: with 18 -->
```python
async def ask_all_limited(questions: list[str], limit: int = 8) -> list[str]:
    sem = asyncio.Semaphore(limit)

    async def one(q: str) -> str:
        async with sem:                # at most `limit` tasks inside at a time
            return await ask(q)

    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(one(q)) for q in questions]
    return [t.result() for t in tasks]
```

### Timeouts and cancellation

Every network wait needs a deadline. `asyncio.timeout` cancels the code inside it when time runs out:

<!-- check: with 18 -->
```python
async def ask_with_deadline(question: str, seconds: float) -> str | None:
    try:
        async with asyncio.timeout(seconds):
            return await ask(question)
    except TimeoutError:
        return None
```

Cancellation in `asyncio` works by raising `asyncio.CancelledError` inside the task, at the `await` where it's paused. That has two consequences you'll meet in chapter 18:

- **Cleanup runs.** `finally` blocks and `async with` exits execute during cancellation, so you can release resources (close a sandbox, record that a run was abandoned).
- **Don't swallow it.** A bare `except Exception:` doesn't catch `CancelledError` (it derives from `BaseException`), which is deliberate. If you catch it to clean up, re-raise it.

```python
async def run_agent(task_id: str) -> None:
    try:
        await asyncio.sleep(3600)        # stands in for a long agent run
    except asyncio.CancelledError:
        print(f"{task_id}: cancelled, cleaning up")
        raise                            # always re-raise
    finally:
        print(f"{task_id}: sandbox released")
```

### Streaming with async iterators

Long responses stream, token by token (chapter 2). An async iterator yields items as they arrive, and `async for` consumes them:

<!-- check: with 18 -->
```python
async def stream_answer(question: str) -> str:
    async with aclient.messages.stream(
        model=MODEL,
        max_tokens=16000,
        messages=[{"role": "user", "content": question}],
    ) as stream:
        async for text in stream.text_stream:
            print(text, end="", flush=True)    # show text as it arrives
        final = await stream.get_final_message()
    return "".join(b.text for b in final.content if b.type == "text")
```

You can write your own with an `async def` function containing `yield`: an **async generator**. Chapter 18 uses one to forward model output to a web client as server-sent events.

### Never block the event loop

The event loop runs on one thread. If a task calls something that blocks, such as `time.sleep`, the synchronous client, `requests.get`, or reading a large file, every other task stops until it returns. Nothing warns you; the program just gets slow under load.

```python
async def bad() -> None:
    time.sleep(2)                         # blocks the whole loop for 2 s

async def good() -> None:
    await asyncio.sleep(2)                # yields to other tasks

async def run_blocking(path: str) -> str:
    # For blocking code you can't rewrite: run it in a worker thread.
    return await asyncio.to_thread(Path(path).read_text)
```

`asyncio.to_thread` is the bridge between the two worlds: it runs a blocking function in a thread pool and lets the loop carry on. Chapter 15 uses it for running sandboxed commands; anything that calls `subprocess.run` from async code should go through it, or use `asyncio.create_subprocess_exec` instead.

To find what's stuck, Python 3.14 can show you every task in a running program and where it's awaiting:

```console
$ python -m asyncio ps <pid>       # a table of tasks and their current await
$ python -m asyncio pstree <pid>   # the same as a tree of who awaits whom
```

### Threads or async?

Both work for this book's I/O-bound calls. The book's choice:

- **Scripts, CLIs and batch jobs** (chapters 1–8): threads with `ThreadPoolExecutor`. Synchronous code is easier to read and debug, and a pool of 8–16 workers is plenty of concurrency.
- **Servers and agents with many concurrent sessions** (chapters 9 onwards, especially 14 and 18): `asyncio`. Thousands of waiting tasks cost little, `TaskGroup` gives structured cleanup, and cancellation (a client disconnects, a budget runs out) works through `await` points.
- **Don't mix them casually.** Call async code from sync code with `asyncio.run` at one entry point; call blocking code from async code with `asyncio.to_thread`. Never call `asyncio.run` from inside a running event loop.

**Used in:** chapter 2 (streaming), 5 (timeouts, retries, rate limits), 6 (parallel workflows), 14 (sub-agents), 15 (subprocesses), 18 (the `tern` server).

## Other tools the book uses

### Context managers

`with` guarantees cleanup: the resource is released when the block exits, normally or by an exception. `contextlib.contextmanager` turns a generator into one:

```python
from collections.abc import Iterator
from contextlib import contextmanager

@contextmanager
def timed(label: str) -> Iterator[None]:
    start = time.perf_counter()
    try:
        yield                                   # the body of the with block runs here
    finally:
        print(f"{label}: {time.perf_counter() - start:.3f} s")

with timed("model call"):
    time.sleep(0.1)
```

The async version, `contextlib.asynccontextmanager`, is how chapter 15 guarantees a sandbox container is removed when an agent run ends.

### Running commands: `subprocess`

Agents run commands (chapters 9, 10, 15). Always pass arguments as a list, never as a shell string built from model output, and always set a timeout:

```python
import subprocess

result = subprocess.run(
    ["pytest", "-q", "tests/test_parser.py"],
    capture_output=True,
    text=True,
    timeout=120,             # raises subprocess.TimeoutExpired
    cwd="/path/to/repo",
)
print(result.returncode, result.stdout[-2000:])
```

`shell=True` with a string that came from a model is how an agent ends up running `; rm -rf ~`. Chapter 15 covers what to do when you genuinely need a shell.

### `pathlib` and `json`

`pathlib.Path` for paths (`Path("src") / "app.py"`, `.read_text()`, `.resolve()`, `.is_relative_to()`), and `json` for the transcripts and eval files. Chapter 10's file tools use `Path.resolve()` and `is_relative_to()` to keep an agent inside its working directory.

### Logging

Use the standard `logging` module, not `print`, for anything an operator might need later. Setting `ANTHROPIC_LOG=debug` makes the SDK log its HTTP requests through `logging` too.

```python
import logging

log = logging.getLogger("tern")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log.info("call finished", extra={"request_id": "req_…", "output_tokens": 812})
```

### Testing with pytest, without calling the model

Unit tests shouldn't call a real model: it's slow, it costs money and it's non-deterministic. Test your code around the model by substituting a fake client. Because the book's code depends on small interfaces, a fake is easy:

```python
from dataclasses import dataclass
from typing import Protocol

class Completer(Protocol):
    def complete(self, prompt: str) -> str: ...

@dataclass
class FakeCompleter:
    reply: str
    def complete(self, prompt: str) -> str:
        return self.reply

def classify(c: Completer, text: str) -> str:
    answer = c.complete(f"Is this a bug report or a question? Answer one word.\n\n{text}")
    return "bug" if "bug" in answer.lower() else "question"

def test_classify_bug() -> None:
    assert classify(FakeCompleter("Bug"), "it crashes") == "bug"
```

pytest finds functions named `test_*` and runs them. `@pytest.mark.parametrize` runs one test over many inputs, and fixtures supply shared setup. What the model actually does is measured separately, by evals (chapter 8), which are a different kind of test: they call the real model on purpose, many times, and report rates.

## Further reading

- *The Python Tutorial* and the *Python Language Reference* (docs.python.org): the authoritative basics.
- The `typing` module documentation and the *mypy* docs: especially "Type narrowing" and "Protocols and structural subtyping".
- The `asyncio` documentation, particularly "Coroutines and Tasks" and "Developing with asyncio".
- *Fluent Python*, 2nd edition, by Luciano Ramalho (O'Reilly, 2022): chapters on concurrency, async and type hints in depth.
- PEP 703 (making the GIL optional), PEP 779 (free-threaded support in 3.14), PEP 649 (lazy annotations) and PEP 750 (template strings): the design documents behind the 3.14 features above.
