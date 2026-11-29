# 6. Composing Calls

## 1. Why This Exists

Part I treated a model call as a component: what goes in, what comes out, what it costs, how it fails. Real features rarely fit in one call. Turning a bug report into a fix plan means understanding the report, finding the relevant code and proposing changes. Reviewing a pull request means checking style, correctness and security, which are different questions. Answering a user means first working out what kind of request it is.

There are two ways to build these. In a **workflow**, your code decides the steps: call the model to do A, check the result, call it to do B, maybe in parallel with C. In an **agent** (Part III), the model decides the steps: it's given tools and a goal, and it chooses what to do next in a loop. Agents are more flexible, and more expensive, slower, harder to test and harder to contain.

This chapter covers workflows first, deliberately. Most production AI features are workflows, and many systems that were built as agents would have been better as workflows. You'll learn five composition patterns, a test for deciding when an agent is worth it, and you'll give `tern` a router that sends each request down the right path.

## 2. Mental Model

### Code decides, or the model decides

![Workflow: code chooses the path. Agent: the model chooses the path.](../diagrams/ch06-workflow-vs-agent.svg)

The difference between a workflow and an agent isn't how many model calls there are. It's **who decides what happens next**. In a workflow, control flow is ordinary Python: `if`, `for`, function calls. You can read it, test it with fakes, and know in advance the maximum number of calls it can make. In an agent, control flow is a model's output, decided at run time.

Every pattern in this chapter keeps control flow in code. That's the property that makes workflows predictable: bounded cost, bounded latency, and testable paths.

### Five patterns

**1. Chaining.** Break a task into steps, each a model call whose output feeds the next. Between steps, code can check the intermediate result (a **gate**) and stop early if it's bad. Each step does one thing, so each prompt can be specific, and each can use the model and effort it needs.

**2. Routing.** Classify the input first, then send it to a specialized handler. A cheap classification call selects among prompts, models or entire pipelines. Questions go to one path, bug reports to another, anything unclear to a human.

**3. Parallelization.** Run independent calls at the same time, then combine the results. Two variants: **sectioning** splits a task into independent parts (check style, security and correctness separately); **voting** runs the same call several times and aggregates (majority vote, or "flag if any sample says so").

**4. Orchestrator-workers.** One call plans: it decides what the subtasks are, as structured output. Code runs a worker call per subtask, often in parallel, and a final call combines the results. The plan is dynamic, but the execution is still code: the orchestrator produces a list, and code iterates it.

**5. Evaluator-optimizer.** One call produces a draft; another evaluates it against criteria; if it falls short, the evaluation goes back to the producer for another attempt. Code bounds the number of rounds.

![The five composition patterns](../diagrams/ch06-patterns.svg)

### Errors compound through chains

If each step of a chain succeeds 95% of the time, independently, then a three-step chain succeeds 0.95³ ≈ 86% of the time, and a ten-step chain 0.95¹⁰ ≈ 60%. Gates between steps help by catching failures where they happen, before later steps build on them. Fewer, better steps beat many fragile ones.

### Should this be an agent?

Before building an agent, check four things. If the answer to any of them is no, a workflow (or a single call) is the better tool:

| Question | An agent is justified when… |
|---|---|
| **Complexity**: is the task hard to specify step by step in advance? | the steps depend on what's discovered along the way ("fix this failing test" might need one edit or twenty). |
| **Value**: is the outcome worth higher cost and latency? | a good result saves real time or money; a minute and a dollar of compute per task is acceptable. |
| **Viability**: can the model actually do this kind of task? | you've seen it succeed on realistic examples, not just demos. |
| **Cost of error**: can mistakes be caught and undone? | there are tests, reviews, sandboxes or rollbacks between the agent and lasting damage. |

"Extract the title from this PDF" fails the complexity test: one call. "Summarize these 200 tickets by theme" fails it too: an orchestrator-workers workflow. "Turn this bug report into a pull request" passes all four, which is why Part III builds an agent for it.

## 3. The Interface

There's no new API in this chapter. Every pattern is built from the pieces Part I covered:

- **`call()`** (chapter 5): one model call with retries and a deadline.
- **Structured outputs** (chapter 4): how code reads a route, a plan or an evaluation.
- **Threads or `asyncio`** (Appendix A): how independent calls run in parallel.
- **Per-call choice of model and effort** (chapter 2): a router can run on a cheap, low-effort call; the hard step can get the strong model at high effort.

One small helper, used from here on:

```python
def text_of(response: Message) -> str:
    """Concatenate the text blocks of a response."""
    return "".join(b.text for b in response.content if b.type == "text")
```

## 4. Small Example

A two-step chain with a gate: write a commit message from a diff, but only after checking that the diff is a single logical change.

```python
from pydantic import BaseModel

class Scope(BaseModel):
    single_change: bool
    reason: str

def commit_message(diff: str) -> str:
    scope = client.messages.parse(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": "low"},
        system="Decide whether a git diff is one logical change or several unrelated ones.",
        messages=[{"role": "user", "content": f"<diff>\n{diff}\n</diff>"}],
        output_format=Scope,
    ).parsed_output
    if scope is None or not scope.single_change:                      # the gate
        raise ValueError(f"split this commit first: {scope.reason if scope else 'no answer'}")
    return text_of(call({
        "model": MODEL,
        "max_tokens": 2000,
        "output_config": {"effort": "low"},
        "system": "Write a git commit message: an imperative subject under 60 characters, "
                  "a blank line, then a short body explaining why.",
        "messages": [{"role": "user", "content": f"<diff>\n{diff}\n</diff>"}],
    }))
```

The gate costs one cheap call and turns "a muddled commit message for a muddled commit" into a clear, early error. Each step's prompt does exactly one job.

## 5. Build and Run

`tern` now accepts free-form requests and routes them:

```console
$ tern "what does parse_header do?"            # → answer a question about code
$ tern "tests/test_parser.py is failing"       # → triage (chapter 4)
$ tern "review my uncommitted changes"         # → parallel review
$ tern "make it faster"                        # → unclear: ask the user
```

### The router

The router is a classification call with a closed set of routes, an escape hatch, and the information each route needs:

<!-- check: with 2 -->
```python
from typing import Literal

class Route(BaseModel):
    route: Literal["question", "triage", "review", "unclear"]
    target: str | None          # a file or test path, if the request names one
    clarifying_question: str | None

ROUTER_SYSTEM = """\
You route requests for a command-line coding assistant. Choose:
- question: the user wants to understand existing code.
- triage: the user reports a failing test or an error and wants to know why.
- review: the user wants feedback on changes they've made.
- unclear: you can't tell which of these they want, or what they want it about. \
Write one short clarifying_question in that case.
Set target to a file or test path only if the request names one."""

def route(request: str) -> Route:
    parsed = client.messages.parse(
        model=MODEL,
        max_tokens=1000,
        output_config={"effort": "low"},
        system=ROUTER_SYSTEM,
        messages=[{"role": "user", "content": request}],
        output_format=Route,
    )
    if parsed.parsed_output is None:
        return Route(route="unclear", target=None, clarifying_question="Could you rephrase that?")
    return parsed.parsed_output
```

And dispatch is plain Python, which makes every path visible and testable:

<!-- check: with 2 3 stub answer_question:str triage_from_request:str review_changes:str -->
```python
def handle(request: str, repo: Path) -> str:
    r = route(request)
    match r.route:
        case "question":
            return answer_question(request, repo, r.target)
        case "triage":
            return triage_from_request(request, repo, r.target)
        case "review":
            return review_changes(repo)
        case "unclear":
            return r.clarifying_question or "Could you say more about what you need?"
```

### Parallel review (sectioning)

Reviewing changes asks three different questions. Asked in one prompt, they compete for attention; asked separately, each reviewer can be specific, and they run at the same time:

<!-- check: with 2 3 -->
```python
from concurrent.futures import ThreadPoolExecutor

class Finding(BaseModel):
    file: str
    line: int | None
    severity: Literal["blocker", "warning", "nit"]
    message: str

class Findings(BaseModel):
    findings: list[Finding]

REVIEWERS = {
    "correctness": "Find bugs: wrong logic, unhandled errors, edge cases, broken invariants.",
    "security": "Find security problems: injection, unsafe deserialization, secrets in code, "
                "missing authorization checks, unsafe file paths.",
    "tests": "Find changes in behavior that no test covers, and tests that no longer test "
             "what their names say.",
}

def review_changes(repo: Path) -> str:
    diff = subprocess.run(["git", "diff"], cwd=repo, capture_output=True, text=True, check=True).stdout
    if not diff.strip():
        return "No uncommitted changes."

    def one(focus: str, instructions: str) -> list[Finding]:
        parsed = client.messages.parse(
            model=MODEL,
            max_tokens=8000,
            output_config={"effort": "medium"},
            system=f"You review a git diff for one concern only: {instructions} "
                   "Report only real problems, with the file and line from the diff. "
                   "An empty list is a good answer when there are none.",
            messages=[{"role": "user", "content": f"<diff>\n{diff}\n</diff>"}],
            output_format=Findings,
        )
        return parsed.parsed_output.findings if parsed.parsed_output else []

    with ThreadPoolExecutor(max_workers=len(REVIEWERS)) as pool:
        results = list(pool.map(lambda kv: one(*kv), REVIEWERS.items()))
    findings = [f for group in results for f in group]
    order = {"blocker": 0, "warning": 1, "nit": 2}
    findings.sort(key=lambda f: (order[f.severity], f.file, f.line or 0))
    return "\n".join(f"[{f.severity}] {f.file}:{f.line or '?'} {f.message}" for f in findings) or "No findings."
```

Combining is done in code: concatenate, sort by severity. No model call is needed to merge three lists. A rule of thumb: **don't use a model for anything code can do exactly.**

### Orchestrator-workers

Some tasks can't be split until you've looked at them. "Explain how authentication works in this repository" depends on which files are involved. An orchestrator call plans; code executes:

<!-- check: with 2 -->
```python
class Subtask(BaseModel):
    file: str
    question: str

class Plan(BaseModel):
    subtasks: list[Subtask]

def explain_topic(topic: str, repo: Path, file_list: list[str], max_workers: int = 4) -> str:
    plan = client.messages.parse(
        model=MODEL,
        max_tokens=4000,
        output_config={"effort": "medium"},
        system="Plan an explanation of a topic in a codebase. Choose at most 6 files from the "
               "list that are most relevant, and one specific question to ask about each.",
        messages=[{"role": "user", "content": f"Topic: {topic}\n<files>\n" + "\n".join(file_list) + "\n</files>"}],
        output_format=Plan,
    ).parsed_output
    if plan is None:
        raise ValueError("no plan")
    known = set(file_list)
    subtasks = [s for s in plan.subtasks if s.file in known][:6]        # validate the plan

    def work(s: Subtask) -> str:
        source = (repo / s.file).read_text(encoding="utf-8")
        return f"## {s.file}\n" + text_of(call({
            "model": MODEL, "max_tokens": 4000, "output_config": {"effort": "low"},
            "messages": [{"role": "user", "content": f'<file path="{s.file}">\n{source}\n</file>\n\n{s.question}'}],
        }))

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        notes = list(pool.map(work, subtasks))
    return text_of(call({
        "model": MODEL, "max_tokens": 8000, "output_config": {"effort": "medium"},
        "system": "Combine notes about individual files into one explanation of the topic, "
                  "for a developer new to this codebase. Cite files by path.",
        "messages": [{"role": "user", "content": f"Topic: {topic}\n\n" + "\n\n".join(notes)}],
    }))
```

The plan is model output, so it's validated like any other: files must exist in the list, and there's a hard cap on subtasks. The orchestrator can suggest anything; code decides what actually runs. This workflow makes at most eight calls, always.

**Try it.** Run `tern` on twenty varied requests you'd plausibly type, including a few deliberately vague ones. Log each route. What to look for: requests sent down the wrong path (a review request routed to `question`), and how often `unclear` is chosen. Then time `review_changes` against a sequential version of the same three calls: the parallel version should take roughly as long as the slowest reviewer, not the sum of all three.

## 6. What the Model Saw

Each call in a workflow sees *only what that call needs*. The router saw the request and nothing else: no files, no diff. Each reviewer saw the diff and one concern. Each worker saw one file and one question. The combiner saw the notes, not the original files.

That isolation is a feature. A smaller, focused context is cheaper (fewer input tokens), faster (shorter prefill) and usually better (no competing instructions). It's also a constraint: the combiner can't check a worker's claim against the file, because it never saw the file. If the combination step needs to verify something, it needs the evidence passed along, or a separate verification step.

Look at the total token cost across the workflow. For `explain_topic` with six files, the six file contents are each read exactly once, by one worker. A single-call version would read all six files in one large request, which is fine for six files and impossible for six hundred. Composition is also how you scale past the context window.

## 7. What the Code Guarantees

**Guaranteed by the code:**

- **A fixed maximum number of calls per workflow**, and so a maximum cost and latency. `explain_topic` makes at most 8; `review_changes` exactly 3.
- **Every route is handled.** The `match` covers all four routes, and the `Literal` type means a new route that isn't handled is a type error.
- **Gates stop bad intermediate results** from flowing into later steps.
- **Orchestrator plans are validated**: unknown files are dropped, and the number of subtasks is capped.
- **Combination that can be done exactly is done in code** (sorting, merging, counting), not by a model.

**Not guaranteed: the model only usually does it.**

- **That the router picks the right route.** A misrouted request gets a confident answer to the wrong question.
- **That reviewers find real problems and only real problems.** Each finding still needs checking (chapter 4's validator approach applies: does the file and line exist in the diff?).
- **That the plan picks the right files.** Validation ensures they exist, not that they're the relevant ones.
- **That errors don't compound.** Gates reduce compounding; they don't eliminate it.

## 8. Observe

**Trace a workflow as one unit.** A workflow is many calls, and debugging one needs all of them together. Give every workflow run an ID and record each step's request, response, timing and cost under it:

<!-- check: with 2 3 -->
```python
import uuid
from contextlib import contextmanager
from collections.abc import Iterator

@contextmanager
def workflow(name: str) -> Iterator[str]:
    run_id = f"{name}-{uuid.uuid4().hex[:8]}"
    start = time.perf_counter()
    try:
        yield run_id
    finally:
        print(f"[{run_id} finished in {time.perf_counter() - start:.1f}s]", file=sys.stderr)
```

Pass `run_id` to every `call()` inside the workflow and write it into each transcript. Chapter 20 turns this into proper distributed tracing; the idea starts here.

**Count routes.** Over a week of use, what fraction of requests go to each route? What to look for: a route that's never used (remove it), `unclear` above a few percent (the router prompt or the routes themselves may be confusing), and requests the user re-types immediately after an answer (a likely misroute).

**Measure each step's contribution.** For a chain, record how often each gate stops a run. A gate that never fires is costing a call for nothing; one that fires constantly means an upstream step is broken.

## 9. Break It

### Compound a chain

Build a five-step chain for a task that doesn't need it: extract the function names from a file, then their signatures, then their docstrings, then a summary of each, then a summary of the summaries. Run it on ten files and check each step's output. What to look for: an early mistake (a missed function in step 1) that every later step faithfully builds on, so the final output is fluent and incomplete. Then do the whole thing in one call and compare quality and cost.

### Misroute silently

Give the router requests that sit between two routes: "is this test supposed to fail?" (question or triage?), "check my fix" (review or triage?). Run each ten times. What to look for: inconsistency between samples on the same request. A router that's 50/50 on a request is telling you the routes overlap. Either sharpen the definitions in the prompt or make those requests `unclear`.

### Vote with correlated errors

Run a classification five times and take the majority, expecting the error rate to fall. Then try it on an input that's genuinely misleading, such as a test failure whose traceback points away from the real cause. What to look for: all five samples making the same mistake. Voting reduces *random* errors; it does nothing for errors every sample shares, because they come from the same model reading the same misleading input.

### An evaluator that rubber-stamps

Build an evaluator-optimizer loop for commit messages where the evaluator is asked "is this commit message good?". What to look for: it approves almost everything on the first round, including messages that break your rules. Then give it concrete, checkable criteria ("subject under 60 characters, imperative mood, body says why"), and better still, check the length in code. Evaluators need criteria as specific as the generators' instructions.

## 10. Improve It

**Start with one call.** Build the single-call version first and measure it. Split it into a workflow only when you can name what the split improves: a specific failure, cost, latency or the context limit.

**Give each step its own model and effort.** Routing and extraction rarely need the strongest model at high effort; the step that does the real reasoning might. Measure each step separately (chapter 8), and change one step at a time.

**Make steps checkable.** Prefer intermediate outputs code can validate: structured outputs, quotes, file paths. A gate that's a deterministic check is free and reliable; a gate that's another model call is neither.

**Cap everything.** Number of subtasks, number of evaluator rounds, total tokens per workflow run. A workflow whose cost depends on model output without a cap is an agent in disguise, without an agent's controls.

**Know when you've outgrown workflows.** When the code that decides the next step starts looking like "ask the model what to do next, then do it, in a loop", you're writing an agent. Part III does that on purpose, with the controls an agent needs.

## 11. Exercises

1. Apply the four-question test to five features you've seen in AI products. Which should have been workflows? Which genuinely needed agents?
2. Add a validation step to `review_changes` that drops findings whose file isn't in the diff, or whose line number isn't in a changed hunk. How many findings does it remove on a real diff?
3. Implement voting for the router: sample it three times in parallel and take the majority, falling back to `unclear` when all three disagree. What does it cost, and on which requests does it change the outcome?
4. Write an evaluator-optimizer loop for `commit_message` with at most three rounds, an evaluator with explicit criteria, and a code check for subject length. Log how many rounds each commit takes.
5. Write unit tests for `handle` with no model calls: replace `route` and the handlers with fakes and check that every route reaches the right handler. What does the `Literal` type catch that the tests don't?
6. Rewrite `review_changes` with `asyncio` and `AsyncAnthropic`, using a `TaskGroup`. What happens to the other reviewers when one raises an exception, compared with the thread version?

## 12. Checkpoint

You should now be able to answer these:

- What distinguishes a workflow from an agent?
- Name the five composition patterns and a task that suits each.
- Why do errors compound through a chain, and what do gates do about it?
- What are the four questions to ask before building an agent?
- Why does `explain_topic` validate the orchestrator's plan, and what does validation guarantee?
- When does voting reduce errors, and when doesn't it?

Next, [chapter 7](07-retrieval.md) solves a problem every one of these workflows has: finding the right context to put in front of the model, from a codebase far too large to send whole.
