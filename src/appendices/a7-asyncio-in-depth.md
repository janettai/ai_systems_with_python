# A.7 `asyncio` in Depth

The main page showed how to *use* `asyncio`: coroutines, tasks, `TaskGroup`, semaphores, timeouts and streaming. This page shows how it *works*, because most hard `asyncio` bugs (a timeout that doesn't fire, a race in single-threaded code, a task that vanishes, a server that stalls under load) make sense only once you know what the event loop is doing. It builds a tiny event loop from scratch, then covers races and locks, context variables, queues, the exact semantics of cancellation, async generator cleanup, bridging to threads, and debugging.

## An event loop from scratch

`await` is built on generators (A.3). A coroutine is a generator-like object: `coro.send(None)` runs it until it reaches an `await` on something that isn't ready, at which point the value that "something" yields travels all the way out to whoever called `send`. That caller is the event loop. It decides what to run next, and later resumes the coroutine with another `send`.

Here's a complete event loop in about 30 lines. Its only kind of waiting is sleeping, but the structure is the real one:

```python
import heapq
import time
from collections.abc import Coroutine, Generator
from typing import Any

class Sleep:
    """An awaitable. Awaiting it yields the delay out to the loop."""
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __await__(self) -> Generator[float, None, None]:
        yield self.seconds

class Loop:
    def __init__(self) -> None:
        self._queue: list[tuple[float, int, Coroutine[Any, Any, Any]]] = []
        self._count = 0                        # tie-breaker: first come, first served

    def spawn(self, coro: Coroutine[Any, Any, Any], at: float = 0.0) -> None:
        heapq.heappush(self._queue, (at, self._count, coro))
        self._count += 1

    def run(self) -> None:
        start = time.monotonic()
        while self._queue:
            at, _, coro = heapq.heappop(self._queue)       # the earliest-due coroutine
            now = time.monotonic() - start
            if at > now:
                time.sleep(at - now)          # nothing is ready: wait for the earliest
            try:
                delay = coro.send(None)       # run it until its next await
            except StopIteration:
                continue                      # it returned: drop it
            self.spawn(coro, at=max(at, time.monotonic() - start) + delay)

async def agent(name: str, steps: int, delay: float) -> None:
    for i in range(steps):
        print(f"{name}: step {i}")
        await Sleep(delay)
    print(f"{name}: done")

loop = Loop()
loop.spawn(agent("a", 3, 0.10))
loop.spawn(agent("b", 2, 0.15))
loop.run()
```

```console
a: step 0
b: step 0
a: step 1
b: step 1
a: step 2
b: done
a: done
```

The whole run took 0.31 s: the two agents' waits overlapped, on one thread, with no threads or callbacks in sight. Each `await Sleep(...)` suspended its coroutine and handed control back to `run`, which picked whichever coroutine was due next.

![The event loop: a queue of ready callbacks, a heap of timers, and a selector watching sockets; each iteration runs every ready callback, then waits in the selector until the next timer or I/O event](../diagrams/a7-event-loop.svg)

`asyncio`'s real loop has the same skeleton with three sources of work instead of one:

- a **ready queue** of callbacks to run now (a task that can resume, a future's done-callback);
- a **heap of timers** (`asyncio.sleep`, `call_later`, timeouts);
- a **selector** (`kqueue` on macOS, `epoll` on Linux) watching sockets and pipes. One system call asks the OS "which of these thousands of connections has data?", waiting at most until the next timer is due.

Each iteration runs every ready callback, then sleeps in the selector until a socket is ready or a timer is due, then moves what became ready onto the ready queue. A **task** is a wrapper that drives one coroutine with `send`, exactly like `Loop.run`, and a **future** is a placeholder for a result that isn't ready yet: when a coroutine awaits a socket read, the task parks on a future, and the selector's callback completes that future when the bytes arrive.

Three consequences follow directly from this design, and each explains a class of bug:

1. **Nothing else runs while your code runs.** The loop only regains control at an `await` that actually suspends. Code between awaits (a CPU-heavy loop, a blocking `time.sleep`, the synchronous client) stalls every other task. The main page called this "never block the event loop"; now you can see why.
2. **Every `await` is a point where other tasks may run.** Code that's atomic in threaded terms because there are no threads isn't atomic across an `await`. That's the next section.
3. **A task only exists while something refers to it.** The loop holds tasks *weakly*. That's two sections down.

## Races without threads

`asyncio` runs on one thread, so there are no data races in the threading sense: no two lines execute at once. But tasks interleave at every `await`, and a read-modify-write that spans one is a race:

```python
import asyncio

class Account:
    def __init__(self) -> None:
        self.spent = 0.0

async def charge(acct: Account, amount: float) -> None:
    current = acct.spent
    await asyncio.sleep(0)             # e.g. awaiting a log write or a database
    acct.spent = current + amount      # writes back a stale value

async def main() -> None:
    acct = Account()
    async with asyncio.TaskGroup() as tg:
        for _ in range(100):
            tg.create_task(charge(acct, 0.01))
    print(f"spent {acct.spent:.2f}, expected 1.00")

asyncio.run(main())                    # spent 0.01, expected 1.00
```

All hundred tasks read `0.0` before any of them wrote, so 99 charges were lost. In a budget tracker (chapter 13), that's a run spending a hundred times its recorded cost. The fixes are the same as for threads: don't hold state across an `await` (here, `acct.spent += amount` with no await in between is safe), or protect the critical section with an **`asyncio.Lock`**:

<!-- check: with 2 -->
```python
lock = asyncio.Lock()

async def safe_charge(acct: Account, amount: float) -> None:
    async with lock:                   # other tasks wait here, without blocking the loop
        await charge(acct, amount)     # the same 100 tasks now record 1.00
```

`asyncio` has async versions of the threading primitives: `Lock`, `Event`, `Condition`, `Semaphore`, `BoundedSemaphore` and `Barrier`. They're *not* thread-safe; they coordinate tasks on one loop. And the reverse: never use a `threading.Lock` in async code, because waiting for it blocks the whole loop.

## Tasks: references, and fire-and-forget

`asyncio.create_task(coro())` schedules a coroutine to run and returns a `Task`. The event loop keeps only a weak reference to it, so a task that nothing else refers to can be garbage-collected *while it's still running*, and it silently disappears. The documentation is explicit about this, and it's an easy mistake in "fire-and-forget" code:

```python
from collections.abc import Coroutine
from typing import Any

background: set[asyncio.Task[None]] = set()

def fire_and_forget(coro: Coroutine[Any, Any, None]) -> None:
    task = asyncio.create_task(coro)
    background.add(task)                       # keep a strong reference
    task.add_done_callback(background.discard) # drop it when it finishes
```

Better still, avoid unowned tasks: start them in a `TaskGroup` owned by something with a clear lifetime (a request, a session, the server), so they're awaited, their exceptions surface, and they're cancelled when their owner ends. Chapter 18's run manager owns every agent task this way.

### Eager tasks

By default, `create_task` only schedules the coroutine: it starts on a later loop iteration. An **eager task factory** starts running the coroutine immediately, inside `create_task`, until its first real suspension:

<!-- check: standalone -->
```python
import asyncio

async def main() -> None:
    order: list[str] = []

    async def quick() -> int:
        order.append("quick ran")
        return 1

    asyncio.get_running_loop().set_task_factory(asyncio.eager_task_factory)
    task = asyncio.create_task(quick())
    order.append("after create_task")
    await task
    print(order, task.done())      # ['quick ran', 'after create_task'] True

asyncio.run(main())
```

With the default factory, `order` would be the other way round. Eager tasks save a loop iteration per task, which adds up when many tasks finish without ever suspending (cache hits, for example). The cost is that code relying on "the task hasn't started yet" changes behavior, so it's an opt-in.

## Context variables: per-task "globals"

Some values belong to the current unit of work, not to any one function: the run ID to put in every log line, the trace span (chapter 20), the user's permissions. Passing them through every function signature is noisy; module globals are wrong, because many runs interleave on one loop. **`contextvars`** is the answer: a variable whose value is per-task.

```python
import asyncio
import contextvars

run_id: contextvars.ContextVar[str] = contextvars.ContextVar("run_id", default="-")

def log(msg: str) -> None:
    print(f"[{run_id.get()}] {msg}")       # reads the value for the current task

async def call_model() -> None:
    await asyncio.sleep(0.01)
    log("model call finished")             # no run_id parameter needed

async def handle(rid: str) -> None:
    run_id.set(rid)
    log("start")
    await call_model()

async def main() -> None:
    async with asyncio.TaskGroup() as tg:
        tg.create_task(handle("run_1"))
        tg.create_task(handle("run_2"))
    log("all done")

asyncio.run(main())
```

```console
[run_1] start
[run_2] start
[run_1] model call finished
[run_2] model call finished
[-] all done
```

The two runs interleave, and each log line still has the right ID. The rule that makes it work: **each task runs in a copy of the context that was current when it was created.** Setting a variable inside a task changes only that task's copy, which is why `main` still sees the default after both tasks set it. Changes flow down to tasks created later, never back up.

`asyncio.to_thread` copies the context into the worker thread too, so a blocking helper's log lines keep their run ID. OpenTelemetry stores the current span in a context variable, which is why spans nest correctly across `await`s in chapter 20.

Use context variables for cross-cutting *ambient* information (IDs, tracing, locale), not as a way to avoid passing real inputs. A function whose behavior depends on a context variable is harder to test and understand than one that takes a parameter.

## Queues: producers, consumers and backpressure

`asyncio.Queue` connects tasks that produce work to tasks that consume it. With a `maxsize`, `put` waits when the queue is full, so a fast producer can't run ahead of slow consumers: that's **backpressure**, the async version of the threaded queue on the main page. Python 3.13 added `shutdown()`, which ends the pipeline cleanly:

```python
import asyncio

async def producer(q: asyncio.Queue[str]) -> None:
    for i in range(5):
        await q.put(f"file{i}.py")      # waits while 2 items are already queued
    q.shutdown()                        # no more items: wake consumers when it's drained

async def consumer(name: str, q: asyncio.Queue[str]) -> None:
    try:
        while True:
            item = await q.get()
            await asyncio.sleep(0.01)   # stands in for indexing or a model call
            print(name, "indexed", item)
            q.task_done()
    except asyncio.QueueShutDown:
        print(name, "exiting")

async def main() -> None:
    q: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
    async with asyncio.TaskGroup() as tg:
        tg.create_task(producer(q))
        for name in ("w1", "w2"):
            tg.create_task(consumer(name, q))

asyncio.run(main())
```

```console
w1 indexed file0.py
w2 indexed file1.py
w1 indexed file2.py
w2 indexed file3.py
w2 exiting
w1 indexed file4.py
w1 exiting
```

After `shutdown()`, consumers still receive the items already queued, and `get()` raises `QueueShutDown` once the queue is empty, so each consumer exits on its own without sentinel values. (`shutdown(immediate=True)` discards queued items instead.) Before 3.13, the equivalent was one `None` sentinel per consumer, as on the main page.

The number of consumers is your concurrency limit, like a semaphore, but with a queue the work items can also come from somewhere slower than a list: a directory walk, a database cursor, a stream of webhook events.

## Cancellation, precisely

The main page's rules were: cancellation raises `CancelledError` at the `await` where the task is paused; `finally` blocks run; catch it only to clean up, and re-raise. Here's why that last rule is absolute.

`asyncio.timeout`, `TaskGroup` and `wait_for` are all *built on* cancellation. A timeout works by cancelling the task when time runs out, then, as the `CancelledError` comes back out of the `async with` block, converting it into a `TimeoutError`. If the code inside catches the `CancelledError` and carries on, the timeout never sees it:

```python
import asyncio
import time

async def stubborn() -> None:
    try:
        await asyncio.sleep(10)
    except asyncio.CancelledError:
        print("swallowed cancellation")      # bug: not re-raised
    await asyncio.sleep(0.2)
    print("stubborn kept running")

async def main() -> None:
    start = time.monotonic()
    try:
        async with asyncio.timeout(0.1):
            await stubborn()
    except TimeoutError:
        print("timeout")
    print(f"took {time.monotonic() - start:.2f} s")

asyncio.run(main())
```

```console
swallowed cancellation
stubborn kept running
took 0.30 s
```

A 0.1-second timeout took 0.3 seconds and never raised. In an agent server, the equivalent is a run that keeps going after its deadline, or a `TaskGroup` that can't shut down. That's why `except Exception` deliberately doesn't catch `CancelledError`, and why code that catches it must re-raise it. (Tasks count cancellation requests, and `Task.uncancel()` exists for the rare structured-concurrency primitive that must absorb one on purpose; application code shouldn't need it.)

A few more precise rules:

- **Cancellation is a request.** `task.cancel()` arranges for `CancelledError` to be thrown in at the next suspension. A task stuck in blocking code isn't cancelled until it reaches an `await`.
- **Cleanup that awaits can itself be interrupted** by a second cancellation. Keep cleanup short, and for cleanup that must finish, shield it.
- **`asyncio.shield(aw)`** protects an awaitable from cancellation by its *caller*: the caller gets `CancelledError` (or the timeout), but the shielded work keeps running.

```python
async def record(event: str) -> None:
    await asyncio.sleep(0.1)
    print("recorded", event)

async def main() -> None:
    task = asyncio.create_task(record("cancelled run"))
    try:
        async with asyncio.timeout(0.01):
            await asyncio.shield(task)         # the timeout can't cancel `task`
    except TimeoutError:
        print("caller timed out")
    await task                                 # still finishes: "recorded cancelled run"
```

Shield the work whose interruption would leave things inconsistent: writing the final run record, returning a sandbox to a pool. Note that the code above keeps a reference to `task` and awaits it later; a shielded task nobody awaits is just a fire-and-forget task.

## Async generators need explicit closing

A.3 showed that an abandoned generator is cleaned up when it's closed, and that CPython usually closes it promptly when it's garbage-collected. **Async generators can't be cleaned up that way**: their `finally` blocks may need to `await`, and the garbage collector can't run a coroutine. `asyncio` closes leftover async generators only at shutdown, so an async generator abandoned mid-stream keeps its connection or file open until then.

The fix is `contextlib.aclosing`, which closes the generator when the block exits:

```python
from collections.abc import AsyncGenerator
from contextlib import aclosing

async def events() -> AsyncGenerator[str]:
    try:
        for i in range(100):
            yield f"event {i}"
            await asyncio.sleep(0)
    finally:
        print("stream closed")           # releases the connection

async def main() -> None:
    async with aclosing(events()) as stream:
        async for event in stream:
            if event == "event 2":
                break                    # leaving the block closes the generator
    print("after loop")
```

With `aclosing`, `stream closed` printed before `after loop`, at the `break`. As in A.3, the return type is `AsyncGenerator`, not `AsyncIterator`, because `aclosing` needs the `aclose` method that only generators promise. Wherever you consume an async generator that holds a resource and might stop early (chapter 18's event streams, when a client disconnects), wrap it.

## Bridging threads and the event loop

Real programs mix the two worlds: a synchronous library that needs to call async code, a background thread that needs to hand results to the loop.

- **Async calling blocking code:** `await asyncio.to_thread(fn, *args)` (main page). It runs `fn` in the loop's default thread pool.
- **A thread calling async code on a loop running elsewhere:** `asyncio.run_coroutine_threadsafe(coro, loop)` submits the coroutine to the loop and returns a `concurrent.futures.Future` the thread can wait on.
- **A thread poking the loop:** `loop.call_soon_threadsafe(callback, *args)` is the only safe way to schedule something on a loop from another thread. Nearly every other loop method is unsafe to call from outside the loop's thread.

<!-- check: standalone -->
```python
import asyncio
import threading

loop = asyncio.new_event_loop()
threading.Thread(target=loop.run_forever, daemon=True).start()   # a loop in a background thread

async def ask(question: str) -> str:
    await asyncio.sleep(0.05)
    return f"answer to {question}"

future = asyncio.run_coroutine_threadsafe(ask("what failed?"), loop)
print(future.result(timeout=1))            # answer to what failed?
loop.call_soon_threadsafe(loop.stop)
```

That "loop in a background thread" pattern is how a synchronous application (a CLI, a notebook, a Django view) can share one async client and connection pool. The Anthropic SDK offers both sync and async clients so you rarely need it, but libraries that are async-only make it necessary.

## Debugging

**Debug mode** (`asyncio.run(main(), debug=True)` or `PYTHONASYNCIODEBUG=1`) turns on extra checks, at a performance cost: it logs coroutines that were never awaited with where they were created, reports non-thread-safe calls from the wrong thread, and warns about any callback or task step that blocks the loop for longer than 100 ms. Running a handler that calls `time.sleep(0.3)` in debug mode logged:

```console
Executing <Task finished name='Task-1' coro=<main() done, defined at a7c.py:6> ...> took 0.303 seconds
```

That message is how you find the blocking call in a server whose latency is mysteriously high under load. Run your test suite in debug mode.

The other tools:

- **`python -m asyncio ps <pid>` and `pstree <pid>`** (3.14, main page) show every task in a running process and what it's awaiting: the async equivalent of a thread dump, for "what is this stuck server doing?"
- **`asyncio.all_tasks()`** lists tasks from inside the program; log it at shutdown to find tasks that never finished.
- **Naming tasks** (`create_task(coro, name=f"run-{run_id}")`) makes all of the above readable.

## Beyond `asyncio`

`asyncio` is the standard library's framework, and the SDK, FastAPI, httpx and the MCP SDK support it. **Trio** is an alternative async framework that pioneered structured concurrency (nurseries, which `TaskGroup` copied) and stricter cancellation semantics. **AnyIO** is a compatibility layer that runs on top of either; the MCP SDK and httpx use it internally, which is why you'll see `anyio` in tracebacks. Everything on this page applies to them in spirit, with cleaner rules about cancellation scopes.

## Takeaways

- A coroutine runs until an `await` that suspends; the event loop then runs whatever else is ready. That one fact explains blocking, races and cancellation.
- Shared state held across an `await` can race. Keep critical sections free of awaits, or use `asyncio.Lock`.
- Keep a reference to every task, preferably by starting it in a `TaskGroup` with a clear owner.
- Use context variables for ambient per-run information such as IDs and trace spans.
- Bound your queues; end pipelines with `Queue.shutdown()`.
- Never swallow `CancelledError`: timeouts and task groups depend on it. Shield only work that must finish.
- Wrap async generators that hold resources in `aclosing`. Run tests in debug mode.

**Next:** [A.8 Parallelism](a8-parallelism.md).
