# A.1 The Data Model: How Python Objects Work

The rest of Appendix A covers what this book uses. This page and the nine after it go further, from intermediate Python to what a professional Python engineer is expected to know. They follow the order in which the ideas build on each other:

| Page | What it covers |
|---|---|
| A.1 The data model (this page) | names and references, mutability, copying, equality and hashing, special methods, container protocols |
| [A.2 Functions in depth](a2-functions-in-depth.md) | parameters, scope, closures, decorators, `functools` |
| [A.3 Iterators and generators](a3-iterators-and-generators.md) | the iteration protocol, laziness, generator pipelines, `itertools` |
| [A.4 Classes in depth](a4-classes-in-depth.md) | properties, inheritance and the MRO, ABCs, `__slots__`, dataclasses, enums, descriptors, metaclasses |
| [A.5 Advanced typing](a5-advanced-typing.md) | variance, `ParamSpec`, overloads, `TypeIs`, `Self`, `Annotated`, discriminated unions |
| [A.6 Errors and resources](a6-errors-and-resources.md) | exception design, chaining, groups, `ExitStack`, object lifetime, shutdown |
| [A.7 `asyncio` in depth](a7-asyncio-in-depth.md) | how the event loop works, `contextvars`, queues, cancellation semantics, bridging threads |
| [A.8 Parallelism](a8-parallelism.md) | processes, subinterpreters and free threading, measured |
| [A.9 Performance](a9-performance.md) | measuring, profiling, memory, data structure costs, vectorizing |
| [A.10 Projects, tooling and testing](a10-projects-tooling-and-testing.md) | packaging, `pyproject.toml`, linting, pytest in depth, property-based tests |

Every sample type-checks under `mypy --strict`, and every output shown was produced by running the code on Python 3.14.

Python's **data model** is the set of rules for how objects behave: what a variable is, what `==` and `is` mean, what makes an object usable in a `for` loop, a `with` block or a `set`. Most surprising Python behavior is one of these rules applied consistently. Learn the rules and the surprises stop.

## Names are references

A Python variable isn't a box that holds a value. It's a **name bound to an object**. Assignment binds a name; it never copies:

```python
a = [1, 2]
b = a              # b is a second name for the same list
b.append(3)
print(a)           # [1, 2, 3]
```

There's one list and two names for it. This matters everywhere the book passes a conversation history around. The agent loop in chapter 9 appends to `messages`; if another part of the program kept a reference to that list "for later", it sees every append too.

Two operations look similar and are completely different:

- **Rebinding** a name (`x = ...`) points the name at a different object. Nothing else that referred to the old object notices.
- **Mutating** an object (`x.append(...)`, `x[0] = ...`, `x.field = ...`) changes the object itself. Every name bound to it sees the change.

Function arguments follow the same rule. Python passes references to objects, so a function can mutate an argument the caller still holds, but rebinding the parameter inside the function changes nothing for the caller:

```python
def add_system_note(messages: list[dict[str, str]]) -> None:
    messages.append({"role": "user", "content": "Be brief."})   # the caller sees this

def reset(messages: list[dict[str, str]]) -> None:
    messages = []                                                 # the caller doesn't
```

A function that mutates its arguments should say so in its name or docstring. Most of the book's functions don't: they build a new request from the history instead of editing it, which is also what keeps prompt caching working (chapter 11).

## Mutable and immutable objects

Some types can't be changed after they're created: `int`, `float`, `str`, `bytes`, `tuple`, `frozenset`, and frozen dataclasses. Others can: `list`, `dict`, `set`, and most classes you write. Immutable objects are safe to share, between functions, threads and tasks, because nobody can change them under you.

"Immutable" is shallow. A tuple can't be changed, but the objects inside it can:

```python
t = (1, [2])
try:
    t[1] += [3]
except TypeError as e:
    print(e)        # 'tuple' object does not support item assignment
print(t)            # (1, [2, 3])
```

That one is a famous puzzle: the statement raised *and* changed the list. `t[1] += [3]` extends the list in place, which succeeds, then tries to store the result back into the tuple, which fails. The data model explains it exactly; it's still a good reason to keep mutable objects out of tuples you think of as fixed.

### The mutable default argument

Default values are evaluated **once**, when the `def` statement runs, not on every call. A mutable default is shared by every call that uses it:

```python
def add_tag(tag: str, tags: list[str] = []) -> list[str]:   # bug
    tags.append(tag)
    return tags

print(add_tag("a"), add_tag("b"))    # ['a', 'b'] ['a', 'b']
```

Both calls appended to the same list. The fix is a `None` default and a fresh object inside:

```python
def add_tag(tag: str, tags: list[str] | None = None) -> list[str]:
    tags = [] if tags is None else tags
    tags.append(tag)
    return tags
```

Dataclasses guard against this for you: `items: list[str] = []` in a dataclass is an error, and `field(default_factory=list)` is the fix (A.4). Linters flag the function version (rule `B006` in Ruff, A.10).

### Copying

When you do want a copy, say how deep:

```python
import copy

msgs = [{"content": ["hi"]}]
shallow = copy.copy(msgs)          # a new outer list, the same dicts inside
deep = copy.deepcopy(msgs)         # new everything, all the way down
msgs[0]["content"].append("there")
print(shallow[0]["content"], deep[0]["content"])    # ['hi', 'there'] ['hi']
```

A shallow copy (`copy.copy`, `list(x)`, `x[:]`, `dict(x)`, `x.copy()`) duplicates the container and shares the contents. A deep copy duplicates the contents recursively. Deep copies are slower and occasionally surprising (they copy everything reachable, including large objects you didn't mean to), so the better habit is to build new data instead of copying and then editing.

The same sharing produces the classic grid bug:

```python
grid = [[0] * 3] * 2       # two references to ONE inner list
grid[0][0] = 1
print(grid)                # [[1, 0, 0], [1, 0, 0]]
grid = [[0] * 3 for _ in range(2)]   # two separate lists
```

## Identity and equality

`==` asks whether two objects have equal *values*, by calling `__eq__`. `is` asks whether they're the *same object*. Use `is` only for singletons: `None`, `True`, `False`, and sentinel objects you create yourself. For everything else, `is` gives answers that depend on implementation details:

```python
a = [1, 2, 3]
print(a == [1, 2, 3], a is [1, 2, 3])        # True False

x, y = 256, int("256")
print(x is y)                                # True: CPython caches small ints
x, y = 257, int("257")
print(x is y)                                # False
```

CPython keeps one copy of each integer from -5 to 256, so `is` happens to work for small numbers and fails for larger ones. Code that compares numbers or strings with `is` works in testing and breaks in production.

A **sentinel** is a unique object that means "no value was given", for cases where `None` is a legitimate value:

```python
_MISSING = object()

def get_setting(name: str, default: object = _MISSING) -> object:
    settings: dict[str, object] = {"timeout": None}
    if name in settings:
        return settings[name]
    if default is _MISSING:          # `is` is right here: identity is the point
        raise KeyError(name)
    return default
```

## Special methods: the protocol behind the syntax

Every piece of Python syntax is a call to a method with a double-underscore name, a **special method** (or "dunder" method). `len(x)` calls `x.__len__()`, `x[i]` calls `x.__getitem__(i)`, `a + b` calls `a.__add__(b)`, `for item in x` calls `x.__iter__()`, `with x:` calls `x.__enter__()` and `x.__exit__(...)`. Define the method and your object supports the syntax.

You never call these methods directly. You define them, and Python calls them.

### `__repr__`: what you see when debugging

The default representation is useless:

```python
class Money:
    def __init__(self, cents: int) -> None:
        self.cents = cents

print(Money(5))      # <__main__.Money object at 0x106561940>
```

Define `__repr__` for every class you'll ever see in a log, a traceback or a debugger. The convention is to return something that looks like the expression that would recreate the object, `Money(cents=5)`. `__str__` is the friendlier form `print` and `str()` use; it falls back to `__repr__` if you don't define it, and most classes only need `__repr__`. Dataclasses write it for you.

### `__eq__` and `__hash__`

By default, `==` falls back to `is`: two distinct objects are never equal, however alike they are. So `Money(5) == Money(5)` is `False`, and a set happily holds two of them.

Defining `__eq__` fixes equality, and has a side effect: Python sets `__hash__` to `None`, which makes instances unusable as dictionary keys or set members.

```python
class Money:
    def __init__(self, cents: int) -> None:
        self.cents = cents
    def __eq__(self, other: object) -> bool:
        return isinstance(other, Money) and other.cents == self.cents

try:
    {Money(1)}
except TypeError as e:
    print(e)        # cannot use 'Money' as a set element (unhashable type: 'Money')
```

That's deliberate, and it protects a rule dictionaries depend on: **objects that compare equal must have equal hashes**, and an object's hash must never change while it's in a dict or set. A mutable object with value-based equality can't promise that: change a field and its hash changes, and the dict can no longer find it. So Python makes you choose. If the object is immutable, define `__hash__` from the same fields `__eq__` uses. If it's mutable, leave it unhashable.

In practice, `@dataclass(frozen=True)` makes that choice for you, generating `__eq__`, `__hash__` and `__repr__` from the fields. It's the right default for value types: usage records, cache keys, configuration.

### Operators: adding up token usage

Arithmetic operators are special methods too. Here's a usage record you can add, so that the usage of a whole agent run is the sum of its calls:

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens,
                     self.output_tokens + other.output_tokens)

    def __radd__(self, other: int) -> Usage:
        if other == 0:              # sum() starts from 0
            return self
        return NotImplemented

calls = [Usage(1200, 300), Usage(1500, 410), Usage(900, 120)]
print(sum(calls))                   # Usage(input_tokens=3600, output_tokens=830)
```

Two details show how operator dispatch works:

- **`sum` starts at `0`**, so its first step is `0 + Usage(...)`. `int.__add__` doesn't know about `Usage` and returns `NotImplemented`, so Python tries the *reflected* method on the right operand, `Usage.__radd__(0)`. That's why `__radd__` exists. (`sum(calls, Usage())` avoids the question by starting from a `Usage`.)
- **`NotImplemented` isn't an error.** It's a value that means "I don't handle this combination; try the other operand". Only if both sides return it does Python raise `TypeError`. Raising an exception yourself would stop Python from trying the other side.

The comparison operators work the same way (`__lt__`, `__le__` and so on). `@dataclass(order=True)` generates them from the fields in order, and `functools.total_ordering` fills in the rest from `__eq__` and `__lt__`.

### Truthiness

`if x:` calls `x.__bool__()`, or `len(x) != 0` if there's no `__bool__`, or treats the object as true if it has neither. So empty containers, `0`, `0.0`, `""` and `None` are false, and `[0]` is true:

```python
print(bool([]), bool(""), bool(0), bool(None), bool([0]))   # False False False False True
```

That's convenient and occasionally a bug. `if response_text:` treats an empty answer the same as no answer at all; `if timeout:` treats a timeout of `0` the same as no timeout. When `None` means "missing", test for it explicitly: `if timeout is not None:`.

### Callable objects

An object with a `__call__` method can be called like a function. It's how you make a function that carries configuration or state, without a closure:

```python
import re

class Redactor:
    def __init__(self, patterns: list[str]) -> None:
        self._compiled = [re.compile(p) for p in patterns]    # compiled once

    def __call__(self, text: str) -> str:
        for pattern in self._compiled:
            text = pattern.sub("[REDACTED]", text)
        return text

redact = Redactor([r"sk-[A-Za-z0-9_-]{16,}", r"\b\d{3}-\d{2}-\d{4}\b"])
print(redact("key sk-abcdefghijklmnop1234 ok"))     # key [REDACTED] ok
```

Anything expecting a `Callable[[str], str]` accepts `redact`. Chapter 20 redacts trace attributes this way.

## Container protocols

To make your own collection, implement the special methods for the operations it should support:

| Operation | Method |
|---|---|
| `len(x)` | `__len__` |
| `x[i]`, `x[a:b]` | `__getitem__` |
| `x[i] = v`, `del x[i]` | `__setitem__`, `__delitem__` |
| `for item in x` | `__iter__` (or `__getitem__` with 0, 1, 2, …) |
| `item in x` | `__contains__` (or a scan using `__iter__`) |
| `reversed(x)` | `__reversed__` (or `__len__` + `__getitem__`) |

Writing all of them by hand is tedious and easy to get subtly wrong. The **abstract base classes** in `collections.abc` do most of it for you: inherit from one, implement its few abstract methods, and it supplies the rest as *mixin methods*. A conversation transcript that behaves like a read-only sequence:

```python
from collections.abc import Sequence
from dataclasses import dataclass
from typing import overload

@dataclass(frozen=True)
class Turn:
    role: str
    text: str

class Transcript(Sequence[Turn]):
    def __init__(self, turns: list[Turn] | None = None) -> None:
        self._turns = list(turns or [])        # our own copy

    @overload
    def __getitem__(self, i: int) -> Turn: ...
    @overload
    def __getitem__(self, i: slice) -> Transcript: ...
    def __getitem__(self, i: int | slice) -> Turn | Transcript:
        if isinstance(i, slice):
            return Transcript(self._turns[i])
        return self._turns[i]

    def __len__(self) -> int:
        return len(self._turns)

    def __repr__(self) -> str:
        return f"Transcript({len(self)} turns)"

    def append(self, turn: Turn) -> None:
        self._turns.append(turn)
```

Two abstract methods, `__getitem__` and `__len__`, and `Sequence` supplies `__iter__`, `__contains__`, `__reversed__`, `index` and `count`:

<!-- check: with 15 -->
```python
t = Transcript([Turn("user", "fix the test"), Turn("assistant", "reading tests/")])
t.append(Turn("user", "thanks"))
print(t, t[-1].text, t[:2])            # Transcript(3 turns) thanks Transcript(2 turns)
print(Turn("user", "thanks") in t)     # True
print([turn.role for turn in reversed(t)])   # ['user', 'assistant', 'user']
print(bool(Transcript()))              # False: no __bool__, so len() == 0 decides
```

The `@overload` declarations tell the type checker that an integer index returns a `Turn` and a slice returns a `Transcript`, so `t[-1].text` type-checks. A.5 covers overloads.

The same pattern works for the other ABCs: `Mapping` (implement `__getitem__`, `__iter__`, `__len__` and get `keys`, `items`, `get`, `==` and `in`), `MutableMapping`, `Set`, `MutableSequence`. For a dict that only needs a small change in behavior, inheriting from `collections.UserDict` or wrapping a dict is safer than inheriting from `dict` itself, whose C methods don't call your overrides (`dict.update` won't call your `__setitem__`).

## Attribute access

`obj.name` looks in the instance's `__dict__`, then in its class and the classes it inherits from. If nothing is found, Python calls `__getattr__(name)` if the class defines one. That makes `__getattr__` a hook for *missing* attributes, useful for proxies and wrappers:

```python
from typing import Any

class Logged:
    """Wraps any object and logs each method call made through it."""
    def __init__(self, target: object) -> None:
        self._target = target

    def __getattr__(self, name: str) -> Any:
        print(f"accessing {name}")
        return getattr(self._target, name)

items = Logged([3, 1, 2])
print(items.count(1))          # accessing count / 1
```

Use it sparingly: a type checker can't see through `__getattr__`, so everything that comes out of it is `Any`, unchecked. `getattr(obj, "name", default)`, `hasattr` and `setattr` are the functional forms, for attribute names you only know at run time. A.4 covers properties and descriptors, the machinery behind computed attributes.

## Object lifetime, briefly

CPython frees an object when nothing refers to it anymore. Each object counts its references; when the count drops to zero, the object is destroyed immediately. A separate **cycle collector** runs occasionally to free groups of objects that refer only to each other, which counting alone can't detect.

Two consequences:

- `del x` removes the *name* `x`, not the object. The object goes away only when its last reference does.
- You can't rely on *when* an object is destroyed, and so can't rely on `__del__` for cleanup: objects in a cycle wait for the collector, other Python implementations don't count references at all, and an exception traceback can keep a whole call stack's worth of objects alive. Release resources explicitly, with `with` and `try`/`finally`. A.6 covers this.

## Takeaways

- Assignment binds names; it never copies. Know whether a function mutates its arguments, and prefer building new data to mutating shared data.
- Use `is` only for `None`, booleans and sentinels.
- Never use a mutable default argument.
- Every piece of syntax is a special method. Equal objects must have equal hashes, which is why only immutable value types should be hashable. `@dataclass(frozen=True)` gets this right for you.
- Build collections from `collections.abc`: implement the abstract methods and inherit the rest.

**Next:** [A.2 Functions in depth](a2-functions-in-depth.md).
