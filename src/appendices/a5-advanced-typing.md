# A.5 Advanced Typing

The main page of this appendix covered the typing you need to read the book: annotations, unions, narrowing, `Literal`, dataclasses, `TypedDict`, `Protocol`, simple generics and Pydantic. This page covers what you need to *design* typed code: why some types that look compatible aren't, how to type decorators and functions whose return type depends on their arguments, how to write your own narrowing functions, how to make illegal states unrepresentable, and how annotations behave at run time. Every type-checker message quoted below is real `mypy --strict` output.

## Variance: why `list[TextBlock]` isn't a `list[Block]`

Suppose `TextBlock` is a subclass of `Block`. Should a `list[TextBlock]` be accepted where a `list[Block]` is expected? It seems obvious, and it would be a hole in the type system:

<!-- check: skip -->
```python
class Block: ...
class TextBlock(Block): ...
class ImageBlock(Block): ...

def add_image(blocks: list[Block]) -> None:
    blocks.append(ImageBlock())          # fine for a list[Block]

texts: list[TextBlock] = [TextBlock()]
add_image(texts)                         # now texts contains an ImageBlock
```

```console
error: Argument 1 to "add_image" has incompatible type "list[TextBlock]"; expected "list[Block]"  [arg-type]
note: "list" is invariant -- see https://mypy.readthedocs.io/en/stable/common_issues.html#variance
note: Consider using "Sequence" instead, which is covariant
```

If the call were allowed, `texts` would hold an `ImageBlock` while its type still claimed every item was a `TextBlock`. Because a list can be written to, a `list[TextBlock]` can't safely stand in for a `list[Block]`. That's **variance**, and there are three kinds:

- **Invariant** (`list`, `dict`, `set`): `C[Sub]` and `C[Base]` are unrelated. Mutable containers must be invariant, for the reason above.
- **Covariant** (`Sequence`, `Mapping` values, `Iterable`, `tuple`, frozen containers): `C[Sub]` is a `C[Base]`. Safe for read-only types, since you can only take items out, and a `TextBlock` taken out is a valid `Block`.
- **Contravariant** (the argument types of `Callable`): the relationship flips. A function that accepts any `Block` can be used where a function accepting `TextBlock` is expected, but not the reverse.

The practical rule follows from the checker's own suggestion: **accept the most abstract, read-only type you can.** A function that only reads should take `Sequence[Block]` or `Iterable[Block]`, and then it accepts a `list[TextBlock]`, a `tuple[ImageBlock, ...]` or anything else that fits. Return concrete types (`list[Block]`), so callers can do anything a list allows.

For your own generic classes, the `class Box[T]` syntax infers variance from how `T` is used: if `T` only appears in return types and read-only attributes, `Box` is covariant; if it appears in a method's parameters, invariant. Making a generic class immutable is often what makes it usable.

## Type parameters: bounds, constraints and defaults

A plain type parameter `T` can be anything. Often you need to restrict it:

```python
from collections.abc import Hashable

def dedupe[T: Hashable](items: list[T]) -> list[T]:        # bound: T must be Hashable
    return list(dict.fromkeys(items))

def longest[T: (str, bytes)](a: T, b: T) -> T:             # constrained: exactly str or bytes
    return a if len(a) >= len(b) else b
```

- A **bound** (`T: Hashable`) means "any subtype of this". Inside the function you can use everything `Hashable` provides, and the result keeps the caller's exact type: `dedupe(["a"])` returns `list[str]`.
- A **constraint** (`T: (str, bytes)`) means "exactly one of these", and the arguments must agree. `longest("ab", b"c")` is an error (`Value of type variable "T" of "longest" cannot be "Sequence[object]"`), because no single choice of `T` fits both. That's how you express "two strings or two byte strings, but not mixed".

Since Python 3.13, type parameters can have **defaults**, used when a caller doesn't specify: `class Page[T = str]` makes a bare `Page` mean `Page[str]`.

## Typing callables

`Callable[[int, str], bool]` describes a function taking an `int` and a `str` and returning a `bool`. It can't express keyword arguments, defaults or overloads. When you need those, describe the call with a **callback protocol**: a `Protocol` with a `__call__` method.

```python
from typing import Protocol

class Approver(Protocol):
    def __call__(self, tool: str, args: dict[str, object], *, timeout: float = ...) -> bool: ...

def ask_human(tool: str, args: dict[str, object], *, timeout: float = 300.0) -> bool:
    return False

approver: Approver = ask_human       # matches: same parameters, including the keyword-only one
```

### `ParamSpec` and `Concatenate`

A.2 used `ParamSpec` (`**P`) to write decorators that keep the wrapped function's signature. **`Concatenate`** goes one step further: it describes a function whose parameters are some fixed ones *plus* `P`. That lets a decorator add or remove parameters and still be checked. Here, a decorator that supplies a client as the first argument, so callers don't pass it:

```python
import functools
from collections.abc import Callable
from typing import Concatenate

class Client: ...

def with_client[**P, R](fn: Callable[Concatenate[Client, P], R]) -> Callable[P, R]:
    client = Client()
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        return fn(client, *args, **kwargs)
    return wrapper

@with_client
def summarize(client: Client, path: str, *, words: int = 100) -> str:
    return path

reveal_type(summarize)       # def (path: str, *, words: int =) -> str
summarize("a.py", words=50)  # checked against the remaining parameters
```

`reveal_type` is a special function the type checker understands: it prints the inferred type of its argument as a note. (It also exists at run time, in `typing`, where it prints the run-time type.) Use it whenever you're unsure what the checker thinks; it's the fastest way to debug a typing problem.

## Overloads: return types that depend on arguments

Some functions return different types depending on their arguments. A union return type is accurate but makes every caller check:

<!-- check: skip -->
```python
def get_text(b: TextBlock | ToolUse, default: str | None = None) -> str | None: ...
```

Called with a `TextBlock`, this always returns a `str`, but the checker doesn't know that, so callers must handle `None` anyway. **`@overload`** declares the specific signatures, followed by the one real implementation:

```python
from typing import Literal, overload
from pydantic import BaseModel

class TextBlock(BaseModel):
    type: Literal["text"]
    text: str

class ToolUse(BaseModel):
    type: Literal["tool_use"]
    id: str
    name: str
    input: dict[str, object]

@overload
def get_text(b: TextBlock, default: None = None) -> str: ...
@overload
def get_text(b: ToolUse, default: str) -> str: ...
@overload
def get_text(b: ToolUse, default: None = None) -> None: ...
def get_text(b: TextBlock | ToolUse, default: str | None = None) -> str | None:
    return b.text if isinstance(b, TextBlock) else default

reveal_type(get_text(TextBlock(type="text", text="x")))                    # str
reveal_type(get_text(ToolUse(type="tool_use", id="1", name="n", input={})))  # None
```

The overloads exist only for the checker; at run time, only the last definition exists. The checker verifies that the implementation is compatible with every overload. A.1's `Transcript.__getitem__` used the same technique to return a `Turn` for an integer and a `Transcript` for a slice. The standard library is full of overloads: `open()` returns a text or binary file depending on its `mode` argument, which is a `Literal`.

Overloads are powerful and verbose. Use them for widely called functions where the precision saves many callers a check, not as a default.

## Writing your own narrowing: `TypeIs` and `TypeGuard`

Narrowing works with `isinstance`, `is None`, `==` against literals and `match`. When the check is more complicated, wrap it in a function whose return type tells the checker what a `True` result means:

<!-- check: with 6 -->
```python
from typing import TypeGuard, TypeIs

def is_text_guard(b: TextBlock | ToolUse) -> TypeGuard[TextBlock]:
    return b.type == "text"

def is_text(b: TextBlock | ToolUse) -> TypeIs[TextBlock]:
    return b.type == "text"

def show(b: TextBlock | ToolUse) -> None:
    if is_text_guard(b):
        reveal_type(b)       # TextBlock
    else:
        reveal_type(b)       # TextBlock | ToolUse: TypeGuard says nothing about False
    if is_text(b):
        reveal_type(b)       # TextBlock
    else:
        reveal_type(b)       # ToolUse: TypeIs narrows both branches
```

**`TypeIs`** (Python 3.13+) narrows in both branches, like `isinstance`: if it's `True` the value is a `TextBlock`, and if `False` it's whatever else the union allowed. **`TypeGuard`** narrows only the `True` branch, and can narrow to a type that isn't a subtype of the input, such as `list[object]` to `list[str]`. Prefer `TypeIs`; use `TypeGuard` only for that second case.

Either way, the checker trusts your function completely. A `TypeIs` function that returns `True` for the wrong values makes the checker wrong everywhere it's used, so keep their bodies trivially correct.

## Making illegal states unrepresentable

The strongest use of types is designing data so that invalid combinations can't be constructed at all. A run result written as one class with optional fields:

```python
from dataclasses import dataclass

@dataclass
class RunResult:
    status: str                 # "done", "failed" or "cancelled"
    answer: str | None = None   # only when done
    error: str | None = None    # only when failed
```

allows `RunResult("done", error="boom")` and `RunResult("failed")`: states that mean nothing, and that every reader must defend against. A **discriminated union** gives each state its own type, with only the fields that state has:

```python
from dataclasses import dataclass
from typing import Literal, assert_never

@dataclass(frozen=True)
class Done:
    answer: str
    status: Literal["done"] = "done"

@dataclass(frozen=True)
class Failed:
    error: str
    retryable: bool
    status: Literal["failed"] = "failed"

@dataclass(frozen=True)
class Cancelled:
    by: str
    status: Literal["cancelled"] = "cancelled"

type RunResult = Done | Failed | Cancelled

def report(r: RunResult) -> str:
    match r:
        case Done(answer=a):
            return f"done: {a[:60]}"
        case Failed(error=e, retryable=True):
            return f"failed (will retry): {e}"
        case Failed(error=e):
            return f"failed: {e}"
        case Cancelled(by=who):
            return f"cancelled by {who}"
        case _:
            assert_never(r)
```

Now a `Done` always has an answer and never an error, the `match` is checked for exhaustiveness, and adding a fourth state makes every unhandled `match` an error. The Anthropic SDK's content blocks are designed this way, which is why `block.type == "text"` narrows (main page).

### Discriminated unions at the boundary

Pydantic validates the same design when data arrives from outside. Mark the union with its discriminator field, and validation picks the right model from the tag, with errors that name the problem:

<!-- check: with 6 -->
```python
from typing import Annotated
from pydantic import Field, TypeAdapter, ValidationError

Block = Annotated[TextBlock | ToolUse, Field(discriminator="type")]
blocks = TypeAdapter(list[Block])

parsed = blocks.validate_json(
    '[{"type": "text", "text": "hi"},'
    ' {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a.py"}}]'
)
print([type(b).__name__ for b in parsed])       # ['TextBlock', 'ToolUse']

try:
    blocks.validate_json('[{"type": "tool_use", "id": "t1", "name": "read"}, {"type": "video"}]')
except ValidationError as e:
    print(e)
```

```console
2 validation errors for list[tagged-union[TextBlock,ToolUse]]
0.tool_use.input
  Field required [type=missing, input_value={'type': 'tool_use', 'id': 't1', 'name': 'read'}, input_type=dict]
1
  Input tag 'video' found using 'type' does not match any of the expected tags: 'text', 'tool_use' [type=union_tag_invalid, ...]
```

Without the discriminator, Pydantic would try each model in turn and report every model's errors for every item. With it, the error says exactly which item failed and why. `TypeAdapter` validates any type, not just `BaseModel` subclasses: here a list of a union.

### `NewType`: distinct types for identical data

Run IDs and session IDs are both strings, and passing one where the other belongs is a real bug that strings can't catch. `NewType` makes distinct types with no run-time cost:

<!-- check: skip -->
```python
from typing import NewType

RunId = NewType("RunId", str)
SessionId = NewType("SessionId", str)

def cancel(run: RunId) -> None: ...

cancel(SessionId("sess_1"))
# error: Argument 1 to "cancel" has incompatible type "SessionId"; expected "RunId"  [arg-type]
```

At run time, `RunId("run_1")` is just the string `"run_1"`. Create the values in one place (where IDs are generated or parsed) and the checker tracks them everywhere else.

## `Annotated`: metadata on types

`Annotated[T, x, y]` is the type `T` with extra metadata attached. Type checkers see only `T`; libraries can read the metadata at run time. Pydantic uses it for constraints:

```python
from typing import Annotated
from pydantic import BaseModel, Field, ValidationError

Score = Annotated[float, Field(ge=0, le=1)]          # a reusable constrained type

class Judgement(BaseModel):
    score: Score
    reason: Annotated[str, Field(max_length=500)]

try:
    Judgement(score=1.5, reason="close, but misses the edge case")
except ValidationError as e:
    print(e.errors()[0]["msg"])     # Input should be less than or equal to 1
```

Chapter 8's model-judge output is validated this way. FastAPI (chapter 18) uses `Annotated` for dependency injection and request parameters, and `typer` for CLI options: the same pattern, a normal type for the checker plus instructions for the library.

## `TypedDict` in depth

The main page introduced `TypedDict` for dicts with known keys. A few more features matter for API-shaped data:

<!-- check: skip -->
```python
from typing import NotRequired, ReadOnly, Required, TypedDict, Unpack

class RequestOptions(TypedDict, total=False):      # every key optional by default...
    timeout: float
    max_retries: int
    metadata: ReadOnly[dict[str, str]]              # ...and this one can't be reassigned

class ToolSpec(TypedDict):
    name: str
    input_schema: dict[str, object]
    description: NotRequired[str]                   # optional in a total TypedDict

def send(prompt: str, **options: Unpack[RequestOptions]) -> None: ...

send("hi", timeout=3, retries=2)
# error: Unexpected keyword argument "retries" for "send"; did you mean "max_retries"?  [call-arg]
```

- `total=False` makes keys optional by default; `Required[...]` and `NotRequired[...]` override per key.
- `ReadOnly[...]` (3.13+) forbids assigning that key through this type, which also makes the `TypedDict` usable covariantly.
- **`Unpack[TD]` types `**kwargs`** precisely: each keyword gets its own type, and unknown keywords are errors, with a suggestion. Without it, `**options: object` accepts any keyword at all. This is how to type a wrapper that forwards options to the SDK.

A `TypedDict` is a plain `dict` at run time: no validation, no methods. For untrusted data, validate with Pydantic (`TypeAdapter(ToolSpec)` works on a `TypedDict` too).

## Smaller tools

- **`Self`** (from `typing`) in a method means "the type of the instance this was called on", for methods that return `self` or a new instance of the same class, including subclasses (A.4's alternate constructors).
- **`Final`** marks a name that mustn't be reassigned (`MAX_TURNS: Final = 50`; reassigning it is `Cannot assign to final name "MAX_TURNS"`). **`@final`** on a class forbids subclassing; on a method, overriding.
- **`ClassVar[int]`** marks a class attribute in a class body, so dataclasses don't treat it as a field.
- **`@override`** (3.12+) on a method says "this overrides a base-class method", and the checker reports an error if it doesn't, catching renamed base methods and typos.
- **`Never`** is the type with no values: the return type of a function that always raises, and what `assert_never` expects.
- **`cast(T, value)`** tells the checker to treat a value as `T`, with no run-time check. It's an assertion you're not making; prefer narrowing, and use `cast` only where you know more than the checker can, with a comment saying why.
- **`if TYPE_CHECKING:`** guards imports needed only for annotations, avoiding import cycles and import-time cost. With 3.14's lazy annotations, it's needed less often.

## Annotations at run time

Type checkers read annotations from source. Libraries like Pydantic, FastAPI and dataclasses read them at run time, from the objects. In Python 3.14, annotations are **evaluated lazily** (PEP 649): the annotation expressions are stored as code and evaluated the first time something asks for them. That's why a class can refer to itself or to a class defined later without quotes.

It also means asking for annotations can fail, if a name still isn't defined at that point. The new `annotationlib` module lets you ask in a way that can't fail:

<!-- check: skip -->
```python
import annotationlib

class Node:
    parent: Node | None
    child: Missing                  # never defined anywhere

# Node.__annotations__ raises NameError: name 'Missing' is not defined
print(annotationlib.get_annotations(Node, format=annotationlib.Format.FORWARDREF))
# {'parent': __main__.Node | None, 'child': ForwardRef('Missing', is_class=True, owner=<class '__main__.Node'>)}
print(annotationlib.get_annotations(Node, format=annotationlib.Format.STRING))
# {'parent': 'Node | None', 'child': 'Missing'}
```

`FORWARDREF` evaluates what it can and leaves placeholders for the rest; `STRING` gives the source text. Library authors need these; application code rarely does. One consequence for everyone: under `from __future__ import annotations` (the older way to postpone annotations, which turns them all into strings) some run-time libraries behave differently than under 3.14's native lazy evaluation, so on 3.14, prefer the native behavior and drop the import.

## Running a type checker on a real project

Configure the checker in `pyproject.toml` (A.10), so every developer and CI run use the same settings:

```toml
[tool.mypy]
python_version = "3.14"
strict = true
warn_unreachable = true

[[tool.mypy.overrides]]
module = ["some_untyped_library.*"]
ignore_missing_imports = true
```

`strict = true` turns on every optional check: no untyped functions, no implicit `Any` from missing imports, no unused `# type: ignore` comments, and more. On a new project, start strict and stay there. On an existing untyped codebase, don't turn it all on at once: type the boundaries first (public functions, data models, anything touching external data), enable strict per module with overrides as each is cleaned up, and keep CI from going backwards.

Several checkers exist. **mypy** is the reference implementation, and this book's checker. **Pyright** (and the community fork **basedpyright**) is faster, powers VS Code's Python support, and infers more aggressively. Newer Rust-based checkers are appearing too. They agree on almost everything in this appendix and differ in edge cases and defaults. Pick one for CI, and use the same one in your editor.

When you suppress an error, be specific: `# type: ignore[arg-type]`, not a bare `# type: ignore`, so the suppression doesn't hide a different error later. Strict mode reports suppressions that are no longer needed.

## Takeaways

- Mutable containers are invariant. Accept read-only abstract types (`Sequence`, `Mapping`, `Iterable`) and return concrete ones.
- Use bounds to restrict type parameters while keeping the caller's exact type, and `ParamSpec`/`Concatenate` for decorators.
- `@overload` when a function's return type depends on its arguments and many callers would benefit.
- Write narrowing helpers with `TypeIs`, and keep them obviously correct.
- Model states as discriminated unions with exhaustive `match`; validate them at the boundary with Pydantic's `discriminator`. Use `NewType` for IDs.
- `Unpack[TypedDict]` types `**kwargs`; `Annotated` carries constraints for libraries.
- Configure strict checking in `pyproject.toml` and suppress errors only by specific code.

**Next:** [A.6 Errors and resources](a6-errors-and-resources.md).
