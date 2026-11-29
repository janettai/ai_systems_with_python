# C. Hosted Agent Platforms

This book builds `tern`'s harness by hand: the loop, the tools, the sandbox, sessions, approvals, budgets and records. That's the right way to *learn* how agents work, and for some products it's the right way to *ship* them. But a lot of what Parts III–V built is infrastructure that every agent needs and few teams want to operate. **Hosted agent platforms** run that infrastructure for you: the provider runs the agent loop on its own servers and gives each session its own sandboxed workspace.

This appendix maps the book's layers onto what a hosted platform provides, shows a minimal example on Anthropic's platform (Claude Managed Agents), and gives a way to decide between hosting and owning. The platform is in beta, so check its documentation for details before relying on anything here.

## What a platform runs for you

![Who runs what: your own harness versus a hosted platform](../diagrams/appc-split.svg)

On a hosted platform, the split of responsibilities moves:

| Layer (chapter) | With your own harness | On a hosted platform |
|---|---|---|
| the agent loop (9) | your code | the platform's orchestration |
| built-in tools: shell, files, code execution (10) | you implement them | provided, configured per agent |
| your own tools (10) | functions in your process | custom tools: the session pauses, your code runs the tool and sends the result back |
| MCP servers (B) | your client code | declared on the agent; credentials in a vault |
| context management (11) | your request builder | handled by the platform's harness |
| sandbox (15) | your containers or VMs | a container per session, with configurable networking, or your own via a self-hosted environment |
| permissions and approvals (15, 17) | your policy and approvers | per-tool policies: always allow, always ask, or a model-evaluated mode that pauses when unsure |
| credentials (15, 16) | your problem | vaults: secrets substituted on the way out, so the sandbox holds only a placeholder |
| sessions, events, reconnection (18) | your server | sessions with an event stream |
| budgets (13, 18) | your accounting | a hard dollar cap per session |
| multi-agent (14) | your code | a roster of sub-agents on the agent definition |
| verification loop (13) | your `finish` check | "outcomes": a separate grader iterates the agent against a rubric |
| scheduling | your cron | scheduled deployments |
| traces and transcripts (20) | your instrumentation | a session viewer, plus OpenTelemetry export |

What *doesn't* move is everything that depends on your problem: the task specification, which tools exist and how they're described, the definition of done, the policy for what needs a person, the evals, and the injection defenses that depend on what your agent can reach. A hosted platform gives you the machinery; the design decisions are still yours.

## The shape of the API

Three kinds of object, created at different times:

1. **An environment** describes the workspace: a cloud container (with networking off, limited to listed hosts, or unrestricted) or a self-hosted one you run.
2. **An agent** is a persisted, *versioned* configuration: model, system prompt, tools, MCP servers, skills. You create it once, in setup or as a version-controlled file, and update it to change its behavior; each change makes a new version.
3. **A session** is one run: an agent version plus an environment, with its own container, event stream and optional budget. You create one per task.

You talk to a session by sending events (a user message, a tool result, an approval) and reading its event stream (agent messages, tool calls, status changes), which is chapter 18's design, provided as a service.

## A minimal example

A coding agent with the built-in toolset, web access off, a model-evaluated permission policy, a per-session budget, and an event loop that answers approval requests, denying them when nobody is there to decide:

<!-- check: standalone -->
```python
import anthropic

client = anthropic.Anthropic()

# Setup: run once and store the IDs (or keep these as version-controlled files).
environment = client.beta.environments.create(
    name="tern-env",
    config={"type": "cloud", "networking": {"type": "limited", "allow_package_managers": True,
                                            "allow_mcp_servers": False}},
)
agent = client.beta.agents.create(
    name="tern",
    model="claude-opus-5-5",
    system="You fix failing tests in Python repositories. Verify with the test suite before finishing.",
    tools=[{
        "type": "agent_toolset_20260401",
        "default_config": {"enabled": True, "permission_policy": {"type": "auto"}},
        "configs": [{"name": "web_fetch", "enabled": False}, {"name": "web_search", "enabled": False}],
    }],
)

# Per task: one session, with a hard spend cap.
session = client.beta.sessions.create(
    agent={"type": "agent", "id": agent.id, "version": agent.version},
    environment_id=environment.id,
    budget={"type": "limit", "max_list_cost": {"amount": "300", "currency": "USD"}},   # $3.00, in cents
)

def approve(event: object) -> bool:
    return False                 # unattended: never approve paused calls blindly

with client.beta.sessions.events.stream(session_id=session.id) as stream:
    client.beta.sessions.events.send(
        session_id=session.id,
        events=[{"type": "user.message",
                 "content": [{"type": "text", "text": "Make tests/test_parser.py pass."}]}],
    )
    for event in stream:
        if event.type == "agent.message":
            for block in event.content:
                if block.type == "text":
                    print(block.text, end="", flush=True)
        elif event.type in ("agent.tool_use", "agent.mcp_tool_use") and event.evaluated_permission == "ask":
            client.beta.sessions.events.send(
                session_id=session.id,
                events=[{"type": "user.tool_confirmation", "tool_use_id": event.id,
                         "result": "allow" if approve(event) else "deny"}],
            )
        elif event.type == "session.status_idle" and event.stop_reason.type != "requires_action":
            break
        elif event.type == "session.status_terminated":
            break
```

Several of the book's lessons are visible in that short program: the agent is created once and versioned, rather than in the request path (chapter 3's "prompts are code"); the web tools are off unless the job needs them (chapter 16's trifecta); the budget is a hard cap (chapter 13); the stream is opened *before* the first message is sent, so no events are missed (chapter 18); and paused calls are denied when nobody's there to decide (chapter 17's rule that silence never approves).

A few platform specifics worth knowing. The budget is in the currency's minor units, as a string ("300" is $3.00), and it's checked before each model request, so a session can exceed it by at most one request; at the cap, the session pauses rather than ending, and raising the budget resumes it. Spend is measured at list prices and includes session running time ($0.08 an hour at the time of writing) as well as tokens. And sessions, with their history, persist until you delete them.

## What carries over from this book

Even when the platform runs the loop, the hardest parts of the job are the ones this book spent most of its pages on, and they transfer directly:

- **Tool design (10).** Custom tools on a platform are defined exactly as in chapter 10: names, descriptions and schemas for a model, with errors it can act on. The platform runs the loop; your tools are still your interface.
- **The definition of done (13).** A platform's rubric-graded outcomes are a model judge (chapter 8), not a test run. For coding work, give the agent a custom `verify` tool whose result comes from your own test run, or run your hidden tests afterwards, so "done" is still decided by code.
- **Injection defenses (16).** Limited networking, vault credentials that never enter the sandbox, and permission policies remove legs of the trifecta, but only if you configure them that way. The defaults matter, and so does what you mount into the session.
- **Evals (8, 21).** A platform session is a system under test like any other: run your suite through it, compare versions of the agent (versioning makes this straightforward), and gate changes.
- **Observability (20).** Session viewers and OpenTelemetry export give you traces; deciding what to keep, what to redact and what to alert on is still yours.

## Deciding

Use a hosted platform when most of these are true:

- the agent is one feature among many, and operating sandboxes, sessions and scaling isn't where you want to spend effort;
- the platform's models, regions and data-handling terms fit your requirements (check them: hosted agent platforms aren't always covered by zero-data-retention or regulated-data agreements, and aren't available on every cloud);
- the platform's control points (tool policies, custom tools, budgets, networking settings) are enough for your guarantees;
- per-session runtime pricing works for your usage.

Own the harness when:

- the agent *is* your product, and its loop, context management and verification are where you differentiate;
- you need guarantees the platform's control points can't express, such as taint-dependent policies (chapter 16) or harness-written reports (chapter 17), applied inside the loop;
- you need a model provider, deployment or data-handling arrangement the platform doesn't offer;
- you need to run entirely inside your own infrastructure (though self-hosted environments cover some of this).

The choice isn't permanent, and it isn't all-or-nothing. A team can prototype on a hosted platform, keep its tools and evals portable, and move the loop in-house later, or the reverse. The parts that are hardest to change are the parts that are yours either way: the tools, the definition of done, the policies and the evals.
