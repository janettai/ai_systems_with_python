# A.2 Functions in Depth

Functions in Python are objects. You can store them in lists, pass them as arguments, return them from other functions, and attach attributes to them. Most of the advanced function features follow from that one fact: closures are functions that remember variables, and decorators are functions that take a function and return a replacement. This page covers parameters, scope, closures, decorators and the `functools` module, which together account for a large share of what separates intermediate Python from professional Python.

## Parameters

A full function signature has up to five kinds of parameter, in this order:

```python
def request(
    url: str,                      # positional-or-keyword
    /,
    method: str = "GET",           # positional-or-keyword, with a default
    *args: str,                    # any extra positional arguments, as a tuple
    timeout: float = 10.0,         # keyword-only: after * or *args
    **headers: str,                # any extra keyword arguments, as a dict
) -> None: ...
```

Everything before `/` is **positional-only**: callers can't pass it by name. Everything after `*` (or `*args`) is **keyword-only**: callers must pass it by name.

Both exist for API design. Keyword-only parameters make call sites readable and safe to extend: `create(model, max_tokens=2000, stream=True)` can't be misread, and you can add a parameter later without breaking callers who passed earlier ones by position. The book's functions put every option after `*` for this reason. Positional-only parameters let you rename a parameter later without breaking anyone, because nobody could have used its name:

<!-- check: skip -->
```python
def div(a: int, b: int, /) -> float:
    return a / b

div(1, 2)          # fine
div(a=1, b=2)      # TypeError: div() got some positional-only arguments
                   # passed as keyword arguments: 'a, b'
```

(The type checker reports that second call before it runs.) Many built-ins are positional-only, which is why `len(obj=x)` doesn't work.

`*` and `**` also work at the call site, to spread a sequence into positional arguments and a mapping into keyword arguments:

```python
from typing import TypedDict

def create(*, model: str, max_tokens: int, stream: bool = False) -> None: ...

class Defaults(TypedDict):
    model: str
    max_tokens: int

defaults: Defaults = {"model": "claude-opus-5-5", "max_tokens": 2000}
create(**defaults, stream=True)     # each key becomes a keyword argument
```

The SDK's request methods are keyword-only, and the book builds requests as dicts (chapter 5's `call(request)`) and spreads them with `**`. The `TypedDict` matters: with a plain `dict[str, object]`, the type checker can't know which key holds which type, and reports that spreading it might pass an `object` where `create` wants a `str` or an `int`. A `TypedDict` tells it exactly. A.5 shows the other direction: typing a function's own `**kwargs` precisely with `Unpack`.

## Scope

When a function reads a name, Python looks for it in four places, in order: the **L**ocal scope (the function's own variables), any **E**nclosing functions, the module's **G**lobal scope, and the **B**uilt-ins. This is the LEGB rule.

One rule decides which scope a name belongs to, and it's decided when the function is compiled, not when it runs: **if a function assigns to a name anywhere in its body, the name is local throughout that function.** That explains this error:

<!-- check: skip -->
```python
x = 10

def f() -> None:
    print(x)       # UnboundLocalError: cannot access local variable 'x'
    x = 5          # ...because this assignment makes x local to f
```

The assignment on the second line makes `x` local for the whole function, so the first line reads a local variable that hasn't been assigned yet. It doesn't fall back to the global.

To assign to a variable in an outer scope, declare it: `global x` for module level, `nonlocal x` for an enclosing function. Needing `global` is usually a sign the state belongs in an object or a parameter instead.

## Closures

A function defined inside another can use the outer function's variables, and keeps them alive after the outer function returns. The inner function plus the variables it captured is a **closure**:

```python
from collections.abc import Callable

def make_counter() -> Callable[[], int]:
    count = 0
    def increment() -> int:
        nonlocal count              # assign to the enclosing variable
        count += 1
        return count
    return increment

counter = make_counter()
counter(); counter()
print(counter())                    # 3
```

Each call to `make_counter` creates a new `count`, so two counters are independent. Closures are a lightweight alternative to a class with one method; the `__call__` class from A.1 is the heavier alternative when there's more state.

### Late binding

A closure captures the *variable*, not its value at the time. It reads the variable when it runs. In a loop, that's a trap:

```python
callbacks: list[Callable[[], int]] = [lambda: i for i in range(3)]
print([f() for f in callbacks])         # [2, 2, 2]
```

All three lambdas refer to the same `i`, which is 2 by the time any of them runs. To capture the current value, bind it as a default argument, which is evaluated when the function is created:

<!-- check: skip -->
```python
callbacks = [lambda i=i: i for i in range(3)]
print([f() for f in callbacks])         # [0, 1, 2]
```

or use `functools.partial`, below. You'll meet this when registering a handler per tool in a loop: every handler ends up calling the last tool.

## Decorators

A **decorator** is a function that takes a function and returns a function. The `@` syntax is shorthand:

<!-- check: skip -->
```python
@timed
def fetch(url: str) -> str: ...

# means exactly:
def fetch(url: str) -> str: ...
fetch = timed(fetch)
```

The returned function usually wraps the original: it does something before and after calling it. Here's a decorator that times each call, written so that the type checker still knows the wrapped function's exact signature:

```python
import functools
import time
from collections.abc import Callable

def timed[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        start = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            print(f"{fn.__name__}: {time.perf_counter() - start:.3f} s")
    return wrapper
```

Three details are worth knowing:

- **`**P` is a `ParamSpec`**: it stands for the wrapped function's entire parameter list, and `R` for its return type. `Callable[P, R]` in and out means the decorated function has exactly the original's signature, so the checker still catches wrong arguments to `fetch`. Without it, you'd write `Callable[..., Any]` and lose all checking at every call site. A.5 covers `ParamSpec` in more depth.
- **`functools.wraps`** copies the original's name, docstring, module and annotations onto the wrapper, and sets `wrapper.__wrapped__` to the original. Without it, every decorated function is called `wrapper` in tracebacks, logs and documentation.
- **`try`/`finally`** makes the timing print even when the call raises. A decorator should be transparent to exceptions unless handling them is its job.

### Decorators with arguments

`@retry(attempts=3)` calls `retry(attempts=3)` first, and *that* returns the decorator. So a configurable decorator is three nested functions: the configuration, the decorator, and the wrapper. Here's a retry decorator with exponential backoff and full jitter, chapter 5's policy in reusable form:

```python
import functools
import random
import time
from collections.abc import Callable

def retry[**P, R](
    attempts: int = 3, base: float = 0.5
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorator(fn: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            for attempt in range(attempts):
                try:
                    return fn(*args, **kwargs)
                except ConnectionError as e:
                    if attempt == attempts - 1:
                        raise                       # out of attempts: let it propagate
                    delay = random.uniform(0, base * 2.0**attempt)
                    print(f"{fn.__name__}: {e}; retrying in {delay:.3f}s")
                    time.sleep(delay)
            raise AssertionError("unreachable")
        return wrapper
    return decorator

@retry(attempts=3, base=0.01)
def fetch(url: str, *, timeout: float = 10.0) -> str:
    """Fetch a URL."""
    return f"body of {url}"     # stands in for a real request
```

Run against a stand-in `fetch` that fails twice and then succeeds:

```console
fetch: connection reset; retrying in 0.001s
fetch: connection reset; retrying in 0.017s
body of https://example.com
```

and the wrapped function still looks like itself: `fetch.__name__` is `'fetch'`, `fetch.__doc__` is `'Fetch a URL.'`, and `fetch.__wrapped__` is the undecorated original, which is handy in tests.

The `raise AssertionError("unreachable")` at the end is for the type checker: it can't prove the loop always returns or raises, and without that line it reports a missing return. That's typical of Python typing: a line that exists to state an invariant the checker can't infer.

In production, the SDK already retries API calls (chapter 5), so a retry decorator belongs on *your* calls: a tool's HTTP request, a sandbox start.

### Decorators that register

Not every decorator wraps. Some record the function somewhere and return it unchanged. That's how a tool registry can collect functions by name:

```python
from collections.abc import Callable

TOOL_FUNCTIONS: dict[str, Callable[..., str]] = {}

def tool[F: Callable[..., str]](fn: F) -> F:
    TOOL_FUNCTIONS[fn.__name__] = fn
    return fn                       # unchanged: the decorator only registers it

@tool
def read_file(path: str) -> str:
    return open(path).read()
```

Flask routes, pytest fixtures and FastAPI endpoints (chapter 18) all work this way. The bound `F: Callable[..., str]` keeps the function's exact type for the checker while requiring it to return a `str`.

### Stacking and order

Decorators apply bottom-up: the one nearest the `def` wraps first.

<!-- check: with 9 10 -->
```python
@timed               # outermost: times everything, including the retries
@retry(attempts=3)   # innermost: retries the bare function
def fetch(url: str) -> str:
    return f"body of {url}"
```

Swap them and you time each attempt separately instead. When stacking, ask what each decorator should see.

### Decorating methods

A decorator on a method receives the plain function, with `self` as its first argument, and `P.args` includes `self`, so the decorators above work on methods unchanged. One decorator doesn't: `functools.lru_cache` on a method caches on `self` as part of the key, which keeps every instance alive as long as the cache does. Use `functools.cached_property` for a per-instance computed attribute, or a cache stored on the instance.

## `functools`

The standard library's toolbox for working with functions.

### `cache` and `lru_cache`

Memoization: remember results by arguments, so repeated calls return instantly. `lru_cache(maxsize=N)` keeps the N most recently used; `cache` keeps everything.

```python
import functools

@functools.lru_cache(maxsize=1024)
def count_tokens(text: str) -> int:
    time.sleep(0.01)                     # stands in for a slow tokenizer
    return len(text.split())

for _ in range(100):
    count_tokens("the same prompt prefix")
print(count_tokens.cache_info())
```

```console
CacheInfo(hits=99, misses=1, maxsize=1024, currsize=1)
```

A hundred calls took 0.012 s instead of a second. The rules: arguments must be hashable (A.1), the function must be pure (same arguments, same answer, no side effects you rely on), and an unbounded `cache` on a function called with ever-new arguments is a memory leak. Never cache a model call this way: it isn't pure, and the cache would silently return a stale answer forever. Chapter 19 covers response caching properly.

### `partial`

`partial(f, *args, **kwargs)` returns a new callable with some arguments filled in:

```python
from functools import partial

def run_tool(name: str, args: dict[str, object], *, timeout: float) -> str:
    return f"{name}({args}) within {timeout}s"

quick = partial(run_tool, timeout=5.0)
print(quick("bash", {"command": "ls"}))      # bash({'command': 'ls'}) within 5.0s

handlers = {name: partial(run_tool, name, timeout=30.0) for name in ["read", "bash"]}
```

That last line is the fix for late binding in a loop: `partial` captures `name`'s value when it's created. It's also how to hand a function with extra arguments to something that calls it with fewer, such as `loop.run_in_executor` or `asyncio.to_thread`.

### `singledispatch`

A function that chooses an implementation by the type of its first argument:

```python
from functools import singledispatch

@singledispatch
def render(block: object) -> str:
    raise TypeError(f"can't render {type(block).__name__}")

@render.register
def _(block: str) -> str:
    return block

@render.register
def _(block: list) -> str:                       # type: ignore[type-arg]
    return "\n".join(render(b) for b in block)

@render.register
def _(block: dict) -> str:                       # type: ignore[type-arg]
    return f"[{block['type']}]"

print(repr(render(["hello", {"type": "image"}, ["nested"]])))   # 'hello\n[image]\nnested'
```

`register` reads the dispatch type from the annotation. (Dispatch works on the class, so `list[str]` can't be used there, hence the bare `list` and the type-checker comments.) Use it when the types come from outside and you can't add a method to them; for your own classes, an ordinary method is simpler. In most of this book, `match` on a discriminating field does this job (A.5).

### And the rest

- **`functools.reduce(f, items, initial)`** folds a sequence into one value. A loop is usually clearer; `sum`, `max`, `any` and `all` cover most uses.
- **`operator.itemgetter("calls")`** and **`operator.attrgetter("name")`** are fast, readable key functions: `sorted(rows, key=itemgetter("calls"))`.
- **`functools.total_ordering`** fills in comparison methods (A.1).
- **`functools.cached_property`** computes an attribute on first access and stores it on the instance (A.4).

## Lambdas

`lambda args: expression` is an anonymous function limited to one expression. It's for short key functions and callbacks: `sorted(chunks, key=lambda c: c.score)`. Anything longer, or anything you'd want in a traceback with a name, should be a `def`. Assigning a lambda to a name (`f = lambda x: ...`) gets you nothing a `def` doesn't, and loses the name.

## Takeaways

- Make options keyword-only (`*`). Use positional-only (`/`) for parameters whose names aren't part of the API.
- Any assignment in a function makes that name local for the whole function.
- Closures capture variables, not values. In a loop, bind the value with a default argument or `partial`.
- Type decorators with `ParamSpec` so wrapped functions keep their signatures, and always use `functools.wraps`.
- Cache only pure functions with hashable arguments, and bound the cache.

**Next:** [A.3 Iterators and generators](a3-iterators-and-generators.md).
