# 9. The Agent Loop

## 1. Why This Exists

Chapter 6 kept control flow in code, and for good reasons. But some tasks can't be written as a fixed sequence of steps. "Make this failing test pass" might need one edit or ten. The model has to read the test, read the code it calls, form a guess, change something, run the test, read the new failure, and decide what to do next. Each step depends on what the previous one found. You could try to anticipate every path in code, but the code would end up as a loop that asks the model what to do next and then does it.

That loop, written on purpose, is an **agent**. The model is given **tools** (functions it can ask your code to run) and a goal. On each turn it either asks for one or more tool calls or decides it's finished. Your code runs the tools, sends back the results, and asks again.

The loop itself is short. What makes an agent trustworthy is everything around it: limits on turns, time and money; validation of every tool call; honest error reporting; a record of every step. This chapter builds the loop by hand so none of that is hidden, then shows the SDK helper that writes the loop for you. `tern` becomes an agent that can read a repository and run its tests.

## 2. Mental Model

### The loop

![The agent loop: the model asks for tools, the harness runs them, results go back](../diagrams/ch09-loop.svg)

1. Send the conversation, plus the **tool definitions**, to the model.
2. If the response's `stop_reason` is `tool_use`, it contains one or more `tool_use` blocks: requests to call a named tool with some arguments.
3. Your code (the **harness**) runs each requested tool and sends the results back as `tool_result` blocks in the next user message.
4. Repeat until `stop_reason` is `end_turn` (the model has finished), or until the harness stops it.

Three facts shape everything else:

- **The model never runs anything.** It produces a request ("call `run_tests` with `path: tests/test_parser.py`"). Your code decides whether to run it, runs it, and decides what to send back. Every guarantee an agent has lives in that harness code.
- **The conversation is the agent's state.** There's no hidden memory: the history of tool requests and results is everything the model knows about what it has done. Chapter 1's statelessness applies at every turn.
- **Each turn re-sends the whole history.** An agent that reads ten files has all ten files in its context on every later turn. Chapter 2's quadratic growth applies with a vengeance: long agent runs are expensive mostly because of re-read context, which is why chapter 11 exists.

### Who owns what

| The model decides | The harness decides |
|---|---|
| which tool to call next, and with what arguments | which tools exist at all |
| when it has enough information | how many turns, seconds and dollars it may spend |
| what to say in its final answer | whether a requested call is valid, and whether it runs |
| how to react to an error | what an error looks like when it's sent back |

An agent is only as safe and predictable as the right-hand column.

### Tool use is a protocol

The messages follow strict rules, enforced by the API:

```text
user:       "Make tests/test_parser.py pass."
assistant:  [thinking] [tool_use id=toolu_1 run_tests {...}]
user:       [tool_result tool_use_id=toolu_1 "FAILED test_empty_header ..."]
assistant:  [thinking] [tool_use id=toolu_2 read_file {...}] [tool_use id=toolu_3 read_file {...}]
user:       [tool_result toolu_2 "..."] [tool_result toolu_3 "..."]
assistant:  [thinking] [text "The parser returns None for an empty ..."]   stop_reason: end_turn
```

![Every tool_use gets exactly one tool_result, matched by id](../diagrams/ch09-protocol.svg)

Every `tool_use` must be answered by exactly one `tool_result` with the same id, in the very next user message. When the model asks for several tools in one turn (**parallel tool calls**), all their results go back together in one message. A missing or extra result is an error.

## 3. The Interface

### Defining tools

A tool definition has a name, a description and a JSON Schema for its input:

```python
from anthropic.types import ToolParam

READ_FILE: ToolParam = {
    "name": "read_file",
    "description": "Read a text file from the repository. Returns the contents with line "
                   "numbers. Use this to inspect source code, tests and configuration.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the repository root"},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    "strict": True,
}
```

`ToolParam` is the SDK's type for a tool definition, so the type checker catches a misspelled key. The description is a prompt: it tells the model what the tool does and when to use it (chapter 10 is about writing them well). `"strict": True` applies chapter 4's constrained decoding to the arguments, so they always match the schema.

### Reading tool requests

A response with `stop_reason == "tool_use"` contains `tool_use` blocks, each with an `id`, a `name` and an `input` (a dict matching the schema):

```python
def show_tool_calls(response: Message) -> None:
    for block in response.content:
        if block.type == "tool_use":
            print(block.id, block.name, block.input)
```

### Sending results

Results go in a user message as `tool_result` blocks. `content` is a string (or a list of text and image blocks). `is_error` marks a failure:

```python
from anthropic.types import ToolResultBlockParam

ok: ToolResultBlockParam = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "   1 import os\n..."}
failed: ToolResultBlockParam = {"type": "tool_result", "tool_use_id": "toolu_2",
                                "content": "File not found: src/parser.py. Use list_files to see what exists.",
                                "is_error": True}
```

A failed tool call isn't a reason to stop the loop. Send the error back, worded so the model can act on it, and let it adjust.

### Stop reasons in a loop

| `stop_reason` | Meaning in an agent loop |
|---|---|
| `tool_use` | Run the requested tools and continue. |
| `end_turn` | The model is done; its final text is the answer. |
| `max_tokens` | The response was cut off. A `tool_use` block in it may have truncated input: don't run it. |
| `pause_turn` | A long server-side tool turn paused. Send the response back unchanged to let it continue. |
| `refusal` | The model declined. Stop, and report it. |

### What you can't force

On current models, `tool_choice` can only be `auto` (the model decides whether to call a tool) or `none`. Forcing a specific tool returns an error. If you need a particular tool used, say so in the prompt; if you just need structured data back, use structured outputs (chapter 4) instead of a tool.

Between tool calls, current models write short progress notes. These come back inside `thinking` blocks, empty by default. You can ask the API to return them as readable summaries, which is useful for showing a user what an agent is doing (chapter 18).

## 4. Small Example

The smallest real agent: one tool, a manual loop, and a turn limit.

<!-- check: with 1 3 -->
```python
def read_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")

def tiny_agent(question: str, max_turns: int = 10) -> str:
    messages: list[MessageParam] = [{"role": "user", "content": question}]
    for _ in range(max_turns):
        response = client.messages.create(
            model=MODEL,
            max_tokens=16000,
            output_config={"effort": "medium"},
            tools=[READ_FILE],
            messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason != "tool_use":
            return text_of(response)
        results: list[ToolResultBlockParam] = []
        for block in response.content:
            if block.type == "tool_use":
                try:
                    output = read_file(str(block.input["path"]))
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
                except OSError as e:
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": f"Error: {e}", "is_error": True})
        messages.append({"role": "user", "content": results})
    return "Stopped: turn limit reached."
```

Every part of the protocol is visible: the assistant message is appended whole (thinking blocks included, as chapter 1 required), every `tool_use` gets a result with its id, failures become `is_error` results instead of exceptions, and the loop has a hard limit. It also has every problem section 5 fixes: no validation of `path` (it can read any file on the machine), no check that `input` has the expected shape, no budget and no timing.

## 5. Build and Run

`tern` becomes an agent:

```console
$ tern fix tests/test_parser.py
```

### Tools as typed objects

Each tool is a Pydantic model for its input plus a function that runs it. The harness generates the definition from the model, validates every call against it, and confines all paths to the repository:

```python
from collections.abc import Callable
from dataclasses import dataclass
from pydantic import BaseModel, Field, ValidationError

class ToolError(Exception):
    """A failure to report back to the model, not to crash on."""

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    run: Callable[[BaseModel], str]
    read_only: bool = True

    def definition(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "input_schema": self.args.model_json_schema(), "strict": True}

def safe_path(repo: Path, relative: str) -> Path:
    path = (repo / relative).resolve()
    if not path.is_relative_to(repo.resolve()):
        raise ToolError(f"{relative} is outside the repository")
    return path
```

The three tools `tern` needs to investigate a failing test:

<!-- check: with 5 -->
```python
REPO = Path.cwd()

class ReadArgs(BaseModel):
    path: str = Field(description="Path relative to the repository root")

class ListArgs(BaseModel):
    directory: str = Field(description="Directory relative to the repository root; '.' for the root")

class TestArgs(BaseModel):
    path: str = Field(description="Test file or directory, relative to the repository root")

def read(a: BaseModel) -> str:
    assert isinstance(a, ReadArgs)
    p = safe_path(REPO, a.path)
    if not p.is_file():
        raise ToolError(f"No such file: {a.path}. Use list_files to see what exists.")
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(f"{i:5} {line}" for i, line in enumerate(lines, 1))

def list_files(a: BaseModel) -> str:
    assert isinstance(a, ListArgs)
    d = safe_path(REPO, a.directory)
    if not d.is_dir():
        raise ToolError(f"No such directory: {a.directory}")
    entries = sorted(p.relative_to(REPO).as_posix() + ("/" if p.is_dir() else "")
                     for p in d.iterdir() if not p.name.startswith("."))
    return "\n".join(entries[:500]) or "(empty)"

def run_tests(a: BaseModel) -> str:
    assert isinstance(a, TestArgs)
    target = safe_path(REPO, a.path)
    try:
        r = subprocess.run(["python", "-m", "pytest", "-q", "-x", str(target)], cwd=REPO,
                           capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise ToolError("Tests timed out after 120 seconds.")
    out = (r.stdout + r.stderr)[-6000:]          # the end has the failure summary
    return f"exit code {r.returncode}\n{out}"

TOOLS = {t.name: t for t in [
    Tool("read_file", "Read a text file from the repository, with line numbers.", ReadArgs, read),
    Tool("list_files", "List the files and subdirectories in a repository directory.", ListArgs, list_files),
    Tool("run_tests", "Run pytest on a test file or directory and return the output. "
                      "Use it to see the current failure and to check a fix.", TestArgs, run_tests),
]}
```

### Dispatching a call

One function turns a `tool_use` block into a `tool_result`, and never raises: an unknown tool, invalid arguments and a failure inside the tool all become error results the model can read:

<!-- check: with 3 5 6 -->
```python
from anthropic.types import ToolUseBlock

def dispatch(block: ToolUseBlock) -> ToolResultBlockParam:
    def error(message: str) -> ToolResultBlockParam:
        return {"type": "tool_result", "tool_use_id": block.id, "content": message, "is_error": True}

    tool = TOOLS.get(block.name)
    if tool is None:
        return error(f"Unknown tool {block.name!r}. Available: {', '.join(TOOLS)}.")
    try:
        args = tool.args.model_validate(block.input)
    except ValidationError as e:
        return error(f"Invalid arguments for {block.name}: {e.errors(include_url=False)}")
    try:
        return {"type": "tool_result", "tool_use_id": block.id, "content": tool.run(args)}
    except ToolError as e:
        return error(str(e))
    except Exception as e:                          # a bug in our tool, not the model's fault
        return error(f"Internal error in {block.name}: {type(e).__name__}. This is not your mistake.")
```

Strict schemas make invalid arguments rare, but validating anyway costs nothing and protects against everything strict mode doesn't cover (and against a future change that turns it off).

### The loop, with limits

<!-- check: with 3 5 6 7 stub cost:float -->
```python
@dataclass
class Limits:
    max_turns: int = 30
    max_seconds: float = 600.0
    max_cost_usd: float = 2.00

@dataclass
class Outcome:
    status: Literal["done", "turn_limit", "time_limit", "budget", "refused", "truncated"]
    answer: str
    turns: int
    cost_usd: float

AGENT_SYSTEM = """\
You are tern, a coding assistant working in a Python repository through tools. \
Investigate before changing anything: run the failing test to see the failure, then \
read the code involved. You can't edit files yet, so finish by explaining the cause of \
the failure with file and line references, and the change you'd make."""

def run_agent(task: str, limits: Limits = Limits()) -> Outcome:
    messages: list[MessageParam] = [{"role": "user", "content": task}]
    definitions = [t.definition() for t in TOOLS.values()]
    start, spent = time.monotonic(), 0.0
    for turn in range(1, limits.max_turns + 1):
        response = call({"model": MODEL, "max_tokens": 32000, "output_config": {"effort": "medium"},
                         "system": AGENT_SYSTEM, "tools": definitions, "messages": messages})
        spent += cost(MODEL, response.usage)
        messages.append({"role": "assistant", "content": response.content})

        match response.stop_reason:
            case "end_turn":
                return Outcome("done", text_of(response), turn, spent)
            case "refusal":
                return Outcome("refused", "", turn, spent)
            case "max_tokens":
                return Outcome("truncated", text_of(response), turn, spent)
            case "pause_turn":
                continue
        calls = [b for b in response.content if b.type == "tool_use"]
        with ThreadPoolExecutor(max_workers=4) as pool:      # all tools here are read-only
            results = list(pool.map(dispatch, calls))
        messages.append({"role": "user", "content": results})

        if spent >= limits.max_cost_usd:
            return Outcome("budget", "", turn, spent)
        if time.monotonic() - start >= limits.max_seconds:
            return Outcome("time_limit", "", turn, spent)
    return Outcome("turn_limit", "", limits.max_turns, spent)
```

A few details carry a lot of weight:

- **Every way the loop can end is a named outcome.** The caller always knows whether the agent finished or was stopped, and why. "The agent said something" and "the agent finished the task" are different, and the type keeps them apart.
- **Limits are checked after every turn**, before the next call is made. The budget can overshoot by at most one turn's cost; chapter 13 tightens that with per-call worst-case checks from chapter 2.
- **Parallel calls run concurrently, and their results go back together**, in request order, in one user message. That's safe here only because every tool is read-only. When chapter 10 adds tools that change files, the harness will run those one at a time.
- **A truncated response's tool calls are never run.** Its `tool_use` input may be cut off mid-argument.

### The SDK's tool runner

The loop above is what the SDK's tool runner does for you, minus the outcome bookkeeping. With it, a tool is a decorated function:

<!-- check: with 5 6 -->
```python
from anthropic import beta_tool

@beta_tool
def read_file_tool(path: str) -> str:
    """Read a text file from the repository, with line numbers.

    Args:
        path: Path relative to the repository root.
    """
    try:
        return read(ReadArgs(path=path))
    except ToolError as e:
        return f"Error: {e}"

runner = client.beta.messages.tool_runner(
    model=MODEL,
    max_tokens=32000,
    tools=[read_file_tool],
    messages=[{"role": "user", "content": "What does src/parser.py export?"}],
)
for message in runner:            # one assistant message per turn
    print(message.stop_reason)
```

The runner builds the schema from the function's signature and docstring, runs the tools and loops until the model stops. For many agents it's the right choice. `tern` keeps its own loop because the next chapters need control at every step: approval gates, ordering of tools with side effects, context management and per-run budgets. Writing the loop once by hand also means you know exactly what any agent framework is doing underneath.

**Try it.** Introduce a bug into a small project with a test suite (change a `<` to `<=` somewhere a test covers), then run `tern fix` on the failing test. What to look for: the order of tool calls (does it run the test first, as the prompt asks?), how many turns it takes, what it costs, and whether its explanation names the right line. Run it five times: how much do the paths and turn counts vary?

## 6. What the Model Saw

On turn one, the model saw the system prompt, three tool definitions and the task. On turn five, it saw all of that plus four assistant turns (with their thinking and tool requests) and four user turns of tool results: test output, file listings, the contents of every file it had read. On every turn the tool definitions were sent again, before everything else.

An illustrative run, summarized (one sample; yours will differ):

```text
turn 1  tool_use  run_tests {"path": "tests/test_parser.py"}           → exit code 1, FAILED test_empty_header
turn 2  tool_use  read_file {"path": "tests/test_parser.py"}           → 48 lines
        tool_use  list_files {"directory": "src"}                       → 6 entries        (parallel)
turn 3  tool_use  read_file {"path": "src/parser.py"}                  → 212 lines
turn 4  end_turn  "test_empty_header fails because parse_header (src/parser.py:57) ..."
```

The model has no memory between those turns beyond what's in the messages. If the harness had dropped turn 2's results to save tokens, turn 3 would have been decided without the test's contents. Everything the agent "knows" is something your harness chose to keep in the conversation.

The token cost follows. The 212-line `parser.py` read on turn 3 is re-sent on turn 4 and on every later turn. In a 30-turn run that reads twenty files, most of the input tokens on the last turn are files read long ago. Chapter 11 is about deciding which of them still need to be there.

## 7. What the Code Guarantees

**Guaranteed by the harness:**

- **The run ends.** At most `max_turns` model calls, and it stops after the turn on which the time or cost limit is reached.
- **Every way of ending is reported as a distinct outcome**: done, refused, truncated, or stopped by a turn, time or budget limit.
- **Every `tool_use` gets exactly one `tool_result`**, with the matching id, in the next message, in request order.
- **Only defined tools run, only with validated arguments.** Unknown tools and invalid arguments become error results, never exceptions or crashes.
- **No tool can touch a path outside the repository.** `safe_path` resolves symlinks and `..` before checking.
- **Commands have time limits.** `run_tests` can't hang the agent.
- **Truncated tool calls are never executed.**

**Not guaranteed: the model only usually does it.**

- **That it solves the task.** "done" means the model stopped calling tools, not that its answer is right. Chapter 8's evals measure that.
- **That it uses tools sensibly**: running the test first, reading the right files, not re-reading the same file five times.
- **That it stops at the right time**, neither giving up early nor wandering until a limit stops it.
- **That its final explanation matches what the tools showed.** It could misread test output, or describe code it never read.

## 8. Observe

**Record the trajectory.** For every run, save every turn: the tool calls with their arguments, the results (or at least their sizes and error flags), the tokens and cost of each call, and the final outcome. A trajectory is to an agent what a stack trace is to a crash: the only way to understand what happened after the fact.

<!-- check: with 5 -->
```python
@dataclass
class Step:
    turn: int
    tool: str
    args: dict[str, Any]
    is_error: bool
    result_chars: int
    seconds: float
```

**Count the shape of runs.** Over many runs: the distribution of turns per task, the most common tool sequences, the error rate per tool, and how runs end. What to look for: runs that hit the turn limit (stuck, or the task is too big), tools with high error rates (the description or the schema is misleading, chapter 10), and repeated identical calls (the agent isn't learning from results).

**Watch cost per run, not per call.** An agent's cost is the sum over its turns, and it grows faster than linearly with turn count, because each turn re-sends more history. The cost of the median run and of the 95th-percentile run tell you what a feature will cost.

## 9. Break It

### A loop with no limit

Remove `max_turns` and give the agent an impossible task: "make tests/test_missing.py pass" for a file that doesn't exist, with `run_tests` always reporting "no tests ran". What to look for: how long it keeps trying before it gives up on its own, if it does. Then put the limits back and see the run end as `turn_limit` or `budget`, with a clear outcome instead of an open-ended bill.

### Drop a result

Change `dispatch` so that a failing tool returns nothing at all (skip appending its result) instead of an error result. What to look for: the next API call fails with a 400, because a `tool_use` has no matching `tool_result`. The protocol isn't a suggestion. Every request needs an answer, even if the answer is "that failed".

### Split parallel results

When the model asks for two tools in one turn, send each result in its own user message instead of together. What to look for: an API error, or, depending on how you split them, a conversation the model reads as two separate turns. Parallel tool calls exist to save turns; answering them one by one throws that away, and models given that history learn to stop asking for parallel calls.

### Crash on a bad call

Replace `dispatch`'s error handling with plain exceptions, then ask the agent about a file that doesn't exist. What to look for: the whole run dies on the first `FileNotFoundError`. With error results, the model reads "No such file: src/parsr.py. Use list_files to see what exists", calls `list_files`, finds `src/parser.py`, and carries on. Errors are information for the model, not reasons to stop.

## 10. Improve It

**Make the loop observable live.** Stream each turn (chapter 2) and print tool calls as they happen, so a user watching `tern` sees "running tests…", "reading src/parser.py…" instead of a long silence. Chapter 18 turns this into a user interface.

**Give the model a way to stop and ask.** A tool such as `ask_user(question)` lets the agent stop when it's genuinely stuck or the task is ambiguous, instead of guessing. In a CLI it reads from stdin; in a server it ends the turn with a question.

**Run independent tools concurrently, and dependent ones in order.** Mark each tool read-only or not (the `read_only` field). The harness runs a turn's read-only calls in parallel and the others one at a time, in order. Chapter 10 adds the first tools where this matters.

**Separate the harness from the tools.** The loop knows nothing about files or tests; it knows `Tool`, `dispatch`, limits and outcomes. Keep it that way, and the same loop serves every agent in Part III.

**Test the harness without a model.** Script a fake model that returns a fixed sequence of responses (a tool call, then another, then an answer), and assert on the messages the harness sends and the outcome it returns. Every protocol rule in section 7 can be tested this way, deterministically and for free.

## 11. Exercises

1. Write the scripted fake model from section 10 and test `run_agent`: a run that ends normally, one that hits `max_turns`, one that receives a `refusal`, and one with two parallel tool calls whose results must come back in one message in order.
2. Add a `search_text` tool that runs a fixed-string search over the repository's Python files and returns matching lines with paths and line numbers. Cap the number of matches. Does the agent use it instead of reading whole files?
3. Record each run's trajectory as JSONL and write a summary script: turns, tool counts, error rate, outcome and cost. Run `tern fix` ten times on the same bug and summarize.
4. Rewrite `run_agent` with `AsyncAnthropic` and `asyncio.TaskGroup` for the parallel tool calls. How do you run `subprocess`-based tools without blocking the event loop?
5. Re-implement `tern fix` with the SDK's tool runner. Which of section 7's guarantees can you keep, and how? Which are harder?
6. Turn `tern fix` into an eval (chapter 8): ten small projects, each with one injected bug and a failing test, graded by whether the explanation names the right file and line. What's the pass rate, with its interval?

## 12. Checkpoint

You should now be able to answer these:

- What's the difference between the agent loop and a workflow, in terms of who decides the next step?
- Why does the model never run a tool, and what does that mean for where guarantees live?
- What are the rules for `tool_use` and `tool_result` blocks, including parallel calls?
- What should the harness do for each `stop_reason`?
- Why are tool failures returned as error results instead of raised?
- Which of `tern`'s guarantees come from the harness, and which behaviors are only usual?

Next, [chapter 10](10-designing-tools.md) looks at the tools themselves: how to design an interface for a model to use, when to give it a shell and when to give it something narrower, and how to make tools that change things safely.
