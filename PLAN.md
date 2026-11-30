# Book Plan: Designing AI Systems from First Principles in Python

Status: **outline locked; first full draft complete: 22 chapters + appendices A–D (2026-11-29); Appendix A expanded with A.1–A.10, intermediate to advanced Python (2026-11-30).** Writing mode: prose + inline code, no model calls (see §6 Numbers). Samples are type-checked offline with `tools/check_samples.py` (mypy --strict against `anthropic` 2.x). Next step: when the user is ready, set up API access with a spending cap and run the experiments (§8 step 4); then a revision pass.

## 1. Positioning

The third book in the series, after *Systems Programming and Engineering from First Principles in Rust* and *Distributed Systems from First Principles in Rust*. It stands alone: it assumes Python, not the earlier books, though it borrows their habits (one system that grows across the book, a fixed chapter structure, "break it" before "improve it").

It's a book about **designing systems that have a language model inside them**: single calls, workflows, agents, and the production machinery around them. Three things make these systems different from the software in the earlier books, and the book is built around them:

1. **The core component is non-deterministic.** The same input gives a distribution of outputs. Unit tests become evals; "it worked" becomes "it worked 47 times out of 50, with this confidence interval". Every chapter measures instead of asserting.
2. **The model is capable and untrusted.** It writes code, calls tools and reads untrusted text. It can be wrong, be manipulated by what it reads, or do something nobody asked for. So the code around it owns every guarantee: validation, permissions, sandboxing, budgets, approvals. The recurring question is *what does the code guarantee, and what does the model only usually do?*
3. **Context is the scarce resource.** Every token costs money, adds latency and competes for the model's attention. What goes into the context window (and in what order, for caching) is the central design decision of an AI system, the way memory layout was in the systems book.

**Reader:** a working programmer who knows Python (functions, classes, typing, `asyncio` basics, packaging with `uv` or `pip`) and has called an HTTP API. No machine-learning background is assumed: the book treats the model as a component with an interface, a cost model and failure modes, not as a neural network to train.

**Not a goal:** training or fine-tuning models, ML theory, a survey of frameworks (LangChain and friends appear as comparisons, not tutorials), prompt-trick collections, or a vendor tour.

## 2. Chapter structure

**Code lives in the chapters.** Like the distributed book, chapters show code samples where they help (types, key functions, the tricky parts) and diagrams for anything spatial or temporal. There is no package per chapter. Samples are inline fenced blocks, kept short; the reader assembles them into their own implementation of the capstone.

Each chapter keeps the series' 12-section structure, with four sections adapted (marked *):

```text
 1. Why This Exists
 2. Mental Model
 3. The Interface                 * was "The Raw Interface": the API request/response shapes involved
 4. Small Example
 5. Build and Run
 6. What the Model Saw            * was "What the Machine Did": the exact request (system prompt,
                                    tools, messages), token counts, cache hits, the transcript
 7. What the Code Guarantees      * was "What the Compiler Proved": what the surrounding code enforces
                                    (schemas, permissions, budgets) vs what the model only usually does
 8. Observe                       * transcripts, traces, token and cost accounting, eval scores
 9. Break It                      a failing eval case, an injection, a runaway loop, a bad tool call
10. Improve It
11. Exercises
12. Checkpoint
```

Teaching loop:

```text
problem -> mental model -> interface -> simplest thing that works
        -> measure (evals) -> break -> improve -> abstraction
```

Questions every chapter comes back to: What does the model see? What does it cost, in tokens, dollars and seconds? How would we know it got worse? What happens when the model is wrong? What can it do that we didn't intend, and what stops it?

## 3. Destination: what the reader builds

```text
 user (CLI / web) ──► tern server ── streaming, sessions, budgets, approvals
                          │
                          v
                 ┌─────────────────────┐       ┌──────────────────────┐
                 │ agent loop          │──────►│ sub-agents           │
                 │  context manager    │       │  (search, review)    │
                 │  planner / todos    │       └──────────────────────┘
                 │  memory             │
                 └─────────┬───────────┘
                           │ tool calls (typed, gated, audited)
          ┌────────────────┼──────────────────┬─────────────────┐
          v                v                  v                 v
     read / edit /     code search        MCP servers       human approval
     bash in a          (retrieval)       (git, tickets)    for risky actions
     sandbox

 around it: eval suite (offline + trajectory), tracing + cost metrics,
            prompt-injection defenses, caching and model routing
```

`tern` is a coding and operations agent. Given a repository and a task ("fix this failing test", "why is the deploy slow?"), it reads code, searches, edits files and runs commands inside a sandbox, asks a human before anything hard to reverse, and reports what it did. It ships with an eval suite that measures its success rate and cost per task, tracing for every run, and defenses against instructions hidden in the files it reads. It stays small enough that the reader can point to every token that goes into a request and every check that runs before a tool executes.

It grows across the book: a CLI that makes one model call (Part I), a workflow with routing and retrieval over the repository (Part II), a real agent loop with tools, context management, memory and sub-agents (Part III), a sandbox and permission system (Part IV), and a served, observable, evaluated system (Part V).

## 4. Outline (5 parts, 22 chapters, 4 appendices)

### Part I: The Model as a Component

1. **What a Model Call Is.** The model as a function from a token sequence to a token distribution. The Messages API as a stateless call: system prompt, messages, roles, stop reasons. Why there's no memory between calls. `tern` v0: a CLI that answers a question about a file. *Break it:* assume the model remembers the previous call.
2. **Tokens, Cost and Latency.** Tokenization, context windows, input vs output pricing, counting tokens before sending. Time to first token vs throughput; streaming. Budget arithmetic for a feature ("what does this cost at 10,000 users a day?"). *Break it:* a prompt that silently grows with every turn.
3. **Prompts as Interfaces.** A prompt as a specification and a contract: role, task, constraints, output format, examples. Writing for the model that's actually there (not tricks for older models). Separating instructions from data. *Break it:* an ambiguous instruction measured across 50 samples.
4. **Structured Output and Validation.** JSON schemas, structured outputs, Pydantic models, strict tool inputs. Parse, validate, then trust. When to retry and when to fail. *Break it:* a schema the model can satisfy while being wrong.
5. **Reliability at the API Boundary.** Timeouts, retries and backoff, rate limits, overload, refusals and fallbacks, idempotency for side effects, streaming failures mid-response. *Break it:* retry storms under a rate limit.

### Part II: Workflows Before Agents

6. **Composing Calls.** Chaining, routing, parallel fan-out, orchestrator-workers, evaluator-optimizer: code-controlled flows. The "should this be an agent?" test (complexity, value, viability, cost of error). `tern` gets a router: question vs task.
7. **Retrieval.** Why models need retrieval, built from first principles: chunking, BM25 by hand, embeddings and vector search, hybrid ranking, reranking, citations. Retrieval over a code repository for `tern`. *Break it:* the right chunk ranked 11th.
8. **Evals: Measuring a Non-Deterministic System.** Eval sets from real tasks, graders (exact, programmatic, model-as-judge), variance and confidence intervals, regression gates, judge bias. The eval harness every later chapter uses. *Break it:* a judge that prefers longer answers.

### Part III: Agents

9. **The Agent Loop.** Tool use from scratch: the manual loop, `stop_reason`, parallel tool calls, tool errors, then the SDK's tool runner. `tern` becomes an agent that reads files and runs tests. *Break it:* a loop that never ends.
10. **Designing Tools.** The tool surface as an interface for a model: names, descriptions, schemas, error messages the model can act on. Bash vs dedicated tools (gating, staleness checks, parallel-safety). Read/edit/search/run for `tern`. *Break it:* an edit tool without a staleness check.
11. **Context Engineering.** What goes into the window and in what order. Prompt caching and prefix stability, context growth over a long run, context editing, compaction, tool search and skills for large tool sets. *Break it:* a timestamp in the system prompt that kills the cache.
12. **Memory and State.** Session state vs long-term memory. The memory tool, what to remember, retrieval of memories, forgetting, and memory as an attack surface. *Break it:* a stale memory that overrides the task.
13. **Planning and Long-Horizon Work.** Todo lists, checkpoints, verification loops ("run the tests before saying done"), effort and task budgets, knowing when to stop and ask. *Break it:* an agent that declares success without checking.
14. **Multi-Agent Systems.** Sub-agents for context isolation, orchestrator/worker splits, cheaper models for reading-heavy work, when multi-agent hurts (cost, lost context, coordination). `tern` gets search and review sub-agents. *Break it:* two agents editing the same file.

### Part IV: Safety and Control

15. **Sandboxing and Permissions.** Least privilege for agents: containers, filesystem and network limits, permission policies (allow / ask / deny), approval gates for irreversible actions. `tern` runs commands in a sandbox. *Break it:* `rm -rf` through a "read-only" bash tool.
16. **Prompt Injection and Untrusted Content.** The threat model: instructions inside files, web pages, tool results and memories. Trust boundaries, data vs instructions, the "lethal trifecta" (private data, untrusted content, an exfiltration channel), and defenses that don't depend on the model obeying. *Break it:* a README that tells `tern` to leak an environment variable.
17. **Guardrails and Human Oversight.** Policy checks before and after tool calls, refusals, classifiers, escalation to humans, reversible-by-default design, audit logs. *Break it:* an approval prompt users click through.

### Part V: AI Systems in Production

18. **Serving AI Applications.** System design for the request path: streaming to clients, sessions, background jobs and queues for long runs, batch processing, rate limits and per-tenant quotas, timeouts that span minutes. `tern` becomes a server. *Break it:* a client disconnect that leaves an agent running.
19. **Cost and Latency Engineering.** Cost per completed task, not per request. Caching, effort levels, model routing, batch processing, fast modes, output length. Measuring before optimizing. *Break it:* a cheaper model that needs three times the turns.
20. **Observability for AI Systems.** Transcripts and traces (OpenTelemetry), token and cost metrics, debugging a bad agent run from its trace, privacy of logged prompts. *Break it:* a failure you can't reproduce without the transcript.
21. **Evaluating Agents in Production.** Trajectory evals, sandboxed eval environments, online evals and sampling, A/B tests, drift, migrating to a new model with an eval gate. *Break it:* an eval set the agent has quietly overfit.
22. **Capstone: Shipping `tern`.** Putting it together: architecture review, the guarantees and known risks, exposing `tern` as an MCP server, hosting the loop yourself vs a managed agent platform, and a design review with capacity and cost estimates.

### Appendices

- **A. Python for This Book.** `asyncio`, typing and Pydantic, `httpx`, `uv`, pytest: the subset the book uses.
- **B. The Model Context Protocol.** Writing an MCP server and client from the protocol up.
- **C. Hosted Agent Platforms.** What a managed agent platform runs for you (the loop, the sandbox, sessions, scheduling), and when to use one instead of your own harness.
- **D. Reading List.**

## 5. Dependency map

```text
1 ─ 2 ─ 3 ─ 4 ─ 5
            │
            6 ─ 7
            │
            8 ──────────────────────────────┐
            │                               │
            9 ─ 10 ─ 11 ─ 12 ─ 13 ─ 14      │
                 │                          │
                15 ─ 16 ─ 17                │
                                            │
                     18 ─ 19 ─ 20 ─ 21 ─ 22 ┘
```

Chapter 8 (evals) is required before everything after it: every later Break It section is an eval case. Part IV can be read right after chapter 10.

## 6. Conventions

- **Python:** 3.14, managed with `uv`; typed throughout (`mypy --strict` clean samples); Pydantic for schemas, `httpx` where raw HTTP is shown, pytest for tests.
- **Model provider:** the official `anthropic` SDK, version 2.x (built on `httpx2`; sends API version `2026-10-21`, which rejects `temperature`/`top_p`/`top_k`). Default model `claude-opus-5-5`; a cheaper model (`claude-haiku-5-5` or `claude-sonnet-5-5`) only where a chapter is about routing or sub-agents. Model IDs exactly as published, no date suffixes. Samples follow the current API surface (adaptive thinking, `output_config.effort`, structured outputs via `output_config.format`, no assistant prefill, no forced `tool_choice`). Check against the SDK docs before each chapter, since this API moves fast.
- **First principles first:** each mechanism is built by hand before the SDK helper or library is shown (the manual tool loop before the tool runner, BM25 before a vector database, our own tracing before OpenTelemetry, our own harness before a hosted platform).
- **Retrieval:** no second model provider for chat. Embeddings come from a small local open model, so the retrieval chapter runs offline.
- **Numbers (drafting rule, 2026-11-29):** no model calls while drafting. The user will set up API access and run things while working through the book. So: no invented measurements. Anything that would need a run (outputs, latencies, eval scores, cache hit rates) is written as *what to run and what to look for*, never as a measured result. Numbers that come from arithmetic on published facts (prices, context sizes, token budgets) are fine and show their working. Example transcripts are labeled as illustrative. Code samples must still be correct Python: they're syntax- and type-checked locally (no network) before a chapter is done.
- **Later, when running:** every number then comes from a real run, as in the sibling books, with sample sizes and confidence intervals for rates.
- **Diagrams:** same pipeline as the sibling books: `diagrams/<chNN-name>.json` → `python3 tools/diagrams.py` → `src/diagrams/<name>.svg` + editable `.excalidraw`. Two to four per chapter.
- **Code:** inline samples only (no `{{#include}}`, no per-chapter packages). No reference prototype for now; `code/` is created when the user starts running things.

## 7. Repository layout

```text
ai_systems_with_python/
├── book.toml
├── README.md            # repo pointer
├── PLAN.md              # this file
├── src/
│   ├── README.md        # book landing page
│   ├── SUMMARY.md
│   ├── tutorials/       # 01-....md … 22-....md
│   ├── appendices/      # a-....md … d-....md
│   └── diagrams/        # rendered SVGs
├── diagrams/            # diagram sources (*.json) + editable *.excalidraw
├── tools/diagrams.py    # copied from the sibling books
└── code/                # author's reference implementation (not in the book)
    ├── pyproject.toml
    ├── tern/            # the growing capstone
    └── evals/           # eval sets and harness used to produce the book's numbers
```

## 8. Work plan

1. ~~**Lock the outline.**~~ Done 2026-11-29.
2. Write chapters in order: prose, inline samples (syntax/type-checked, never run against the API), 2–4 diagrams each.
3. Write appendices last, then revise `src/README.md`.
4. Later, with the user: set up API access with a spending cap, build `code/` (the `tern` prototype and eval harness), run every Observe/Break It experiment, and replace "what to look for" passages with measured results.

## 9. Prototype status and findings

Deferred until the user sets up API access (§8 step 4).

## 9a. Forward commitments made in drafted text

All checked at the end of the first draft (2026-11-29): t-strings in chapter 16, `asyncio.to_thread` and an async context manager for sandboxes in chapter 15, an async generator for server-sent events in chapter 18, and `Protocol`s for sandboxes (15) and approvers (17).

## 9b. What was verified locally while drafting (no model calls)

- Every Python sample (189 blocks) type-checks with mypy --strict against anthropic 2.14, pydantic, fastapi, mcp 2.3 and opentelemetry-sdk (`tools/check_samples.py`).
- Measured on the author's machine and quoted in the text: GIL vs free-threaded timings and lost updates (appendix A); BM25 over the Python 3.14 stdlib, recall@k (ch. 7); retry-storm simulation (ch. 5); eval statistics (ch. 8); container sandbox probes in colima (ch. 15); span-context propagation (ch. 20); the serving layer end to end with a stand-in agent (ch. 18); the MCP handshakes, legacy and 2026-07-28, against a hand-written server (appendix B).
- Behavior tests that found real bugs, fixed in the text: memory root resolution on macOS (ch. 12), `git clean` deleting user files (ch. 13), diff parsing under `diff.mnemonicPrefix` (ch. 13, 17, 21), SDK error messages hidden unless `ToolError` (appendix B).
- Appendix A.1–A.10 (2026-11-30): every output quoted was produced by running the code on Python 3.14.7 (and 3.14t where stated): data-model behaviors, closures and decorators, generator memory (stdlib line scan, 37.5 MB vs 1.4 MB peak), `__slots__` memory, mypy messages for variance/NewType/Unpack/TypeIs, chaining/notes/groups tracebacks, ExitStack and `weakref.finalize` ordering, SIGTERM handling, a from-scratch event loop, async races, contextvars, `Queue.shutdown`, swallowed-cancellation timeout, threads vs processes vs subinterpreters vs free threading (A.8), profiling a naive BM25 scorer (32 s to 0.075 s), NumPy top-k (0.94 s vs 1.9 ms), tracemalloc, import time. A.10's project, tests, Ruff and mypy output come from a scratch `uv init --package` project (those blocks are `check: skip` here because they import pytest/hypothesis/tern; they passed mypy --strict there). Hypothesis found two real bugs in the truncation helper (limit smaller than the marker; `text[-0:]` returning the whole string) plus a wrong omitted-count.
- Not verified (needs API access): every model output, latency, cost from a real call, and eval score. These are written as "what to look for".

## 10. Open questions

- **API access and budget.** Deferred (user decision 2026-11-29): set up when working through the book. Needs credentials (`ANTHROPIC_API_KEY` or `ant auth login`) and a spending limit.
- **Sandbox technology** for chapter 15: Docker/colima (already on this machine) vs a lighter option (bubblewrap on Linux, `sandbox-exec` on macOS). Leaning Docker, with notes on the others.

## 11. Decision log

| Date | Decision |
|---|---|
| 2026-11-29 | Book scaffolded as the third in the series: Python, prose with inline samples and diagrams (no per-chapter packages), capstone = coding/ops agent. |
| 2026-11-29 | Draft: 5 parts, 22 chapters + 4 appendices; capstone named `tern`. Template sections 3/6/7/8 adapted (The Interface, What the Model Saw, What the Code Guarantees, Observe). |
| 2026-11-29 | Draft: Anthropic SDK as the model provider; mechanisms built by hand before SDK helpers; evals introduced in chapter 8 and used by every later chapter. |
| 2026-11-29 | Outline locked as drafted. No model calls while drafting: prose + inline code, no invented measurements; runs happen later with the user. |
