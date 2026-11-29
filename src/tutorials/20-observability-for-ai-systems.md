# 20. Observability for AI Systems

## 1. Why This Exists

When a conventional program misbehaves, you can usually reproduce the problem: same input, same bug. AI systems take that away. A user reports that `tern` "deleted the wrong function", and running the same task again produces a perfect fix, because the model sampled differently. The run that went wrong exists only once, and if you didn't record it, it's gone.

Every chapter has added a piece of recording: transcripts (chapter 1), cost and latency per call (chapter 2), workflow run IDs (chapter 6), trajectories (chapter 9), cache reports (chapter 11), audit logs (chapter 17), run events (chapter 18). This chapter pulls them into one coherent system using the standard tools, **OpenTelemetry** traces and metrics, so that any run can be found, read and understood after the fact, and the system's health is visible at a glance. It also deals with the uncomfortable side of recording everything: prompts and transcripts contain code, secrets and personal data, and an observability pipeline is a place where those leak.

## 2. Mental Model

### Three signals

![Traces, metrics and transcripts: one run, three views](../diagrams/ch20-signals.svg)

| Signal | Answers | Shape | Kept for |
|---|---|---|---|
| **Traces** | what happened in *this* run, step by step, and how long each step took | a tree of spans per run | days to weeks, sampled |
| **Metrics** | how the system is doing *overall*: rates, costs, percentiles | numbers aggregated over time | months |
| **Transcripts** | exactly what the model saw and said | full request and response bodies | short, access-controlled |

They're linked by identifiers: a metric spike leads to the runs behind it, a run's trace leads to its transcripts, and every model call carries the provider's request ID for when you need the provider's help.

### A run is a tree of spans

A **span** is a timed operation with a name, a start and end time, attributes (key-value data) and a parent. A **trace** is all the spans of one operation, linked by parentage into a tree. For `tern`, the tree mirrors the agent loop:

```text
tern.run  run_id=7f3a  outcome=done  cost_usd=0.84                       (2m 41s)
├── tern.turn 1                                                          (6.2s)
│   ├── anthropic.messages.create   input=6,350 output=410               (5.1s)
│   └── tern.tool run_shell  exit=1                                      (1.0s)
├── tern.turn 2
│   ├── anthropic.messages.create
│   ├── tern.tool read_file  src/parser.py
│   └── tern.tool investigate
│       └── tern.run (sub-agent)  investigator
│           └── …
└── tern.verify  target=passed suite=passed                              (38s)
```

With that tree, "why did this run take ten minutes?" is a glance: one span is long. "Why did it cost $4?" is the sum of the model-call spans' token attributes, grouped by turn. "Which tool failed?" is a filter on `error=true`.

### Standard names

OpenTelemetry defines **semantic conventions** for AI workloads: attributes named `gen_ai.*`, such as `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` and `gen_ai.conversation.id`. Using them means any observability backend that understands the conventions can show token usage, cost and conversation threads without custom mapping. The Anthropic SDK emits spans for its own API calls using these conventions, so `tern` only has to add spans for its own operations around them.

### Content is the hard part

The most useful thing to record is the content: the prompts and responses. It's also the most dangerous. A coding agent's prompts contain your source code, file contents, test output with stack traces and environment details, and occasionally secrets that slipped into a file. Sending all of that to a third-party observability service, kept for 90 days and visible to everyone with dashboard access, is a data leak with good intentions.

So `tern` separates the two:

- **Traces and metrics carry metadata only**: identifiers, timings, token counts, tool names, outcomes. Safe to send to a shared backend.
- **Transcripts carry content**, stored separately, redacted for known secret patterns, access-controlled, and deleted after a short retention period.

## 3. The Interface

OpenTelemetry's Python API has two halves: the **API** (what your code calls to create spans and record metrics) and the **SDK** (which processes and exports them). Configure the SDK once at startup:

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))   # swap for an OTLP exporter
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("tern")
```

The console exporter prints spans for a first look; in practice you'd use an OTLP exporter pointed at a collector or a backend (Jaeger locally; Honeycomb, Grafana, Datadog and others hosted).

The Anthropic SDK emits a span for every API call, under whatever span is current when the call is made. Its options are set on the client:

<!-- check: with 1 -->
```python
client = anthropic.Anthropic(
    open_telemetry={"tracer_provider": provider, "traces": {"content_mode": "metadata_only"}},
)
```

`metadata_only` is the default and records identifiers, timing, status and token usage; `content` adds the full prompts and responses to the spans. `tern` keeps the default and stores content in its own transcripts instead (section 5). A `conversation_id` option links several calls into one conversation; it's exported in both modes, so never put personal data in it.

Two details of the SDK's spans are worth knowing. The span attribute `gen_ai.usage.input_tokens` *includes* cache reads and writes, unlike the API response's `usage.input_tokens`, which excludes them: don't add the cache attributes to it again. And OpenTelemetry export is a beta feature, so pin the SDK version and check span names when upgrading.

Separately, the API can export its own server-side spans (including each model request inside an API call, and server-side tools) to an OTLP endpoint your organization configures. Together with the SDK's spans they form one trace.

## 4. Small Example

A span around an operation, with attributes and error status:

<!-- check: with 1 -->
```python
from opentelemetry.trace import Status, StatusCode

def traced_tool(name: str, args: dict[str, Any], run: Callable[[], str]) -> str:
    with tracer.start_as_current_span(f"tern.tool {name}") as span:
        span.set_attribute("tern.tool.name", name)
        span.set_attribute("tern.tool.path", str(args.get("path", "")))
        try:
            result = run()
        except ToolError as e:
            span.set_status(Status(StatusCode.ERROR, str(e)))
            span.set_attribute("tern.tool.error", True)
            raise
        span.set_attribute("tern.tool.result_chars", len(result))
        return result
```

`start_as_current_span` makes the new span the parent of any span started inside it, including the SDK's spans for model calls. That's how the tree in section 2 builds itself: each layer of `tern` opens a span, and everything inside nests under it.

Notice what the tool span records: the tool name, the path (useful, and not secret), whether it failed and how big the result was. Not the result's content.

## 5. Build and Run

### Spans for runs and turns

<!-- check: with 1 3 -->
```python
from contextlib import contextmanager

@contextmanager
def run_span(run_id: str, user: str, kind: str) -> Iterator[trace.Span]:
    with tracer.start_as_current_span("tern.run") as span:
        span.set_attribute("tern.run.id", run_id)
        span.set_attribute("tern.run.kind", kind)                 # "fix", "ask", "investigator"…
        span.set_attribute("enduser.id", user)                    # an opaque ID, never an email
        yield span

def finish_run_span(span: trace.Span, outcome: Outcome) -> None:
    span.set_attribute("tern.run.outcome", outcome.status)
    span.set_attribute("tern.run.turns", outcome.turns)
    span.set_attribute("tern.run.cost_usd", round(outcome.cost_usd, 4))
    if outcome.status not in ("done",):
        span.set_status(Status(StatusCode.ERROR, outcome.status))
```

The agent loop wraps each turn in a `tern.turn` span with the turn number, and verification in a `tern.verify` span with the results. Sub-agents (chapter 14) open their own `tern.run` span inside the main agent's `investigate` tool span, so a whole multi-agent run is one trace.

### Don't lose the parent in a thread

Span context lives in Python's `contextvars`, which follow `asyncio` tasks automatically but **not** plain threads. `tern` runs read-only tools in a `ThreadPoolExecutor` (chapter 10), and a span started in a pool worker has no parent: it shows up as a separate, orphaned trace. Here's what an in-memory exporter recorded for the same tool span started three ways inside a `tern.turn` span:

```text
tern.tool plain-thread           parent is turn: False
tern.tool copied-context         parent is turn: True
tern.tool asyncio.to_thread      parent is turn: True
```

`asyncio.to_thread` copies the context for you. A thread pool doesn't, so copy it explicitly:

```python
import contextvars

def run_parallel(calls: list[ToolUseBlock], dispatch: Callable[[ToolUseBlock], ToolResultBlockParam]) -> list[ToolResultBlockParam]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(contextvars.copy_context().run, dispatch, c) for c in calls]
        return [f.result() for f in futures]
```

Each call gets its own copy of the current context, made in the submitting thread, so every tool span nests under the turn that requested it.

### Metrics

Metrics answer questions about the whole system. A handful cover most of what matters for `tern`:

```python
from opentelemetry import metrics

meter = metrics.get_meter("tern")
runs = meter.create_counter("tern.runs", description="Runs finished, by kind and outcome")
spend = meter.create_counter("tern.cost", unit="USD", description="Spend, by kind and model")
tokens = meter.create_counter("tern.tokens", description="Tokens, by kind: input, cache_read, cache_write, output")
turn_seconds = meter.create_histogram("tern.turn.duration", unit="s", description="Time per agent turn")
approvals = meter.create_counter("tern.approvals", description="Approval decisions, by tool and result")

def record_call(kind: str, model: str, usage: Any, seconds: float) -> None:
    attrs = {"tern.run.kind": kind, "gen_ai.request.model": model}
    tokens.add(usage.input_tokens, {**attrs, "tern.token.kind": "input"})
    tokens.add(usage.cache_read_input_tokens or 0, {**attrs, "tern.token.kind": "cache_read"})
    tokens.add(usage.cache_creation_input_tokens or 0, {**attrs, "tern.token.kind": "cache_write"})
    tokens.add(usage.output_tokens, {**attrs, "tern.token.kind": "output"})
    spend.add(cost(model, usage), attrs)                  # chapter 2's cost()
    turn_seconds.record(seconds, attrs)
```

Every metric's attributes are drawn from small, fixed sets: run kinds, outcomes, model names, token kinds, tool names. That's deliberate (section 9): an attribute whose values are unbounded, like a run ID or the task text, multiplies the number of time series until the metrics backend falls over.

From these few metrics come the numbers previous chapters asked for: cost per completed task (spend divided by runs where outcome is `done`, chapter 19), cache hit rate (cache reads divided by all input, chapter 11), turn latency percentiles (chapter 2), approval rates (chapter 17).

### Transcripts: content, kept carefully

The full request and response for every model call go into a transcript store, separate from traces, with three protections:

```python
def redact(text: str) -> str:
    return SECRET.sub("[REDACTED]", text)                  # chapter 12's credential patterns

@dataclass(frozen=True)
class TranscriptStore:
    root: Path
    retention_days: int = 14

    def save(self, run_id: str, turn: int, request: dict[str, Any], response: Message) -> Path:
        body = json.dumps({"run_id": run_id, "turn": turn, "request": request,
                           "response": response.to_dict(), "request_id": response._request_id},
                          default=str)
        path = self.root / run_id / f"{turn:03d}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(redact(body), encoding="utf-8")
        path.parent.chmod(0o700)                            # readable only by tern's own user
        return path

    def expire(self) -> int:
        cutoff, removed = time.time() - self.retention_days * 86_400, 0
        for f in self.root.glob("*/*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        return removed
```

Redaction catches common credential formats before anything is written (not everything; chapter 12 explained the limits). Permissions keep transcripts readable only by the service's own account. And retention deletes them after two weeks, so a leak of the transcript store exposes two weeks, not two years. The run ID links a transcript to its trace; the provider's request ID links it to the provider's records.

### Debugging a run

With all three signals in place, investigating a report ("`tern` deleted the wrong function in run 7f3a") is a sequence of lookups, not guesswork:

1. **Find the trace** for `tern.run.id = 7f3a`. Look at the tree: which turn contained the edit? Did verification pass? Were there approvals, denials or stuck nudges?
2. **Open that turn's transcript.** What did the model see before it made the edit: which files, which test output, and was anything in its context from an untrusted source (chapter 16)?
3. **Replay the turn.** Send the same request again a few times and look at the distribution of responses. Is this edit a likely response to that context, or a rare one? A likely response means the context misled it, so fix the context or the tools. A rare one means variance, which chapter 13's verification and chapter 17's review are there to catch.
4. **Turn it into an eval case** (chapter 8), so the fix is measured and the failure can't come back unnoticed.

**Try it.** Run `tern` with the console exporter for one task and read the printed spans. Then send them to a local Jaeger instance (one `docker run`, then an OTLP exporter pointed at it) and look at the trace as a tree. What to look for: the tool spans nested under their turns (if any appear as separate traces, a thread is losing context), the SDK's model-call spans under each turn, and the run span's total cost matching the sum of the per-call costs.

## 6. What the Model Saw

Nothing. Observability happens entirely outside the model's context: spans, metrics and transcripts are written by the harness about the requests, not added to them. That's important to preserve. If trace IDs, timestamps or debugging annotations crept into prompts, they'd break the cache (chapter 11) and change the model's behavior in ways you'd then have to observe.

The one point of contact is the transcript store, which records exactly what the model saw. When debugging, that's the ground truth: not what the code was *supposed* to send, but what it did send, byte for byte, as chapter 1 recommended from the start.

## 7. What the Code Guarantees

**Guaranteed by the instrumentation:**

- **Every run is one trace**, with turns, model calls, tools, verification and sub-agents nested in it, including tools run in worker threads.
- **Every failed run's span is marked as an error**, with its outcome.
- **Traces and metrics carry no prompt or response content**: the SDK runs in metadata-only mode, and `tern`'s own spans record names, paths, sizes and outcomes.
- **Metric attributes come from small, fixed sets**, so the number of time series is bounded.
- **Transcripts are redacted for known credential formats, readable only by the service account, and deleted after the retention period.**
- **Every model call can be traced to the provider's records** through its request ID.

**Not guaranteed:**

- **That redaction catches every secret.** Patterns catch common formats.
- **That a replay reproduces a failure.** It shows how likely the failing response was, not that it will recur.
- **That nothing sensitive is in metadata.** File paths and tool names are usually harmless; in some repositories, a path is itself sensitive (a customer's name in a directory). Review what your spans record.
- **That the backend keeps everything.** Sampling and backend retention decide what's still there when you go looking (section 10).

## 8. Observe

The metrics above feed a small dashboard and a few alerts. What belongs on it:

| Panel | Built from | Alert when |
|---|---|---|
| runs per hour, by outcome | `tern.runs` | the failed or `turn_limit` share jumps |
| cost per completed task, by kind | `tern.cost`, `tern.runs{outcome=done}` | a significant rise week over week (chapter 19) |
| cache hit rate | `tern.tokens` by token kind | it falls well below its usual level (chapter 11) |
| turn duration p50 and p95 | `tern.turn.duration` | p95 doubles |
| approval rate and decision time | `tern.approvals` | approvals near 100% in seconds (chapter 17) |
| API errors by class | chapter 5's failure classes | any fatal errors; transient errors above background |

Alert on symptoms users feel (failed runs, slow results, cost) more than on causes. A cache-hit-rate alert is the exception worth having, because a broken cache is invisible to users and expensive.

## 9. Break It

### A failure you can't reproduce

Turn off transcript saving. Run `tern` on a task until one run goes wrong (a wrong edit, a needless detour). Then try to explain why, using only the final report and the diff. What to look for: you can see *what* went wrong, but not *why*: what the model saw just before, what it was told, what it read. Rerunning the task produces a different run. Without the transcript, the failure is a story you can't check.

### Lose the parent in a thread

Remove `contextvars.copy_context()` from `run_parallel`. Run a task where the agent reads several files in parallel. What to look for: the read-only tool spans missing from the run's trace, appearing instead as dozens of single-span traces with no parent. Every parallel turn's work disappears from the tree, exactly when the tree is most useful.

### Send full content to a shared backend

Switch the SDK to `content` mode and point it at a hosted backend, then run `tern` on a repository with a `.env` file that the agent reads during a task. What to look for: the file's contents in span attributes, searchable by everyone with dashboard access, retained for the backend's retention period. Then check what the backend's retention and access settings actually are. Full content belongs in a store with access control and short retention, not in a shared dashboard.

### Use the task as a metric label

Add the user's task text as an attribute on the `tern.runs` counter. Run a hundred varied tasks. What to look for: a hundred time series for one counter, and in a real deployment, a metrics bill and query latency that grow with every new task. High-cardinality data belongs on spans and in transcripts, not in metric labels.

## 10. Improve It

**Sample traces deliberately.** Keep every trace for runs that failed, cost more than a threshold, were slow, or involved an approval or a denial. Keep a fixed small percentage of the rest. You almost never look at a fast, cheap, successful run, and you always want the ones that weren't.

**Build evals from production.** The traces and transcripts of failed and corrected runs are the best eval cases you'll ever get, because they came from real use (chapter 8). Make "turn this run into an eval case" a one-command operation for the team.

**Connect to the provider's traces.** API-side tracing adds spans for each model request inside an API call and for server-side tools; with SDK tracing, they appear inside your own trace. It's the fastest way to separate "the model was slow" from "our code was slow".

**Define service-level objectives.** For example: 95% of `tern ask` requests show first text within 5 seconds; 90% of `tern fix` runs that finish do so within 10 minutes; cost per completed `fix` under $1. Alert on the error budget being spent, not on every blip.

**Review what you record.** Periodically sample spans and transcripts and ask: is anything here that shouldn't be? Observability pipelines accrete data over time, and the default direction is always "more".

## 11. Exercises

1. Instrument `tern`'s agent loop with `run_span`, turn spans and `traced_tool`, export to the console, and check that one run produces one tree with model-call spans nested under turns.
2. Write a test using OpenTelemetry's in-memory exporter that runs two tools in parallel through `run_parallel` and asserts that both spans have the turn span as parent. Then remove the context copy and watch it fail.
3. Implement tail-based sampling in a custom span processor: buffer a run's spans until the run span ends, then keep them all if the run failed or cost more than $1, and keep 10% of the others.
4. Build the dashboard from section 8 in a local Grafana with Prometheus (or any backend you have), from a day of `tern` runs.
5. Write `tern debug RUN_ID`: it prints the run's span tree with timings and costs, then lists the transcripts for each turn and opens the one you choose.
6. Audit your transcripts: run a stronger secret scanner over a week of them and count what `redact` missed. What would you change?

## 12. Checkpoint

You should now be able to answer these:

- What are traces, metrics and transcripts each for, and how are they linked?
- What does a `tern` run look like as a tree of spans?
- Why do spans from a thread pool lose their parent, and how do you fix it?
- Why do `tern`'s traces carry metadata only, and where does content go instead?
- What makes a good metric attribute, and what happens with a bad one?
- How would you investigate a report about a single bad run, step by step?

Next, [chapter 21](21-evaluating-agents-in-production.md) brings evaluation to agents in production: grading trajectories and outcomes, running evals on every change, and migrating to a new model safely.
