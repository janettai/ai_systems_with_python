# Designing AI Systems from First Principles in Python

This is a 22-chapter course on building software that has a language model inside it, and on the engineering it takes to make that software hold up in production. We begin with a single model call and treat the model the way the earlier books in this series treated the operating system: as a component with an interface, a cost model and failure modes. Then we build workflows, retrieval, evaluation, agents, sandboxes and the serving and observability around them into `tern`: a small coding and operations agent that is measured, contained and observable.

This is not a machine-learning course. You won't train a model or need any linear algebra. It's also not a tour of frameworks or a collection of prompt tricks. Each chapter follows the same rhythm:

```text
problem -> mental model -> interface -> simplest thing that works
        -> measure (evals) -> break -> improve -> abstraction
```

The recurring questions are: What does the model see? What does it cost, in tokens, dollars and seconds? How would we know it got worse? What happens when the model is wrong? What can it do that we didn't intend, and what stops it?

## Three ideas

1. **The core component is non-deterministic.** The same input produces a distribution of outputs. Unit tests become evals, and "it works" becomes "it works on 47 of 50 tasks, and here's how sure we are of that".
2. **The model is capable and untrusted.** It writes code, calls tools and reads text written by strangers. It can be wrong, be manipulated by what it reads, or do something nobody asked for. So the code around it owns every guarantee: validation, permissions, sandboxing, budgets and approvals.
3. **Context is the scarce resource.** Every token costs money, adds latency and competes for the model's attention. Deciding what goes into the context window, and in what order, is the central design decision of an AI system.

## Prerequisites

You should know Python: functions and classes, type hints, `async`/`await` basics, and installing packages with `uv` or `pip`. You should have called an HTTP API before. Appendix A summarizes the parts of Python this book relies on. No machine-learning background is assumed.

You'll need Python 3.14, `uv`, and an Anthropic API key for the experiments. The examples use the official `anthropic` SDK. The ideas carry over to any model provider; the code doesn't, without changes.

## How to read the code

Code samples appear inline, where they help: types, the key functions, and the tricky parts. There's no companion package to download. The point is for you to build `tern` yourself as you read, chapter by chapter, with the samples as a guide.

Many sections end with an experiment to run against the real API. Model outputs vary from run to run, so the book tells you what to run and what to look for rather than printing a single "correct" output. Example transcripts are illustrative: yours will differ in wording, and that variation is itself one of the book's subjects.

## Read as an mdBook

```console
$ cargo install mdbook
$ mdbook serve --open
```

## Destination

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

Given a repository and a task ("fix this failing test", "why is the deploy slow?"), `tern` reads code, searches, edits files and runs commands inside a sandbox. It asks a human before anything that's hard to reverse, and reports what it did. It comes with an eval suite that measures its success rate and cost per task, a trace of every run, and defenses against instructions hidden in the files it reads. It stays small enough that you can point to every token that goes into a request and every check that runs before a tool executes.

## The path

Chapters 1–5 treat the model as a component: what a call is, what tokens cost, prompts as interfaces, structured output, and reliability at the API boundary. Chapters 6–8 build workflows before agents: composing calls, retrieval, and the eval harness every later chapter uses. Chapters 9–14 build the agent: the loop, tools, context engineering, memory, planning and sub-agents. Chapters 15–17 contain it: sandboxing, prompt injection and human oversight. Chapters 18–22 put it in production: serving, cost and latency, observability, evaluating agents, and shipping `tern`. The appendices cover the Python the book uses, the Model Context Protocol, hosted agent platforms, and what to read next.

Do the experiments. A loop that never ends, a cache that never hits, a README that talks your agent into leaking a secret, or a judge that prefers longer answers teaches more than another page of explanation.
