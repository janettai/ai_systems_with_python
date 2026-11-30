# A.6 Errors and Resources

An agent harness spends much of its code on things going wrong: a tool fails, the model times out, a sandbox won't start, the user presses Ctrl-C, the process receives `SIGTERM` during a deploy. Getting this right is mostly about two disciplines: designing exceptions so callers can tell failures apart and act on them, and making sure every resource is released however the code exits. This page covers both: exception hierarchies, chaining, notes, groups, the rules of `finally`, `ExitStack`, object finalization, warnings, and shutting down cleanly.

## How exceptions work

An exception unwinds the call stack until something catches it. At each frame it passes through, `finally` blocks and `with` exits run. If nothing catches it, the interpreter prints a traceback and exits.

All exceptions derive from `BaseException`. Almost all derive from its subclass `Exception`; the few that don't are the ones that mean "stop", not "something failed":

```text
BaseException
├── BaseExceptionGroup
├── GeneratorExit            closing a generator (A.3)
├── KeyboardInterrupt        Ctrl-C
├── SystemExit               sys.exit()
├── asyncio.CancelledError   task cancellation (A.7)
└── Exception                everything else: errors
```

That layout is why `except Exception:` is the widest catch you should normally write: it catches errors, and lets Ctrl-C, `sys.exit()` and cancellation through. A bare `except:` (or `except BaseException:`) catches those too, which leaves a program that can't be interrupted, a task that can't be cancelled, and a `sys.exit()` that doesn't exit. If you catch `BaseException` to clean up, re-raise it.

## Designing exceptions

### Catch narrowly, as close to the cause as you can act

A `try` block should cover the statement that can fail and catch the exceptions you can do something about:

```python
from pathlib import Path

def read_config(path: Path) -> str:
    try:
        return path.read_text()
    except FileNotFoundError:
        return ""                    # a missing config is fine: use defaults
    # PermissionError, IsADirectoryError, ...: not handled here, so they propagate
```

The opposite, a big `try` around a whole function with `except Exception: log and continue`, turns bugs into silent wrong behavior. A `KeyError` from a typo in your code gets handled exactly like the network error you meant to tolerate.

Python style favors **EAFP** ("easier to ask forgiveness than permission": try it and handle the failure) over **LBYL** ("look before you leap": check first). For files and other shared resources, EAFP isn't just style: checking `path.exists()` and then opening it is a race, because the file can change between the check and the use. Chapter 15's path checks in the sandbox are written to avoid exactly that gap.

### A hierarchy for your package

A library or application should define its own exceptions, arranged so callers can catch at the level of detail they need:

```python
class TernError(Exception):
    """Base class: catch this to handle anything tern raises on purpose."""

class ConfigError(TernError):
    """Invalid configuration. Not retryable: fix the config."""

class ToolFailed(TernError):
    """A tool ran and failed. The message is shown to the model."""
    def __init__(self, tool: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.retryable = retryable

class BudgetExceeded(TernError):
    def __init__(self, spent_usd: float, limit_usd: float) -> None:
        super().__init__(f"spent ${spent_usd:.2f} of ${limit_usd:.2f}")
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd
```

The design rules:

- **One base class per package**, so callers can write `except TernError` to handle every *intended* failure while letting bugs (`TypeError`, `KeyError`) propagate as bugs.
- **One subclass per way the caller should react**, not one per place that raises. `ConfigError` (stop and tell the user), `ToolFailed` (report it to the model and continue), `BudgetExceeded` (end the run and record why) need different handling; two different config problems don't.
- **Data in attributes, not just the message.** Code shouldn't parse `str(e)` to find the tool name or whether to retry. `retryable` as an attribute is what a retry loop checks.
- **Pass a message to `super().__init__`**, so `str(e)` and tracebacks are useful.

Chapter 9's `ToolError` and chapter 13's budget checks follow this shape. The SDK does the same: `anthropic.APIError` is its base, with `RateLimitError`, `OverloadedError` and the rest beneath it (chapter 5).

## Chaining: keep the cause

When you catch a low-level exception and raise a higher-level one, chain them with `raise ... from`:

```python
import json

class ConfigError(Exception): ...

def load_settings(text: str) -> dict[str, object]:
    try:
        settings: dict[str, object] = json.loads(text)
        return settings
    except json.JSONDecodeError as e:
        raise ConfigError("tern.toml: invalid settings") from e
```

The traceback then shows both, with the original first:

```console
json.decoder.JSONDecodeError: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  ...
    raise ConfigError("tern.toml: invalid settings") from e
ConfigError: tern.toml: invalid settings
```

The caller gets a meaningful exception type to catch, and whoever debugs it still sees the root cause. The original is kept in `e.__cause__`.

Without `from e`, Python still records the original (as `__context__`), but the traceback says `During handling of the above exception, another exception occurred`, which reads as a *second bug in the error handler*. Use `from e` to say "this is a translation"; use `from None` to hide the original deliberately, when it's an implementation detail that would only confuse.

### Notes: add context on the way up

Sometimes the exception type is right and it just needs more context. `add_note` attaches extra lines, printed after the message:

```python
e = ValueError("tool input invalid")
e.add_note("tool: edit_file")
e.add_note("hint: 'old' must occur exactly once")
raise e
```

```console
Traceback (most recent call last):
  ...
ValueError: tool input invalid
tool: edit_file
hint: 'old' must occur exactly once
```

A common pattern is catching, annotating and re-raising: `except Exception as e: e.add_note(f"while running case {case.id}"); raise`. The eval runner in chapter 8 can do this so a failure deep inside a grader says which case it was grading.

## Exception groups

Concurrent code can have several failures at once. When three sub-agents run in a `TaskGroup` and two fail, both errors matter. Python represents this as an **`ExceptionGroup`**: an exception holding a list of exceptions, which can themselves be groups. `except*` handles a group by type, running each clause for the matching *part* of the group:

```python
eg = ExceptionGroup("2 sub-agents failed", [
    TimeoutError("search timed out"),
    ValueError("bad plan"),
    TimeoutError("tests timed out"),
])
try:
    raise eg
except* TimeoutError as group:
    print("timeouts:", [str(e) for e in group.exceptions])   # ['search timed out', 'tests timed out']
except* ValueError as group:
    print("values:", [str(e) for e in group.exceptions])     # ['bad plan']
```

Unlike `except`, *several* `except*` clauses can run for one group, each receiving a group of just its matching exceptions. Anything unmatched is re-raised as a smaller group. Uncaught, a group prints as a tree:

```console
  + Exception Group Traceback (most recent call last):
  |   ...
  | ExceptionGroup: 2 sub-agents failed (3 sub-exceptions)
  +-+---------------- 1 ----------------
    | TimeoutError: search timed out
    +---------------- 2 ----------------
    | ValueError: bad plan
    +---------------- 3 ----------------
    | TimeoutError: tests timed out
    +------------------------------------
```

`eg.split(TimeoutError)` divides a group into matching and non-matching parts, and `eg.subgroup(...)` keeps only the matching part, for code that inspects groups without `except*`.

You'll mostly meet groups from `asyncio.TaskGroup` (main page, A.7). The rule to remember: code that calls something using a task group may receive an `ExceptionGroup` *wrapping* the exception you expected, so `except TimeoutError` won't match it. Either handle it with `except*`, or have the function that owns the task group translate the group into one exception that its callers understand.

## `finally`, and what not to put in it

`finally` runs however the `try` block exits: normally, by `return`, by `break`, or by an exception. That's what makes it the place for cleanup.

It's not the place for control flow. A `return` (or `break` or `continue`) inside `finally` silently discards any exception in flight:

```python
def f() -> int:
    try:
        raise ValueError("lost")
    finally:
        return 1             # the ValueError vanishes

print(f())                   # 1
```

That's such a common accidental bug that Python 3.14 warns about it at compile time (`SyntaxWarning: 'return' in a 'finally' block`, PEP 765). Keep `finally` to cleanup that can't fail, or that handles its own failures.

The same concern applies to exceptions *raised* during cleanup: if cleanup raises while another exception is propagating, the new one replaces it (with the original as its `__context__`). When cleanup can fail, catch and log inside it, so the original error isn't masked.

## Releasing resources

A **resource** is anything that must be released: an open file, a socket, a lock, a subprocess, a container, a temporary directory, a database transaction. The main page covered `with` and `@contextmanager`. Two more tools handle the harder cases.

### `ExitStack`: a dynamic number of resources

`with a, b, c:` works when you know the resources when you write the code. When you don't (one sandbox per sub-agent, one file per input), `contextlib.ExitStack` collects context managers at run time and exits them all, in reverse order, when its own block ends:

```python
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

@contextmanager
def resource(name: str, fail: bool = False) -> Iterator[str]:
    if fail:
        raise RuntimeError(f"could not open {name}")
    print("open", name)
    try:
        yield name
    finally:
        print("close", name)

try:
    with ExitStack() as stack:
        for name in ["sandbox", "worktree", "log"]:
            stack.enter_context(resource(name, fail=(name == "log")))
except RuntimeError as e:
    print("error:", e)
```

```console
open sandbox
open worktree
close worktree
close sandbox
error: could not open log
```

The third resource failed to open, and the two already opened were closed, newest first, before the error propagated. Getting that right by hand, with nested `try` blocks, is error-prone. `stack.callback(fn, *args)` registers any cleanup function, and `stack.pop_all()` transfers the cleanups to a new stack, for the pattern "acquire everything, and only if it all succeeded, keep it open beyond this block".

`AsyncExitStack` is the async version, with `enter_async_context`. Chapter 15's sandbox setup, which starts a container, creates a worktree and opens a log, is exactly this shape.

### `suppress`, `closing` and friends

`contextlib` has small context managers for common cases:

- **`suppress(FileNotFoundError)`**: ignore one specific exception: `with suppress(FileNotFoundError): path.unlink()`.
- **`closing(obj)`**: call `obj.close()` on exit, for objects with `close()` but no context manager support (A.3 used it for generators).
- **`chdir(path)`**: change directory and change back. Process-wide, so not for concurrent code.
- **`nullcontext(value)`**: a context manager that does nothing, for code that conditionally uses a real one.

### Object lifetime and `weakref.finalize`

A.1 said not to rely on `__del__` for cleanup. Sometimes you still want a *safety net*: if an object owning an external resource (a running container) is dropped without being closed, release the resource anyway. `weakref.finalize` registers a function to run when the object is garbage-collected, or at interpreter exit, whichever comes first, and at most once:

```python
import weakref

class Container:
    def __init__(self, cid: str) -> None:
        self.cid = cid
        self._finalizer = weakref.finalize(self, print, f"removing container {cid}")

    def close(self) -> None:
        self._finalizer()        # runs the cleanup now; later calls do nothing

c = Container("abc")
c.close()                        # removing container abc
c.close()                        # nothing: already finalized
d = Container("def")
del d                            # removing container def: the last reference went away
```

The finalizer must not refer to `self` (here it gets the container ID instead); if it did, it would keep the object alive and never run. Objects in a reference cycle are finalized only when the cycle collector runs, and anything still alive at exit is finalized then: in a test, a container dropped inside a cycle was removed only after `gc.collect()`, and one still referenced at the end of the script was removed during interpreter shutdown.

So: `close()` and `with` are the mechanism; `finalize` is the backstop that turns a leak into a late cleanup. Log when the backstop fires, because it means some code path forgot to close.

## Warnings

Not every problem should stop the program. The `warnings` module reports conditions that callers should know about without raising:

```python
import warnings

def run(max_turns: int | None = None, *, turn_limit: int | None = None) -> None:
    if max_turns is not None:
        warnings.warn("max_turns is deprecated; use turn_limit", DeprecationWarning, stacklevel=2)
        turn_limit = max_turns
```

`stacklevel=2` attributes the warning to the *caller's* line, which is where the fix belongs. By default, each warning is shown once per location, and `DeprecationWarning` is shown only for code in `__main__` (and by test runners). Run tests with warnings turned into errors (`python -W error`, or pytest's `filterwarnings = ["error"]`, A.10) so deprecations in your dependencies are found in CI, not when the next major version removes the feature.

## Shutting down cleanly

A long-running process (chapter 18's server, a batch eval) gets stopped from outside: Ctrl-C sends `SIGINT`, which Python turns into `KeyboardInterrupt`; deploy systems and container runtimes send `SIGTERM`, which by default kills the process immediately, with no `finally` blocks run. Containers left running, half-written results and unrecorded costs follow.

Install a handler that turns `SIGTERM` into an orderly stop:

```python
import signal
import threading

stop = threading.Event()

def on_term(signum: int, frame: object) -> None:
    print("SIGTERM: finishing current step")
    stop.set()

signal.signal(signal.SIGTERM, on_term)

def run_steps() -> None:
    while not stop.is_set():
        ...                  # one step of work: an eval case, a queued job
```

Sending the process `SIGTERM` during a test run printed `SIGTERM: finishing current step`, and the loop exited after its current step, with its `finally` blocks and finalizers running normally. The rules:

- Signal handlers run in the main thread, between bytecodes. Keep them tiny: set a flag or event, and let the main code notice.
- Decide on a **deadline**. Deploy systems send `SIGTERM`, wait (often 10 to 30 seconds), then send `SIGKILL`, which can't be caught. Finish or checkpoint the current step within that window; don't start a 20-minute agent run after being asked to stop.
- In `asyncio` programs, use `loop.add_signal_handler(signal.SIGTERM, callback)` and cancel the main task, so cancellation runs every task's cleanup (A.7). Chapter 18's server shutdown works this way.

## Logging exceptions

When you handle an exception by logging it, log the traceback too:

```python
import logging

log = logging.getLogger("tern")

def run_case(case_id: str) -> None:
    try:
        ...
    except Exception:
        log.exception("case %s failed", case_id)   # message plus the full traceback
        raise
```

`log.exception` (inside an `except` block) records the traceback; `log.error(...)` doesn't, and an error log without a traceback is a mystery to whoever reads it later. Pass values as arguments (`"case %s failed", case_id`) rather than formatting the string first, so log aggregation can group identical messages and the formatting is skipped when the level is disabled.

Log *or* raise, at any one level, not both: if every layer logs and re-raises, one failure appears five times in the logs. Log where the exception is finally handled.

## Takeaways

- Catch narrowly, where you can act. `except Exception`, never bare `except`, and re-raise anything you catch only to clean up.
- Give your package one base exception and a subclass per way of reacting, with data in attributes.
- Chain with `raise ... from e`; add context with `add_note`.
- Expect `ExceptionGroup`s from concurrent code, handle them with `except*`, or translate them at the boundary.
- Never `return` from `finally`. Use `ExitStack` for a dynamic number of resources, and `weakref.finalize` only as a backstop.
- Handle `SIGTERM`: set a flag, finish the current step within the deadline, let cleanup run.

**Next:** [A.7 `asyncio` in depth](a7-asyncio-in-depth.md).
