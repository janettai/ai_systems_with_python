# A.10 Projects, Tooling and Testing

Professional Python is as much about the project around the code as the code itself: a layout that packages cleanly, dependencies that install the same way everywhere, a linter and a type checker that catch mistakes before review, and tests that give you the confidence to change things. This page builds that around a small `tern` package: project layout and `pyproject.toml`, dependency management with `uv`, Ruff, mypy, pytest in depth (fixtures, parametrization, monkeypatching, async tests), property-based testing with Hypothesis (which found two real bugs while this page was being written), testing code that calls models, and continuous integration.

Everything shown was run: the project was created with `uv`, and the test, lint and type-check output is real.

## Project layout

`uv init --package tern` creates:

```text
tern/
├── .python-version         # "3.14": the interpreter uv uses for this project
├── pyproject.toml          # metadata, dependencies, tool configuration
├── README.md
└── src/
    └── tern/
        └── __init__.py
```

Add `tests/` next to `src/`, and `uv.lock` appears with the first dependency. This is the **src layout**: the package lives under `src/`, not at the top level. The reason is subtle and important. With the package at the top level, running tests from the project root can import your *source directory* directly, because the current directory is on `sys.path`. Tests then pass even when the installed package is broken: a missing file in the build, a misconfigured package name. With the src layout, the only way to import `tern` is to install it (`uv` installs it in editable mode automatically), so tests exercise what users actually get.

Inside the package, a few conventions:

- **`__init__.py`** marks the directory as a package and defines what `import tern` provides. Keep it small; importing a package runs its `__init__.py`, and a heavy one slows every import (A.9).
- **`__main__.py`** makes `python -m tern` work. It usually just calls `main()`.
- **A `py.typed` marker file** tells type checkers that the package ships type hints, which matters once others depend on it.
- **One module per concept** (`config.py`, `output.py`, `runner.py`), with private helpers prefixed by `_`. Avoid a `utils.py` that becomes a junk drawer.

## `pyproject.toml`

One file holds the project's metadata, its dependencies, how to build it, and the configuration of every tool:

```toml
[project]
name = "tern"
version = "0.1.0"
description = "A coding agent that fixes failing tests"
readme = "README.md"
requires-python = ">=3.14"
dependencies = [
    "anthropic>=2.14,<3",
    "pydantic>=2.12,<3",
]

[project.scripts]
tern = "tern:main"                 # installs a `tern` command that calls tern.main()

[dependency-groups]
dev = ["pytest", "pytest-asyncio", "hypothesis", "ruff", "mypy"]

[build-system]
requires = ["uv_build>=0.13.10,<0.14.0"]
build-backend = "uv_build"
```

- **`[project]`** is standard metadata (PEP 621) that every tool understands. `requires-python` stops installation on interpreters you don't support.
- **`[project.scripts]`** declares command-line entry points. After `uv sync`, `uv run tern` runs `tern.main()`; after `pip install tern`, the `tern` command is on the user's path.
- **`[dependency-groups]`** holds development-only dependencies, which aren't installed for users of the package. `uv add --dev pytest` writes here.
- **`[build-system]`** names the build backend that turns the source into a wheel. `uv build` produced `tern-0.1.0-py3-none-any.whl`, containing the four modules, the metadata, and an `entry_points.txt` for the `tern` command. Hatchling and setuptools are common alternatives; the choice rarely matters for pure-Python packages.

### Version constraints: libraries and applications differ

How tightly to pin depends on what you're building:

- **A library** (installed into other people's environments) should declare *wide* ranges: `anthropic>=2.14,<3`. Tight pins in a library cause conflicts with every other library its users install.
- **An application or service** (deployed as a whole) should be *exactly reproducible*, and that's what the lock file is for. Keep `pyproject.toml` ranges reasonable and let `uv.lock` pin every transitive dependency to an exact version and hash.

`uv lock --upgrade` (or `--upgrade-package anthropic`) moves the lock forward deliberately; run the tests, commit the new lock. Automated tools (Dependabot, Renovate) can open those upgrade pull requests for you. An unpinned deployment, by contrast, can change behavior on any install because a dependency released a new version.

## Linting and formatting with Ruff

**Ruff** is a linter and formatter in one fast tool. It replaces flake8, isort, pyupgrade, Black and dozens of plugins. Configure it in `pyproject.toml`:

```toml
[tool.ruff]
line-length = 100

[tool.ruff.lint]
select = ["E", "F", "W", "I", "B", "UP", "SIM", "ASYNC", "RUF"]
```

The selected rule families: `E`/`W`/`F` are the classic style and correctness checks (unused imports, undefined names); `I` sorts imports; `B` (bugbear) catches likely bugs such as mutable default arguments and loop variables captured by closures (A.1, A.2); `UP` modernizes syntax for your Python version; `SIM` simplifies; `ASYNC` catches blocking calls inside `async` functions (A.7); `RUF` is Ruff's own set.

Run on the example project, it caught an import style issue:

```console
$ uv run ruff check .
I001 [*] Import block is un-sorted or un-formatted
 --> tests/test_output.py:1:1
...
Found 1 error.
[*] 1 fixable with `--fix`.
```

and the formatter found comment spacing to fix. `ruff check --fix` and `ruff format` apply the fixes. Run the formatter on save in your editor, and never discuss formatting in code review again.

## Type checking in the project

A.5 covered `mypy` configuration. Set `strict = true` in `[tool.mypy]` and check both `src` and `tests`:

```console
$ uv run mypy src tests
Success: no issues found in 8 source files
```

Type-checking tests is worth it: tests use your API the way callers do, so they catch signature changes that would break users.

## pytest in depth

The main page introduced pytest with a fake client. Here are the features that make a large test suite manageable.

### Fixtures

A **fixture** is a function that provides something a test needs. A test asks for it by naming it as a parameter, and pytest calls the fixture and passes in the result:

<!-- check: skip -->
```python
# tests/conftest.py: fixtures here are available to every test file
from collections.abc import Iterator
from pathlib import Path

import pytest

@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Path]:
    """A throwaway repository with a config file."""
    (tmp_path / "tern.toml").write_text('model = "claude-sonnet-5-5"\nmax_turns = 10\n')
    yield tmp_path
    # code after yield is teardown: it runs after the test, pass or fail
```

Fixtures can use other fixtures: `repo` uses `tmp_path`, a built-in fixture that provides a fresh temporary directory per test. That's the right way to test file-handling code: never write to the real filesystem or share a directory between tests. Other useful built-ins: `monkeypatch` (below), `capsys` (captured stdout and stderr), `caplog` (captured log records).

A fixture's **scope** controls how often it runs: `function` (the default, once per test), `module`, `session` (once per test run). Use wider scopes for expensive setup, such as starting a container for sandbox tests (chapter 15), and make sure session-scoped fixtures don't leak state between tests.

### Tests that read like specifications

Here's the configuration loader from the example project being tested, using the fixture:

<!-- check: skip -->
```python
from pathlib import Path

import pytest

from tern.config import ConfigError, load_config

def test_reads_file(repo: Path) -> None:
    config = load_config(repo / "tern.toml")
    assert config.model == "claude-sonnet-5-5"
    assert config.max_turns == 10

def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert load_config(tmp_path / "absent.toml").max_turns == 50

def test_env_overrides_budget(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERN_BUDGET_USD", "1.5")
    assert load_config(repo / "tern.toml").budget_usd == 1.5
```

**`monkeypatch`** changes environment variables, attributes and dictionary entries for the duration of one test, and undoes the change afterwards, even if the test fails. Use it for configuration and environment. Avoid using it to replace your own functions deep inside the code under test: if a test needs to swap out a dependency, that dependency should be a parameter (dependency injection, as with the fake client on the main page), which makes the code better as well as more testable.

Plain `assert` is all you need. pytest rewrites assertions to show the values involved when one fails, as the Hypothesis output below shows.

### Parametrize

One test, many cases:

<!-- check: skip -->
```python
@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("budget_usd = 0", "must be positive"),
        ("budget_usd = -3", "must be positive"),
        ('colour = "blue"', "unexpected keyword argument 'colour'"),
    ],
    ids=["zero", "negative", "unknown-key"],
)
def test_rejects_bad_config(tmp_path: Path, contents: str, message: str) -> None:
    path = tmp_path / "tern.toml"
    path.write_text(contents)
    with pytest.raises(ConfigError, match=message):
        load_config(path)
```

Each case is reported as its own test (`test_rejects_bad_config[unknown-key]`), so a failure says exactly which input broke. `pytest.raises(..., match=...)` checks both the exception type and its message (`match` is a regular expression). Adding a case is one line, which is what makes regression tests cheap: every bug you fix becomes a row.

### Async tests

With the `pytest-asyncio` plugin and `asyncio_mode = "auto"`, `async def` tests just work. Here, a test of A.7-style concurrent code, using a fake that records how many calls were in flight at once:

<!-- check: skip -->
```python
import asyncio

from tern.runner import answer_all

class SlowEcho:
    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0

    async def complete(self, prompt: str) -> str:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        return prompt.upper()

async def test_answers_in_order_and_respects_limit() -> None:
    fake = SlowEcho()
    answers = await answer_all(fake, [f"q{i}" for i in range(10)], limit=3)
    assert answers == [f"Q{i}" for i in range(10)]
    assert fake.peak == 3                     # the semaphore held concurrency at 3
```

Concurrency limits, ordering and cancellation are properties you can only trust if a test pins them down, and fakes like this make them testable in milliseconds.

### Configuration and running

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
filterwarnings = ["error"]
markers = ["slow: needs a network or a real model; deselect with -m 'not slow'"]
```

`filterwarnings = ["error"]` turns every warning into a test failure, so deprecations surface immediately (A.6). Custom **markers** label tests: mark the ones that need a network or a real model as `slow`, and run `pytest -m "not slow"` locally and on every push, with the full suite on a schedule.

Day to day: `pytest -x` stops at the first failure, `pytest -k config` runs tests whose names match, `pytest --lf` reruns only the last failures, and `pytest -n auto` (with `pytest-xdist`) runs tests in parallel processes. **Coverage** (`pytest-cov`, `pytest --cov=tern`) reports which lines the tests never ran; use it to find untested code, not as a target, because a covered line isn't a tested behavior.

## Property-based testing with Hypothesis

An example-based test checks the cases you thought of. A **property-based test** states something that should be true for *every* input, and the library generates inputs trying to break it. When it finds a failure, it **shrinks** the input to the simplest one that still fails.

Here's a function every agent harness needs: truncate a long tool output to a character limit, keeping the start and end, with a marker saying how much was cut (chapter 10). A first version:

```python
MARKER = "\n[... {n} characters omitted ...]\n"

def truncate_middle(text: str, limit: int) -> str:
    """Keep the start and end of `text`, so the result is at most `limit` characters."""
    if len(text) <= limit:
        return text
    marker = MARKER.format(n=len(text) - limit)
    keep = limit - len(marker)
    head = keep // 2
    return text[:head] + marker + text[-(keep - head):]
```

It looks right, and it works on `truncate_middle("x" * 100, 50)`. The property: whatever the input, the output never exceeds the limit.

<!-- check: skip -->
```python
from hypothesis import given
from hypothesis import strategies as st

@given(st.text(), st.integers(min_value=0, max_value=10_000))
def test_never_exceeds_limit(text: str, limit: int) -> None:
    assert len(truncate_middle(text, limit)) <= limit
```

```console
E       AssertionError: assert 32 <= 0
E        +  where 32 = len('\n[... 1 characters omitted ...]\n')
E        +    where '\n[... 1 characters omitted ...]\n' = truncate_middle('0', 0)
E       Failing test case: test_never_exceeds_limit(
E           text='0',
E           limit=0,
E       )
```

A one-character text and a limit of zero: when the limit is smaller than the marker itself, the "truncated" output is longer than the limit. Hypothesis tried random strings and limits, found a failure, and shrank it to the simplest case.

The obvious fix (if `keep < 0`, cut the text without a marker) made the test pass. That wasn't the end of the story. A second property, that the number in the marker matches the number of characters actually removed, *also* passed, and that turned out to say more about the test than the code: with limits up to 10,000 and Hypothesis's default string lengths, the inputs were almost never long enough to be truncated with a marker at all, so the interesting code barely ran. Narrowing the strategies to the region that matters (limits up to 200, texts up to 1,000 characters) found the next bug at once:

```console
E           Failing test case: test_marker_counts_what_was_removed(
E               text='000000000000000000000000000000000',
E               limit=32,
E           )
```

Thirty-three characters with a limit of 32, where the 32-character marker leaves `keep = 0`. Then `text[-(keep - head):]` is `text[-0:]`, and `-0` is `0`, so the slice is *the whole string*: the output was the marker followed by all 33 characters, more than double the limit. Along the way, the property also exposed that the marker's count was wrong in every case: it reported `len(text) - limit`, ignoring the characters the marker itself displaced.

The fixed version, with the three properties that now guard it:

```python
MARKER = "\n[... {n} characters omitted ...]\n"

def truncate_middle(text: str, limit: int) -> str:
    """Keep the start and end of `text`, so the result is at most `limit` characters."""
    if len(text) <= limit:
        return text
    widest = MARKER.format(n=len(text))      # the marker can't be longer than this
    keep = limit - len(widest)
    if keep <= 0:                            # no room for a marker: plain cut
        return text[:limit]
    head, tail = keep // 2, keep - keep // 2 # tail >= 1, so text[-tail:] is never text[-0:]
    marker = MARKER.format(n=len(text) - keep)
    return text[:head] + marker + text[-tail:]
```

<!-- check: skip -->
```python
import re

from hypothesis import given
from hypothesis import strategies as st

texts = st.text(max_size=1000)
limits = st.integers(min_value=0, max_value=200)
OMITTED = re.compile(r"\n\[\.\.\. (\d+) characters omitted \.\.\.\]\n")

@given(texts, limits)
def test_never_exceeds_limit(text: str, limit: int) -> None:
    assert len(truncate_middle(text, limit)) <= limit

@given(texts, limits)
def test_marker_counts_what_was_removed(text: str, limit: int) -> None:
    out = truncate_middle(text, limit)
    if m := OMITTED.search(out):
        kept = len(out) - len(m.group(0))
        assert kept + int(m.group(1)) == len(text)

@given(texts, limits)
def test_short_text_unchanged(text: str, limit: int) -> None:
    if len(text) <= limit:
        assert truncate_middle(text, limit) == text
```

Run against the original version, the first two of these tests failed every time (three runs, each from a clean Hypothesis database, in about half a second each); against the fixed version, all three pass.

Three lessons, all general:

- **Properties find the cases you didn't think of**: boundaries (zero, exactly-equal, one-off), empty inputs, Python's own quirks like `-0` in a slice.
- **The strategy decides what gets tested.** A property that passes may only mean the generator never reached the interesting region. Ask what inputs would exercise each branch, and shape the strategies to produce them.
- **Good properties for AI-system code** are often invariants like these: an output limit is never exceeded, a parser and a serializer round-trip (`parse(render(x)) == x`), a prompt renderer never lets untrusted text close its delimiter (chapter 16), a token-budget packer never exceeds its budget and never drops a pinned message (chapter 11).

Hypothesis saves failing examples in a local `.hypothesis/` directory and replays them first on the next run, so a bug it found stays found until fixed.

## Testing code that calls models

The book's testing strategy, gathered in one place:

1. **Unit-test your code, not the model.** Everything around the model (request building, response parsing, tool dispatch, budgets, retries, truncation) is deterministic and should be tested with fakes, as above. Design for it: depend on small protocols (`Completer`, `Sandbox`, `Approver`), pass dependencies in, and keep side effects at the edges.
2. **Record and replay real responses** for tests of parsing and control flow: save a real `Message` as JSON once, load it in tests with `Message.model_validate_json(...)`. Your tests then exercise exactly the shapes the API returns, including thinking blocks and tool-use blocks, without calling it.
3. **Snapshot-test prompts.** A rendered prompt is an output of your code. Store the expected rendering for representative inputs as files (a "golden" file) and compare; any change to a prompt then shows up in review as a diff, which is how chapter 3's "prompts are code" works in practice.
4. **Evaluate the model separately** (chapters 8 and 21). Evals call the real model on purpose, many times, and report rates with confidence intervals. They're not pass/fail unit tests and don't belong in the fast suite.
5. **Keep a few end-to-end smoke tests** against the real API, marked `slow`, run on a schedule with a small budget, to catch integration breakage (an SDK upgrade, an API change).

## Continuous integration

Run the same checks on every push. A GitHub Actions workflow for the project:

```yaml
name: ci
on: [push, pull_request]
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v10
      - run: uv sync --locked              # fails if uv.lock is out of date with pyproject.toml
      - run: uv run ruff check .
      - run: uv run ruff format --check .
      - run: uv run mypy src tests
      - run: uv run pytest -m "not slow"
```

`--locked` makes CI fail if someone changed dependencies without updating the lock, so the environment CI tests is the one you'll deploy. Keep CI fast (minutes, not tens of minutes) so people wait for it rather than around it. A **pre-commit hook** running Ruff locally catches most failures before they're pushed.

## Takeaways

- Use the src layout, so tests run against the installed package.
- Keep metadata, dependencies and all tool configuration in `pyproject.toml`; commit `uv.lock` for applications; give libraries wide version ranges.
- Ruff for linting and formatting, mypy (strict) for types, both in CI and in your editor.
- pytest: fixtures for setup, `tmp_path` for files, `monkeypatch` for environment, `parametrize` for cases, markers to separate fast tests from slow ones, warnings as errors.
- Property-based tests find boundary bugs you'd never write examples for, but only in the input region your strategies actually reach.
- Unit-test the code around the model with fakes and recorded responses; evaluate the model itself separately.

That's the end of Appendix A. **Back to:** [the main page](a-python-for-this-book.md), or on to [Appendix B: the Model Context Protocol](b-the-model-context-protocol.md).
