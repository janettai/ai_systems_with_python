# 11. Context Engineering

## 1. Why This Exists

Chapter 9 noted that an agent re-sends its whole history on every turn, and chapter 10 bounded each tool's output. This chapter deals with what's left: over a long run, the context window fills with old tool results, files read twenty turns ago, and reasoning about problems already solved. That has three costs, and they compound:

- **Money.** Every token in the window is paid for again on every turn.
- **Time.** Longer inputs mean a longer prefill before the first token.
- **Attention.** Models find details less reliably in a long, cluttered context than in a short, focused one. Context isn't free storage; it's working memory, and clutter degrades work.

**Context engineering** is deciding, deliberately, what's in the window on each turn: what stays, what goes, what gets summarized, what gets loaded only when needed, and in what order, so that the parts that never change are cached and cheap. It's the AI-systems equivalent of memory management, and for long-running agents it's the single biggest lever on cost and quality. `tern` gets a context strategy: a frozen, cached prefix, automatic clearing of stale tool results, and summarization when a run gets very long.

## 2. Mental Model

### The context is a stack of layers, ordered by stability

![Order the context by how often each part changes](../diagrams/ch11-layers.svg)

The API renders every request in a fixed order: **tools, then system, then messages**. Within that, think of the context as layers ordered by how often they change:

1. **Static**: tool definitions and the system prompt. Identical for every request, every session.
2. **Per session**: the task, and anything fixed for this run (a repository summary, the user's settings).
3. **Growing**: the turns: assistant responses and tool results, appended one after another.
4. **Per request**: anything that changes every call. Ideally nothing, or only the very last message.

That order matters because of the prompt cache.

### Prompt caching is a prefix match

The provider can cache the processed form of a request's prefix and reuse it for later requests that start with exactly the same bytes. A cached prefix is billed at a fraction of the input price (for Opus 5.5, $0.20 per million tokens instead of $4.00) and skips most of the prefill work, so it's faster too. Writing a prefix to the cache costs a little more than normal input (1.25× for entries that live five minutes, 2× for an hour).

The rule that everything follows from: **any change anywhere in the prefix invalidates the cache for everything after it.** A timestamp in the system prompt, a tool list in a different order, a reworded instruction: each one makes everything after it a cache miss, on every request. So stable content must physically come first, and volatile content last.

For an agent loop, the arithmetic is dramatic. Take a 30-turn run with 6,000 tokens of tools and system prompt, where each turn adds about 600 tokens of output and 2,500 tokens of tool results. Over the run, the model reads **1,534,500 input tokens**, and the last turn alone is 96,100. At Opus 5.5 prices:

```text
without caching:  1,534,500 input × $4.00/M            = $6.14
                  + 18,000 output × $20/M              = $0.36     total $6.50

with caching:     1,438,400 read from cache × $0.20/M  = $0.29
                  + 96,100 written to cache × $5.00/M  = $0.48
                  + 18,000 output × $20/M              = $0.36     total $1.13
```

![Per-turn input in a 30-turn run: nearly all of it read from cache](../diagrams/ch11-cache.svg)

Each turn reads everything up to the previous request from the cache and writes only what was appended since. Caching cut this run's cost by more than 80%, without changing a single token the model saw.

### Append-only

The cache rewards a conversation that only grows at the end. Current models add a second reason. Their thinking blocks are tied to the conversation that produced them: the API checks that the system prompt, the tools and every earlier message are unchanged when an old thinking block is sent back. Edit the middle of the history (delete an old tool result, rewrite the system prompt mid-run, insert a reminder and later remove it) and, depending on the account and settings, the old reasoning is dropped or the request is rejected.

So the default discipline is **append-only**: never edit what's already been sent. When something must change, use the mechanisms built for it:

| You want to | Instead of editing history | Use |
|---|---|---|
| change instructions mid-run | rewriting `system` | a mid-conversation `role: "system"` message (chapter 3) |
| drop stale tool results | deleting them client-side | server-side **context editing** |
| shrink a very long history | rewriting it yourself | server-side **compaction** |
| add tools mid-run | changing `tools` | **tool search**, which appends definitions (section 3) |

### Six strategies, from cheapest to most drastic

1. **Keep it out.** Bounded tool outputs (chapter 10), focused retrieval (chapter 7). The cheapest token is one that never enters the window.
2. **Load on demand.** Don't put every tool definition or every instruction in the prompt up front. Let the model find them when needed (tool search, skills).
3. **Clear what's stale.** A test run from 20 turns ago, a file the agent has since edited: replace old tool results with a short placeholder.
4. **Summarize.** When the history gets too long, replace older turns with a summary.
5. **Externalize.** Write state to files the agent can re-read: notes, a plan, a todo list (chapters 12 and 13).
6. **Isolate.** Give a sub-task to a sub-agent with its own fresh context, and keep only its result (chapter 14).

## 3. The Interface

### Prompt caching

Two ways to mark what to cache. **Automatic caching**: a top-level `cache_control` puts a cache breakpoint on the last cacheable block, and moves it forward as the conversation grows. **Explicit breakpoints**: a `cache_control` on a specific block caches the prefix up to and including that block. Up to four breakpoints per request.

The robust combination for an agent loop: an explicit breakpoint at the end of the static prefix (the system prompt, which also covers the tools rendered before it), plus automatic caching for the growing tail:

```python
response = client.messages.create(
    model=MODEL,
    max_tokens=32000,
    tools=[SEARCH_CODE],
    system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
    cache_control={"type": "ephemeral"},          # automatic breakpoint on the conversation tail
    messages=[{"role": "user", "content": "Make tests/test_parser.py pass."}],
)
u = response.usage
print(u.cache_read_input_tokens, u.cache_creation_input_tokens, u.input_tokens)
```

`"ttl": "1h"` on a breakpoint keeps the entry for an hour instead of five minutes, at twice the write price. A cache entry's timer restarts every time it's read, so a loop whose turns are under five minutes apart keeps the default cache warm on its own.

Prefixes shorter than a model-dependent minimum aren't cached at all (512 tokens on current Opus models), silently: no error, just zero cache tokens in `usage`.

### Context editing

The API can clear old tool results from the conversation for you, server-side, before the model sees it. It's a beta feature configured per request:

```python
response = client.beta.messages.create(
    model=MODEL,
    max_tokens=32000,
    betas=["context-management-2025-06-27"],
    tools=[SEARCH_CODE],
    system=SYSTEM,
    messages=[{"role": "user", "content": "Make tests/test_parser.py pass."}],
    context_management={"edits": [{
        "type": "clear_tool_uses_20250919",
        "trigger": {"type": "input_tokens", "value": 80_000},    # start clearing above this size
        "keep": {"type": "tool_uses", "value": 5},              # always keep the 5 most recent results
        "clear_at_least": {"type": "input_tokens", "value": 20_000},
    }]},
)
```

Cleared results are replaced by a short placeholder, so the model knows a result existed and can call the tool again if it needs it. Clearing changes the conversation's prefix from the first cleared point, so it costs cache hits; `clear_at_least` makes each clearing worth that cost by removing a large chunk at once instead of a trickle every turn. Your client-side message list stays as it was: you keep appending as usual.

### Compaction

For runs that would otherwise approach the context limit, the API can summarize the earlier part of the conversation server-side:

```python
response = client.beta.messages.create(
    model=MODEL,
    max_tokens=32000,
    betas=["compact-2026-01-12"],
    messages=[{"role": "user", "content": "Make tests/test_parser.py pass."}],
    context_management={"edits": [{"type": "compact_20260112"}]},
)
```

When the input passes the trigger (150,000 tokens by default), the response includes a `compaction` block containing the summary. **Append `response.content` to your history as always**, compaction block included: on the next request, the API uses that block in place of everything before it.

### Loading tools on demand

With dozens of tools, sending every definition on every turn wastes tokens and attention. **Tool search** lets you mark tools `defer_loading: true`: they're not sent up front, and the model uses a search tool to find and load the ones it needs. Loaded definitions are appended, not swapped in, so the cache survives. **Skills** apply the same idea to instructions: a short description of each skill is always in context, and the full instructions are read only when a task calls for them.

## 4. Small Example

Find out whether caching is working, in three turns:

```python
def cache_report(responses: list[Message]) -> None:
    for i, r in enumerate(responses, 1):
        u = r.usage
        read, write = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        total = read + write + u.input_tokens
        print(f"turn {i}: {total:>7,} input = {read:>7,} read + {write:>6,} written + {u.input_tokens:>5,} uncached")
```

A healthy agent loop looks like this (illustrative numbers):

```text
turn 1:   6,350 input =       0 read +  6,340 written +    10 uncached
turn 2:   9,460 input =   6,340 read +  3,110 written +    10 uncached
turn 3:  12,570 input =   9,450 read +  3,110 written +    10 uncached
```

From turn 2 onwards, everything up to the previous request is read from the cache, and only the newly appended turn is written. If `read` stays at zero, or `written` is close to the whole input on every turn, something is changing the prefix. Section 9 shows the usual suspects.

## 5. Build and Run

### Freeze the prefix

Everything that goes before the conversation must be byte-for-byte identical across requests and runs. Three rules for `tern`:

```python
from functools import cache

@cache
def agent_prefix() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Tools and system prompt: built once, never changed, in a deterministic order."""
    tools = sorted((t.definition() for t in TOOLS.values()), key=lambda d: d["name"])
    system = [{"type": "text", "text": load_prompt("agent").text, "cache_control": {"type": "ephemeral"}}]
    return tools, system
```

1. **No volatile values in the prefix.** No dates, times, request IDs, user names or random values in the system prompt or tool descriptions. If the model needs today's date, put it in the task message, after the prefix.
2. **Deterministic order.** Tools sorted by name; any JSON serialized with sorted keys. Python dicts preserve insertion order, but sets don't have one, and building a tool list from a set is a classic silent cache-breaker.
3. **Built once.** `@cache` means every request in the process uses the same objects, so there's no chance of an accidental difference.

### The context policy

`tern`'s loop now builds each request through one function that applies the whole strategy:

<!-- check: with 5 -->
```python
@dataclass(frozen=True)
class ContextPolicy:
    clear_trigger: int = 80_000          # input tokens at which old tool results start being cleared
    keep_recent_results: int = 5
    clear_at_least: int = 20_000
    compact: bool = True                 # summarize near the context limit

def build_agent_request(messages: list[MessageParam], policy: ContextPolicy = ContextPolicy()) -> dict[str, Any]:
    tools, system = agent_prefix()
    edits: list[dict[str, Any]] = [{
        "type": "clear_tool_uses_20250919",
        "trigger": {"type": "input_tokens", "value": policy.clear_trigger},
        "keep": {"type": "tool_uses", "value": policy.keep_recent_results},
        "clear_at_least": {"type": "input_tokens", "value": policy.clear_at_least},
    }]
    betas = ["context-management-2025-06-27"]
    if policy.compact:
        edits.append({"type": "compact_20260112"})
        betas.append("compact-2026-01-12")
    return {
        "model": MODEL,
        "max_tokens": 32000,
        "output_config": {"effort": "medium"},
        "tools": tools,
        "system": system,
        "cache_control": {"type": "ephemeral"},
        "messages": messages,
        "betas": betas,
        "context_management": {"edits": edits},
    }
```

The request goes to `client.beta.messages.create(**request)` (the betas require the beta endpoint), through the same retry wrapper as before. The message list itself is handled exactly as in chapter 9: append each response's full content, then the tool results. Nothing in `tern`'s own code ever edits an earlier message. All trimming happens server-side, where it's compatible with both the cache and the model's preserved reasoning.

### Put volatile context at the end

Some context changes per turn but helps the model, such as how much of the budget is left. Append it, after the tool results, as a short text block, rather than editing anything earlier:

```python
def tool_results_message(results: list[ToolResultBlockParam], spent: float, budget: float) -> MessageParam:
    note = f"[harness] Budget used: ${spent:.2f} of ${budget:.2f}."
    return {"role": "user", "content": [*results, {"type": "text", "text": note}]}
```

The note becomes part of the history like everything else. It's never removed, so the prefix stays append-only, and each turn's note is a few tokens.

### Report context use every turn

```python
def context_line(turn: int, u: Any) -> str:
    read, write = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
    total = read + write + u.input_tokens
    hit = read / total if total else 0.0
    return f"[turn {turn}: {total:,} input tokens, {hit:.0%} from cache, {u.output_tokens:,} output]"
```

**Try it.** Run `tern fix` on a task that takes 20 or more turns, with the context line printed on every turn. What to look for: the cache hit rate from turn 2 on (it should be high, typically above 90% once the prefix is established), the turn at which clearing first kicks in (a sudden drop in total input, and a dip in the hit rate on that turn), and whether the agent ever re-reads a file whose earlier result was cleared. Then run the same task with caching and context editing turned off, and compare total cost.

## 6. What the Model Saw

With caching, the model saw *exactly* what it would have seen without caching. Caching is invisible to the model; it only changes cost and speed. That's what makes it the first optimization to reach for: no quality risk at all.

Context editing is different. After clearing kicked in, the model saw its earlier tool calls still in place, but the results of all except the five most recent replaced by a placeholder saying the content was cleared. It still knows *that* it ran the tests on turn 3 and read `parser.py` on turn 4. It no longer knows *what* they returned. If it needs that information again, it has to call the tool again, which is usually right: `parser.py` has probably changed since turn 4 anyway, and the old content was misleading.

After compaction, the model saw a summary in place of the earliest turns, followed by the recent turns verbatim. The summary keeps what was decided and done; it loses detail. A detail the summary missed (say, a specific error message from turn 6) is gone unless the agent wrote it down somewhere it can re-read (chapter 12).

## 7. What the Code Guarantees

**Guaranteed by the code:**

- **The static prefix is byte-identical on every request**: built once, deterministically ordered, with no volatile values.
- **History is append-only on the client.** `tern` never edits or deletes an earlier message, so it never invalidates the cache or the model's preserved reasoning through its own edits.
- **Old tool results are cleared above a size threshold, in large batches**, always keeping the five most recent.
- **Very long runs are summarized before they hit the context limit.**
- **Cache behavior is visible on every turn**, in the context line and the transcript.

**Not guaranteed: depends on the provider and the model.**

- **That the cache hits.** Entries expire after their time-to-live, are scoped to a workspace and model, and need a minimum prefix length. Verify with `usage`, every time anything changes.
- **That the model re-fetches what it needs** after clearing, rather than guessing from memory.
- **That a summary keeps what matters.** Compaction decides what to keep; anything critical should also live somewhere durable (chapter 12).
- **That a long context is used well.** Even within the limit, more context means more for the model to sift.

## 8. Observe

**Track the healthy-loop signature.** In a steady agent loop, each turn should read the whole previous prefix from cache and write only what was appended. Log `cache_read_input_tokens`, `cache_creation_input_tokens` and `input_tokens` on every call, and alert when a run's hit rate after turn 2 falls below what it usually is. Caching failures are silent: requests succeed, and the bill just goes up.

**Find invalidators by diffing requests.** When the hit rate drops, save two consecutive request bodies as JSON and diff them. Everything except the newly appended messages must be identical. The first difference before that point is the invalidator.

**Measure total input per run, not just per call.** Plot input tokens per turn over a run, with markers where clearing and compaction happened. The shape tells you whether the policy's thresholds suit your workload: clearing that never triggers, or that triggers every few turns, both suggest different settings.

## 9. Break It

### A timestamp in the system prompt

Add `f"Current time: {datetime.now().isoformat()}"` to the top of `tern`'s system prompt. Run a 10-turn task. What to look for: `cache_read_input_tokens` is zero on every turn, and `cache_creation_input_tokens` is the whole input every time, because the first line of the prefix changes every second. The run costs several times as much and nothing else looks different. Move the time to the task message and the cache comes back.

### Tools in a different order

Build the tool list from a `set` of names instead of sorting it. Restart `tern` a few times (string hashing is randomized per process, so set order changes between runs). What to look for: some runs where the first request writes the whole prefix again, even though the same process run before cached it. Within a run the order is stable; across processes, it isn't, so every new process misses the cache that the last one wrote.

### Edit the middle of the history

Make `tern` delete old tool results from its own message list (client-side) instead of using context editing. What to look for: the cache misses from the first deleted point on every turn after the edit. Depending on your account and on `thinking.block_binding` settings, the API may also drop the model's earlier thinking blocks, or reject the request outright, because the conversation they belong to has changed.

### Clear what's still needed

Set `keep_recent_results` to 0 and the trigger low, then give the agent a task that needs to compare two test runs far apart in the conversation. What to look for: the agent re-running tests it already ran, or answering from an incorrect recollection of an earlier result. Clearing saves tokens by throwing information away; too aggressive a policy throws away work.

## 10. Improve It

**Treat cache hit rate as a metric with an alert.** It's the most common silent regression in AI systems: a refactor adds a field to the system prompt, the hit rate drops to zero, and the only symptom is cost. Put it on a dashboard (chapter 20) and fail CI if an eval run's hit rate falls well below its baseline.

**Pre-warm the cache for latency.** For an interactive tool, sending a request containing only the static prefix with `max_tokens: 0` when a session starts writes the prefix to the cache before the user's first question arrives, so the first real request is fast.

**Keep sub-tasks out of the main context.** Reading 30 files to find one function fills the main agent's window with 29 irrelevant files. A sub-agent with its own context can do the search and return one paragraph (chapter 14).

**Write things down.** Anything the agent will need after the context is cleared or compacted (the plan, decisions made, constraints discovered) belongs in a file the agent maintains. Chapter 12 builds that.

**Tune thresholds with evals.** The clearing trigger, the number of results kept and the compaction threshold trade cost against quality. Change one, run the agent eval, compare cost per task and success rate together (chapter 19).

## 11. Exercises

1. Reproduce section 2's arithmetic for your own agent: measure the static prefix with `count_tokens`, and the average output and tool-result size per turn from a few transcripts. What would caching save on a typical run?
2. Write a test that builds two requests for the same session, one turn apart, and asserts that the first request's tools, system and messages are a byte-identical prefix of the second's (serialize with `json.dumps(..., sort_keys=True)`).
3. Run a long task with context editing, and count how often the agent calls a tool whose earlier result was cleared. Is it re-fetching information it needed, or information it didn't?
4. Add the 1-hour cache TTL as an option, and work out from section 2's prices how many reads it takes for a 1-hour entry to pay for its higher write cost. When does a `tern` session benefit from it?
5. Implement pre-warming: when `tern chat` starts, send the prefix with `max_tokens: 0`. Measure time to first token on the first real question with and without it.
6. Turn chapter 10's six tools into twenty (add git, linting and formatting tools), mark the rarely used ones `defer_loading: true`, and add a tool search tool. How do input tokens per turn and tool selection change?

## 12. Checkpoint

You should now be able to answer these:

- What are the three costs of a large context, and why do they compound over an agent run?
- In what order does the API render a request, and why should content be ordered by stability?
- Why does a timestamp in the system prompt break caching, and how would you notice?
- What does "append-only" mean, and what are the two reasons for it on current models?
- What's the difference between context editing and compaction, and what does the model see after each?
- What does the healthy-loop signature look like in `usage`?

Next, [chapter 12](12-memory-and-state.md) handles what has to survive beyond a single context window: notes the agent keeps during a run, and memory that persists between runs.
