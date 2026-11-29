# 13. Planning and Long-Horizon Work

## 1. Why This Exists

Short agent runs mostly succeed or fail on whether the model can do the task. Long runs fail in different ways. The agent loses track of what it was doing after twenty turns. It fixes the symptom and declares victory without running the tests. It spends its whole budget on the first sub-problem. It wanders off into an unrelated refactor. It gets stuck repeating the same failing command. Or it runs out of budget halfway through a multi-file change and leaves the repository broken.

None of these is solved by a smarter model alone, and none is solved by telling the model to "plan carefully". They're solved by structure in the harness: a visible plan the agent maintains, a definition of "done" that code checks, budgets the model can see, checkpoints you can roll back to, detection of loops, and a way for the agent to stop and ask. This chapter adds all of them to `tern`, so that a long run either finishes with verified work or stops cleanly with a clear account of where it got to.

## 2. Mental Model

### "The model stopped" is not "the task is done"

In chapter 9, a run ended when `stop_reason` was `end_turn`. That's when the model *decided* it was finished, which is a claim, not a fact. For a coding task, "done" has a checkable definition: the failing test passes, no other tests broke, the change is limited to what the task needed. **The harness should check that definition itself**, and treat "the model stopped" without passing the check as unfinished.

![Done means verified: the harness checks before accepting](../diagrams/ch13-verify.svg)

This is the single most effective change for long-horizon reliability: move "is it done?" from the model's judgment to code. The model still decides when to *try* to finish; the harness decides whether it *has*.

### Plans are state, not ceremony

Current models plan without being told to; adding "think step by step" or "plan before acting" to a prompt mostly causes over-planning (chapter 3). What helps is making the plan **visible and durable**: a short list the agent maintains through a tool, which the harness stores outside the context window and can show to a user. A visible plan does three things:

- **It survives context clearing and compaction** (chapters 11 and 12): the plan is re-readable even when the reasoning that produced it is gone.
- **It lets a person see progress** and intervene early when the plan is wrong.
- **It gives the harness something to check**: an item marked "done" that isn't, or a plan that hasn't changed in fifteen turns.

### Budgets the model can see

Chapter 9's limits stop a run. But a model that doesn't know about its budget can't pace itself: it explores thoroughly, then gets cut off mid-edit. Two complementary mechanisms:

- **Hard limits in the harness** (turns, seconds, dollars), checked before every call, using chapter 2's worst-case estimate so the budget can't be overshot.
- **A soft budget the model knows about**, so it can prioritize and wrap up gracefully. The API offers **task budgets** for this: you tell the model how many tokens it has for the task, and it sees a countdown as it works.

### Checkpoints make stopping safe

A run that stops halfway through changing four files leaves the repository in a state nobody intended. If the harness records a checkpoint before the agent starts changing things (a git commit on a scratch ref, or a stash), then any outcome can be inspected as one diff and undone with one command. Long runs need cheap undo more than they need anything else.

### Stuck is detectable

An agent that calls `run_tests` with the same arguments five times in a row, getting the same failure each time, isn't making progress. Neither is one that hasn't changed a file or its plan in ten turns. The harness can detect these patterns and intervene: tell the model what it's doing, ask it to change approach, or stop and ask the user.

## 3. The Interface

### Task budgets

A task budget gives the model a token allowance for the whole agentic task, distinct from `max_tokens` (a per-response ceiling the model isn't aware of). It's a beta feature, set in `output_config`, with a minimum of 20,000 tokens:

```python
with client.beta.messages.stream(
    model=MODEL,
    max_tokens=64000,
    betas=["task-budgets-2026-03-13"],
    output_config={"effort": "high", "task_budget": {"type": "tokens", "total": 200_000}},
    messages=[{"role": "user", "content": "Make tests/test_parser.py pass."}],
) as stream:
    response = stream.get_final_message()
```

The server tracks what the model generates and the tool results it reads during the task, and shows the model a countdown. The model uses it to pace itself: fewer exploratory calls when the budget is tight, wrapping up as it runs low. It's advisory (the model is aware of it, but nothing cuts it off at zero), which is why the harness keeps its own hard limits. In a normal loop that re-sends the full history, leave `remaining` unset and let the server track it; set it only if you rewrite history yourself and the server can no longer work out what's been spent.

### Effort for long tasks

Effort (chapter 1) matters more on long tasks than short ones. Higher effort means more thinking per turn and usually fewer wasted turns; lower effort means faster, cheaper turns that may need more of them. Long agentic coding work is usually run at `high` or `xhigh`, with the full task specification given up front. Measure rather than assume (chapter 19).

### Progress updates

Between tool calls, current models write brief notes on what they're doing. They arrive inside `thinking` blocks, empty by default; asking for readable thinking summaries returns them, which is useful for showing progress to a person watching a long run.

## 4. Small Example

The smallest version of "done means verified": the model must call a `finish` tool to end, and the harness checks before accepting.

```python
class FinishArgs(BaseModel):
    summary: str = Field(description="What you changed and why, for the person who asked")

def finish(repo: Path, target: str, a: FinishArgs) -> tuple[bool, str]:
    """Return (accepted, message). Only accept if the target test passes."""
    r = subprocess.run(["python", "-m", "pytest", "-q", target], cwd=repo,
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        return False, ("Not finished: the target test still fails.\n"
                       + (r.stdout + r.stderr)[-3000:] + "\nKeep working, or use ask_user if you're stuck.")
    return True, a.summary
```

When `finish` returns `False`, its message goes back to the model as an error result, and the loop continues. The model can't talk its way past the test.

## 5. Build and Run

`tern fix` now runs long tasks properly:

```console
$ tern fix tests/test_parser.py --budget 3.00
```

### A plan tool

```python
class PlanItem(BaseModel):
    text: str
    status: Literal["pending", "in_progress", "done", "blocked"]

class PlanArgs(BaseModel):
    items: list[PlanItem] = Field(description="The whole plan, in order. Replace it each time; keep it short.")

@dataclass
class RunState:
    repo: Path
    run_dir: Path
    target: str
    plan: list[PlanItem] = field(default_factory=list)
    plan_updated_turn: int = 0
    files_changed_turn: int = 0
    recent_calls: list[str] = field(default_factory=list)

def update_plan(state: RunState, turn: int, a: PlanArgs) -> str:
    if not 1 <= len(a.items) <= 12:
        raise ToolError("A plan has 1 to 12 items. Merge small steps.")
    if sum(i.status == "in_progress" for i in a.items) > 1:
        raise ToolError("Mark at most one item in_progress: the one you're working on now.")
    state.plan, state.plan_updated_turn = a.items, turn
    rendered = "\n".join(f"[{'x' if i.status == 'done' else ' '}] {i.text} ({i.status})" for i in a.items)
    (state.run_dir / "plan.md").write_text(rendered + "\n", encoding="utf-8")
    print(f"\nplan:\n{rendered}\n", file=sys.stderr)        # visible to the person watching
    return "Plan updated."
```

The plan is validated (a bounded length, one item in progress), written to the run directory where it survives any context management, and printed for whoever is watching. The model gets a one-line confirmation, not a copy of what it just wrote.

### Checkpoints with git

Before the agent's first edit, record the repository's state on a ref that doesn't touch the user's branches:

```python
def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

def checkpoint(repo: Path, run_id: str) -> str:
    """Snapshot the working tree (including uncommitted changes) without changing it."""
    git(repo, "add", "-A")
    tree = git(repo, "write-tree")
    git(repo, "reset", "-q")                                  # unstage again: leave the index as it was
    commit = git(repo, "commit-tree", tree, "-p", "HEAD", "-m", f"tern checkpoint {run_id}")
    git(repo, "update-ref", f"refs/tern/{run_id}", commit)
    return commit

def changes_since(repo: Path, commit: str) -> str:
    git(repo, "add", "-A")
    # Explicit prefixes: local settings such as diff.mnemonicPrefix change the defaults.
    diff = git(repo, "diff", "--cached", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", commit)
    git(repo, "reset", "-q")
    return diff

def restore(repo: Path, commit: str) -> None:
    """Put the working tree back exactly as it was at the checkpoint."""
    git(repo, "add", "-A")
    added = git(repo, "diff", "--cached", "--name-only", "--diff-filter=A", commit)
    git(repo, "reset", "-q")
    for name in added.splitlines():                          # files the agent created
        (repo / name).unlink()
    git(repo, "restore", "--source", commit, "--worktree", "--", ".")
```

`write-tree` and `commit-tree` record a snapshot of everything, including uncommitted work, as a commit on `refs/tern/<run_id>`, without switching branches or touching the user's history. At the end of any run, finished or not, `changes_since` shows exactly what the agent did as one diff, and `restore` undoes it: it deletes only the files the agent created, then restores every other file from the snapshot. (Reaching for `git clean` instead would also delete untracked files the user had before the run.) (This simple version assumes the user's index was clean before the run; exercise 2 handles the general case.)

### A stricter definition of done

`finish` now checks three things, not one:

<!-- check: with 3 4 -->
```python
def verify(state: RunState, base: str) -> list[str]:
    problems: list[str] = []
    r = subprocess.run(["python", "-m", "pytest", "-q", state.target], cwd=state.repo,
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        problems.append("The target test still fails:\n" + (r.stdout + r.stderr)[-2000:])
    full = subprocess.run(["python", "-m", "pytest", "-q", "-x"], cwd=state.repo,
                          capture_output=True, text=True, timeout=900)
    if full.returncode != 0:
        problems.append("Another test now fails:\n" + (full.stdout + full.stderr)[-2000:])
    diff = changes_since(state.repo, base)
    if not diff:
        problems.append("No files were changed.")
    elif diff.count("\n+") + diff.count("\n-") > 400:
        problems.append("The change is over 400 lines. Keep the fix minimal, or explain why it can't be.")
    return problems
```

The target passes, nothing else broke, and the change is non-empty and reasonably small. Each problem is described specifically enough for the model to act on. The thresholds are policy: a team might allow larger changes, or require a type check too.

### Detecting a stuck run

<!-- check: with 3 -->
```python
def stuck(state: RunState, turn: int, calls: list[ToolUseBlock]) -> str | None:
    for c in calls:
        state.recent_calls.append(f"{c.name}:{json.dumps(c.input, sort_keys=True)}")
    state.recent_calls = state.recent_calls[-12:]
    if state.recent_calls[-3:] and len(set(state.recent_calls[-3:])) == 1 and len(state.recent_calls) >= 3:
        return "You've made the same call three times in a row with the same result. Try a different approach."
    if turn - max(state.plan_updated_turn, state.files_changed_turn) >= 10:
        return ("Ten turns without changing a file or updating the plan. Update the plan with what "
                "you've learned, or use ask_user if you need information you can't find.")
    return None
```

When `stuck` returns a message, the harness appends it as a `[harness]` text block after the turn's tool results (chapter 11's append-only pattern). It's a nudge, not a stop: the hard limits still apply if nudges don't work.

### The loop, assembled

<!-- check: with 3 4 5 6 stub build_long_request:dict[str,Any] progress_report:str dispatch_long:ToolResultBlockParam -->
```python
@dataclass
class LongLimits:
    max_turns: int = 80
    max_cost_usd: float = 3.00
    max_finish_attempts: int = 3

def worst_case(request: dict[str, Any]) -> float:
    """Chapter 2: counted input at full price plus max_tokens of output."""
    n: int = client.messages.count_tokens(model=request["model"], system=request["system"],
                                            tools=request["tools"], messages=request["messages"]).input_tokens
    max_out: int = request["max_tokens"]
    p = PRICES[request["model"]]
    return (n * p.input + max_out * p.output) / 1_000_000

def run_long(state: RunState, task: str, limits: LongLimits = LongLimits()) -> Outcome:
    base = checkpoint(state.repo, state.run_dir.name)
    messages: list[MessageParam] = [{"role": "user", "content": task}]
    spent, finish_attempts = 0.0, 0
    for turn in range(1, limits.max_turns + 1):
        request = build_long_request(messages)
        if spent + worst_case(request) > limits.max_cost_usd:
            return Outcome("budget", progress_report(state, base), turn, spent)
        response = call(request)
        spent += cost(MODEL, response.usage)
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason in ("refusal", "max_tokens"):
            kind: Literal["refused", "truncated"] = "refused" if response.stop_reason == "refusal" else "truncated"
            return Outcome(kind, progress_report(state, base), turn, spent)
        calls = [b for b in response.content if b.type == "tool_use"]
        if not calls:                                    # stopped without calling finish
            messages.append({"role": "user", "content": "[harness] To end the task, call finish. "
                             "If you can't complete it, call ask_user and explain what's blocking you."})
            continue
        results: list[ToolResultBlockParam] = []
        for c in calls:
            if c.name == "finish":
                finish_attempts += 1
                problems = verify(state, base)
                if not problems:
                    return Outcome("done", changes_since(state.repo, base), turn, spent)
                if finish_attempts >= limits.max_finish_attempts:
                    return Outcome("turn_limit", progress_report(state, base), turn, spent)
                results.append({"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                                "content": "Not finished:\n- " + "\n- ".join(problems)})
            else:
                results.append(dispatch_long(state, turn, c))
        note = stuck(state, turn, calls)
        content: list[Any] = [*results, *([{"type": "text", "text": f"[harness] {note}"}] if note else [])]
        messages.append({"role": "user", "content": content})
    return Outcome("turn_limit", progress_report(state, base), limits.max_turns, spent)
```

Every way out of this loop returns something useful. A finished run returns the verified diff. A run that hits a limit, refuses, or fails verification three times returns a progress report: the plan's state from `plan.md`, the diff so far, and how to restore the checkpoint. Nobody is left guessing what happened to their repository.

`build_long_request` is chapter 11's request builder with the task budget added (`"task_budget": {"type": "tokens", "total": ...}` in `output_config`, plus its beta), and `dispatch_long` is chapter 10's dispatcher extended with `update_plan`, the run-notes tools from chapter 12, and an `ask_user` tool that ends the turn with a question.

**Try it.** Give `tern fix` a bug whose fix needs changes in two files, and run it with a generous budget and with a tight one. What to look for: how the plan evolves (print it every time it changes), whether the model calls `finish` before running the tests itself and gets rejected, and how the tight-budget run ends. Is its progress report enough for you to pick up where it stopped?

## 6. What the Model Saw

The model saw the same prefix as before, plus three new tools (`update_plan`, `finish`, `ask_user`) and, with a task budget, a countdown of tokens remaining that the server inserted as it worked.

When it called `finish` too early, it saw an error result: "Not finished: the target test still fails", followed by the test output. That's information it can act on, and it arrived exactly at the moment it was trying to stop.

When it repeated itself, it saw a `[harness]` note after the tool results. The note is clearly marked as coming from the harness, not from a tool, and it's appended, never inserted earlier, so it doesn't disturb the cache or the model's earlier reasoning.

What it didn't see: the checkpoint. The snapshot exists entirely outside the model's world, and it doesn't need to know about it. Safety mechanisms that don't depend on the model's cooperation are the ones that hold.

## 7. What the Code Guarantees

**Guaranteed by the harness:**

- **A run reported as done has passed verification**: the target test passes, the full suite passes, and the change is non-empty and under the size limit.
- **The cost limit is never exceeded.** Each call's worst case is checked before the call is made.
- **Every run, however it ends, can be inspected as one diff and undone**, from the checkpoint taken before the first change.
- **Every run that doesn't finish ends with a progress report** (plan, diff, how to restore).
- **The plan is always on disk and visible**, whatever happens to the context.
- **Repetition and stagnation are detected** and reported to the model.

**Not guaranteed: depends on the model and the tests.**

- **That passing tests mean a correct fix.** The tests define done. A fix that games a weak test (special-casing its input) passes verification. Chapter 21's evals and a human review catch what tests don't.
- **That the plan is good**, or that the model follows it.
- **That nudges work.** A stuck model may stay stuck until a limit stops it.
- **That the model paces itself well against the task budget.** It's aware of the budget; using it wisely is judgment.

## 8. Observe

**Record why runs end.** For every run: the outcome, the number of `finish` attempts and why each was rejected, how many stuck nudges fired, and cost. Over many runs, the distribution says where long-horizon work fails. Many rejections for "another test now fails" means the agent doesn't run the full suite before finishing. Many budget stops means tasks are bigger than budgets, or the agent explores inefficiently.

**Watch plans change over a run.** Save every version of the plan with its turn number. What to look for: plans that never change after turn 2 (the agent isn't learning), plans that grow without bound (scope creep), and items marked done long before the test passes (premature optimism).

**Read the progress reports.** For runs that didn't finish, would a developer be able to continue from the report? If not, improve what the report includes.

## 9. Break It

### Declare success without checking

Remove the `finish` requirement: let `end_turn` end the run as in chapter 9. Give the agent a bug that has an obvious-looking but wrong fix (a test that fails for two reasons, where fixing the visible one isn't enough). What to look for: runs that end "done" with the test still failing, the final message confidently describing a fix. Restore `finish` and watch the same runs get rejected and continue.

### Ask for a plan in the prompt

Add "Before doing anything, write a detailed step-by-step plan, and think step by step at every stage" to the system prompt. What to look for: longer first turns, plans with more steps than the task needs, and more output tokens overall, without a better success rate. Current models plan on their own; telling them to do it more mostly buys verbosity.

### Run out of budget mid-change

Set the budget very low on a two-file fix. What to look for: the run stops after editing one file, leaving the code inconsistent. Then check the progress report and restore from the checkpoint. Without the checkpoint, someone would have to work out by hand which changes the agent made.

### Game the test

Write a test that checks only one input value, then ask `tern` to make it pass. What to look for: a fix that special-cases that exact value. Verification passes, because the test is all verification knows about. The definition of done is only as good as the checks behind it.

## 10. Improve It

**Strengthen the definition of done per task type.** For a bug fix: the target test passes and nothing else breaks. For a feature: new tests exist and pass. For a refactor: behavior is unchanged (the full suite passes), and the diff touches only the intended files. Encode each as a `verify` function.

**Review the diff with a second model.** Before accepting `finish`, have a separate, cheaper call review the diff against the task with a narrow rubric: does the change special-case test inputs? Does it touch unrelated code? (Chapter 14 makes this a reviewer sub-agent.) It's not a guarantee, but it catches some of what tests don't.

**Escalate in stages.** First stuck signal: a nudge. Second: ask the model to rewrite its plan. Third: `ask_user`, or stop with a progress report. Each stage costs more of a person's attention, so use them in order.

**Size budgets from data.** Use the distribution of cost per successful run (chapter 8's harness) to set budgets: the 90th percentile of successful runs is a reasonable starting limit, and runs that pass it are worth reading.

**Keep the full task up front.** Long-horizon models do best with the whole task, its constraints and its definition of done stated at the start, rather than discovering requirements partway through.

## 11. Exercises

1. Add an `ask_user` tool that, in the CLI, prints the question and reads an answer from stdin, then continues the run. What should it do when `tern` runs non-interactively?
2. Make `checkpoint` work when the user has staged changes: save and restore the index state as well as the working tree, so the user's staging is exactly as they left it.
3. Write a test suite for `stuck` using sequences of fake tool calls: three identical calls, alternating calls, ten turns with no plan update. No model needed.
4. Run `tern fix` on five bugs with task budgets of 50,000, 100,000 and 200,000 tokens. Record success and cost. Does the model visibly change behavior as the budget shrinks?
5. Implement the reviewer from section 10 as a single structured-output call returning `{special_cases_tests: bool, unrelated_changes: bool, notes: str}`. Run it on the "game the test" experiment. Does it catch it?
6. Write `progress_report(state, base)`: the plan, a diff summary (files and lines changed), and the exact command to restore the checkpoint. Then hand three reports from unfinished runs to someone else and see whether they can continue from them.

## 12. Checkpoint

You should now be able to answer these:

- Why isn't `end_turn` the same as "done", and what does `tern` check instead?
- What does a visible plan give you that a model's internal planning doesn't?
- What's the difference between a task budget and the harness's cost limit, and why have both?
- How does `tern` checkpoint a repository without touching the user's branches, and why does that matter for long runs?
- What patterns indicate a stuck run, and how does the harness respond?
- What can a passing verification still miss?

Next, [chapter 14](14-multi-agent-systems.md) splits work across several agents: sub-agents with their own contexts for searching and reviewing, and when splitting helps and when it costs more than it saves.
