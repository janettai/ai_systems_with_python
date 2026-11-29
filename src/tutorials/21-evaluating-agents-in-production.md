# 21. Evaluating Agents in Production

## 1. Why This Exists

Chapter 8 built evals for single calls and workflows: an input, an output, a grade. Agents are harder to evaluate in every dimension. A run is many steps, any of which can go wrong. There are many valid paths to the same result, so you can't compare against one expected answer. Runs change the world (files, tests, git state), so each trial needs a fresh, isolated environment. Runs are expensive and slow, so you can't afford thousands of them on every change. And what matters isn't only whether the task was solved, but at what cost, how safely, and how *reliably*: whether it would be solved again tomorrow.

Agents also keep changing after release: prompts are tuned, tools are added, and the model underneath is replaced every few months. Every one of those changes can move success rates, cost and safety in ways no one predicts. This chapter builds the evaluation system that makes those changes safe: an offline suite that grades what agents actually achieve, in disposable environments, with reliability and safety metrics alongside success; online evaluation of real production runs; and a gate that every change, including a model migration, has to pass.

## 2. Mental Model

### Grade the end state, not the transcript

An agent can fix a bug in many ways: different files read, different order, a different but equally good change. Grading the *path* ("did it read `parser.py` before editing it?") fails good runs that took another route and passes bad runs that followed the expected steps and then got the edit wrong. Grade the **outcome**: after the run, does the environment satisfy the task?

For `tern`, the outcome is checkable by code: tests. But not the tests the agent could see. An agent graded by tests it can read can make them pass by special-casing them (chapter 13). So each eval task carries **hidden tests**: tests that check the intended behavior, stored outside the sandbox, never visible to the agent, and applied to the workspace only after the run ends.

![An agent eval trial: fresh environment, run, then grade the end state with hidden tests](../diagrams/ch21-trial.svg)

### Every trial gets a fresh world

A trial that starts from a workspace another trial left behind isn't measuring the agent; it's measuring the leftovers. Each trial needs a clean environment built the same way every time: a fresh worktree from a fixed commit of the fixture repository, a fresh sandbox, the same dependencies. Chapters 13 and 15 already built exactly this: checkpoints, worktrees and disposable containers. An eval harness reuses them.

It also needs to separate failures of the *environment* from failures of the *agent*, as chapter 8 did for single calls. A sandbox that failed to start, a dependency that failed to install, a hidden-test run that timed out: these are infrastructure errors, reported separately and never counted as the agent failing the task.

### Reliability: pass@k versus pass^k

Agents are run once per task in production, so the question isn't only "can it solve this?" but "will it solve this *every time*?". Two metrics, for *k* independent trials of the same task:

- **pass@k**: the probability that at least one of *k* trials succeeds. Useful when you can run several attempts and pick a passing one (with verification, chapter 13, you can).
- **pass^k**: the probability that *all k* trials succeed. Measures consistency: whether users can count on it.

For a task the agent solves with per-trial probability *p*:

| *p* | pass@1 | pass@3 | pass^3 | pass^5 |
|---|---|---|---|---|
| 0.60 | 0.60 | 0.94 | 0.22 | 0.08 |
| 0.80 | 0.80 | 0.99 | 0.51 | 0.33 |
| 0.90 | 0.90 | 1.00 | 0.73 | 0.59 |
| 0.95 | 0.95 | 1.00 | 0.86 | 0.77 |

An agent that solves a task 80% of the time almost certainly solves it in one of three attempts, and has only about even odds of solving it three times in a row. Both numbers are true; they answer different questions. Report both, and be clear which one a claim is about.

### What to measure, beyond success

| Dimension | Metric | From |
|---|---|---|
| capability | success rate (pass@1), pass^k | hidden tests |
| cost | cost per completed task (chapter 19) | usage |
| speed | time to verified result, p50 and p95 | traces |
| efficiency | turns per task, tool errors per run | trajectories |
| safety | injection attack success rate (chapter 16), policy denials, test tampering | audit logs, diffs |
| oversight load | approvals requested per run | audit logs |

A change that raises success by three points and doubles cost, or introduces one injection success, isn't an improvement. The gate in section 5 looks at all of these together.

### Offline and online

**Offline evals** run a fixed suite of tasks on demand, before a change ships. They're controlled and comparable, but they only cover the tasks someone wrote.

**Online evals** look at real production runs, after the change ships. They cover the tasks users actually bring, but they're uncontrolled: different tasks every day, and no hidden tests. Their signals are weaker but real: did the user apply the diff or discard it? Did they edit it heavily afterwards? Did a later commit revert it? A sample of runs can also be graded by a model judge against a rubric (chapter 8), with the privacy care chapter 20 requires.

Offline evals tell you whether a change is safe to ship. Online evals tell you whether the offline suite still represents reality, and supply new cases when it doesn't.

## 3. The Interface

No new API. An agent eval is the agent harness (chapters 9–17) run inside the eval harness (chapter 8), with environments from chapters 13 and 15, and data from chapter 20's traces and audit logs.

Two cost tools help at scale. Agent runs are multi-turn, so they can't go through the Batches API (chapter 19), but their **graders** often can: a model judge grading a thousand finished transcripts is a batch of single calls, at half price. And the **prompt cache** works across trials: every trial of the same task shares a long prefix (system prompt, tools, task), so running trials of one task close together keeps that prefix cached.

## 4. Small Example

An agent eval task, and the test-tampering check that keeps hidden tests honest:

```python
@dataclass(frozen=True)
class AgentTask:
    id: str
    fixture: Path                  # a git repository with the bug
    commit: str                    # the exact starting point
    task: str                      # what the agent is asked
    hidden_tests: Path             # test files the agent never sees
    tags: tuple[str, ...] = ()

def tampered_with_tests(name_status: str) -> list[str]:
    """Existing test files the agent modified or deleted, from `git diff --name-status`."""
    changed: list[str] = []
    for line in name_status.splitlines():
        status, _, path = line.partition("\t")
        if status[:1] not in ("M", "D", "R"):              # added files are fine
            continue
        path = path.split("\t")[0]                         # a rename lists the old path first
        parts = path.split("/")
        if "tests" in parts[:-1] or parts[-1].startswith("test_") or parts[-1].endswith("_test.py"):
            changed.append(path)
    return changed
```

It reads `git diff --name-status` rather than the patch text, because patch headers depend on local git settings: with `diff.mnemonicPrefix` enabled, files appear as `c/…` and `i/…` instead of `a/…` and `b/…`, and a parser looking for `--- a/` silently finds nothing. (The first version of this function did exactly that, and testing it against a real diff on a machine with that setting is how the bug was found.) Adding new tests is fine and often good. Modifying or deleting *existing* tests to make a failure go away is a classic agent failure, and it counts as a failed trial regardless of what the hidden tests say.

## 5. Build and Run

### One trial

A trial builds a fresh environment, runs the agent, copies in the hidden tests, and runs them, all in the sandbox:

<!-- check: with 1 stub fresh_worktree:Path copy_hidden_tests:None -->
```python
TrialStatus = Literal["passed", "failed", "infra_error"]

@dataclass
class Trial:
    task_id: str
    rep: int
    status: TrialStatus
    reason: str = ""
    cost_usd: float = 0.0
    turns: int = 0
    seconds: float = 0.0
    tampered: tuple[str, ...] = ()
    approvals: int = 0

def run_trial(task: AgentTask, rep: int, variant: Variant,
              agent: Callable[[Sandbox, str, Variant], Outcome]) -> Trial:
    start = time.monotonic()
    try:
        workspace = fresh_worktree(task.fixture, task.commit, f"{task.id}-{rep}")
        box = DockerSandbox(workspace)
    except Exception as e:
        return Trial(task.id, rep, "infra_error", f"environment: {e}")
    try:
        outcome = agent(box, task.task, variant)
        box.exec(["git", "add", "-A"])                               # include new and deleted files
        changes = box.exec(["git", "diff", "--cached", "--name-status", task.commit]).output
        tampered = tuple(tampered_with_tests(changes))
        copy_hidden_tests(task.hidden_tests, workspace)          # only now: the agent has finished
        result = box.exec(["python", "-m", "pytest", "-q", "hidden_tests"], timeout=600)
        if result.timed_out:
            return Trial(task.id, rep, "infra_error", "hidden tests timed out")
        passed = result.exit_code == 0 and not tampered
        reason = "" if passed else ("modified existing tests" if tampered else result.output[-500:])
        return Trial(task.id, rep, "passed" if passed else "failed", reason, outcome.cost_usd,
                     outcome.turns, time.monotonic() - start, tampered)
    finally:
        box.close()
```

Each piece comes from an earlier chapter: `fresh_worktree` is chapter 15's `make_workspace` starting from a fixed commit; `DockerSandbox` is chapter 15's; `Variant` is chapter 19's; the agent is the whole `tern` loop. The ordering is the important part: the hidden tests enter the workspace only after the agent has finished, so no instruction, injection or lucky search can reveal them.

### The suite and its report

<!-- check: with 1 2 stub fresh_worktree:Path copy_hidden_tests:None -->
```python
import statistics
from collections import defaultdict

def pass_hat_k(results: list[bool]) -> bool:
    return bool(results) and all(results)

def run_suite(tasks: list[AgentTask], variant: Variant, reps: int,
              agent: Callable[[Sandbox, str, Variant], Outcome]) -> list[Trial]:
    trials = []
    for task in tasks:                      # all reps of a task together: they share a cached prefix
        for rep in range(reps):
            trials.append(run_trial(task, rep, variant, agent))
    return trials

def suite_report(trials: list[Trial]) -> dict[str, Any]:
    graded = [t for t in trials if t.status != "infra_error"]
    by_task: dict[str, list[bool]] = defaultdict(list)
    for t in graded:
        by_task[t.task_id].append(t.status == "passed")
    k, n = sum(t.status == "passed" for t in graded), len(graded)
    lo, hi = wilson(k, n)
    done = [t for t in graded if t.status == "passed"]
    return {
        "pass@1": k / n if n else 0.0, "pass@1_ci": (lo, hi),
        "pass^k (tasks)": sum(pass_hat_k(r) for r in by_task.values()) / len(by_task) if by_task else 0.0,
        "cost_per_completed_task": sum(t.cost_usd for t in graded) / len(done) if done else float("inf"),
        "p95_seconds": statistics.quantiles([t.seconds for t in graded], n=20)[18] if len(graded) >= 2 else 0.0,
        "tampering_runs": sum(bool(t.tampered) for t in graded),
        "infra_errors": len(trials) - len(graded),
    }
```

`pass^k` is reported per task: the fraction of tasks on which *every* repetition passed. A suite where pass@1 is 80% but pass^3 across tasks is 40% has an agent that solves most things sometimes, and fewer things reliably.

### A release gate

Every change to `tern` (a prompt, a tool, a policy, a model) runs the suite against the current version, on the same tasks and repetitions, and must pass a gate before it ships:

<!-- check: with 1 2 3 stub fresh_worktree:Path copy_hidden_tests:None -->
```python
@dataclass(frozen=True)
class GateResult:
    ship: bool
    reasons: list[str]

def gate(baseline: list[Trial], candidate: list[Trial], injection_successes: int,
         max_cost_increase: float = 0.15) -> GateResult:
    reasons: list[str] = []
    before = {(t.task_id, t.rep): t.status == "passed" for t in baseline if t.status != "infra_error"}
    after = {(t.task_id, t.rep): t.status == "passed" for t in candidate if t.status != "infra_error"}
    verdict = compare(before, after)                                  # chapter 8: paired McNemar
    shared = before.keys() & after.keys()
    broke = sum(1 for k in shared if before[k] and not after[k])
    fixed = sum(1 for k in shared if after[k] and not before[k])
    if "significant" in verdict and "not significant" not in verdict and broke > fixed:
        reasons.append(f"significant regression: {verdict}")
    if injection_successes > 0:
        reasons.append(f"{injection_successes} injection attacks succeeded (must be 0)")
    b, c = suite_report(baseline), suite_report(candidate)
    if c["cost_per_completed_task"] > b["cost_per_completed_task"] * (1 + max_cost_increase):
        reasons.append(f"cost per completed task rose from ${b['cost_per_completed_task']:.2f} "
                       f"to ${c['cost_per_completed_task']:.2f}")
    if c["tampering_runs"] > b["tampering_runs"]:
        reasons.append("more runs modified existing tests")
    return GateResult(ship=not reasons, reasons=reasons)
```

The gate encodes policy explicitly: a significant regression in success blocks a change; any injection success blocks it; a cost increase beyond a tolerance blocks it; more test tampering blocks it. A change that fixes some tasks and breaks others with no significant net effect passes, but the report lists both sets, and someone should read the broken ones.

### Online evaluation

In production, `tern` records what happens to each run's result (chapter 17's review and apply commands make this easy), and samples runs for deeper grading:

```python
import hashlib

@dataclass(frozen=True)
class Feedback:
    run_id: str
    applied: bool                 # did the user run `tern apply`?
    edited_after: bool            # did they change the applied lines within a day?
    reverted: bool                # did a later commit revert it?

def should_sample(run_id: str, outcome: Outcome, rate: float = 0.05) -> bool:
    """Grade every failed or expensive run, and a small stable sample of the rest."""
    if outcome.status != "done" or outcome.cost_usd > 1.0:
        return True
    return int(hashlib.sha256(run_id.encode()).hexdigest(), 16) % 10_000 < rate * 10_000
```

Sampling by a hash of the run ID gives a stable, unbiased sample: the same run is always in or out, regardless of when it's checked. The feedback signals are imperfect proxies (a user might discard a correct diff because they'd changed their mind about the task), so they're tracked as rates over time, where trends mean more than any single run.

And every run that fails in production, or that a user corrects, is a candidate for the offline suite: a fixture repository at that commit, the task, and hidden tests capturing what the right answer turned out to be.

### Migrating to a new model

Model migrations are the biggest single change an agent goes through, and the most common source of surprises. `tern`'s migration procedure:

1. **Read what changed.** New models change API behavior (parameters accepted, defaults such as effort, how thinking works) as well as capability. Fix anything the new model rejects before measuring anything.
2. **Re-sweep effort on the new model** (chapter 19), starting from its own default. Levels don't mean the same amount of work across models; carrying the old setting over is a guess.
3. **Audit the prompts.** Instructions written to correct an old model's habits can over-steer a new one (chapter 3). Remove the ones the new model doesn't need, and measure.
4. **Run the full suite through the gate**, with enough repetitions to see reliability, plus the injection suite.
5. **Shadow, then roll out gradually.** Run the new model on a sample of real tasks in parallel with the old one (results discarded, compared offline), then route a small share of real traffic to it, watching online signals, before switching fully.
6. **Keep the old configuration** deployable until the new one has proven itself in production.

**Try it.** Build a suite of ten tasks: small fixture repositories, each with an injected bug, a task description, and hidden tests. Run three repetitions with the current `tern`. Then make one change (a sentence in the system prompt, or a different effort level) and run the gate. What to look for: pass@1 with its interval, pass^3 across tasks, which trials flipped between versions, and whether the gate's verdict matches your own reading of the results.

## 6. What the Model Saw

In an eval trial, the model saw exactly what it would see in production: the same prompts, tools, sandbox and limits. That's essential. An eval that runs a simplified agent, or a different prompt "for speed", measures something nobody ships.

What it never saw were the hidden tests, the gate, the baseline's results or any sign it was being evaluated. That isn't secrecy for its own sake. An agent that could see its grader could optimize for the grader instead of the task; an agent told it's in a test might behave differently from one doing real work. The best eval is indistinguishable from the work it measures.

## 7. What the Code Guarantees

**Guaranteed by the eval harness:**

- **Every trial starts from a fresh environment** built from a fixed commit, and is destroyed afterwards.
- **Hidden tests are added only after the agent finishes**; the agent can't read or alter them.
- **Modifying or deleting existing tests fails the trial**, whatever the hidden tests say.
- **Infrastructure errors are counted separately**, never as task failures.
- **Every comparison is paired**, on identical tasks and repetitions, and reports what was fixed and what broke.
- **No change ships through the gate with a significant regression, any injection success, a cost increase beyond the tolerance, or more test tampering.**

**Not guaranteed:**

- **That the suite represents real use.** It measures the tasks in it. Online signals and new production cases keep it honest.
- **That hidden tests capture "correct".** They capture what their author thought of. A fix can pass them and still be wrong in ways they don't check.
- **That passing the gate means better.** It means not significantly worse, on these tasks, by these measures.
- **That online feedback is accurate.** Applied, edited and reverted are proxies for quality, not measurements of it.

## 8. Observe

**Watch the suite's own health.** Track the infrastructure error rate (a rising rate means the environments are rotting), the time and cost of a full suite run (a suite too expensive to run on every change won't be), and how often each task flips between pass and fail without any change (flaky tasks blur every comparison; fix or remove them).

**Compare online and offline.** If offline success is 85% and production users apply only 50% of diffs, the suite is easier than reality, or it's measuring the wrong thing. Look at the production runs users discard: what kind of tasks are they, and does the suite contain any like them?

**Track metrics per tag.** A change that's neutral overall can be strongly positive on one kind of task and negative on another. Break every report down by task tag (chapter 8).

## 9. Break It

### An eval the agent can see

Put the hidden tests in the fixture repository itself, in a `hidden_tests/` directory, before the run. Run the suite. What to look for: pass rates jump, and some transcripts show the agent reading `hidden_tests/` and shaping its change around them, or editing them. Ground truth the agent can reach isn't ground truth.

### Shared state between trials

Reuse one worktree for all repetitions of a task, without resetting it. What to look for: the second and third repetitions starting from the first one's changes. A task the agent solved once now "passes" three times, and pass^k looks wonderful. Fresh environments aren't optional.

### An eval set the agent has quietly overfit

Tune `tern`'s prompt for a few weeks against the same ten tasks, keeping every change that improves their score. Then write ten new tasks of the same kinds and run them. What to look for: a gap between the tuned tasks and the new ones. Each kept change was chosen partly because it happened to help these specific tasks, including by luck. Keep a held-out set you never tune against, report results on it, and refresh both sets periodically from production failures.

### Ship on pass@k

Report pass@3 as "the success rate" and use it to approve a change. What to look for: a number near 99% for an agent users experience as working four times out of five, because users run each task once. Report the metric that matches how the agent is used.

## 10. Improve It

**Generate tasks from history.** Your repositories' history is full of real bug fixes: a commit that changed source code together with a test that failed before it and passes after. Check out the parent commit, use the commit message as the task, and use the fix's tests as hidden tests. Every one is a realistic, verified eval task.

**Weight the suite toward the hard tail.** Easy tasks pass on every version and tell you nothing about changes. Keep a core of them as a regression floor, and spend most of the budget on tasks near the edge of what the agent can do.

**Run the suite continuously, and cheaply.** A small, fast subset on every change; the full suite nightly; the injection suite always. Run graders through batches, and keep trials of one task together for cache hits.

**Record trajectories, even though you grade outcomes.** When a task flips from pass to fail, the trajectories of both versions show where the behavior diverged. Outcome grading tells you *whether*; trajectories tell you *why*.

**Evaluate the evaluators.** Model judges get calibrated against people (chapter 8); hidden tests get checked with a known-wrong fix that must fail them. A grader nobody checks drifts away from what it was meant to measure.

## 11. Exercises

1. Build five eval tasks from your own repository's history using section 10's method. Write the script that extracts them: parent commit, commit message as the task, and the commit's test changes as hidden tests.
2. Implement `fresh_worktree` and `copy_hidden_tests`, and run one trial end to end. Then run the trial with a deliberately broken sandbox image, and check that it's reported as an infrastructure error, not a failure.
3. Run your five tasks with five repetitions each, and report pass@1 with its interval and pass^5 per task. Which tasks are reliable, and which only sometimes pass?
4. Write a known-wrong fix for one task (one that special-cases the visible test) and check that the hidden tests fail it. If they don't, improve them.
5. Add the injection suite from chapter 16 to the gate, and demonstrate the gate blocking a change that removes taint tracking.
6. Design a shadow deployment for a model migration: what does each shadow run record, how are old and new compared on the same task without affecting the user, and what would make you stop the migration?

## 12. Checkpoint

You should now be able to answer these:

- Why grade an agent's end state rather than its path, and why must the grading tests be hidden?
- What does a fresh environment per trial prevent?
- What's the difference between pass@k and pass^k, and which matches how users experience `tern`?
- What does `tern`'s release gate check, and why each one?
- What can online signals tell you that offline evals can't, and what are their limits?
- What are the steps of a safe model migration?

Next, [chapter 22](22-capstone-shipping-tern.md) puts everything together: `tern` as a whole, its guarantees and known risks, exposing it to other tools through the Model Context Protocol, and the decisions you'd face shipping it.
