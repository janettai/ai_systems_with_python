# 2. Tokens, Cost, and Latency

## 1. Why This Exists

Chapter 1 treated a model call as a function. This chapter puts a price and a stopwatch on it. Every design decision in an AI system, such as how much context to include, which model to use, whether to stream, or how many calls an agent may make, is ultimately a trade between three quantities: what it costs, how long it takes, and how good the result is. The first two are measurable before you write any prompt, and both are counted in **tokens**.

Teams that skip this arithmetic find out about it later: a demo that costs pennies becomes a feature that costs thousands of dollars a day, or a chatbot that answers instantly at turn one takes twenty seconds at turn thirty. Neither is a mystery once you can count tokens. This chapter makes `tern` count them, price them, and stream its output so the user isn't staring at a blank terminal.

## 2. Mental Model

### Tokens

A model doesn't read characters or words. Before your text reaches the model, a **tokenizer** splits it into tokens from a fixed vocabulary of tens of thousands of entries. Common words are single tokens; rare words, identifiers and unusual strings split into several pieces:

```text
"The function returns None"   →  The | function | returns | None
"parse_http_header_v2"        →  parse | _http | _header | _v | 2
"    if x:"                   →  (indent) | if | x | :
```

(Illustrative: real token boundaries depend on the model's tokenizer.)

What matters for engineering:

- **Tokens per character varies with content.** English prose is efficient. Code, with its identifiers, punctuation and indentation, needs more tokens per character. Minified or encoded data (base64, UUIDs, long numbers) is the worst: little in it matches the vocabulary. As a rough rule, English text averages three to four characters per token, but measure your own content rather than trusting a rule.
- **Tokenizers are model-specific.** Different model families, and sometimes different generations of the same family, split text differently. A tokenizer from another provider gives wrong counts for this one. Count with the provider's own endpoint.
- **Everything is tokens.** The system prompt, every message in the history, tool definitions (chapter 9), images, and the model's own thinking are all counted.

### What a call costs

Providers price input and output tokens separately, per million tokens. At the time of writing (November 2026), the models this book uses cost:

| Model | Input | Output | Cache read |
|---|---|---|---|
| `claude-opus-5-5` | $4.00 | $20.00 | $0.20 |
| `claude-sonnet-5-5` | $2.00 | $10.00 | $0.10 |
| `claude-haiku-5-5` | $0.10 | $0.50 | |

(Per million tokens. Prices change: check the provider's pricing page before relying on these. Haiku's prices are for prompts up to 100,000 tokens.)

So the cost of one call is:

```text
cost = input_tokens × input_price + output_tokens × output_price
```

Two facts dominate this formula:

1. **Output costs five times as much as input**, because each output token takes a full pass through the model, while input tokens are processed together.
2. **Thinking is output.** On current models the reasoning the model does before answering is billed as output tokens, even when you don't see it. A short visible answer can sit on top of a lot of thinking. The `effort` setting (chapter 1) is the main control over how much.

### Where the time goes

A call's latency has two parts:

![Where the time goes in one call](../diagrams/ch02-latency.svg)

- **Time to first token (TTFT).** The request travels to the provider, waits in a queue, and the model processes the entire input (the *prefill*). Prefill grows with input length, so a huge prompt delays the first token.
- **Generation time.** Then output tokens come out one at a time, at some rate in tokens per second. Thinking tokens come first, then the visible answer.

```text
latency ≈ TTFT + output_tokens / tokens_per_second
```

So output length usually dominates latency for long answers, and input length dominates TTFT. A user waiting for a reply feels the TTFT as "is it working?" and the generation time as "how long will this take?". Streaming (section 3) attacks the first: show text as it arrives, and the wait feels much shorter, even though the total time is the same.

### Conversations grow quadratically

Chapter 1's `Session` re-sends the whole history every turn. If the history at turn *k* has *k* exchanges in it, then the input tokens summed over *n* turns grow with *n²*, not *n*:

```text
turn 1 input:  F + u
turn 2 input:  F + (u + a) + u
turn k input:  F + (k−1)(u + a) + u

total input over n turns ≈ n·F + (u + a)·n²/2
```

where *F* is the fixed part (system prompt and file), *u* a user message and *a* an assistant reply. Section 6 puts numbers on it.

## 3. The Interface

### Counting tokens before you send

The count tokens endpoint takes the same shape as a Messages request (model, system, messages, tools) and returns how many input tokens it would be, without running the model:

```python
count = client.messages.count_tokens(
    model=MODEL,
    system=SYSTEM,
    messages=[{"role": "user", "content": prompt}],
)
print(count.input_tokens)
```

Use it to enforce budgets *before* spending money: refuse a file that's too large, or decide to summarize a history before it gets expensive. Pass the same model ID you'll use for the real call, because counts are model-specific.

### Reading the bill afterwards

Every response's `usage` reports what you were charged for:

| Field | Meaning |
|---|---|
| `input_tokens` | Input tokens processed at the normal input price (after any cache hits). |
| `output_tokens` | Output tokens generated, including thinking. |
| `cache_creation_input_tokens` | Input tokens written to the prompt cache (chapter 11), at a premium. |
| `cache_read_input_tokens` | Input tokens read from the cache, at a steep discount. |

The total input the model saw is the sum of the three input fields. Chapter 11 is about making the last one large.

### Streaming

With streaming, the server sends the response as a sequence of events over one HTTP connection (server-sent events) instead of one JSON body at the end:

```text
message_start          the message object, with input token usage
content_block_start    a new block begins (thinking, then text)
content_block_delta    a piece of the block: thinking_delta, signature_delta, text_delta
content_block_stop     the block is complete
   … more blocks …
message_delta          the stop_reason and final output token usage
message_stop           done
```

The SDK's `messages.stream()` helper consumes these events, gives you the text as it arrives, and assembles the same `Message` object a non-streaming call would have returned:

```python
with client.messages.stream(
    model=MODEL,
    max_tokens=64000,
    messages=[{"role": "user", "content": "Explain TCP slow start."}],
) as stream:
    for text in stream.text_stream:
        print(text, end="", flush=True)
    message = stream.get_final_message()
print("\n", message.usage)
```

Streaming isn't only a user-interface nicety. A non-streaming request holds an HTTP connection open, silently, until the whole response is generated. For long outputs (a large `max_tokens`, a long thinking phase) that can exceed timeouts in the SDK, proxies and load balancers. The SDK requires streaming for very large `max_tokens` values for this reason. The book's rule: **stream any call that might produce a long response.**

## 4. Small Example

A cost function, kept in one place so prices change in one place:

```python
from dataclasses import dataclass
from anthropic.types import Usage

@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""
    input: float
    output: float
    cache_read: float
    cache_write: float      # 5-minute cache writes cost 1.25 × input

PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
}

def cost(model: str, usage: Usage) -> float:
    p = PRICES[model]
    return (
        usage.input_tokens * p.input
        + usage.output_tokens * p.output
        + (usage.cache_read_input_tokens or 0) * p.cache_read
        + (usage.cache_creation_input_tokens or 0) * p.cache_write
    ) / 1_000_000
```

The cache fields can be `None` in some responses, hence the `or 0`. A real system would load prices from configuration and record the date they were last checked.

## 5. Build and Run

This chapter gives `tern ask` three new abilities:

```console
$ tern ask --estimate src/parser.py "Explain parse_header"   # count and price, don't send
$ tern ask src/parser.py "Explain parse_header"              # streams the answer, then the cost
$ tern ask --max-input 50000 big_file.py "..."               # refuse oversized requests
```

The request is built once, as a dict, so the same thing is counted, sent and logged:

```python
from typing import Any

MAX_OUTPUT = 16000

def build_request(path: Path, question: str, effort: str = "medium") -> dict[str, Any]:
    source = path.read_text(encoding="utf-8")
    numbered = "\n".join(f"{i:4} {line}" for i, line in enumerate(source.splitlines(), 1))
    return {
        "model": MODEL,
        "max_tokens": MAX_OUTPUT,
        "output_config": {"effort": effort},
        "system": SYSTEM,
        "messages": [{"role": "user", "content": f'<file path="{path}">\n{numbered}\n</file>\n\n{question}'}],
    }
```

Before sending, count and check the budget. The worst case for one call is known in advance: the input is counted exactly, and output can't exceed `max_tokens`:

<!-- check: with 3 -->
```python
class OverBudget(Exception):
    pass

def preflight(request: dict[str, Any], max_input: int) -> int:
    n = client.messages.count_tokens(
        model=request["model"], system=request["system"], messages=request["messages"]
    ).input_tokens
    if n > max_input:
        raise OverBudget(f"request is {n} input tokens; the limit is {max_input}")
    p = PRICES[request["model"]]
    worst = (n * p.input + request["max_tokens"] * p.output) / 1_000_000
    print(f"[{n} input tokens; worst case ${worst:.4f}]", file=sys.stderr)
    return n
```

Then stream the answer, timing the first event and the first visible text separately, because with thinking they're different moments:

<!-- check: with 3 -->
```python
import time

def stream_answer(request: dict[str, Any]) -> Message:
    start = time.perf_counter()
    first_event: float | None = None
    first_text: float | None = None
    with client.messages.stream(**request) as stream:
        for event in stream:
            now = time.perf_counter() - start
            if first_event is None:
                first_event = now
            if event.type == "content_block_delta" and event.delta.type == "text_delta":
                if first_text is None:
                    first_text = now
                print(event.delta.text, end="", flush=True)
        message = stream.get_final_message()
    total = time.perf_counter() - start
    u = message.usage
    print(
        f"\n[first event {first_event or 0:.2f}s, first text {first_text or 0:.2f}s, "
        f"total {total:.2f}s; {u.input_tokens} in, {u.output_tokens} out; "
        f"${cost(request['model'], u):.4f}]",
        file=sys.stderr,
    )
    return message
```

`main` wires them together: parse the flags, `build_request`, `preflight`, and either stop (with `--estimate`) or `stream_answer`. The `stop_reason` checks from chapter 1 still apply to `message`.

**Try it.** Run the same question on a small file and on a large one (a few thousand lines). What to look for:

- **Input tokens vs file size.** Divide the file's character count by `input_tokens`. Is it close to the three-to-four rule for prose, or lower, as code usually is?
- **First event vs first text.** The gap between them is mostly the model thinking. Run with `--effort low` and `--effort high`: how does the gap change? How do `output_tokens` change, even when the visible answer is about the same length?
- **TTFT vs input size.** Does the large file's first event arrive noticeably later than the small file's?
- **Estimate vs actual.** Is `preflight`'s count equal to the response's `input_tokens`? (It should be, for the same request and model.) How close was the worst-case price to the actual price?

## 6. What the Model Saw

The model saw the same request as in chapter 1. What's new is that we can now see what that request *cost*, and how the cost of a conversation grows.

Take `tern chat` from chapter 1's exercises: a 20,000-token file plus system prompt (*F* = 20,000), and ten follow-up questions of about 100 tokens (*u*), each answered in about 600 tokens including thinking (*a*). Using the formula from section 2:

| Turn | Input tokens this turn | Running total of input |
|---|---|---|
| 1 | 20,100 | 20,100 |
| 2 | 20,800 | 40,900 |
| 5 | 22,900 | 107,500 |
| 10 | 26,400 | 232,500 |

![Every turn re-sends the whole history](../diagrams/ch02-growth.svg)

Over ten turns the model read 232,500 input tokens to produce 6,000 output tokens. At Opus 5.5 prices:

```text
input:  232,500 × $4  / 1,000,000 = $0.93
output:   6,000 × $20 / 1,000,000 = $0.12
total                              $1.05
```

Input dominates, even though it's five times cheaper per token, because the file is re-read on every turn. And this is a conversation with a fixed file: the *F* term is 200,000 of those 232,500 tokens. Without the file, the growing history (the *n²* term) would be the part that dominates, and it keeps growing for as long as the conversation does.

Now scale it. Suppose `tern chat` becomes a feature used by 2,000 developers, each having five such ten-turn conversations a day:

```text
10,000 conversations/day × $1.05 = $10,500/day ≈ $315,000/month
```

That's the number that decides whether a feature ships. The prompt cache (chapter 11) is the first lever: the file prefix is identical on every turn, so turns 2–10 could read it at $0.20 per million instead of $4. Applied to the 180,000 tokens of file re-read on turns 2–10:

```text
without cache: 180,000 × $4.00 / 1M = $0.72
with cache:    180,000 × $0.20 / 1M = $0.036   (plus a one-time cache write premium on turn 1)
```

Even after paying the turn-1 write premium (20,000 tokens at $5 instead of $4 per million, $0.02), that one change takes the conversation from $1.05 to about $0.39. Chapter 19 goes through the other levers: effort, smaller models for easy turns, trimming history, and batching work nobody's waiting for.

## 7. What the Code Guarantees

**Guaranteed by the code:**

- **An upper bound on the cost of every call, known before sending.** `preflight` counts the input exactly; `max_tokens` caps the output. Worst case = counted input × input price + `max_tokens` × output price.
- **Oversized requests are refused before they cost anything.** The `--max-input` check runs on an exact count, not an estimate.
- **Every call's actual cost is recorded**, from `usage`, priced in one place.
- **Long responses don't hit HTTP timeouts**, because they're streamed.

**Not guaranteed: depends on the model and the provider.**

- **How many output tokens a response uses.** Anywhere from a handful to `max_tokens`. Effort shifts the distribution; the prompt can ask for brevity; neither sets an exact number.
- **How much the model thinks.** Thinking is output, and it varies with the question and the effort level.
- **TTFT and tokens per second.** They depend on load on the provider's side, the time of day, and the size of your input. Measure them, and design for their variation, not their average (chapter 5).
- **That tomorrow's price is today's price.** Prices are configuration, not constants.

## 8. Observe

**Log cost and latency for every call.** Add to the transcript from chapter 1: the model, the four usage fields, the computed cost, time to first event, time to first text, and total time. With those in every transcript, questions like "what does a `tern ask` cost on average?" and "how slow is the slowest 5%?" become a few lines of Python over a directory of JSON files.

**Summarize with percentiles, not averages.** Latency distributions have long tails. Report the median (p50) and the 95th percentile (p95):

```python
import json
import statistics
from pathlib import Path

def summarize(root: Path = Path(".tern/transcripts")) -> None:
    runs = [json.loads(p.read_text()) for p in root.glob("*.json")]
    totals = sorted(r["timing"]["total"] for r in runs if "timing" in r)
    costs = [r["cost"] for r in runs if "cost" in r]
    if len(totals) < 2:
        print("not enough runs yet")
        return
    q = statistics.quantiles(totals, n=20)          # 5% steps: q[9] is p50, q[18] is p95
    print(f"{len(totals)} calls: p50 {q[9]:.2f}s, p95 {q[18]:.2f}s, "
          f"mean cost ${statistics.mean(costs):.4f}, total ${sum(costs):.2f}")
```

What to look for once you have twenty or more calls: how far apart are p50 and p95? A wide gap means some calls are much slower than typical, and a user will hit one of those regularly. Which calls are slow: the ones with the largest input, the most output, or neither (suggesting provider-side variation)?

**Watch output tokens per question type.** Group your transcripts by the kind of question. Explanations produce long outputs; yes/no questions short ones. Output tokens are where both cost and latency hide.

## 9. Break It

### Let the prompt grow

Run `tern chat` for twenty turns on a medium-sized file and print each turn's `input_tokens`. What to look for: input grows by roughly the size of each exchange, every turn. Plot input tokens against turn number. Then compute the cumulative cost and compare turn 20's price to turn 1's. Nothing about the conversation looked expensive from the inside; every individual turn felt like "one question".

### Run out of output budget while thinking

Set `max_tokens` to 1,000 and ask a hard question about a complicated function at `--effort high`. What to look for: `stop_reason` is `max_tokens`, and the visible answer is short or empty, because the model used most of the budget thinking before it reached the answer. The fix isn't to lower effort blindly. Give the call room, and decide the effort level on purpose.

### Estimate with the wrong tokenizer

Count a file with a tokenizer library meant for a different model family (any popular open-source tokenizer will do), then with `count_tokens`. What to look for: the counts differ, and the difference is larger for code than for prose. A budget check built on the wrong tokenizer either refuses requests that would fit or lets through ones that don't.

## 10. Improve It

**Budget per session, not just per call.** A conversation or an agent run is many calls. Track the running total and stop (or ask) before it passes a limit:

<!-- check: with 3 5 -->
```python
@dataclass
class Budget:
    limit_usd: float
    spent_usd: float = 0.0

    def charge(self, model: str, usage: Usage) -> None:
        self.spent_usd += cost(model, usage)

    def check(self, next_call_worst_case: float) -> None:
        if self.spent_usd + next_call_worst_case > self.limit_usd:
            raise OverBudget(f"spent ${self.spent_usd:.2f} of ${self.limit_usd:.2f}")
```

Chapter 13 gives agents a budget like this, and chapter 18 makes it per user.

**Choose effort per task.** A yes/no classification doesn't need deep reasoning; a tricky debugging question does. Effort is the cheapest lever on output tokens: try `low` for simple routes and measure whether quality holds (chapter 8 shows how to measure).

**Send less.** The cheapest token is the one you don't send. Send the function the question is about, not the whole file, once you can find it (chapter 7's retrieval). Drop or summarize old turns (chapter 11).

**Cache what repeats.** System prompts, tool definitions and large documents that appear in every call are the prompt cache's job (chapter 11).

**Batch what nobody's waiting for.** Work without a user waiting on it, such as nightly summaries or eval runs, can go through the Message Batches API at half price, in exchange for results arriving within hours instead of seconds (chapter 19).

## 11. Exercises

1. Use `count_tokens` on three files of the same size in characters: English documentation, Python source, and a JSON file full of UUIDs. Compute characters per token for each. Which is the most expensive per character, and why?
2. Add `--effort` to the `--estimate` path. Why can't `preflight` tell you how effort will change the cost? What *can* it tell you?
3. Extend `cost()` with batch pricing (half price on every token) and use it to price section 6's 10,000-conversations-a-day example as an overnight batch job. Which parts of a product could actually wait for a batch?
4. Measure tokens per second: in `stream_answer`, record when the first and last text deltas arrive, and divide the output tokens by the time between them. Run it ten times. How much does the rate vary? Why is "output tokens divided by total time" the wrong formula?
5. Write `tern chat --budget 0.50`, which stops a conversation before it would exceed 50 cents, using `Budget` and `preflight`. What should it tell the user, and what should it offer to do instead?
6. Redo section 6's arithmetic for Claude Sonnet 5.5 and Claude Haiku 5.5. At what point would you rather pay for a stronger model on fewer turns than a cheaper one on more? (Chapter 19 measures this for real.)

## 12. Checkpoint

You should now be able to answer these:

- What is a token, and why does the same number of characters cost different amounts in prose, code and encoded data?
- Why does output cost more per token than input, and why does thinking count as output?
- What are the two parts of a call's latency, and which input or output property drives each?
- Why do conversation costs grow quadratically, and what's the formula?
- What does `count_tokens` let you guarantee before a call, and what can't it tell you?
- Why should any call that might produce a long response be streamed, even when no human is watching?

Next, [chapter 3](03-prompts-as-interfaces.md) looks at what goes inside those tokens: the prompt as a specification the model has to follow, and how to tell a precise one from a vague one.
