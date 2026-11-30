# A.4 Classes in Depth

Python classes are simpler than they look: a class is an object holding a namespace of attributes, an instance is an object with its own namespace and a pointer to its class, and attribute lookup walks from one to the other. Everything on this page, from properties to dataclasses to metaclasses, is a variation on that lookup. This page covers how attributes work, inheritance and the method resolution order, abstract base classes, `__slots__`, dataclasses in depth, enums, descriptors, class registration hooks, and when (rarely) to reach for a metaclass.

## Instance and class attributes

An instance stores its attributes in its own namespace (`obj.__dict__`). A class stores its methods and any class-level attributes in its namespace. `obj.name` looks in the instance first, then the class, then the class's bases:

```python
class Agent:
    max_turns = 50                       # class attribute: shared by every instance

    def __init__(self, name: str) -> None:
        self.name = name                 # instance attribute

a, b = Agent("a"), Agent("b")
a.max_turns = 10                         # creates an instance attribute that shadows the class's
print(a.max_turns, b.max_turns, Agent.max_turns)    # 10 50 50
```

Assigning through an instance never changes the class attribute; it creates an instance attribute with the same name. Mutating a class attribute through an instance does change it for everyone, which is the class-level version of the mutable default argument (A.1):

```python
class Bad:
    history: list[str] = []              # one list, shared by every instance

    def record(self, event: str) -> None:
        self.history.append(event)       # mutates the shared list
```

Initialize per-instance state in `__init__`. Use class attributes for constants and for defaults of immutable values.

## Methods, `classmethod` and `staticmethod`

A function defined in a class becomes a method: accessed through an instance, it's **bound**, with the instance passed as `self` automatically. Two decorators change what's passed:

```python
import json
from pathlib import Path
from typing import Self

class Budget:
    def __init__(self, limit_usd: float) -> None:
        self.limit_usd = limit_usd
        self.spent_usd = 0.0

    @classmethod
    def from_file(cls, path: Path) -> Self:          # an alternate constructor
        return cls(json.loads(path.read_text())["limit_usd"])

    @classmethod
    def unlimited(cls) -> Self:
        return cls(float("inf"))

    @staticmethod
    def format_usd(amount: float) -> str:             # no self, no cls: a plain function
        return f"${amount:,.2f}"
```

- A **`classmethod`** receives the class (`cls`) instead of an instance. Its main use is **alternate constructors**: `Budget.from_file(path)`, `Budget.unlimited()`, `datetime.fromtimestamp(...)`. Because it calls `cls(...)`, not `Budget(...)`, a subclass calling `from_file` gets an instance of the subclass, and `Self` tells the type checker so.
- A **`staticmethod`** receives nothing extra. It's a plain function that lives in the class's namespace for organization. Often a module-level function is just as good.

Prefer one simple `__init__` that takes the fields, plus classmethods for each other way of building the object, over an `__init__` with many optional arguments and branches.

## Properties

A **property** looks like an attribute and runs a method:

```python
class Run:
    def __init__(self, limit_usd: float) -> None:
        self.limit_usd = limit_usd
        self._spent_usd = 0.0

    @property
    def spent_usd(self) -> float:            # read like an attribute: run.spent_usd
        return self._spent_usd

    @property
    def remaining_usd(self) -> float:        # computed on each access
        return self.limit_usd - self._spent_usd

    def charge(self, amount: float) -> None:
        if amount < 0:
            raise ValueError("charges can't be negative")
        self._spent_usd += amount
```

`spent_usd` can be read but not assigned (`run.spent_usd = 0` raises `AttributeError`), so the only way to change it is `charge`, which checks its argument. That's the main use of properties: **keeping an invariant** while keeping attribute syntax. A property can also have a setter (`@spent_usd.setter`) that validates assignments.

Python's convention is to start with plain attributes and switch to a property later if you need logic, which is invisible to callers. There's no need for Java-style `get_x()` and `set_x()` methods.

The leading underscore in `_spent_usd` means "internal: not part of the public interface". Nothing enforces it; it's a convention linters and readers respect. (Two leading underscores, `__spent`, trigger *name mangling* to `_Run__spent`, which prevents accidental clashes in subclasses. It isn't privacy, and is rarely needed.)

### `cached_property`

A property computed once and then stored on the instance:

```python
import functools

class Document:
    def __init__(self, text: str) -> None:
        self.text = text

    @functools.cached_property
    def tokens(self) -> list[str]:
        print("tokenizing")
        return self.text.split()

d = Document("a b c")
d.tokens                 # prints "tokenizing"
print(len(d.tokens))     # 3, without tokenizing again
```

The first access computes the value and stores it in the instance's `__dict__` under the same name, where later lookups find it first. It suits expensive values derived from data that doesn't change. If the data can change, the cached value goes stale silently; `del d.tokens` clears it.

## Inheritance and the MRO

A class can inherit from one or more bases. Looking up an attribute searches the class, then its bases, in a fixed order called the **method resolution order** (MRO), which you can inspect:

```python
class Base:
    def __init__(self) -> None:
        print("Base")

class Logging(Base):
    def __init__(self) -> None:
        print("Logging")
        super().__init__()

class Metrics(Base):
    def __init__(self) -> None:
        print("Metrics")
        super().__init__()

class Service(Logging, Metrics):
    def __init__(self) -> None:
        print("Service")
        super().__init__()

print([c.__name__ for c in Service.__mro__])   # ['Service', 'Logging', 'Metrics', 'Base', 'object']
Service()                                      # Service / Logging / Metrics / Base
```

![Diamond inheritance: Service inherits from Logging and Metrics, which both inherit from Base; the MRO line visits each class once, Base last](../diagrams/a4-mro.svg)

The surprise is that `Logging`'s `super().__init__()` called `Metrics`, not `Base`. **`super()` doesn't mean "my parent class". It means "the next class in the MRO of the object's actual type."** For a `Service`, the class after `Logging` is `Metrics`. That's what lets every class in a diamond run exactly once, with `Base` last, after everything that depends on it.

The MRO is computed by an algorithm called **C3 linearization**, which guarantees two things: every class appears before its bases, and the order of bases in each class statement is preserved. If no order satisfies both, Python refuses to create the class.

The practical rules for this **cooperative** inheritance:

- Every class in the hierarchy calls `super().__init__()` (and `super()` for any other method they all implement), even if its parent is `object`.
- Because you don't know which class comes next, pass extra arguments through as keywords: `def __init__(self, *, retries: int, **kwargs: object)` then `super().__init__(**kwargs)`.

### Prefer composition

Inheritance couples a subclass to every implementation detail of its parents. For most designs in this book, **composition** (an object that *has* a sandbox, a client and a policy, passed in to its constructor) is clearer than inheritance (an object that *is* a sandbox). Composition makes the dependencies explicit and lets tests pass fakes, which is how the book structures `tern` (chapters 15, 17, 22).

Inheritance is right for genuine "is a" relationships with a shared interface, for **mixins** (small classes that add one capability, such as a `ReprMixin`, combined through multiple inheritance), and for frameworks that expect it (`Exception` subclasses, `BaseModel` subclasses, `collections.abc` bases).

## Abstract base classes and protocols

An **abstract base class** (ABC) declares methods a subclass must implement, and refuses to be instantiated until it has:

<!-- check: skip -->
```python
import abc

class Sandbox(abc.ABC):
    @abc.abstractmethod
    def run(self, cmd: list[str]) -> str: ...

    def run_all(self, cmds: list[list[str]]) -> list[str]:   # shared, concrete
        return [self.run(c) for c in cmds]

class Unfinished(Sandbox):
    pass

Unfinished()   # TypeError: Can't instantiate abstract class Unfinished
               # without an implementation for abstract method 'run'
```

The type checker reports that line too, before anything runs: `Cannot instantiate abstract class "Unfinished" with abstract attribute "run"`.

The appendix's main page introduced `Protocol`, which describes an interface *structurally*: any class with matching methods satisfies it, without inheriting from anything. When to use which:

- **`Protocol`** when you're describing what *you need* from an argument, especially when the implementations live elsewhere (other teams' code, third-party classes, test fakes). This is the book's default.
- **ABC** when you're providing a *base class* that implementations should inherit from, typically because it supplies shared concrete methods (like `run_all` above) or because you want instantiation to fail early when a method is missing.

A protocol decorated with `@typing.runtime_checkable` can be used with `isinstance`, but the check only confirms that the methods *exist*, not that their signatures match. Don't rely on it for validation.

## `__slots__`

By default, each instance can hold any attributes you assign. A class can instead declare a fixed set with `__slots__`, which stores them in a fixed layout and removes the per-instance `__dict__`:

<!-- check: skip -->
```python
class Hit:
    __slots__ = ("path", "start", "score")

    def __init__(self, path: str, start: int, score: float) -> None:
        self.path, self.start, self.score = path, start, score

h = Hit("src/app.py", 1, 0.5)
h.extra = 1    # mypy reports this line; at run time it's an AttributeError: 'Hit' object has no attribute 'extra'
               # and no __dict__ for setting new attributes
```

Creating a million search results (chapter 7's retrieval can produce that many candidates before ranking), measured with `tracemalloc` on Python 3.14:

```console
plain class:          136 MB
__slots__ class:       96 MB
dataclass:            136 MB
dataclass(slots=True): 96 MB
```

Those totals include the list holding the objects and the integer objects for `start`; the difference, 40 MB, is the saving: about 40 bytes per object. (The gap used to be bigger. Recent CPython versions store a plain instance's attributes inline until something asks for its `__dict__`, which narrowed it.) Slots also catch typos in attribute names, since assigning to an undeclared name fails.

The costs: no adding attributes later, and multiple inheritance gets awkward when more than one base defines non-empty slots. Use slots for small classes you create in large numbers. `@dataclass(slots=True)` writes them for you.

## Dataclasses in depth

The main page used `@dataclass(frozen=True)` for simple value types. The decorator does more:

```python
from dataclasses import dataclass, field

@dataclass(frozen=True, kw_only=True)
class RunConfig:
    model: str = "claude-opus-5-5"
    max_turns: int = 50
    budget_usd: float = 5.0
    tags: tuple[str, ...] = ()
    allowed_tools: list[str] = field(default_factory=lambda: ["read", "edit"])

    def __post_init__(self) -> None:
        if self.budget_usd <= 0:
            raise ValueError(f"budget_usd must be positive, got {self.budget_usd}")
```

- **`kw_only=True`** makes every field keyword-only in the generated `__init__`: `RunConfig(max_turns=20)`, never `RunConfig("claude-opus-5-5", 20)`. For configuration objects with many fields, that's the readable choice, and it lets fields with and without defaults appear in any order.
- **`field(default_factory=...)`** gives each instance a fresh mutable default. A plain `= []` raises an error at class creation, because it would be shared.
- **`__post_init__`** runs after the generated `__init__`. Use it to validate fields or compute derived ones. (In a frozen dataclass, assigning a derived field there needs `object.__setattr__(self, "name", value)`, because normal assignment is blocked.)
- **`frozen=True`** blocks assignment after construction (`FrozenInstanceError: cannot assign to field 'max_turns'`) and, with the default `eq=True`, makes instances hashable.

Working with instances:

<!-- check: with 9 -->
```python
import copy
import dataclasses

c = RunConfig(max_turns=20)
print(copy.replace(c, budget_usd=1.0))
# RunConfig(model='claude-opus-5-5', max_turns=20, budget_usd=1.0, tags=(), allowed_tools=['read', 'edit'])
print(dataclasses.asdict(c)["max_turns"])     # 20: asdict converts recursively to dicts
```

`copy.replace` (Python 3.13+; `dataclasses.replace` before that) makes a modified copy of a frozen instance, and it runs `__post_init__` again, so the copy is validated too. That's how you "change" an immutable configuration.

One caution about `frozen`: it's shallow (A.1). The `allowed_tools` list above can still be mutated in place. For configuration that must not change, use tuples and frozensets for collection fields.

### Dataclass, `NamedTuple`, `TypedDict` or Pydantic?

| | Use for | Validation | Mutability |
|---|---|---|---|
| `@dataclass` | your own objects and value types | only what you write in `__post_init__` | your choice (`frozen`) |
| `NamedTuple` | small records that should also *be* tuples (unpacking, indexing) | none | immutable |
| `TypedDict` | plain dicts with a known shape: JSON, API parameters | none (static only) | mutable dict |
| Pydantic `BaseModel` | data crossing a trust boundary: model output, requests, config files | full, at run time, with coercion | mutable by default; `frozen` available |

The book's rule: Pydantic at the edges, where untrusted data enters; dataclasses inside, where your own code constructs the values.

## Enums

An **enum** is a fixed set of named values:

```python
import enum

class Effort(enum.StrEnum):
    LOW = enum.auto()          # auto() in a StrEnum gives the lowercased name: "low"
    MEDIUM = enum.auto()
    HIGH = enum.auto()

print(Effort.LOW, Effort("high"), isinstance(Effort.LOW, str))  # low high True
print(list(Effort))            # [<Effort.LOW: 'low'>, <Effort.MEDIUM: 'medium'>, <Effort.HIGH: 'high'>]
Effort("extreme")              # ValueError: 'extreme' is not a valid Effort
```

`StrEnum` members *are* strings, so they compare equal to their values (`Effort.MEDIUM == "medium"` is `True`, though `mypy --strict` flags the comparison as a likely mistake) and serialize to JSON without help, which makes them convenient for values sent to an API. `Effort("high")` converts and validates in one step. `IntEnum` is the integer equivalent, and `enum.Flag` supports combinations with `|` (`Permission.READ | Permission.WRITE`).

Enums versus `Literal` (main page): both give exhaustive `match` checking. `Literal["low", "medium", "high"]` is lighter: the values are plain strings, which is easiest for TypedDicts and JSON. An enum is a real class: it can have methods, can be iterated over (`list(Effort)` for a CLI's `--help`), and gives you one place to change a value. Use `Literal` for values that appear only in type hints, and an enum when the program needs to enumerate or attach behavior to the values.

## Descriptors: how properties work

`property`, `classmethod`, `staticmethod`, `cached_property`, `__slots__` and even ordinary methods are all built on one mechanism: the **descriptor protocol**. A descriptor is an object stored as a *class* attribute that defines `__get__` (and optionally `__set__` and `__delete__`). When you access the attribute through an instance, Python calls the descriptor's method instead of returning the descriptor itself.

That lets you write reusable attribute logic. A validated numeric field, shared by any class:

```python
class Positive:
    def __set_name__(self, owner: type, name: str) -> None:
        self.private = "_" + name             # told its own name when the class is created

    def __get__(self, obj: object, objtype: type | None = None) -> float:
        return float(getattr(obj, self.private))

    def __set__(self, obj: object, value: float) -> None:
        if value <= 0:
            raise ValueError(f"{self.private[1:]} must be positive, got {value}")
        setattr(obj, self.private, value)

class Limits:
    timeout = Positive()
    budget = Positive()

    def __init__(self, timeout: float, budget: float) -> None:
        self.timeout = timeout        # goes through Positive.__set__
        self.budget = budget

limits = Limits(30, 5)
limits.budget = -1                    # ValueError: budget must be positive, got -1
```

`__set_name__` is called once, when the `Limits` class is created, telling each `Positive` what it was named, so it can store its value under `_timeout` or `_budget` and write a useful error message.

The ordering rule that makes this work: a descriptor with `__set__` (a *data descriptor*, like `property` and `Positive`) takes priority over the instance's `__dict__`; one with only `__get__` (a *non-data descriptor*, like a method or `cached_property`) doesn't. That's exactly why `cached_property` can store its result in the instance dict and have it found on the next lookup, bypassing the descriptor.

You'll rarely write descriptors in application code. You'll use them constantly: they're how Pydantic fields, SQLAlchemy columns and Django model fields work. Knowing the protocol makes those libraries unsurprising.

## Hooking class creation: `__init_subclass__`

A base class can run code whenever it's subclassed, by defining `__init_subclass__`. It receives the new subclass, plus any keyword arguments given in the class statement. That makes self-registering plugins easy:

<!-- check: drop Tool -->
```python
class Tool:
    registry: dict[str, type[Tool]] = {}
    name: str

    def __init_subclass__(cls, *, name: str, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls.name = name
        Tool.registry[name] = cls

class ReadFile(Tool, name="read_file"):
    ...

class RunTests(Tool, name="run_tests"):
    ...

print(Tool.registry)
# {'read_file': <class 'ReadFile'>, 'run_tests': <class 'RunTests'>}
```

Defining the class registers it, and forgetting `name=` is an error at import time rather than a missing tool at run time. This is the class-level counterpart of A.2's registering decorator; which to use is mostly taste.

## Metaclasses, and why you rarely need one

Classes are objects, so they have a type. The type of a class is its **metaclass**, which by default is `type`:

<!-- check: with 12 -->
```python
print(type(Limits), type(type))      # <class 'type'> <class 'type'>
```

A custom metaclass (a subclass of `type`) controls how classes are created: it can rewrite the class namespace, add methods, or intercept attribute access on the class itself. That's real power, and it's what powered ORMs and Pydantic's older versions.

But almost everything people used metaclasses for now has a simpler tool: `__init_subclass__` for registration and validation of subclasses, `__set_name__` for fields that need their names, class decorators (`@dataclass` is one) for adding generated methods. Metaclasses also conflict: a class can't inherit from two bases with unrelated metaclasses. Reach for one only when you're writing a framework and the simpler hooks genuinely can't do the job.

## Takeaways

- Attribute lookup goes instance, then class, then bases in MRO order. Most class features are variations on that.
- Use classmethods for alternate constructors, and properties to protect invariants without changing call sites.
- `super()` means "next in the MRO", not "my parent". Prefer composition to inheritance.
- Use `Protocol` for what you need, and an ABC for a base class you provide.
- Dataclasses: `kw_only` for configuration, `default_factory` for mutable defaults, `__post_init__` to validate, `copy.replace` to modify frozen instances. Use `slots=True` for objects you create by the million.
- Descriptors are the mechanism behind properties, methods and every ORM-style field. `__init_subclass__` replaces most metaclasses.

**Next:** [A.5 Advanced typing](a5-advanced-typing.md).
