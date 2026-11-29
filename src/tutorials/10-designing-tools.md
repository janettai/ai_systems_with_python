# 10. Designing Tools

## 1. Why This Exists

Chapter 9's agent could look but not touch: read files, list directories, run tests. To fix anything, it needs tools that change things, and that's where tool design starts to matter. A tool is an interface between two parties: your code, which runs it, and a model, which decides when and how to call it based only on a name, a description, a schema and whatever the tool sends back. A badly designed tool gets misused in ways no amount of prompting fixes. A well-designed one makes the right call easy and the wrong call hard, or impossible.

People who design APIs for other programmers already know most of the principles: clear names, narrow responsibilities, helpful errors, safe defaults. Two things are different when the caller is a model. It reads the documentation every single time and follows it literally. And it can't ask you what you meant; it only sees what the tool returns.

This chapter designs `tern`'s working tool set: search, read, edit and run. It covers when to give an agent a general shell and when to give it something narrower, how to size tool output for a context window, and how to make a file edit safe against the most common way agents destroy work.

## 2. Mental Model

### The model knows a tool only by its definition and its results

![What the model sees of a tool, and what only the harness sees](../diagrams/ch10-surface.svg)

From the model's side, a tool is four things: a **name**, a **description**, an **input schema**, and the **results** it gets back. It never sees your implementation. So everything the model needs to use a tool well must be in those four places:

- **The name** says what kind of thing it is. `search_code` beats `search`, which beats `tool_2`.
- **The description** says what it does, when to use it, when *not* to, and anything surprising about it ("returns at most 50 matches", "paths are relative to the repository root"). It's a prompt, and chapter 3's rules apply.
- **The schema** says what arguments mean, through property names, types, enums and field descriptions.
- **The results** teach as much as the description. A result that says "No file named src/paser.py. Did you mean src/parser.py?" corrects the model's next call. A result that says "Error" teaches nothing.

### Design for how a skilled person would work

A good test for a tool set: would a skilled developer, given only these tools, be able to work comfortably? Developers search with `grep`, read *parts* of files, make small targeted edits, and run tests. An agent given only "read the whole file" and "overwrite the whole file" works clumsily: it reads 2,000 lines to change one, then rewrites all 2,000 and risks corrupting the rest. Match the tools to the work.

### Bash, or dedicated tools?

You could give an agent one tool, `bash`, and let it do everything: `grep`, `cat`, `sed`, `pytest`, `git`. Models are good at shells, and one tool is simple. But to the harness, every bash call looks the same: an opaque command string. A **dedicated tool** gives the harness a typed, action-specific hook. That matters for four things:

| Need | With a dedicated tool | With `bash` |
|---|---|---|
| **Gating** irreversible actions | `delete_branch(name)` is easy to require approval for | `bash -c "git push origin --delete …"` is just a string |
| **Staleness checks** | `edit_file` can refuse if the file changed since it was read | `sed -i` can't know |
| **Rendering** for a user | an edit can be shown as a diff | a command is shown as a command |
| **Scheduling** | read-only tools can run in parallel safely | `grep` and `git push` look alike, so everything must be serialized |

The rule of thumb: **start with breadth, and promote an action to a dedicated tool when you need to gate, check, render, audit or parallelize it.** `tern` uses dedicated tools for searching, reading and editing (it needs staleness checks and diffs), and a restricted command tool for running things.

### Size outputs for a context window

Every tool result stays in the conversation for the rest of the run (chapter 9). A tool that returns 50,000 lines of log output has spent a large part of the context window on one call, and the cost is paid again on every later turn. Tools should return what's useful, bounded: the first N matches with a count of the rest, a window of lines around a location, the tail of a test run where the failure summary is. And tell the model when output was cut, so it knows to narrow the request.

### Make wrong use hard

Borrow a manufacturing idea: design so mistakes can't happen, rather than relying on care. For agents:

- **Edits by exact replacement, not by line number.** Line numbers shift after every edit; an exact `old` string either matches once or the edit fails.
- **Refuse ambiguous edits.** If `old` appears twice, fail and say so, rather than guessing which.
- **Refuse stale edits.** If the file changed since the agent last read it, fail and ask it to read again.
- **Separate creating from overwriting.** A `write_file` that only creates new files can't destroy an existing one.
- **One root for all paths**, resolved and checked on every call.

## 3. The Interface

### Your own tools

As in chapter 9: a name, a description and an `input_schema`, with `"strict": true` for guaranteed-valid arguments. Write the description for a reader who has never seen your codebase:

```python
SEARCH_CODE: ToolParam = {
    "name": "search_code",
    "description": (
        "Search the repository's text files for a regular expression and return matching "
        "lines as path:line: text. Returns at most 50 matches; if there are more, it says how "
        "many and you should narrow the pattern or the path. Use this to find where something "
        "is defined or used before reading files. Patterns use Python regex syntax."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regular expression, e.g. 'def parse_header\\\\b'"},
            "path": {"type": "string", "description": "Directory or file to search, relative to the repository root. Use '.' for everything."},
        },
        "required": ["pattern", "path"],
        "additionalProperties": False,
    },
    "strict": True,
}
```

### Provider-defined tools

The API also offers tools whose schemas are built into the model: a **bash** tool and a **text editor** tool. You declare them by type and name only, and the model already knows how to use them well:

```python
from anthropic.types import ToolUnionParam

PROVIDER_TOOLS: list[ToolUnionParam] = [
    {"type": "bash_20250124", "name": "bash"},
    {"type": "text_editor_20250728", "name": "str_replace_based_edit_tool"},
]
```

They're still **executed by your code**: the model sends a `tool_use` with, for bash, `{"command": "..."}` (or `{"restart": true}`), and for the editor, a `command` of `view`, `create`, `str_replace` or `insert` with a `path` and the relevant text. Your harness implements each one, with the same confinement and checks as your own tools. Nothing about "provider-defined" means "safe": the provider defines the interface; the sandbox is yours (chapter 15).

The text editor's design is a useful reference: viewing with an optional line range, creating, replacing an exact string that must occur exactly once, and inserting after a line. It's the shape this chapter's own tools follow.

## 4. Small Example

Two versions of the same tool. The first is what people write first:

```python
def grep_v1(pattern: str) -> str:
    out = subprocess.run(["grep", "-rn", pattern, "."], capture_output=True, text=True)
    return out.stdout or "Error"
```

Every problem from section 2 is here. Output is unbounded: a common pattern in a large repository returns megabytes. "Error" is returned both for "no matches" and for an invalid pattern, and the model can't tell them apart. It searches `.git`, virtual environments and binary files. And the pattern is passed to `grep`, whose regex dialect isn't Python's, while the model will most likely write Python regex.

The second version:

```python
import re

SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache"}
MAX_MATCHES = 50

def search(repo: Path, pattern: str, path: str) -> str:
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ToolError(f"Invalid regular expression {pattern!r}: {e}")
    base = safe_path(repo, path)
    files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
    matches: list[str] = []
    total = 0
    for f in files:
        if SKIP & set(f.relative_to(repo).parts):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue                                   # binary or unreadable: skip silently
        for n, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                total += 1
                if len(matches) < MAX_MATCHES:
                    matches.append(f"{f.relative_to(repo).as_posix()}:{n}: {line.strip()[:200]}")
    if not matches:
        return f"No matches for {pattern!r} in {path}."
    more = f"\n... {total - MAX_MATCHES} more matches not shown; narrow the pattern or path." if total > MAX_MATCHES else ""
    return "\n".join(matches) + more
```

Bounded output, with the truncation stated and an instruction for what to do about it. Distinct, informative messages for an invalid pattern and for no matches. Noise directories and binary files skipped. Long lines clipped. Python regex, as the description promises. Each of these is a small decision; together they're the difference between a tool the agent uses well and one it fights.

## 5. Build and Run

`tern` gets the tools to fix things:

```console
$ tern fix tests/test_parser.py      # now it can edit, and verify its edit by running the tests
```

### Reading with ranges, and remembering what was read

The harness keeps a small amount of state per session: a content hash for every file the agent has read. That's what makes safe edits possible.

```python
import hashlib

@dataclass
class Session:
    repo: Path
    read_versions: dict[Path, str] = field(default_factory=dict)   # path -> hash at last read

    def digest(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

class ReadRangeArgs(BaseModel):
    path: str = Field(description="File path relative to the repository root")
    start: int = Field(1, description="First line to show (1-based)")
    end: int | None = Field(None, description="Last line to show; omit for the end of the file")

def read_file(s: Session, a: ReadRangeArgs, max_lines: int = 400) -> str:
    p = safe_path(s.repo, a.path)
    if not p.is_file():
        raise ToolError(f"No such file: {a.path}")
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    s.read_versions[p] = s.digest(p)                     # the version the agent now knows
    last = min(a.end or len(lines), len(lines), a.start + max_lines - 1)
    body = "\n".join(f"{i:5} {lines[i - 1]}" for i in range(a.start, last + 1))
    if last < len(lines) and a.end is None:
        body += f"\n... file continues to line {len(lines)}; read again with start={last + 1}."
    return body
```

### Editing by exact replacement, with a staleness check

<!-- check: with 5 -->
```python
class EditArgs(BaseModel):
    path: str = Field(description="File path relative to the repository root")
    old: str = Field(description="Exact text to replace, copied from the file, including indentation. Must occur exactly once.")
    new: str = Field(description="Replacement text")

def edit_file(s: Session, a: EditArgs) -> str:
    p = safe_path(s.repo, a.path)
    if not p.is_file():
        raise ToolError(f"No such file: {a.path}. Use write_file to create a new file.")
    if p not in s.read_versions:
        raise ToolError(f"Read {a.path} before editing it.")
    if s.digest(p) != s.read_versions[p]:
        raise ToolError(f"{a.path} has changed since you last read it. Read it again, then edit.")
    text = p.read_text(encoding="utf-8")
    count = text.count(a.old)
    if count == 0:
        raise ToolError("The old text was not found. Copy it exactly from the file, including whitespace.")
    if count > 1:
        raise ToolError(f"The old text occurs {count} times. Include more surrounding lines so it is unique.")
    updated = text.replace(a.old, a.new, 1)
    p.write_text(updated, encoding="utf-8")
    s.read_versions[p] = s.digest(p)                     # the agent knows the new version: it wrote it
    line = text[: text.index(a.old)].count("\n") + 1
    return f"Edited {a.path} at line {line}."
```

![An edit planned on an old version is refused; the agent re-reads first](../diagrams/ch10-staleness.svg)

Look at what each check prevents:

- **Must have read the file:** the agent can't edit code it hasn't seen, based on a guess about what's there.
- **Must not have changed since:** if the user (or a test run that regenerates files, or another agent) changed the file after the agent read it, the edit is refused instead of overwriting their work with a change based on an old version.
- **Must match exactly once:** no edits to the wrong occurrence of a common line.
- **Errors say what to do next:** read again, copy exactly, include more context, use `write_file`.

After a successful edit, the stored version is updated, because the agent knows exactly what the file now contains: it just wrote it.

### Creating files

<!-- check: with 5 -->
```python
class WriteArgs(BaseModel):
    path: str = Field(description="New file path relative to the repository root")
    content: str

def write_file(s: Session, a: WriteArgs) -> str:
    p = safe_path(s.repo, a.path)
    if p.exists():
        raise ToolError(f"{a.path} already exists. Use edit_file to change it.")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(a.content, encoding="utf-8")
    s.read_versions[p] = s.digest(p)
    return f"Created {a.path} ({a.content.count(chr(10)) + 1} lines)."
```

### Running commands, narrowly

The agent needs to run tests, and sometimes a linter or a type checker. It doesn't need an arbitrary shell. An allowlist of programs, run without a shell, with a timeout and bounded output:

<!-- check: with 5 -->
```python
import shlex

ALLOWED = {"pytest", "python", "ruff", "mypy"}

class RunArgs(BaseModel):
    command: str = Field(description="A command line starting with one of: pytest, python, ruff, mypy")

def run_command(s: Session, a: RunArgs, timeout: int = 120) -> str:
    try:
        argv = shlex.split(a.command)
    except ValueError as e:
        raise ToolError(f"Could not parse the command: {e}")
    if not argv or argv[0] not in ALLOWED:
        raise ToolError(f"Only these programs can be run: {', '.join(sorted(ALLOWED))}")
    if argv[0] == "python" and argv[1:2] not in (["-m"],):
        raise ToolError("python can only be run as 'python -m <module>', e.g. 'python -m pytest'.")
    try:
        r = subprocess.run(argv, cwd=s.repo, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"Command timed out after {timeout} seconds.")
    out = r.stdout + r.stderr
    clipped = f"[output clipped to the last 6000 of {len(out)} characters]\n" if len(out) > 6000 else ""
    return f"exit code {r.returncode}\n{clipped}{out[-6000:]}"
```

`shlex.split` plus `subprocess.run` with a list means no shell ever interprets the string: `;`, `&&`, backticks and `$(...)` are just characters in an argument. That's a real guarantee. It's not a sandbox: `pytest` runs the repository's test code, which can do anything the user's account can do. Chapter 15 contains that.

### Ordering: read-only in parallel, changes in sequence

Each tool now declares whether it changes anything, and the harness uses that to schedule a turn's calls:

```python
def run_turn(calls: list[ToolUseBlock], dispatch: Callable[[ToolUseBlock], ToolResultBlockParam],
             read_only: Callable[[str], bool]) -> list[ToolResultBlockParam]:
    results: dict[str, ToolResultBlockParam] = {}
    parallel = [c for c in calls if read_only(c.name)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for call_, result in zip(parallel, pool.map(dispatch, parallel)):
            results[call_.id] = result
    for c in calls:                          # mutating calls one at a time, in the order requested
        if not read_only(c.name):
            results[c.id] = dispatch(c)
    return [results[c.id] for c in calls]    # results back in request order
```

The read-only calls run first, concurrently. Then the mutating ones run one by one in the order the model listed them. If the model asked to edit a file and read it in the same turn, the read sees the old version, which is consistent with what the model knew when it asked. Results go back in request order either way.

**Try it.** Rerun the injected-bug experiment from chapter 9, now with editing. What to look for: does the agent run the test after editing, to check its fix? How often does an edit fail, and with which error? Does it recover from "occurs 2 times" by including more context? Then, while the agent is running, edit the same file yourself in your editor: does the staleness check refuse its next edit and make it re-read?

## 6. What the Model Saw

On every turn, the model saw six tool definitions before anything else: names, descriptions and schemas. That's a few thousand tokens per request, re-sent on every turn (the prompt cache in chapter 11 makes that cheap). More tools would mean more tokens and more choices to weigh on every turn, which is a reason to keep the set small and each tool's purpose distinct.

It also saw every result and every error. The error messages matter as much as the descriptions, because they arrive exactly when the model is deciding what to do next. An illustrative exchange:

```text
tool_use     edit_file {"path": "src/parser.py", "old": "    return None", "new": "    return Header()"}
tool_result  [error] The old text occurs 3 times. Include more surrounding lines so it is unique.
tool_use     edit_file {"path": "src/parser.py", "old": "    if not raw:\n        return None", "new": "    if not raw:\n        return Header()"}
tool_result  Edited src/parser.py at line 57.
```

One failed call, and a precise error, turned an ambiguous edit into a correct one. Without the uniqueness check, the first call would have silently changed whichever `return None` came first in the file.

## 7. What the Code Guarantees

**Guaranteed by the tools:**

- **No edit is based on a version of a file the agent hasn't read**, or on a version that has since changed.
- **Every edit changes exactly one occurrence** of text that occurred exactly once.
- **`write_file` never overwrites an existing file.**
- **Every path is inside the repository**, after resolving symlinks and `..`.
- **Every tool's output is bounded**, and truncation is always stated.
- **Commands are restricted to an allowlist, run without a shell, and time-limited.**
- **Mutating calls run one at a time, in the order requested**; results always return in request order.

**Not guaranteed: the model only usually does it.**

- **That an edit is correct.** It applies cleanly; whether it fixes the bug is the test's job and, ultimately, the eval's.
- **That the agent runs the tests after editing.** The prompt asks; chapter 13 makes verification part of finishing.
- **That allowed commands are harmless.** `pytest` runs arbitrary code from the repository. The allowlist limits which programs, not what they do (chapter 15).
- **That the agent chooses the right tool**, such as searching before reading whole files.

## 8. Observe

**Track errors per tool, by message.** For each tool, the share of calls that return an error, broken down by error type. What to look for: a high rate of "old text was not found" (the model isn't copying exactly; maybe it's working from memory of an earlier read), "occurs N times" (descriptions should push for more context), or "changed since you last read it" (something else is modifying files during runs).

**Measure output size per tool.** Record the length of every result. The tools whose outputs dominate the context are where truncation limits and better defaults pay off most.

**Look at call sequences.** Common, healthy sequences look like search → read → edit → run tests. Unhealthy ones: reading the same file repeatedly, editing without reading, never running the tests. Each suggests a change to a description, an error message or the system prompt.

## 9. Break It

### Edit without a staleness check

Remove the version check from `edit_file`. Start a run, and once the agent has read `parser.py`, fix the bug yourself, your own way, in your editor, and save. What to look for: the agent's next edit was planned against the version it read. If its `old` text still occurs, the edit lands on top of your change, leaving the function with both fixes or a broken mix of them. If it doesn't, the agent gets "not found" with no idea why, and tries again from memory. With the check, it's told the file changed and re-reads it first. Tools that write a whole file back from an earlier read, a common design, are worse still: they silently erase everything changed in between. This is the most common way coding agents destroy a user's work, and one hash comparison prevents it.

### Return everything

Change `search` to return every match with no limit, then ask the agent to "find every use of `self`". What to look for: one tool result of tens of thousands of lines, a jump in input tokens on every subsequent turn, and an agent that reasons more poorly afterwards because its context is full of noise.

### Write a vague description

Change `edit_file`'s description to "Edit a file." and remove the field descriptions. What to look for: more failed edits. The model may try line numbers, or paraphrase the old text, or put the whole new file in `new`. The schema still validates; the misuse is semantic, and only the description prevented it.

### Block instead of allow

Replace the allowlist with a blocklist (`rm`, `curl`, `wget` refused; everything else allowed) and run commands through a shell. Then ask the agent to "clean up the build directory". What to look for: `find . -name build -exec rm -rf {} +`, or `python -c "import shutil; shutil.rmtree('build')"`. A blocklist lists the dangerous things you thought of. An allowlist lists the things you need.

## 10. Improve It

**Iterate on tools with evals.** Tool descriptions and error messages are prompts, and they're tuned the same way: change one, run the agent eval (chapters 8 and 21), compare. A one-sentence change to `edit_file`'s description can move edit success rates noticeably.

**Return diffs, not just confirmations.** Have `edit_file` return a small unified diff of the change. The model sees exactly what it did; a human watching sees it too (chapter 17 uses this for approvals).

**Make side effects idempotent.** For tools that act outside the repository (opening a pull request, posting a comment), require an idempotency key derived from the task and action, and record completed actions, so a retried step (chapter 5) doesn't do it twice.

**Offer a dry run.** For risky tools, a `dry_run: true` argument that reports what would change without changing it gives the model (and a reviewer) a way to look before leaping.

**Consolidate before you add.** Each new tool costs tokens on every turn and adds a choice to every decision. Before adding one, check whether an existing tool with a new argument would do. When the set gets large anyway, chapter 11 covers loading tool definitions on demand.

## 11. Exercises

1. Write `list_files` with a `pattern` argument (a glob) and bounded output. What should it return for a directory with 10,000 files?
2. Make `edit_file` return a unified diff using `difflib.unified_diff`, limited to a few lines of context. Does the agent behave differently when it sees diffs?
3. Implement the provider-defined text editor tool (`str_replace_based_edit_tool`) as a dispatcher over `read_file`, `edit_file`, `write_file` and an `insert` function, with the same staleness checks. Compare agent behavior with your custom tools versus the provider-defined one.
4. Write unit tests for `edit_file` with no model: not read yet, stale, zero matches, two matches, success. Then a test that the stored version updates after a successful edit.
5. Add a `max_matches` argument to `search_code`, capped at 200. Do agents use it sensibly, or always ask for the maximum?
6. Design a `git` tool for `tern` that allows `status`, `diff` and `log` but not `push`, `reset` or `checkout`. Should it be one tool with a `subcommand` enum, or three tools? Argue both sides.

## 12. Checkpoint

You should now be able to answer these:

- What are the four things the model knows about a tool, and why does each matter?
- When should an action be a dedicated tool instead of a bash command?
- Why should tool output be bounded, and what should a tool say when it truncates?
- What does `edit_file`'s staleness check prevent, and how does it work?
- Why does `run_command` use an allowlist and no shell, and what does that still not protect against?
- How does the harness order a turn's tool calls, and why?

Next, [chapter 11](11-context-engineering.md) deals with what all these tool calls do to the context window over a long run: what to keep, what to drop, and how to keep the parts that never change cheap.
