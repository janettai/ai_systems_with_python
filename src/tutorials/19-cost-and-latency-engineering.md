# 19. Cost and Latency Engineering

## 1. Why This Exists

Chapter 2 put a price and a stopwatch on a single call. Since then, `tern` has grown into an agent that makes dozens of calls per task, delegates to sub-agents, verifies its work and runs as a service for many users. Its cost and latency are now properties of a whole system, and they're product requirements: a fix that costs $5 and takes twenty minutes is a different product from one that costs 40 cents and takes three.

The trap in this area is optimizing the wrong number. Cost per call goes down when you switch to a cheaper model, and cost per *task* can go up, because the cheaper model needs more turns and fails more often. Latency per call goes down when you cap output, and time to a *working fix* goes up, because answers get cut off. This chapter measures the right numbers (cost per completed task, time to a verified result, and their distributions), works through the levers in the order that's safest to pull them, and uses chapter 8's evals to decide which changes are real improvements.

## 2. Mental Model

### Cost per completed task

The number that matters is:

```text
cost per completed task = total spend on all attempts / number of tasks completed successfully
```

Failed attempts count in the numerator. Retries count. Verification, sub-agents and judges count. Here's why it matters, with illustrative numbers (assumptions for the sake of the arithmetic, not measurements):

| Configuration | Turns per run | Input (mostly cached) | Output | Cost per run | Success | **Cost per completed task** |
|---|---|---|---|---|---|---|
| Opus 5.5, medium effort | 14 | 422,000 tokens | 9,000 | $0.464 | 85% | **$0.546** |
| Sonnet 5.5, medium effort | 30 | 1,144,000 tokens | 20,000 | $0.538 | 70% | **$0.769** |

The model with half the price per token cost more per run, because it took twice the turns and re-read a longer history on each one, and it cost 41% more per completed task, because it succeeded less often. Per-token price lists don't predict this ranking; only measurement on your own tasks does.

![Cost per run versus cost per completed task](../diagrams/ch19-per-task.svg)

(Per run, with Opus 5.5 prices: 380,000 cache-read tokens × $0.20/M + 40,000 cache-write tokens × $5.00/M + 2,000 uncached × $4.00/M + 9,000 output × $20/M = $0.464. With Sonnet 5.5 prices: 1,050,000 × $0.10/M + 90,000 × $2.50/M + 4,000 × $2.00/M + 20,000 × $10/M = $0.538.)

### Latency is a distribution, and users feel the tail

Report latency as percentiles (chapter 2): the median says what's typical, the 95th percentile says what users regularly put up with. For an agent, measure three things:

- **time to first event**: how long before anything appears (queueing, sandbox start, the first model call's prefill);
- **time to first text**: when the user sees the agent's progress;
- **time to a verified result**: what the user actually wanted.

### The order to pull levers

Some changes cut cost or latency without any risk to quality. Others trade quality for savings. Do the free ones first, and treat each trade as an experiment:

![Free wins first, then trade-offs, each checked against the eval](../diagrams/ch19-levers.svg)

**Free (no quality risk):**

1. **Prompt caching** (chapter 11): the biggest single lever for agent loops. Verify the hit rate.
2. **Input hygiene**: bounded tool outputs, focused retrieval, tool definitions loaded on demand (chapters 7, 10, 11).
3. **Loop hygiene**: sub-agents for bulky, self-contained reading (chapter 14); compaction for very long runs. Note what's *not* here: clearing old tool results makes room in the context window, but each clearing rewrites the cached prefix, so with caching on it often costs more than it saves. Use it for room, not for money.
4. **Output hygiene**: ask for the output shape you need. Not a tight `max_tokens`: that cuts answers off, and a cut-off attempt is a failed attempt.
5. **Batch processing**: half price for work nobody is waiting for.

**Trade-offs (measure each against the eval):**

6. **Effort**: lower effort, less thinking, fewer tokens, faster turns. Often the largest trade-off lever, and frequently free on easy workloads.
7. **Task budgets** (chapter 13): the model paces itself to a token allowance.
8. **Model choice**: last, and priced in cost per completed task, including "the stronger model at lower effort".
9. **Multi-model designs**: routing, escalation and sub-agents on cheaper models (chapters 6 and 14).

### Escalate instead of choosing

When you have a reliable signal of failure (tests, a validator, chapter 13's verification), you don't have to pick one setting for everything. Run every task at a cheaper setting and re-run only the failures at a more expensive one. With illustrative numbers: suppose low effort costs 55% as much per run and succeeds 75% of the time, and medium effort succeeds on 40% of the tasks low effort failed.

```text
medium for everything:              $0.464 per run,  85% success  →  $0.546 per completed task
low first, medium on failures:      0.55 × $0.464 + 25% × $0.464 = $0.371 per run
                                    75% + 25% × 40% = 85% success  →  $0.437 per completed task
```

Same success rate, 20% cheaper per completed task, in this example. The price is latency: tasks that fail the first time take two attempts.

### Latency levers

| Lever | Helps | Costs |
|---|---|---|
| streaming (chapter 2) | perceived latency: text appears immediately | nothing |
| prompt caching | time to first token, on long prefixes | nothing |
| pre-warming the cache (chapter 11) | the first request of a session | a cache write |
| less input | prefill time | needs retrieval to work |
| lower effort | time per turn | possibly quality |
| parallel tool calls and sub-agents | wall-clock time for independent work | more tokens, coordination |
| fewer turns (better tools, clearer tasks) | everything | design work |
| **fast mode** | output speed: up to 2.5× more tokens per second | double the price per token |

## 3. The Interface

**Batches.** Up to 100,000 requests per batch, results within 24 hours (usually much sooner), 50% off every token, including cache reads and writes:

```python
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request

def submit_batch(prompts: dict[str, str]) -> str:
    batch = client.messages.batches.create(requests=[
        Request(custom_id=key, params=MessageCreateParamsNonStreaming(
            model=MODEL, max_tokens=8000, output_config={"effort": "low"},
            messages=[{"role": "user", "content": prompt}],
        ))
        for key, prompt in prompts.items()
    ])
    return batch.id
```

Results come back keyed by `custom_id`, in any order. Each request in a batch is a single call: there's no tool loop inside a batch. So batches suit single-call work (classification, triage, grading, summarizing), not multi-turn agent runs.

**Fast mode.** On Claude Opus 5.5, `speed="fast"` runs the same model with up to 2.5 times higher output speed, at twice the standard price per token. It has its own rate limit, and it isn't available in batches:

```python
response = client.messages.create(
    model=MODEL,
    max_tokens=16000,
    speed="fast",
    messages=[{"role": "user", "content": "Explain this stack trace: …"}],
)
print(response.usage.speed)          # which speed actually served the request
```

**Effort** is `output_config.effort` (chapter 1). **Task budgets** are `output_config.task_budget` (chapter 13). Changing the top-level effort between requests in one conversation invalidates the cached conversation; current models also accept a per-message effort change, as a mid-conversation system message, that keeps the cache.

## 4. Small Example

Compute cost per completed task, and latency percentiles, from eval results:

```python
import statistics

@dataclass(frozen=True)
class TaskResult:
    task_id: str
    succeeded: bool
    cost_usd: float
    seconds_to_result: float

def summarize_variant(results: list[TaskResult]) -> dict[str, float]:
    successes = sum(r.succeeded for r in results)
    total = sum(r.cost_usd for r in results)
    times = sorted(r.seconds_to_result for r in results)
    q = statistics.quantiles(times, n=20) if len(times) >= 2 else [times[0]] * 19
    return {
        "success_rate": successes / len(results),
        "cost_per_run": total / len(results),
        "cost_per_completed_task": total / successes if successes else float("inf"),
        "p50_seconds": q[9],
        "p95_seconds": q[18],
    }
```

Every comparison in this chapter is two calls to this function on the same tasks, under different settings.

## 5. Build and Run

### Variants as data

A variant is a named set of settings applied to the same agent, and every experiment compares variants on the same eval tasks (chapter 8):

```python
@dataclass(frozen=True)
class Variant:
    name: str
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    caching: bool = True
    task_budget: int | None = None
    speed: Literal["standard", "fast"] = "standard"

def apply_variant(request: dict[str, Any], v: Variant) -> dict[str, Any]:
    r = {**request, "model": v.model}
    r["output_config"] = {**request.get("output_config", {}), "effort": v.effort}
    if v.task_budget:
        r["output_config"]["task_budget"] = {"type": "tokens", "total": v.task_budget}
        r["betas"] = [*request.get("betas", []), "task-budgets-2026-03-13"]
    if not v.caching:
        r.pop("cache_control", None)
        r["system"] = [{k: val for k, val in block.items() if k != "cache_control"} for block in r["system"]]
    if v.speed == "fast":
        r["speed"] = "fast"
    return r
```

### Run an effort sweep

The first experiment for any workload, because it's the cheapest trade-off to test and the most often worthwhile:

<!-- check: with 3 4 -->
```python
SWEEP = [Variant("low", effort="low"), Variant("medium", effort="medium"), Variant("high", effort="high")]

def run_sweep(tasks: list[Case], variants: list[Variant],
              run_task: Callable[[Case, Variant], TaskResult]) -> None:
    print(f"{'variant':10} {'success':>8} {'$/run':>8} {'$/done':>8} {'p50 s':>7} {'p95 s':>7}")
    for v in variants:                                    # one setting at a time, same task order
        s = summarize_variant([run_task(t, v) for t in tasks])
        print(f"{v.name:10} {s['success_rate']:8.0%} {s['cost_per_run']:8.3f} "
              f"{s['cost_per_completed_task']:8.3f} {s['p50_seconds']:7.0f} {s['p95_seconds']:7.0f}")
```

Running each setting over all tasks before starting the next keeps cache behavior comparable between settings. What to look for in the result: a **flat** curve (lower effort does the job: take the savings), a **steep** one (higher effort earns its cost: keep it), or a **mixed** one, where some tasks flip between settings. A mixed curve is the case for escalation.

### Escalate on failure

<!-- check: with 3 4 -->
```python
def run_with_escalation(task: Case, run_task: Callable[[Case, Variant], TaskResult],
                        ladder: list[Variant]) -> TaskResult:
    spent, elapsed = 0.0, 0.0
    for v in ladder:
        r = run_task(task, v)
        spent += r.cost_usd
        elapsed += r.seconds_to_result
        if r.succeeded:
            return TaskResult(task.id, True, spent, elapsed)
    return TaskResult(task.id, False, spent, elapsed)

ESCALATION = [Variant("low", effort="low"), Variant("high", effort="high")]
```

This only works because "succeeded" is decided by code: chapter 13's verification, not the model's opinion of its own work. Each rung starts from a fresh worktree (chapter 15), so a failed cheap attempt doesn't leave its changes behind for the expensive one.

### Move waiting work to batches

Nightly jobs have nobody waiting: triaging every failing test in CI (chapter 4's `tern triage`, a single structured call per failure), grading yesterday's eval runs, summarizing the day's agent runs for a report. Each is a batch of single calls:

```python
def collect_batch(batch_id: str) -> dict[str, str]:
    while client.messages.batches.retrieve(batch_id).processing_status != "ended":
        time.sleep(60)
    out: dict[str, str] = {}
    for item in client.messages.batches.results(batch_id):
        if item.result.type == "succeeded":
            out[item.custom_id] = text_of(item.result.message)
        else:
            out[item.custom_id] = f"[{item.result.type}]"     # errored, canceled or expired: resubmit
    return out
```

Half price for every one of those calls, with no change to their quality: it's the same model, the same prompt and the same output.

### Spend fast mode where a person is waiting

Fast mode doubles the price for faster output, which is worth it only where a person is watching output arrive: the final explanation a user reads, an interactive question. It's rarely worth it for an agent's intermediate turns, where the time is dominated by tool execution and nobody reads the text as it streams. Make it a per-route decision, measured by time to first text and time to result.

**Try it.** Take your `tern fix` eval set (chapter 13's exercise 6) and run the effort sweep: low, medium and high. Then run the escalation ladder. What to look for: the shape of the curve, cost per completed task for each, and the p95 time to result. Are there tasks that only high effort solves? Those are your hard tail, and they decide whether escalation pays.

## 6. What the Model Saw

Under different variants, the model saw almost the same requests: the same tools, system prompt and task. What changed was the effort setting (how much it was allowed to think), sometimes a task budget countdown, and sometimes a different model reading it entirely.

That's worth keeping in mind when reading sweep results. Lower effort doesn't change the prompt; it changes how much reasoning the model does before acting. When low effort fails a task medium solves, the transcripts usually show why: a skipped check, a hastier first guess, fewer files read. Reading a few failing transcripts at each level tells you more about where the effort goes than the numbers alone.

Batch requests saw exactly what the equivalent real-time requests would have seen. Fast mode served the same model, with the same behavior, faster. Neither changed the model's world at all. That's why they're on the free side of the ledger: batching changes when you get the answer, and fast mode changes what you pay for speed.

## 7. What the Code Guarantees

**Guaranteed by the harness:**

- **Cost per completed task includes everything**: failed attempts, escalations, verification, sub-agents and judges are all in the numerator.
- **Variants differ only in the settings they name.** `apply_variant` changes nothing else, so a sweep compares like with like.
- **Escalation is decided by verification, not by the model**, and each rung starts from a clean worktree.
- **Batch results are matched by `custom_id`**, never by position, and failed items are reported, not dropped.
- **Fast mode is used only where configured**, and `usage.speed` records which speed actually served each request.

**Not guaranteed: needs measurement.**

- **That a cheaper setting keeps quality.** Only the eval, on your tasks, says so, with chapter 8's caveats about sample size.
- **That a result from last month still holds.** New models and prompt changes move these curves. Re-sweep after any change to the model or the prompt.
- **That averages represent users.** A setting that's cheaper on average can be much worse on the hardest tenth of tasks, which is where users notice.

## 8. Observe

**Break cost down by component.** For each route (`ask`, `triage`, `fix`) and each day: uncached input, cache writes, cache reads and output, plus each component's share of the bill. What to look for: cache reads small relative to input (caching isn't working, chapter 11), output dominating (effort or verbose answers), or one route accounting for most of the spend.

**Watch the tail.** Rank tasks by cost. In agent workloads, a small fraction of tasks often accounts for a large share of the spend. Read the most expensive runs: are they hard tasks that deserved the cost, or runs that looped (chapter 13's stuck detection) and should have been stopped earlier?

**Track cost per completed task over time.** Plot it weekly, next to success rate. A rise with no rise in success rate is a regression: a cache break, a prompt change that added turns, a tool that started returning bigger outputs.

## 9. Break It

### A cheaper model that needs three times the turns

Switch `tern fix`'s main loop to a cheaper model and run the eval. What to look for: cost per call down, turns per task up, input tokens per run up even more (more turns, each re-reading a longer history), success rate down, and cost per completed task possibly *higher*, as in section 2's table. Then try the strong model at low effort instead. It's often the cheaper configuration of the two.

### Cap the output

Set `max_tokens` to 2,000 across the agent "to save money". What to look for: responses ending with `stop_reason: "max_tokens"`, some mid-way through a tool call (chapter 9: never executed), failed runs, and cost per completed task rising, because capped attempts are cheaper per attempt but solve proportionally fewer tasks.

### Batch something interactive

Route `tern ask` through the Batches API to halve its cost. What to look for: answers arriving minutes or hours later. Batching is for work nobody is waiting on. Price is one requirement; latency is another.

### Break the cache with a variant

Run a sweep that changes effort at the top level *between turns* of each run (low for the first turns, high after), and watch the cache. What to look for: cache reads dropping on every change, because a top-level effort change invalidates the cached conversation. Use the per-message effort form if you need to change effort mid-conversation.

## 10. Improve It

**Make cost per completed task a release metric.** Report it next to success rate in every eval run (chapter 21), and treat a significant rise as a regression, like a drop in accuracy.

**Budget by percentile.** Set per-run budgets from the cost distribution of successful runs: the 90th percentile is a sensible starting point, and runs that exceed it are worth reading before raising it.

**Separate interactive and background capacity.** Interactive runs get priority, fast mode where it's measured to help, and the main rate limit. Background work goes to batches, or to a separate workspace with its own limits (chapter 5).

**Re-sweep after every model release.** The best setting moves when models change. The cheapest upgrade is often the newer model at a lower effort setting than the old one needed, but only a sweep on your tasks shows it.

**Remember people are a cost too.** A run that costs 30 cents and needs a developer to fix its half-right patch is more expensive than a $2 run that's right. Include review time in your sense of cost per completed task, even when you can't put an exact number on it.

## 11. Exercises

1. Reproduce section 2's per-run arithmetic from the stated token counts and prices, then redo it with the cache turned off for both configurations. How does the ranking change?
2. Run the effort sweep on ten `tern fix` tasks with three repetitions each. Plot success rate against cost per completed task for each effort level. Is the curve flat, steep or mixed?
3. Implement the escalation ladder and compare it with the best single setting from exercise 2 on cost per completed task, success rate and p95 time to result.
4. Move `tern triage` for a batch of 50 CI failures to the Batches API. Compare the total cost with the same 50 run in real time, and record how long the batch took.
5. Measure fast mode on `tern ask` for twenty questions: time to first text, total time and cost, standard versus fast. For which questions does the speed-up matter to you?
6. Write a weekly cost report from your transcripts: cost per completed task by route, the five most expensive runs, and the cache hit rate, with a comparison to the previous week.

## 12. Checkpoint

You should now be able to answer these:

- Why is cost per completed task the right metric, and what goes in its numerator?
- In section 2's example, why did the cheaper model cost more per completed task?
- Which levers are free and which are trade-offs, and in what order should you try them?
- When does escalating on failure beat choosing one setting, and what does it need to work?
- What are batches good for, and why can't they run an agent loop?
- When is fast mode worth double the price?

Next, [chapter 20](20-observability-for-ai-systems.md) makes all of these numbers visible in one place: traces of every run, metrics for cost and latency, and the logs you need when something goes wrong.
