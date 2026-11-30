# A.3 Iterators and Generators

A `for` loop in Python doesn't know about lists. It knows about one small protocol, and anything that follows the protocol can be looped over: lists, files, dictionaries, database cursors, a model's streaming response, and functions you write with `yield`. This page covers that protocol, generators, and the lazy pipelines they make possible. Laziness matters in AI systems because the data is often bigger than you want in memory at once: a repository to index, a corpus to chunk, a log of a million traces to scan for an eval.

## The iteration protocol

Two kinds of object take part:

- An **iterable** is anything you can loop over. It has an `__iter__` method that returns an iterator. Lists, tuples, dicts, sets, strings and files are iterables.
- An **iterator** produces values one at a time. It has a `__next__` method that returns the next value or raises `StopIteration` when there are none left, and an `__iter__` that returns itself.

`for x in items:` is shorthand for:

```python
items = [1, 2, 3]
it = iter(items)                 # calls items.__iter__()
while True:
    try:
        x = next(it)             # calls it.__next__()
    except StopIteration:
        break
    print(x)
```

The distinction matters because **an iterator can be used up**. A list can be looped over any number of times, because each `for` asks it for a fresh iterator. An iterator is its own iterator, so the second loop finds it already exhausted:

```python
nums = [1, 2, 3]
squares = (n * n for n in nums)      # a generator expression: an iterator
print(sum(squares), sum(squares))    # 14 0
```

The second `sum` got nothing and silently returned 0. No error. This is the most common iterator bug: a function that takes an `Iterable`, loops over it once to validate and again to process, works with a list, and silently does nothing the second time when given a generator. If you need two passes, take a `Sequence` (or call `list()` on the argument once), and say so in the type.

## Generators

Writing an iterator class by hand (`__iter__`, `__next__`, keeping track of position in attributes) is tedious. A **generator function** does it for you: any function containing `yield` returns a generator, an iterator whose `__next__` runs the function body until the next `yield`, hands out the yielded value, and pauses there with all its local variables intact.

```python
from collections.abc import Iterator

def countdown(n: int) -> Iterator[int]:
    print("starting")
    while n > 0:
        yield n            # pause here; resume on the next next()
        n -= 1
    print("done")

gen = countdown(3)          # nothing printed yet: the body hasn't started
print(list(gen))            # starting / done / [3, 2, 1]
```

Calling `countdown(3)` runs none of the body. The body runs step by step, as values are asked for. That's laziness: work happens on demand, one item at a time, and the generator holds only its current state, never the whole sequence.

**Generator expressions** are the comprehension form: `(n * n for n in nums)` instead of `[n * n for n in nums]`. When a generator expression is the only argument to a function, the extra parentheses can go: `sum(n * n for n in nums)`.

### What laziness buys: memory

A list holds all its items. A generator holds one frame:

```python
import sys
print(sys.getsizeof([n for n in range(1_000_000)]))    # 8448728
print(sys.getsizeof(n for n in range(1_000_000)))      # 200
```

That's 8.4 MB for the list's array of pointers alone (the integers themselves are extra) against 200 bytes for the generator, whatever the length.

A more realistic test: count the function definitions in every `.py` file of the Python 3.14 standard library (1,059 files, tests included), once by reading all the lines into a list and once lazily, measuring peak memory with `tracemalloc` (A.9):

```python
from collections.abc import Generator, Iterable
from pathlib import Path

def lines_list(root: Path) -> list[str]:
    out: list[str] = []
    for p in sorted(root.rglob("*.py")):
        out.extend(p.read_text(errors="replace").splitlines())
    return out

def lines_lazy(root: Path) -> Generator[str]:
    for p in sorted(root.rglob("*.py")):
        with p.open(errors="replace") as f:
            for line in f:                   # files are lazy iterators over lines
                yield line.rstrip("\n")

def count_defs(lines: Iterable[str]) -> int:
    return sum(1 for line in lines if line.lstrip().startswith("def "))
```

```console
list:      21143 defs, peak 37.5 MB, 0.29 s
generator: 21143 defs, peak  1.4 MB, 0.22 s
```

The same answer, a 27th of the memory, and slightly faster, since nothing builds a 37 MB list only to throw it away. The difference grows with the data: the list version's memory is proportional to the corpus, and the generator's is proportional to the largest file. On a large repository, that's the difference between indexing working and the process being killed.

### Pipelines

Generators compose. Each stage takes an iterable and yields results, so a pipeline is a chain of function calls, and items flow through it one at a time:

<!-- check: with 5 -->
```python
import itertools
from dataclasses import dataclass

@dataclass(frozen=True)
class Chunk:
    path: str
    start: int
    text: str

def files(root: Path, pattern: str = "*.py") -> Iterator[Path]:
    yield from sorted(root.rglob(pattern))

def chunks(paths: Iterable[Path], lines_per_chunk: int = 40) -> Iterator[Chunk]:
    for path in paths:
        lines = path.read_text(errors="replace").splitlines()
        for start in range(0, len(lines), lines_per_chunk):
            text = "\n".join(lines[start:start + lines_per_chunk])
            yield Chunk(str(path), start + 1, text)

def non_trivial(cs: Iterable[Chunk], min_chars: int = 200) -> Iterator[Chunk]:
    return (c for c in cs if len(c.text.strip()) >= min_chars)

def batches(cs: Iterable[Chunk], size: int = 64) -> Iterator[tuple[Chunk, ...]]:
    return itertools.batched(cs, size)

for batch in batches(non_trivial(chunks(files(Path("src"))))):
    ...   # index the batch: compute embeddings or BM25 statistics (chapter 7)
```

That's chapter 7's indexing as a pipeline. Each stage is small and testable on its own (pass it a list in a test), and the whole pipeline holds one file's lines and one batch of chunks at a time, however big the repository.

Two things happen in that code worth naming:

- **`yield from iterable`** yields every item of another iterable. It's a loop (`for x in it: yield x`), and more: when the inner iterable is a generator, `yield from` also passes `send` and `close` through to it and evaluates to the inner generator's return value (below).
- A stage can **return** a generator expression instead of containing `yield`, as `non_trivial` does. The caller can't tell the difference.

### Pipelines are pulled, not pushed

Nothing in a generator pipeline runs until the last stage asks for an item. The `for` loop asks `batches` for a batch; `batches` asks `non_trivial` for 64 chunks; each request travels back up to `files`, which yields one path. This **pull** model has a useful property: stopping early stops everything. Take the first ten chunks with `itertools.islice(pipeline, 10)` and only enough files to produce ten chunks are ever read.

It also has a trap: an exception raised in an early stage surfaces in whichever later stage pulled the item, possibly far from its cause. A traceback will show the full chain of generator frames; read it from the bottom.

## Generators that clean up

A generator can hold resources: an open file, a database cursor, a network stream. When it's exhausted, any `with` block or `finally` clause in it runs normally. When it's *abandoned* halfway, they run only when the generator is closed:

```python
from collections.abc import Generator

def numbers() -> Generator[int, None, str]:
    try:
        yield 1
        yield 2
        return "finished"
    finally:
        print("cleanup")

g = numbers()
print(next(g))     # 1
g.close()          # raises GeneratorExit inside the generator at its yield: prints "cleanup"
```

`close()` raises `GeneratorExit` at the paused `yield`, so `finally` blocks and `with` exits run. If you don't call it, CPython calls it when the generator is garbage-collected, which for an ordinary generator is when its last reference goes away. That's usually soon, but not guaranteed (A.1), and on other Python implementations it can be much later. For generators that hold something important, make the cleanup explicit:

<!-- check: with 5 -->
```python
from contextlib import closing

with closing(lines_lazy(Path("src"))) as lines:
    for line in lines:
        if "TODO" in line:
            break                  # the generator is closed here, and its open file with it
```

This is also why `lines_lazy` is annotated as returning `Generator[str]` rather than `Iterator[str]`: an `Iterator` promises only `__next__`, and the type checker rejects `closing()` on something that might not have a `close` method. Annotate with `Generator` when callers may need `close`, `send` or `throw`; with `Iterator` when they'll only loop.

The same issue is sharper for **async generators** (A.7), where cleanup needs the event loop and can't run from the garbage collector; there, `contextlib.aclosing` is the rule, not the precaution.

### Generator return values and `send`

The full type of a generator is `Generator[Yield, Send, Return]`: what it yields, what can be sent into it, and what it returns. Most generators only yield, and `Iterator[Yield]` is the simpler annotation for them.

A generator's `return value` ends iteration; the value travels inside the `StopIteration`, and `yield from` evaluates to it:

<!-- check: with 7 -->
```python
def outer() -> Generator[int, None, None]:
    result = yield from numbers()
    print("inner returned", result)

print(list(outer()))        # cleanup / inner returned finished / [1, 2]
```

`gen.send(value)` resumes the generator and makes the paused `yield` *expression* evaluate to `value`. That turns a generator into a coroutine that consumes values as well as producing them:

<!-- check: with 7 -->
```python
def running_mean() -> Generator[float, float, None]:
    total, count = 0.0, 0
    value = yield 0.0                 # the first next() runs to here
    while True:
        total += value
        count += 1
        value = yield total / count

m = running_mean()
next(m)                                # "prime" it: run to the first yield
print(m.send(10), m.send(20), m.send(60))   # 10.0 15.0 30.0
```

You'll rarely write `send`-based generators today; this was how Python did coroutines before `async`/`await`, and `asyncio` was originally built on exactly this mechanism. A.7 builds a tiny event loop from generators to show how `await` works underneath.

## `itertools`

The standard library's tools for working with iterators. They're all lazy, written in C, and worth knowing by name:

```python
import itertools

list(itertools.batched(range(7), 3))          # [(0, 1, 2), (3, 4, 5), (6,)]
list(itertools.pairwise([1, 4, 9, 16]))       # [(1, 4), (4, 9), (9, 16)]
list(itertools.accumulate([1200, 1500, 900])) # [1200, 2700, 3600]: running totals
list(itertools.islice(itertools.count(1), 5)) # [1, 2, 3, 4, 5]: slice any iterator
list(itertools.chain.from_iterable([[1, 2], [3], []]))   # [1, 2, 3]: flatten one level
```

- **`batched(items, n)`** groups into tuples of `n`, the last one possibly shorter. Pass `strict=True` to raise `ValueError` instead when the last batch is incomplete. It's how you send work to a batch API (chapter 19) or an embedding endpoint in fixed-size groups.
- **`pairwise`** gives consecutive pairs: the gaps between timestamps, the change between versions.
- **`accumulate`** gives running totals, or running anything with a function argument (`accumulate(costs, max)`).
- **`islice`** slices an iterator without materializing it, and works on infinite ones such as `count()`.
- **`chain`** joins iterables end to end; `chain.from_iterable` flattens an iterable of iterables.
- **`takewhile` / `dropwhile`** stop or start at the first item failing a test.
- **`product`, `permutations`, `combinations`** generate combinations lazily; `product(models, prompts, seeds)` is an eval grid (chapter 8) without nested loops.
- **`tee(it, n)`** splits one iterator into `n` independent ones, buffering whatever one has read and another hasn't. If one runs far ahead, the buffer holds everything in between: usually `list()` is simpler.

### `groupby` groups runs, not values

`groupby` groups *consecutive* items with the same key. Unsorted input gives one group per run:

<!-- check: with 11 -->
```python
events = [("read", 1), ("read", 2), ("bash", 3), ("read", 4)]
print([(k, len(list(g))) for k, g in itertools.groupby(events, key=lambda e: e[0])])
# [('read', 2), ('bash', 1), ('read', 1)]
print([(k, len(list(g))) for k, g in itertools.groupby(sorted(events), key=lambda e: e[0])])
# [('bash', 1), ('read', 3)]
```

That's useful for collapsing runs (consecutive tool calls of the same kind in a transcript) and a bug when you wanted totals: sort first, or use `collections.Counter` or a `defaultdict(list)`, which don't need sorted input. Each group is also an iterator that's invalidated when you advance to the next group, so consume it (here with `list`) before moving on.

## Comprehensions

List, dict and set comprehensions build a collection from an iterable in one expression:

```python
tools = ["read", "edit", "bash"]
lengths = {name: len(name) for name in tools}        # dict
initials = {name[0] for name in tools}               # set
flat = [c for word in tools for c in word]           # nested: outer loop first
```

Two rules keep them readable. Nest at most two loops; beyond that, write the loops. And use them to build collections, not for side effects: `[print(x) for x in items]` builds a list of `None`s you throw away; write a `for` loop.

A comprehension has its own scope, so its loop variable doesn't leak:

```python
x = "outer"
print([x for x in "ab"], x)          # ['a', 'b'] outer
```

The walrus operator (`:=`) assigns inside an expression, which lets a comprehension filter on a computed value without computing it twice:

```python
def score(path: str) -> float: return len(path) / 10

ranked = [(p, s) for p in ["a.py", "long_name.py"] if (s := score(p)) > 0.5]
```

## Writing an iterator class

Sometimes an iterator needs methods besides `__next__`, or needs to be restartable. Then write the protocol by hand, keeping the *iterable* (which can make many iterators) separate from the *iterator* (which is used once):

```python
class Pages:
    """An iterable over a paginated API: each `for` starts again from page one."""
    def __init__(self, fetch: Callable[[str | None], tuple[list[str], str | None]]) -> None:
        self._fetch = fetch

    def __iter__(self) -> Iterator[str]:
        cursor: str | None = None
        while True:
            items, cursor = self._fetch(cursor)
            yield from items
            if cursor is None:
                return
```

The trick is that `__iter__` itself is a generator function, so each `for` loop over a `Pages` gets a fresh generator with its own cursor. This is how the SDK's paginated list methods behave: you iterate over all results, and pages are fetched as you go.

## Takeaways

- Iterables can be looped over many times; iterators only once. A second pass over a used iterator silently yields nothing.
- Generators are lazy. They turn memory proportional to the data into memory proportional to one item, and let you stop early for free.
- Build data processing as a pipeline of small generator stages.
- A generator abandoned halfway cleans up only when closed. Close it explicitly (`closing`, `aclosing`) when it holds resources.
- Learn `itertools`, and remember that `groupby` groups runs.

**Next:** [A.4 Classes in depth](a4-classes-in-depth.md).
