# A.8 Parallelism: Processes, Interpreters and Free Threading

*Concurrency* is having many things in progress at once; *parallelism* is executing many things at the same instant, on several CPU cores. Threads and `asyncio` give an I/O-bound program concurrency, and that's all most of this book needs, because model calls spend their time waiting. But AI systems do CPU-heavy work too: scoring retrieval candidates (chapter 7), parsing and chunking large repositories, computing eval statistics over thousands of transcripts, running local tokenizers or embedding models. For that, Python has three routes to parallelism, and as of 3.14 all three are officially supported: **processes**, **subinterpreters** and the **free-threaded build**. This page measures them against each other and explains when each is right.

All timings are from one Apple M5 laptop (four performance cores, six efficiency cores), running Python 3.14.

## The benchmark

The CPU-bound job from the main page: count the primes below 200,000, in pure Python. One job takes 0.14 s. Eight jobs, run through each kind of pool with one and with four workers:

```python
import time
from collections.abc import Callable
from concurrent.futures import (Executor, InterpreterPoolExecutor,
                                ProcessPoolExecutor, ThreadPoolExecutor)

def count_primes(n: int) -> int:
    return sum(1 for k in range(2, n) if all(k % d for d in range(2, int(k**0.5) + 1)))

def run(make: Callable[..., Executor], workers: int, jobs: int = 8, n: int = 200_000) -> float:
    start = time.perf_counter()
    with make(max_workers=workers) as pool:
        list(pool.map(count_primes, [n] * jobs))
    return time.perf_counter() - start

if __name__ == "__main__":
    for make in (ThreadPoolExecutor, ProcessPoolExecutor, InterpreterPoolExecutor):
        for workers in (1, 4):
            print(f"{make.__name__:24} {workers}: {run(make, workers):.2f} s")
```

```console
                         standard build (GIL)     free-threaded build
                         1 worker   4 workers     1 worker   4 workers
threads                    1.15 s     1.15 s        1.22 s     0.35 s
processes                  1.20 s     0.37 s        1.32 s     0.46 s
interpreters               1.17 s     0.35 s        1.30 s     0.41 s
```

On the standard build, threads get no speedup, as the main page showed: the GIL lets one thread run Python at a time. Processes and subinterpreters both get about 3.2 times faster with four workers, because each has its own GIL. On the free-threaded build, plain threads get the same speedup, with no change to the code. (Every option tops out near four times, because this machine has four performance cores.)

The three routes reach the same speed on long-running jobs. They differ in what it costs to start workers, what it costs to send them data, and what they can share.

## Processes

`ProcessPoolExecutor` runs workers in separate operating-system processes. Each has its own interpreter, its own memory, and its own GIL. It's the oldest route and the one that works for everything.

### Everything crosses by pickling

Processes don't share memory. Every argument sent to a worker and every result sent back is serialized with `pickle`, copied through a pipe, and deserialized on the other side. That has three consequences:

- **The function and its arguments must be picklable.** Module-level functions are (they're pickled by name); lambdas, nested functions and objects holding open files, locks or sockets aren't. A process pool given a lambda fails with a pickling error.
- **Data transfer costs time.** Pickling 40 MB of text (200,000 chunks of 200 characters) took 14 ms on its own. Sending those chunks to four workers to compute something trivial took 31 ms through a process pool against 9 ms through a thread pool. The work per item has to be large enough to pay for moving it.
- **Workers can't update your objects.** A worker that modifies an argument modifies its own copy. Results must be returned.

The design rule: send small inputs (a file path rather than the file's contents, a chunk ID range rather than the chunks) and return small results (scores, not the scored objects), and give each task enough work to dwarf the transfer.

### Start methods

How a worker process starts matters more than it seems:

- **`spawn`** starts a fresh Python interpreter, which imports your main module and then receives the function to run. It's safe and slow. It's the default on macOS and Windows.
- **`fork`** copies the parent process instantly, memory and all. It's fast, and unsafe in any process that has threads: the child gets a copy of every lock in whatever state it was in, but only the thread that called `fork`, so a lock held by another thread at that moment is held forever in the child. Because so much code starts threads (the SDK's HTTP client, logging handlers, OpenTelemetry exporters), `fork` is no longer the default anywhere.
- **`forkserver`** forks workers from a clean, single-threaded server process started early. It's the default on Linux since Python 3.14.

The practical consequence of `spawn`: your main module is imported again in every worker. Code at module level runs again, which is why process pools need the `if __name__ == "__main__":` guard. Without it, each worker would start its own pool. Startup is also slow: creating a four-process pool and running four trivial tasks took 44 ms, and 10,000 trivial tasks took 556 ms, against 23 ms for threads.

`multiprocessing` also offers shared memory (`multiprocessing.shared_memory`) for large arrays that workers read without copying, and managers for shared objects. They work, and they bring back the locking problems that separate memory was meant to avoid. Reach for them only after measuring that transfer cost dominates.

## Subinterpreters

Python 3.14 added `concurrent.interpreters` (PEP 734) and `InterpreterPoolExecutor`. A **subinterpreter** is a separate Python interpreter running *inside the same process*, with its own modules, its own objects and, since 3.12, its own GIL. Several of them, each driven by its own thread, run Python in parallel, like processes, but without the cost of starting processes.

```python
from concurrent import interpreters

interp = interpreters.create()
interp.exec("counter = 41")                   # runs in the subinterpreter's own namespace
print(interp.call(len, "hello"))              # 5

q = interpreters.create_queue()               # a queue that can cross interpreters

def work(q: interpreters.Queue) -> None:
    q.put(sum(range(1_000_000)))

interp.call_in_thread(work, q).join()         # runs in parallel with the main interpreter
print(q.get())                                # 499999500000
interp.close()
```

Most code will use the pool instead: `InterpreterPoolExecutor` is a drop-in replacement for the other two executors, and it matched processes on the benchmark (0.35 s with four workers). It's lighter to start: a four-worker pool plus four tasks took 19 ms against 44 ms for processes, and 10,000 trivial tasks took 194 ms against 556 ms.

The isolation is the same as for processes: interpreters share no Python objects. Data crosses by copying (`pickle` for general objects; some simple types, and the special queues, are shared more efficiently). The limitation that matters most today: **extension modules must explicitly support subinterpreters**, and many don't yet. Importing an unsupported module in a subinterpreter raises an `ImportError`. Pure-Python code and most of the standard library work. Check your dependencies before choosing this route.

Note also the free-threaded column of the startup measurement below: on that build, `InterpreterPoolExecutor`'s per-task overhead was much higher (1,202 ms for 10,000 tiny tasks). On the free-threaded build, plain threads make subinterpreters unnecessary for parallelism anyway.

## Free threading

The free-threaded build (`python3.14t`) removes the GIL. Threads run Python in parallel, share memory directly, and need no pickling. That's the simplest programming model of the three, and on the benchmark it was the fastest (0.35 s), with the cheapest startup:

```console
pool startup + 4 tiny tasks, then 10,000 tiny tasks (4 workers):
                     standard build           free-threaded build
processes            44 ms / 556 ms           46 ms / 364 ms
interpreters         19 ms / 194 ms           47 ms / 1202 ms
threads               0 ms /  23 ms            0 ms /   36 ms
```

The costs are the ones the main page measured: single-threaded code runs a little slower (1.22 s against 1.15 s here), and races that the GIL happened to hide become real. Without the GIL, the interpreter still protects its own data structures: a `list` or `dict` shared between threads won't be corrupted, and individual operations like `list.append` remain safe. But compound operations (`counter += 1`, check-then-insert into a dict, iterating a list while another thread modifies it) were never atomic, and now they interleave constantly. The main page's lost-update experiment lost 60% of its increments on this build.

Three more practical points:

- **C extensions must declare support.** An extension that hasn't been built for free threading causes the interpreter to re-enable the GIL when it's imported, with a warning. Check `sys._is_gil_enabled()` after importing your dependencies to be sure you're getting what you think. Support across popular packages has grown quickly since 3.13, but verify yours.
- **Use `threading.local`, locks and queues** as on the main page. Prefer immutable shared data and message passing.
- **It's a separate build.** You choose it at install time (`uv python install 3.14t`), and wheels are built separately for it.

## Which to use

For I/O-bound work (model calls, HTTP requests, subprocesses), use threads or `asyncio`. Parallelism doesn't help code that's waiting.

For CPU-bound work:

1. **Check whether the work already releases the GIL.** NumPy, most compression and hashing in the standard library, regular-expression matching in some libraries, and many C extensions release the GIL while they work. Threads then run in parallel even on the standard build. A.9's vectorized scoring is an example: the fix there isn't parallelism at all, but moving the loop into NumPy.
2. **On the free-threaded build, use threads**, with the usual discipline about shared state.
3. **On the standard build, use processes** when your dependencies don't support subinterpreters, when you want the strongest isolation (a crash, or a memory leak in a C extension, stays in its worker), or when you need to use other machines later (the same design scales out to a job queue).
4. **Use subinterpreters** on the standard build when dependencies support them and startup or per-task cost matters.

All three share the `concurrent.futures.Executor` interface, so a program written against it can switch with a one-line change and a measurement. That's the strongest argument for writing CPU-bound fan-out with executors rather than with `threading` or `multiprocessing` directly.

## More from `concurrent.futures`

A few executor features matter in real programs:

```python
import concurrent.futures as cf

def first_good(urls: list[str], fetch: Callable[[str], str]) -> str:
    """Return the first successful result; cancel the rest."""
    with cf.ThreadPoolExecutor(max_workers=len(urls)) as pool:
        pending = {pool.submit(fetch, u) for u in urls}
        while pending:
            done, pending = cf.wait(pending, return_when=cf.FIRST_COMPLETED)
            for f in done:
                if f.exception() is None:
                    for p in pending:
                        p.cancel()               # only cancels tasks that haven't started
                    return f.result()
        raise RuntimeError("every attempt failed")
```

- **`wait(..., return_when=FIRST_COMPLETED)`** returns as soon as anything finishes, for "first answer wins" patterns such as hedged requests (chapter 19). `FIRST_EXCEPTION` and `ALL_COMPLETED` are the other modes.
- **`Future.cancel()`** only prevents tasks that haven't started. A running thread can't be stopped from outside; the task has to check a flag (a `threading.Event`) and stop itself. That's a real difference from `asyncio`, where cancellation reaches into the task at its next `await`.
- **`pool.shutdown(cancel_futures=True)`** discards queued tasks instead of running them all before exiting, which is what you want after the first failure in a batch.
- **Exceptions travel with the result.** A worker's exception is re-raised by `future.result()`; for process pools, the traceback from the worker is attached as the cause.

## Takeaways

- Parallelism helps CPU-bound work, never waiting. Most of an AI system is waiting.
- On the standard build, threads can't run Python in parallel; processes and subinterpreters can, at the cost of copying data across.
- Processes: maximum compatibility and isolation, slowest startup, everything pickled, `__main__` guard required.
- Subinterpreters: same isolation inside one process, lighter startup, but extensions must support them.
- Free threading: parallel threads with shared memory and the cheapest startup, in exchange for real races and slightly slower single-threaded code.
- Write CPU fan-out against `Executor` so you can switch strategies with one line and a measurement.

**Next:** [A.9 Performance](a9-performance.md).
