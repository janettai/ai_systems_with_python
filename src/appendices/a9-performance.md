# A.9 Performance

In an AI system, the model call dominates: a few seconds of waiting per call, against microseconds for most of your own code. So the first rule of performance here is not to optimize Python at all until you've measured that Python is the problem. Chapter 19 covers the costs that usually matter: tokens, caching, model choice and latency. But some of your code does real work: indexing a repository, scoring retrieval candidates, parsing transcripts, computing eval statistics, starting a CLI. When that code is slow, this page is how to find out why and fix it: measure, profile, choose the right data structure, move loops out of Python, and watch memory.

## Measure first

Intuition about Python performance is unreliable, including experienced engineers' intuition. Measure, change one thing, measure again.

For small pieces of code, use `timeit`, which runs the code many times and reports the best, avoiding one-off noise:

```console
$ python -m timeit -s 'pieces = [f"line {i}" for i in range(100_000)]' '"".join(pieces)'
```

or from Python:

```python
import timeit

pieces = [f"line {i}\n" for i in range(100_000)]

def concat() -> str:
    s = ""
    for p in pieces:
        s += p
    return s

def join() -> str:
    return "".join(pieces)

for fn in (concat, join):
    best = min(timeit.repeat(fn, number=20, repeat=5)) / 20
    print(f"{fn.__name__}: {best * 1000:.3f} ms")
```

```console
concat: 2.160 ms
join: 0.232 ms
```

Building a string with `+=` in a loop was nine times slower than `join` here. (CPython sometimes optimizes `+=` on strings in place, which is why it's not far worse; don't rely on it.) Use `time.perf_counter()` for timing larger operations, and always time with realistic data sizes: a lot of performance problems only appear at scale.

## Profile to find where the time goes

`timeit` tells you how long something takes. A **profiler** tells you which functions the time is spent in. The standard library's `cProfile` records every function call:

```console
$ python -m cProfile -s tottime score_slow.py
```

Here's a deliberately naive BM25 scorer (chapter 7) over the top-level modules of the standard library, 3,345 chunks of 40 lines:

```python
import math
import re

STOPWORDS = ["the", "a", "an", "of", "to", "in", "and", "is", "for", "if",
             "return", "self", "def", "none", "not"]

def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z_]+", text.lower()) if t not in STOPWORDS]

def score(query: str, chunks: list[str]) -> list[tuple[float, int]]:
    terms = tokenize(query)
    docs = [tokenize(c) for c in chunks]
    avg = sum(len(d) for d in docs) / len(docs)
    results = []
    for i, doc in enumerate(docs):
        s = 0.0
        for t in terms:
            df = sum(1 for d in docs if t in d)       # document frequency
            tf = doc.count(t)
            idf = math.log(1 + (len(docs) - df + 0.5) / (df + 0.5))
            s += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(doc) / avg))
        results.append((s, i))
    return sorted(results, reverse=True)[:10]
```

One query took **32 seconds**. The profile:

```console
         6803160 function calls (6803009 primitive calls) in 32.222 seconds

   Ordered by: internal time

   ncalls  tottime  percall  cumtime  percall filename:lineno(function)
  6669930   31.795    0.000   31.795    0.000 score_slow.py:24(<genexpr>)
    16726    0.273    0.000   32.068    0.002 {built-in method builtins.sum}
     3346    0.039    0.000    0.039    0.000 {method 'findall' of 're.Pattern' objects}
     3346    0.039    0.000    0.080    0.000 score_slow.py:6(tokenize)
```

How to read it: `tottime` is time spent in the function itself; `cumtime` includes the functions it called; `ncalls` is how many times it ran. Sort by `tottime` to find hot spots, by `cumtime` to find which high-level operation is expensive.

Here the answer is unambiguous: 31.8 of 32.2 seconds were in one generator expression on line 24, the document-frequency count, called 6.7 million times. It recomputes the same number, for each query term, *for every document*, scanning every document each time: quadratic work. Tokenizing, which you might have guessed was the slow part, took 0.08 s.

The fix is to compute each term's document frequency once, and to use the right data structures (a `Counter` per document for term counts, a `frozenset` for stopwords):

```python
import math
import re
from collections import Counter

STOPWORDS = frozenset(["the", "a", "an", "of", "to", "in", "and", "is", "for", "if",
                       "return", "self", "def", "none", "not"])
TOKEN = re.compile(r"[a-z_]+")

def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOPWORDS]

def score(query: str, chunks: list[str]) -> list[tuple[float, int]]:
    terms = tokenize(query)
    docs = [Counter(tokenize(c)) for c in chunks]            # term -> count, per document
    lengths = [sum(d.values()) for d in docs]
    avg = sum(lengths) / len(docs)
    df = {t: sum(1 for d in docs if t in d) for t in set(terms)}    # once per term
    idf = {t: math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5)) for t in df}
    results = []
    for i, doc in enumerate(docs):
        s = 0.0
        for t in terms:
            if tf := doc[t]:
                s += idf[t] * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * lengths[i] / avg))
        results.append((s, i))
    return sorted(results, reverse=True)[:10]
```

The same top ten results, in **0.075 seconds**: over 400 times faster. The new profile is led by `re.findall`, which is now the right thing to be slowest. In a real index (chapter 7), the document frequencies and per-document counts are computed once at indexing time, not per query, which removes most of what's left.

This is the typical shape of a Python performance problem. It's rarely "Python is slow". It's an algorithm doing far more work than it needs to, often hidden inside an innocent-looking expression, and a profiler finds it in one run.

### Profiling in production

`cProfile` slows the program down a lot and needs to start with it. For a running process (a slow server, a stuck batch job), use a **sampling profiler**, which periodically records each thread's stack from outside the process with negligible overhead. **py-spy** is the common choice: `py-spy top --pid 12345` shows a live view, and `py-spy record -o profile.svg --pid 12345` produces a flame graph. For `asyncio` programs, combine it with `python -m asyncio ps` (A.7), since a sampling profiler sees where the loop is *running*, not where tasks are *waiting*.

## Data structure costs

Most performance problems that aren't algorithmic are data-structure choices. The costs that matter:

| Operation | `list` | `deque` | `set` / `dict` |
|---|---|---|---|
| `x in container` | O(n): scans | O(n) | O(1): hashes |
| append / pop at the end | O(1) | O(1) | n/a |
| insert / pop at the front | O(n): shifts everything | O(1) | n/a |
| index `c[i]` | O(1) | O(n) in the middle | n/a (`dict` by key: O(1)) |

Measured with 10,000 items and a 100,000-item queue:

```console
1,000 lookups in a list:      29.086 ms
1,000 lookups in a set:        0.019 ms
drain 100,000 with list.pop(0): 568.015 ms
drain 100,000 with deque.popleft: 1.538 ms
```

That's 1,500 times faster for membership and 370 times faster for a queue, by changing the container. The patterns to recognize:

- **`if x in some_list` inside a loop** is a hidden nested loop. Build a set first.
- **A list used as a queue** (`pop(0)`, `insert(0, x)`) is quadratic. Use `collections.deque`, or `heapq` for a priority queue.
- **Repeated searches for the best item** (`max` inside a loop) can often become a heap: `heapq.nlargest(k, items, key=...)` is O(n log k).
- **Counting and grouping**: `collections.Counter` and `defaultdict(list)` are faster and clearer than hand-written dict code.
- **Sorted data with range queries**: the `bisect` module does binary search on a sorted list.

## Move loops out of Python: vectorizing

Each operation in a Python loop pays interpreter overhead: dispatching bytecode, boxing numbers as objects, checking types. For numeric work over large arrays, that overhead dominates, and the fix is to express the loop as one operation on whole arrays, which runs in compiled code. That's **vectorizing**, and NumPy is the standard tool.

Retrieval with embeddings (chapter 7) is a typical case: score a query vector against every stored vector by cosine similarity and keep the top ten. With 100,000 vectors of 256 dimensions:

```python
import math

def top_k_python(query: list[float], vecs: list[list[float]], k: int = 10) -> list[int]:
    qn = math.sqrt(sum(x * x for x in query))
    scores = []
    for i, v in enumerate(vecs):
        dot = sum(a * b for a, b in zip(query, v))
        scores.append((dot / (qn * math.sqrt(sum(x * x for x in v))), i))
    return [i for _, i in sorted(scores, reverse=True)[:k]]
```

```python
import numpy as np
import numpy.typing as npt

def normalize_rows(vecs: list[list[float]]) -> npt.NDArray[np.float32]:
    m = np.array(vecs, dtype=np.float32)
    return m / np.linalg.norm(m, axis=1, keepdims=True)       # done once, at indexing time

def top_k_numpy(query: npt.NDArray[np.float32], m: npt.NDArray[np.float32], k: int = 10) -> list[int]:
    q = query / np.linalg.norm(query)
    scores = m @ q                                   # all 100,000 dot products in one call
    idx = np.argpartition(scores, -k)[-k:]           # the top k, unordered: O(n)
    top: list[int] = idx[np.argsort(scores[idx])[::-1]].tolist()
    return top
```

```console
pure Python: 0.94 s per query
NumPy:       1.9 ms per query      (same top ten)
```

About 500 times faster. Three things contributed: the matrix-vector product runs in optimized, multi-core linear-algebra code; the vectors were normalized once instead of on every query; and `argpartition` finds the top ten without sorting all 100,000 scores. Memory improved too: the vectors take 102 MB as a `float32` array, against about 835 MB as Python lists of floats (measured with `tracemalloc` on a 10,000-vector sample), because each Python float is a separate 24-byte object plus an 8-byte pointer.

The vectorizing mindset: when you see a Python loop over numbers, ask whether it's one array operation (`@`, `sum(axis=...)`, comparisons producing boolean masks, `np.where`). Beyond NumPy, the same idea appears as **polars** or **pandas** for tables (express the computation as column operations, not row loops) and as **Numba**, which compiles numeric Python functions to machine code.

At larger scales, don't write this yourself: a vector index (FAISS, or a database with vector search) does approximate nearest-neighbor search in sublinear time.

## Memory

Memory problems show up as a process killed by the operating system, a container restarted for exceeding its limit, or a slow, swapping machine. **`tracemalloc`** (standard library) records where every allocation came from, and tells you which lines hold the most memory:

```python
import tracemalloc

tracemalloc.start()
# ... build the index ...
snapshot = tracemalloc.take_snapshot()
for stat in snapshot.statistics("lineno")[:3]:
    print(stat)
```

On the scorer above, after tokenizing every chunk:

```console
score_fast.py:10: size=9567 KiB, count=205864, average=48 B
.../collections/__init__.py:712: size=5504 KiB, count=3336, average=1690 B
score_slow.py:13: size=4782 KiB, count=3346, average=1464 B
```

Line 10 (the token lists) holds 9.6 MB in 206,000 small objects; the `Counter`s hold 5.5 MB; the chunk text 4.8 MB. Two snapshots can also be compared (`snapshot2.compare_to(snapshot1, "lineno")`) to find what grew between them, which is how to find a leak in a long-running server: take a snapshot, run a thousand requests, take another, and look at the top of the difference.

The common fixes, all covered earlier in this appendix:

- **Stream instead of loading** (A.3): generators turn memory proportional to the data into memory proportional to one item.
- **Smaller objects** (A.4): `__slots__` for objects created by the million; tuples or arrays instead of dicts for fixed records.
- **Compact numeric storage**: a NumPy array, or the standard library's `array` module, instead of lists of floats.
- **Bounded caches**: `lru_cache(maxsize=...)`, never an unbounded dict that grows with traffic (A.2).
- **Watch for references that keep things alive**: a global list of "recent requests", exception tracebacks stored for later (they reference every frame's locals), closures capturing large objects.

## Startup time

For a CLI like `tern`, the time before anything happens matters. `python -X importtime` reports how long each import takes:

```console
$ python -X importtime -c "import anthropic" 2>&1 | sort -t'|' -k2 -n | tail -2
import time:      2165 |     504741 |   anthropic.types
import time:      1249 |     692835 | anthropic
```

The middle column is cumulative microseconds: importing the SDK took 0.69 s on that run (less on later runs, once files are in the OS cache). If a CLI's `--help` or a fast subcommand doesn't need the SDK, import it inside the function that does, so the common path doesn't pay for it. Python 3.15 is adding explicit lazy imports for exactly this; until then, a function-level import is the tool.

## Faster Python itself

Recent CPython releases have each made pure-Python code faster, through a specializing interpreter that adapts bytecode to the types it sees. 3.13 and 3.14 also include an experimental just-in-time compiler, off by default. The practical advice is simple: use a current Python version, and don't contort code for micro-optimizations (caching attribute lookups in locals, avoiding function calls) that the interpreter increasingly does for you. Readable code on a current interpreter usually beats clever code on an old one.

When pure Python genuinely isn't fast enough after the algorithm and data structures are right, the options, in order of effort:

1. **Use a library that already does it in compiled code**: NumPy, polars, `re`, `hashlib`, a C-backed parser.
2. **Parallelize** the CPU-bound part (A.8).
3. **Compile the hot function**: Numba for numeric code, Cython or mypyc for typed Python.
4. **Write the hot part in Rust** with PyO3 and maturin, which is how many of the fastest Python tools (Ruff, uv, polars, pydantic-core) are built. The companion book in this series, *Systems from First Principles in Rust*, covers the Rust side.

## Takeaways

- In AI systems, model calls usually dominate. Measure before optimizing anything else.
- Profile with `cProfile` (or py-spy in production); the slow part is rarely where you'd guess, and is usually an algorithm doing redundant work.
- Choose data structures by their costs: sets for membership, `deque` for queues, heaps for top-k.
- Vectorize numeric loops with NumPy, and precompute what doesn't change per query.
- Find memory problems with `tracemalloc` snapshots; fix them by streaming, smaller objects and bounded caches.
- Defer heavy imports in CLIs. Keep Python current, and drop to compiled code only after the algorithm is right.

**Next:** [A.10 Projects, tooling and testing](a10-projects-tooling-and-testing.md).
