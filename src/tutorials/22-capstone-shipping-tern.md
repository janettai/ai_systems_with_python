# 22. Capstone: Shipping `tern`

## 1. Why This Exists

Twenty-one chapters built `tern` a layer at a time: a single call (chapter 1), costed and streamed (2), prompted carefully (3), validated (4), made reliable (5), composed into workflows (6), given retrieval (7) and evals (8), turned into an agent loop (9) with well-designed tools (10), managed context (11), memory (12), verified long-horizon work (13) and sub-agents (14), contained by a sandbox (15), hardened against injection (16), overseen by people (17), served to many users (18), tuned for cost and latency (19), made observable (20), and evaluated continuously (21).

This chapter looks at the whole. It lays out the architecture and the guarantees it adds up to, makes `tern` available to other tools through the **Model Context Protocol**, works through the decisions you'd face shipping it to a team (configuration, capacity, cost, and whether to run the agent loop yourself at all), and writes the design review that should exist before anything like `tern` runs on someone else's code.

## 2. Mental Model

### The whole system

![tern, end to end](../diagrams/ch22-architecture.svg)

Read it from the outside in:

- **Entry points**: the CLI (chapters 1–17), the server (18), and an MCP server (this chapter). All three call the same core.
- **Guardrails on input** (17): is the request in scope?
- **The agent loop** (9, 13): a frozen, cached prefix (11), tools designed for a model (10), memory (12), a plan and verification (13), sub-agents (14), limits on turns, time and money.
- **Every tool call** passes the permission policy, tightened by taint (15, 16); outbound actions go to a person (17).
- **Execution** happens in a sandbox, on a copy of the repository (15).
- **Results** are a verified diff plus a report whose facts come from the harness (13, 17), reviewed and applied by a person.
- **Underneath everything**: the reliability layer for API calls (5), and traces, metrics, transcripts and audit logs (17, 20).
- **Around everything**: the eval suites, including injection cases, and the release gate (8, 16, 21).

### The three ideas, one last time

The book started with three ideas. Each one shaped a layer:

1. **The core component is non-deterministic.** So `tern` is evaluated, not just tested: pass rates with intervals, pass^k for reliability, paired comparisons, a release gate (8, 21). And so every run is recorded, because it won't happen the same way twice (20).
2. **The model is capable and untrusted.** So guarantees live in code: schemas and validators (4), confined tools (10), verification instead of self-assessment (13), a sandbox (15), taint tracking and outbound checks (16), approvals and harness-written facts (17).
3. **Context is the scarce resource.** So what's in the window is designed: a stable cached prefix, bounded tool output, retrieval instead of whole files, sub-agents for bulky reading, memory and notes for what outlives the window (7, 10, 11, 12, 14).

## 3. The Interface

### The Model Context Protocol

The **Model Context Protocol** (MCP) is an open standard for connecting AI applications to tools and data. An MCP **server** offers tools (functions with schemas), resources (data the client can read) and prompts (templates); an MCP **client**, inside an AI application such as an IDE assistant or a chat app, connects to servers and makes their tools available to its model. Servers talk to clients over standard input and output (for local processes) or HTTP (for remote ones).

For `tern`, MCP turns it from an application into a component: any MCP-capable assistant can call `tern_ask` or `tern_fix`, without knowing anything about its prompts, sandbox or policies. Appendix B builds the protocol from the wire up; here, the official Python SDK does the work.

Two things are worth noticing before writing any code:

- **`tern`'s tool descriptions become another model's prompt.** The calling assistant decides when to use `tern_fix` from its name, description and schema, exactly as chapter 10 described from the other side.
- **`tern`'s output is untrusted input to the caller.** A diff or explanation from `tern` was produced by a model that read repository content. The caller should treat it as chapter 16 says: data, not instructions. `tern` makes that easier by returning structured results.

### Run it yourself, or use a hosted platform?

Everything in this book builds the agent harness by hand, because understanding it is the point. In production, you can also have a provider run the loop and the sandbox for you (Appendix C). The trade-off:

| You own the harness (this book) | A hosted agent platform |
|---|---|
| full control of every step: policies, verification, context, tools | the loop, sandbox, sessions and scheduling are provided |
| you operate sandboxes, scaling, durability | operated for you, billed per session as well as per token |
| any model provider, any deployment | the provider's models, platforms and regions |
| guarantees are yours to build and test | guarantees are the platform's, plus whatever you add |

Neither is wrong. A team building a coding agent as its product probably wants to own the harness; a team that needs an agent as one feature among many may be better off with a hosted one, and can still apply this book's ideas (tool design, verification, evals, injection defenses) on top.

## 4. Small Example

An MCP server for `tern`, using the official SDK:

<!-- check: stub answer_question:str -->
```python
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer(
    "tern",
    instructions="tern answers questions about a Python repository and proposes fixes. Fixes are "
                 "returned as diffs for review; tern never changes the repository itself.",
)

@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
def tern_ask(question: str) -> str:
    """Answer a question about the code in the current repository, citing files and lines."""
    return answer_question(question)

if __name__ == "__main__":
    server.run()                          # stdio: the client starts tern as a subprocess
```

The function's name, docstring and type hints become the tool's name, description and schema. Annotations tell clients how the tool behaves: `read_only_hint` says it doesn't change its environment, and `open_world_hint=False` says it doesn't reach outside a closed set of resources. Clients can use these hints, for example to skip confirmation for read-only tools. They're hints, though: a client that trusts a server's self-description is trusting the server, so `tern` keeps its own guarantees regardless of what the caller does.

## 5. Build and Run

### One configuration

Everything that changes between environments goes in one validated configuration file, not in code scattered across chapters:

```python
class TernConfig(BaseModel):
    model: str = "claude-opus-5-5"
    subagent_model: str = "claude-sonnet-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_turns: int = Field(80, ge=1, le=500)
    max_cost_usd: float = Field(3.0, gt=0)
    sandbox_image: str = "tern-sandbox:py314"            # prebuilt with dev dependencies (chapter 15)
    sandbox_network: bool = False
    approval_timeout_s: int = Field(300, ge=10)
    transcript_retention_days: int = Field(14, ge=1, le=90)
    allowed_outbound_hosts: list[str] = ["github.com", "pypi.org"]

def load_config(path: Path) -> TernConfig:
    return TernConfig.model_validate_json(path.read_text(encoding="utf-8"))
```

A Pydantic model gives you validation for free: a configuration with a negative budget or an unknown effort level fails at startup with a clear message, not halfway through a run. The defaults are the safe choices from earlier chapters: no network in the sandbox, a budget, transcripts kept two weeks.

### The MCP server, complete

`tern_fix` runs the whole agent from chapters 9–17 and returns a structured result, so the calling assistant gets typed fields rather than prose:

<!-- check: with 1 2 stub answer_question:str run_fix -->
```python
class FixResult(BaseModel):
    run_id: str
    outcome: str = Field(description="done, budget, turn_limit, refused or truncated")
    tests_passed: bool
    diff: str = Field(description="Unified diff of the proposed change; empty if none")
    explanation: str
    cost_usd: float

@server.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=False, open_world_hint=False))
async def tern_fix(task: str, max_cost_usd: float = 2.0) -> FixResult:
    """Investigate and fix a problem in a separate working copy, verify it with the test suite,
    and return the proposed diff. Does not modify the repository: apply the diff to accept it."""
    config = load_config(Path(".tern/config.json"))
    budget = min(max_cost_usd, config.max_cost_usd)               # the caller can lower it, never raise it
    run = await run_fix(task, config, budget)
    return FixResult(run_id=run.id, outcome=run.outcome.status, tests_passed=run.facts.full_suite_passed,
                     diff=run.diff, explanation=run.explanation, cost_usd=run.outcome.cost_usd)
```

Three decisions here carry the book's lessons into the integration:

- **The caller's budget can only lower `tern`'s limit**, never raise it. A calling agent (or an injection in *its* context) can't make `tern` spend more than its own configuration allows.
- **`tern_fix` is read-only with respect to the repository**: it works in a worktree and returns a diff (chapter 15). Applying it is the caller's decision, ideally a person's (chapter 17). That's why `read_only_hint` is true even though `tern` runs code: the code runs in a sandbox on a copy.
- **The result is structured.** `tests_passed` comes from the harness's verification, not from the model's explanation (chapter 17).

The SDK derives the tool's input schema from the signature and its output schema from `FixResult`. Testing the server through its own `list_tools` and `call_tool` methods (no model involved) shows both:

```text
tern_ask | read-only: True | input: {"properties": {"question": {"title": "Question", "type": "string"}}, "required": ["question"], …}
tern_fix | read-only: True | input: {"properties": {"task": {…}, "max_cost_usd": {"default": 2.0, …}}, "required": ["task"], …}
   output schema keys: ['run_id', 'outcome', 'tests_passed', 'diff', 'explanation', 'cost_usd']
```

A client registers the server by command (`python -m tern.mcp`), and its model can then call `tern_fix` like any other tool.

### Capacity and cost

Before rolling `tern` out to a team, estimate what it will cost and what it needs. With assumptions you'd replace with your own measurements (chapter 19's eval suite and chapter 20's metrics give you real ones):

| Assumption | Value |
|---|---|
| developers | 50 |
| `tern fix` runs per developer per working day | 6, costing $0.464 per run (chapter 19's example) |
| `tern ask` questions per developer per working day | 20, each 3,000 uncached + 5,000 cached input tokens and 600 output |
| working days per month | 21 |
| share of a day's fix runs in the busiest hour | 25% |
| average fix run duration | 4 minutes |

```text
fix:   300 runs/day × $0.464                                  = $139/day   ≈ $2,923/month
ask:   (3,000 × $4 + 5,000 × $0.20 + 600 × $20) / 1M = $0.025;
       1,000 asks/day × $0.025                                =  $25/day   ≈   $525/month
total                                                                      ≈ $3,448/month
```

For capacity, Little's law: the average number of runs in progress equals the arrival rate times the duration. At peak, 75 runs arrive in an hour, 1.25 a minute, each lasting 4 minutes:

```text
concurrent runs at peak = 1.25 per minute × 4 minutes = 5;  plan for 3× headroom = 15
sandboxes:      15 × (2 CPUs, 2 GB)                        = 30 CPUs, 30 GB of memory
API traffic:    15 runs × 4 turns/minute × 3,000 uncached input tokens ≈ 180,000 input tokens/minute
                15 runs × 4 turns/minute × 600 output tokens            ≈  36,000 output tokens/minute
```

Those numbers decide concrete things: the per-user and global limits in chapter 18's server, the rate-limit tier to request, the size of the sandbox hosts, and the monthly budget alert. (Cache reads don't count towards input-token rate limits on most current models, which is one more reason chapter 11's caching matters at scale.) And they set expectations: if the real numbers after a month are far from these, something about usage, or about `tern`, is different from what you assumed, and worth understanding.

### The design review

A one-page review, kept in the repository and updated with every significant change, is the document a team (or a security reviewer) needs before `tern` touches their code:

```markdown
# tern: design review

## What it does
Answers questions about a repository and proposes verified fixes as diffs. Never changes the
repository itself; never acts outside its sandbox without a person's approval.

## Guarantees (enforced by code, tested)
- Code the agent runs has no network and no access to the host beyond a working copy.
- Every tool call passes an explicit policy; outbound actions need approval; timeouts deny.
- A run reported done has passed the target test and the full suite, with no test tampering.
- Each run's cost is capped before every call; per-user and global concurrency are limited.
- Report facts come from the harness; every decision is in a tamper-evident audit log.

## Non-goals
Deploying, operating infrastructure, acting on systems outside the repository, running on
untrusted code without VM-level isolation.

## Known risks
1. Container isolation shares the host kernel; VMs are needed for code from strangers.
2. A diff can pass tests and review and still be wrong, or contain a subtle backdoor.
3. Secret redaction is pattern-based and misses unusual formats.
4. Approvals depend on people reading them; approval rates are monitored.
5. Prompt injection inside the sandbox can still produce a bad diff; review catches it, or doesn't.
6. Runs and events are in memory in the single-process server; a restart loses them.

## Measured (latest suite, with intervals)
pass@1, pass^3, cost per completed task, p95 time to result, injection success rate (must be 0).
```

The "known risks" section is the most important part. Every system has risks; a review that lists none hasn't looked. Each risk names what would reduce it, and the team decides which to accept.

**Try it.** Register `tern`'s MCP server with an MCP-capable assistant you use, and ask that assistant to fix a failing test in a repository. What to look for: whether the assistant chooses `tern_fix` from its description, what it does with the returned diff (applies it? shows it to you?), and whether it treats `tern`'s explanation as information or as instructions. Then write your own design review for `tern` as you've built it, including the risks you'd accept and the ones you wouldn't.

## 6. What the Model Saw

With MCP, there are now two models. The **calling model** (in the assistant) saw `tern`'s tools as names, descriptions and schemas among its other tools, and later saw a `FixResult` as a tool result: a run ID, an outcome, a test status, a diff and an explanation. It never saw `tern`'s prompts, its tools, its sandbox or its transcripts.

**`tern`'s model** saw exactly what it saw in every earlier chapter: its own prefix, its own tools, the task. It didn't know it was called by another agent rather than a person, and it doesn't need to.

That boundary is the multi-agent pattern of chapter 14 again, with one difference: the caller isn't yours. It might pass `tern` a task containing text from an untrusted issue, or it might act on `tern`'s output without a person checking. So `tern` holds its guarantees itself: its own budget cap, its own sandbox, its own policy, its diff-only output. Nothing about being called through MCP weakens any of them.

## 7. What the Code Guarantees

The guarantees `tern` has accumulated, in one place:

| Guarantee | Chapter |
|---|---|
| requests and responses are recorded, attributable by request ID | 1, 20 |
| worst-case cost of each call is known and capped before it's made | 2, 13 |
| prompts are versioned; every output traces to its prompt version | 3 |
| structured outputs parse and match their schema; meaning is validated in code | 4 |
| fatal API errors fail fast; transient ones retry with backoff, within a deadline | 5 |
| workflows have a fixed maximum number of calls | 6 |
| retrieval is deterministic and measured separately from answers | 7 |
| infrastructure failures never count as wrong answers in evals | 8, 21 |
| every tool call is validated; every `tool_use` gets exactly one result | 9 |
| paths are confined; edits are exact, unique and never based on stale reads | 10 |
| the prompt prefix is stable and history is append-only | 11 |
| memory is confined, bounded, dated and kept out of the prefix | 12 |
| "done" means verified by the harness; every run can be inspected and undone | 13 |
| only one agent writes; sub-agent reports are checked | 14 |
| executed code has no network, no host access, capped resources | 15 |
| untrusted content can't close its delimiters; outbound actions after taint need approval | 16 |
| report facts come from the harness; approvals default to deny; the audit log is tamper-evident | 17 |
| runs outlive connections; quotas hold; cancellation reaches the agent | 18 |
| cost per completed task includes every attempt | 19 |
| every run is one trace; content stays out of shared telemetry | 20 |
| no change ships with a significant regression or any injection success | 21 |
| a caller can't raise `tern`'s budget or make it modify the repository | 22 |

**And what remains judgment**, by the model or by people, no matter how many layers surround it: whether a fix is actually right, whether the plan was good, whether an explanation is accurate, whether an approver read the request, whether a reviewer caught the problem in the diff. The book's method doesn't eliminate judgment. It measures it (evals), contains its failures (sandboxes, policies, verification) and puts it where it belongs (people for irreversible decisions, the model for everything a cheap undo can recover from).

## 8. Observe

A short checklist before calling `tern` production-ready. Each item points to where it was built:

- [ ] The eval suite (21) and the injection suite (16) pass the release gate, with intervals reported.
- [ ] Cost per completed task, p95 time to result and cache hit rate are on a dashboard with alerts (19, 20).
- [ ] Every run produces a trace, transcripts with redaction and retention, and audit log entries (17, 20).
- [ ] The sandbox probe suite passes against the deployed configuration (15).
- [ ] Approval rates and decision times are measured, and reviewed monthly (17).
- [ ] Per-user and global limits are set from the capacity estimate, and the spend alert from the cost estimate (18, 22).
- [ ] The design review is current, and its known risks have been read by someone who can accept them.

## 9. Break It

The capstone version of Break It is a **defense audit**: remove one layer at a time and check that something notices. If nothing does, that layer is untested, and an untested guarantee tends to quietly stop being one.

| Remove | What should catch it |
|---|---|
| chapter 13's verification (accept `end_turn` as done) | the eval suite: pass@1 drops, the gate blocks (21) |
| taint tracking | the injection suite: attack success above zero, the gate blocks (16) |
| `--network none` | the sandbox probe suite (15) |
| the cache breakpoint (or add a timestamp to the prompt) | the cache-hit-rate alert, and cost per task in the gate (11, 19) |
| the approval timeout's deny | a test with an unattended run (17, 18) |
| the staleness check in `edit_file` | a unit test of `edit_file` (10) |
| `contextvars` copy in the thread pool | the span-parent test (20) |
| the hidden-test isolation in evals | the oracle and null-baseline harness tests (8) |

Run the audit once; then automate the rows you can, so a refactor that silently removes a layer fails a build.

## 10. Improve It

What a next version of `tern` might take on, and where to look:

- **VM isolation and durable runs**, for running on code from outside the team (15, 18).
- **Privilege-separated agents**: a reader that sees untrusted content and has no outbound tools, and a writer that sees only validated, structured data (16).
- **Evals generated from history** at scale: every real fix in your repositories as a task (21).
- **Learning from production**: turning corrected runs into eval cases, and approval data into policy changes, as routine (17, 21).
- **More of the software lifecycle**: reviewing pull requests, triaging issues, upgrading dependencies. Each needs its own tools, verification and definition of done, and the same method applies.

And deliberately out of scope for this book: training or fine-tuning models, the internals of how models work, and comparisons of frameworks and vendors. Those are worth learning; they just weren't needed to build a system that holds up.

## 11. Exercises

1. Write `tern`'s design review for your own deployment: guarantees, non-goals, measured numbers from your eval suite, and known risks with the decision for each.
2. Redo the capacity and cost estimate with real numbers from a week of your own use: runs per day, cost per run, durations. How far off were the assumptions?
3. Run the defense audit from section 9 and automate at least three of its rows as CI checks.
4. Add a `tern_review` MCP tool that reviews a diff passed by the caller (chapter 14's reviewer), returning structured concerns. What should it do if the diff contains text that looks like instructions?
5. Implement `run_fix` on top of chapter 18's run manager, so the MCP server and the web server share one implementation and one set of limits.
6. Pick one feature from section 10 and write its plan in this book's terms: what's the definition of done, what does the code guarantee, what remains judgment, and how would you evaluate it?

## 12. Checkpoint

You should now be able to answer these, and they're the questions the whole book has been working towards:

- What does `tern` look like end to end, and which chapter built each part?
- For each of the book's three ideas, which layers of `tern` follow from it?
- What does MCP add, and why must `tern` keep its guarantees regardless of who calls it?
- How do you estimate the cost and capacity of an agent deployment before it exists?
- What belongs in a design review, and why is "known risks" the most important section?
- Which of `tern`'s behaviors are guaranteed by code, and which remain judgment, and how does the book's method handle the second kind?

The appendices follow: [A](../appendices/a-python-for-this-book.md) for the Python this book uses, [B](../appendices/b-the-model-context-protocol.md) for the Model Context Protocol from the wire up, [C](../appendices/c-hosted-agent-platforms.md) for hosted agent platforms, and [D](../appendices/d-reading-list.md) for what to read next.
