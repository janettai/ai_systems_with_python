# 5. Reliability at the API Boundary

## 1. Why This Exists

Chapter 4 handled output that arrives with the wrong meaning. This chapter handles output that doesn't arrive at all. A model call crosses the internet to a shared service that thousands of other customers are also using. Connections drop. The service gets overloaded. You hit your rate limit. A response takes four minutes instead of twenty seconds. Your own process is killed halfway through a stream.

At small scale, these are rare annoyances: retry and move on. At production scale, they're daily events. A feature making 100,000 calls a day will see every failure mode the API has, every day. And the obvious fix, retrying, can make things worse: a thousand clients retrying instantly against an overloaded service keep it overloaded.

This chapter builds `tern`'s API boundary properly: it classifies failures, retries only what's worth retrying, with backoff and jitter, under deadlines and limits, so that `tern` degrades gracefully instead of failing loudly or hammering a service that's already struggling.

## 2. Mental Model

### Three kinds of failure

![Classify first: retry only what can succeed on retry](../diagrams/ch05-taxonomy.svg)

Every failed call falls into one of three groups, and each needs a different response:

1. **Won't succeed on retry.** The request itself is wrong, or you're not allowed to make it: a malformed request (400), a bad key (401), no permission (403), an unknown model (404), a request that's too large (413), or a monthly spend cap reached (a 429 with no `retry-after`). Retrying sends the same doomed request again. These are bugs or configuration problems, and they should fail fast and loudly.
2. **Transient.** The request is fine, but the service can't handle it right now: rate limited (429), overloaded (529), an internal error (500), a dropped connection, a timeout. Retrying later will probably work.
3. **Succeeded, but unusable.** HTTP 200, but the response isn't what you need: `stop_reason` is `refusal` or `max_tokens`, or the structured output failed validation (chapter 4). Whether to retry depends on why.

The first job of any reliability layer is to tell these apart. Retrying group 1 wastes time and hides bugs; not retrying group 2 turns a blip into an outage.

### Rate limits are a token bucket

Providers limit how fast you can call, on several dimensions at once: **requests per minute**, **input tokens per minute** and **output tokens per minute**, per model. Think of each limit as a bucket that refills continuously at your allowed rate: each request takes some tokens out, and if the bucket is empty, the request gets a 429 with a `retry-after` header saying how long to wait.

Two consequences. First, a single large request (a 500,000-token document) can drain the input-token bucket by itself, so rate-limit planning is about tokens, not just request counts. Second, the limit is shared across everything using your key. Your batch job and your interactive feature compete for the same bucket unless you separate them.

### Retries add load

A retry is another request. When a service is overloaded and every client retries immediately, the load *increases* at the moment the service most needs it to decrease. This is a **retry storm**, and it can keep a recovering service down.

Two techniques prevent it:

- **Exponential backoff.** Wait longer after each failure: 0.5 s, 1 s, 2 s, 4 s and so on, up to a cap. Clients that keep failing back off further.
- **Jitter.** Randomize each wait (for example, uniformly between zero and the backoff value). Without jitter, clients that failed together retry together, in synchronized waves that hit the limit again and again. Jitter spreads them out.

Section 9 measures the difference with a simulation.

### Deadlines, not just timeouts

A **timeout** limits one attempt. A **deadline** limits the whole operation, including every retry. A user waiting on `tern ask` doesn't care that each attempt timed out after 60 seconds if there were five of them. Decide how long the *caller* can wait, and make every retry fit inside that.

### Idempotency

A model call has no side effects except its cost: retrying it is safe. But the code around it often does have side effects: an agent that creates a ticket, sends a message or writes a file, then crashes before recording that it did. Retrying that whole step repeats the side effect. Retry at the level of the model call, which is safe, and make side effects idempotent: give each action an ID and check whether it's already been done (chapter 10).

## 3. The Interface

### The SDK's built-in retries

The Python SDK already retries some failures: connection errors, 408, 409, 429 and 5xx responses, with exponential backoff, twice by default. It honours the server's `retry-after` header, and a server can tell it not to retry with an `x-should-retry: false` header. Configure it on the client or per request:

```python
import anthropic

client = anthropic.Anthropic(
    max_retries=4,
    timeout=anthropic.Timeout(120.0, connect=5.0),   # seconds: total per attempt, and connecting
)

response = client.with_options(max_retries=0, timeout=20.0).messages.create(
    model=MODEL,
    max_tokens=1000,
    messages=[{"role": "user", "content": "ping"}],
)
```

The default timeout is ten minutes per attempt, which is generous on purpose: long, non-streaming responses take time. Combined with retries, a single call can block for `timeout × (max_retries + 1)` in the worst case. That's why `tern` sets its own deadline (section 5).

### The exception hierarchy

When the SDK gives up, it raises a typed exception. Catch them from most specific to least:

| Exception | Raised for | Group |
|---|---|---|
| `anthropic.BadRequestError` | 400 | won't succeed |
| `anthropic.AuthenticationError` | 401 | won't succeed |
| `anthropic.PermissionDeniedError` | 403 | won't succeed |
| `anthropic.NotFoundError` | 404 | won't succeed |
| `anthropic.ContentTooLargeError` | 413 | won't succeed as sent |
| `anthropic.RateLimitError` | 429 | transient, unless it's a spend cap |
| `anthropic.OverloadedError` | 529 | transient |
| `anthropic.InternalServerError` | 500 and other 5xx (base class of `OverloadedError`) | transient |
| `anthropic.APIStatusError` | any other non-2xx status (base class of the above) | depends |
| `anthropic.APITimeoutError` | an attempt timed out (a subclass of `APIConnectionError`) | transient |
| `anthropic.APIConnectionError` | the connection failed | transient |

Every response and status error carries a **request ID** (`response._request_id`, or `e.request_id` on an error). Log it with every failure: it's how the provider finds your request.

### Rate limit headers

Every response reports your remaining quota in headers such as `anthropic-ratelimit-requests-remaining` and `anthropic-ratelimit-input-tokens-remaining`, plus when each resets. Reach them through the raw response:

```python
raw = client.messages.with_raw_response.create(
    model=MODEL,
    max_tokens=1000,
    messages=[{"role": "user", "content": "ping"}],
)
print(raw.headers.get("anthropic-ratelimit-input-tokens-remaining"))
message = raw.parse()                     # the usual Message object
```

### Refusals and fallbacks

A refusal arrives as a successful response with `stop_reason: "refusal"` and a `stop_details` object giving a category and explanation. Safety classifiers occasionally decline requests that are fine, especially in security-adjacent work like a coding agent reading exploit-shaped test fixtures. The API can retry a refused request on another model for you, within the same call, using a beta feature:

```python
response = client.beta.messages.create(
    model=MODEL,
    max_tokens=16000,
    betas=["server-side-fallback-2026-07-01"],
    fallbacks="default",             # let the API choose the fallback by refusal category
    messages=[{"role": "user", "content": "Explain what this fuzzing harness does: …"}],
)
if response.stop_reason == "refusal":
    print("declined by every model in the chain")
```

`response.model` tells you which model actually answered. The final `stop_reason` can still be `refusal` if the fallback declines too.

## 4. Small Example

The core of the reliability layer is one function that decides what kind of failure an exception is:

```python
from enum import Enum

class Failure(Enum):
    FATAL = "fatal"            # don't retry: fix the request or the configuration
    TRANSIENT = "transient"    # retry with backoff
    RATE_LIMITED = "rate"      # retry, honouring retry-after

def classify(e: Exception) -> Failure:
    if isinstance(e, anthropic.RateLimitError):
        # A spend cap is also a 429, but without retry-after: retrying won't help.
        if e.response.headers.get("retry-after") is None:
            return Failure.FATAL
        return Failure.RATE_LIMITED
    if isinstance(e, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
        return Failure.TRANSIENT
    if isinstance(e, anthropic.APIStatusError):
        return Failure.TRANSIENT if e.status_code >= 500 or e.status_code in (408, 409) else Failure.FATAL
    return Failure.FATAL
```

Anything unrecognized is fatal by default. It's better to surface an unexpected error than to retry it blindly.

## 5. Build and Run

`tern` gets a `call` function that every later chapter uses instead of calling `client.messages.create` directly. It owns the retry policy, so the SDK's own retries are turned off to avoid retrying twice:

<!-- check: with 4 -->
```python
import random
import time
from dataclasses import dataclass
from typing import Any

raw_client = anthropic.Anthropic(max_retries=0, timeout=anthropic.Timeout(300.0, connect=5.0))

@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 1.0        # seconds before the first retry, before jitter
    max_delay: float = 30.0
    deadline: float = 600.0        # total seconds for the whole call, all attempts included

class DeadlineExceeded(Exception):
    pass

def backoff(attempt: int, policy: RetryPolicy) -> float:
    """Full jitter: uniform between 0 and the exponential ceiling."""
    return random.uniform(0, min(policy.max_delay, policy.base_delay * 2.0 ** attempt))

def call(request: dict[str, Any], policy: RetryPolicy = RetryPolicy()) -> Message:
    start = time.monotonic()
    for attempt in range(policy.max_attempts):
        remaining = policy.deadline - (time.monotonic() - start)
        if remaining <= 0:
            raise DeadlineExceeded(f"gave up after {attempt} attempts")
        try:
            response: Message = raw_client.with_options(timeout=min(remaining, 300.0)).messages.create(**request)
            return response
        except Exception as e:
            kind = classify(e)
            if kind is Failure.FATAL or attempt == policy.max_attempts - 1:
                raise
            wait = backoff(attempt, policy)
            if kind is Failure.RATE_LIMITED and isinstance(e, anthropic.RateLimitError):
                wait = max(wait, float(e.response.headers.get("retry-after", "0")))
            if time.monotonic() - start + wait >= policy.deadline:
                raise DeadlineExceeded(f"next retry would pass the deadline: {e}") from e
            log_retry(attempt, kind, wait, e)
            time.sleep(wait)
    raise AssertionError("unreachable")

def log_retry(attempt: int, kind: Failure, wait: float, e: Exception) -> None:
    request_id = getattr(e, "request_id", None)
    print(f"[attempt {attempt + 1} failed ({kind.value}, {type(e).__name__}, {request_id}); "
          f"retrying in {wait:.1f}s]", file=sys.stderr)
```

Three properties are worth checking in that code. Every attempt's timeout is capped by the time left before the deadline, so the deadline really holds. A rate-limited retry waits at least as long as the server asked. And the final failure is re-raised as the original exception, with its type and request ID, so callers can still tell a 401 from a 529.

### Limiting concurrency

When `tern` runs many calls at once, for example summarizing every file in a directory, the bigger risk is causing the rate limit yourself. Cap concurrency at the source with a pool, as Appendix A showed:

<!-- check: with 4 5 -->
```python
from concurrent.futures import ThreadPoolExecutor

def summarize_all(paths: list[Path], workers: int = 4) -> dict[Path, str | Exception]:
    def one(path: Path) -> str:
        r = call({
            "model": MODEL,
            "max_tokens": 2000,
            "output_config": {"effort": "low"},
            "messages": [{"role": "user", "content": f"Summarize in two sentences:\n\n{path.read_text()}"}],
        })
        return "".join(b.text for b in r.content if b.type == "text")

    results: dict[Path, str | Exception] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, p): p for p in paths}
        for future, path in futures.items():
            try:
                results[path] = future.result()
            except Exception as e:          # one file's failure doesn't sink the batch
                results[path] = e
    return results
```

Four workers means at most four requests in flight. Partial failure is a normal outcome: the result records which files failed and why, so the caller can report them or retry just those.

**Try it.** There's no need to wait for a real outage to test this. Point `raw_client` at an address nothing listens on (`base_url="http://127.0.0.1:9"`) and watch `call` classify the connection errors as transient, back off with growing, jittered waits, and stop at the deadline. Then use an invalid API key: what to look for is an immediate failure with no retries, because a 401 is fatal. Finally, run `summarize_all` over a large directory with `workers=32` and watch for 429s in the retry log.

## 6. What the Model Saw

For the failures in this chapter, often nothing: a request rejected with a 429 or a 529 never reached a model. What matters here is what the **service** saw, and a retry log shows it. Here's an illustrative log from `call` during a burst of overload:

```text
[attempt 1 failed (transient, InternalServerError, req_…); retrying in 0.7s]
[attempt 2 failed (transient, InternalServerError, req_…); retrying in 1.6s]
[attempt 3 failed (rate, RateLimitError, req_…); retrying in 12.0s]
```

Read it as the provider would. Each line is a separate request with its own ID. The waits grow and are irregular (jitter). On the third failure the server sent `retry-after: 12`, and the client waited twelve seconds rather than its own shorter backoff. From the service's side, this client is well-behaved: it backs off when told to and doesn't arrive in lockstep with everyone else.

For refusals, the model did see the request and declined it. With fallbacks on, a second model may have seen it too, and both appear in the response's usage.

## 7. What the Code Guarantees

**Guaranteed by the code:**

- **Fatal errors fail immediately**, with their original type, message and request ID: bad keys, invalid requests and spend caps aren't retried.
- **A call never runs past its deadline**, including retries and waits.
- **Retries back off exponentially with jitter**, and never sooner than a server's `retry-after`.
- **Retries happen in exactly one layer.** The SDK's retries are off for `raw_client`, so attempts don't multiply.
- **At most `workers` requests are in flight** from a batch.
- **One failed item doesn't fail a batch**; failures are recorded per item.

**Not guaranteed: depends on the provider and the world.**

- **That a transient failure clears within the deadline.** During a long outage, `call` fails after its deadline. That's correct behavior, and the caller must handle it.
- **That rate limits aren't hit.** Concurrency limits reduce the chance; other code sharing the same key can still exhaust the bucket.
- **That a fallback model gives an equally good answer.** It's a different model, and refusal fallbacks route away from the model you chose.
- **That side effects aren't repeated** if code above `call` retries a whole step. That's what idempotency keys are for (chapter 10).

## 8. Observe

**Count failures by class, not just in total.** Log every attempt with its class (`fatal`, `transient`, `rate`), exception type, status code and request ID. Then the questions that matter have quick answers:

- **Any fatal errors?** Each one is a bug or a misconfiguration. In a healthy system the rate should be zero, so alert on any.
- **Transient error rate?** A few per thousand is normal background. A sudden rise means the provider is struggling, or your network is.
- **429 rate?** Rising 429s mean you're approaching your limits: time to lower concurrency, spread work out, or ask for higher limits.

**Watch remaining quota.** Sample the rate-limit headers and record the remaining input tokens over time. What to look for: how close to zero you get at peak. If a batch job routinely drains the bucket, interactive users will hit 429s during that job.

**Track attempts per success.** One attempt per successful call is ideal; 1.05 is fine; 2.0 means half your requests are wasted retries, and the cost and latency of your system have quietly doubled.

## 9. Break It

### A retry storm, simulated

You don't need to overload a real service to see a retry storm. This simulation runs 500 clients against a service that accepts 50 requests per second and rejects the rest, each client allowed eight attempts, under three retry policies:

```python
import heapq
import random
from collections import Counter
from collections.abc import Callable

Policy = Callable[[int, random.Random], float]   # attempt number -> seconds to wait

def immediate(attempt: int, rng: random.Random) -> float:
    return 0.1

def exponential(attempt: int, rng: random.Random) -> float:
    return min(0.5 * 2.0 ** attempt, 30.0)

def full_jitter(attempt: int, rng: random.Random) -> float:
    return rng.uniform(0, min(0.5 * 2.0 ** attempt, 30.0))

def simulate(policy: Policy, clients: int = 500, capacity: int = 50,
             max_attempts: int = 8, seed: int = 1) -> tuple[int, int, float]:
    rng = random.Random(seed)
    events = [(rng.uniform(0, 1), 0) for _ in range(clients)]   # (time, attempt): all arrive in the first second
    heapq.heapify(events)
    used: Counter[int] = Counter()                               # accepted requests in each second
    attempts = done = 0
    last = 0.0
    while events:
        t, n = heapq.heappop(events)
        attempts += 1
        if used[int(t)] < capacity:
            used[int(t)] += 1
            done += 1
            last = t
        elif n + 1 < max_attempts:
            heapq.heappush(events, (t + policy(n, rng), n + 1))
    return attempts, done, last

for name, policy in [("retry after 0.1 s", immediate), ("exponential backoff", exponential),
                     ("backoff + full jitter", full_jitter)]:
    a, d, t = simulate(policy)
    print(f"{name:24} attempts {a:5}   succeeded {d:3}/500   last success at {t:5.1f} s")
```

```console
retry after 0.1 s        attempts  3491   succeeded 100/500   last success at   1.0 s
exponential backoff      attempts  2150   succeeded 500/500   last success at  32.5 s
backoff + full jitter    attempts  2317   succeeded 500/500   last success at  24.1 s
```

![Retry storm: synchronized retries waste capacity; jitter spreads them out](../diagrams/ch05-storm.svg)

Immediate retries were a disaster: every client burned all eight attempts within about a second, the service could accept only 100 requests in that time, and **400 of the 500 clients failed**, after 3,491 attempts. The service had plenty of capacity over the next few seconds; the clients had simply given up by then.

Exponential backoff got everyone through, but it took 32.5 seconds. Without jitter, clients that failed together waited exactly the same time and came back together: each wave slammed into the 50-per-second limit, most of it was rejected, and the seconds between waves went unused.

Full jitter finished in 24.1 seconds, 26% sooner, by spreading retries across the seconds that synchronized clients left idle. The best possible time is 10 seconds (500 requests at 50 per second); real retry policies trade some of that away to avoid hammering the service. Try changing the capacity, the number of clients and the cap in the simulation to see how the gap moves.

### No deadline

Set `timeout=None` on the client, `max_retries` to 10, and point it at a host that accepts connections but never responds (`nc -l 9999` and `base_url="http://127.0.0.1:9999"`). What to look for: the call hangs, indefinitely, and so does whatever was waiting on it. A missing timeout is the most common way an AI feature "freezes".

### Retry a side effect

Write a function that calls the model to draft a ticket, then appends it to a `tickets.json` file, then raises an exception on purpose (simulating a crash after the write). Wrap the *whole function* in a retry loop. What to look for: the ticket appears in the file twice. The model call was safe to retry; the step containing a side effect wasn't. Retry the call, not the step, or record each action with an ID and skip ones already done.

### Retry a doomed request

Send an invalid request (say, an empty `messages` list) through a naive loop that retries every exception five times. What to look for: five identical 400 errors and several seconds of waiting for nothing, and an error report that says "failed after 5 retries" instead of "your request is invalid". Classification first, then retries.

## 10. Improve It

**Separate traffic by priority.** Interactive requests (a user waiting) and background requests (batch summaries, evals) shouldn't compete for one rate limit unprotected. Give background work a lower concurrency limit, run it through the Batches API (chapter 19), or use a separate API key and workspace with its own limits.

**Shed load instead of queueing forever.** When `tern` becomes a server (chapter 18), a request that will certainly miss its deadline should be rejected immediately, not queued. A fast "busy, try again" is better than a slow timeout.

**Use a circuit breaker for sustained failure.** If the last twenty calls all failed with overload errors, the next one probably will too. A circuit breaker stops sending for a short cooling-off period after a run of failures, then lets a single trial request through. It protects both you (no pile-up of waiting calls) and the provider.

**Fall back deliberately.** On sustained overload, switching to a different model can keep a feature working, at a cost: different quality, a different cache (chapter 11), possibly different behavior with your prompts. Make the fallback a decision recorded in the transcript, measured by evals like any other model change (chapter 21), not a silent swap.

**Make every response attributable.** Log the request ID, model, attempt number and failure class for every attempt. When something goes wrong at 3 a.m., the log is the only witness.

## 11. Exercises

1. Extend `call` so that a 413 (`anthropic.ContentTooLargeError`) is still fatal but reaches the caller as a specific exception, `RequestTooLarge`, so `tern` can respond by trimming its input. What should it trim first?
2. Add a retry budget to `call`: across the whole process, allow retries to be at most 20% of first attempts in any one-minute window. When the budget is spent, fail immediately. Why does this protect a struggling service better than per-call limits alone?
3. Modify the simulation to add a fourth policy: full jitter plus honouring a server-provided `retry-after` that tells each client when its next slot is free. How close does it get to the 10-second ideal?
4. Implement a circuit breaker class with three states (closed, open, half-open) and wire it into `call`. Test it with a fake client that fails 30 times and then recovers, with no real API calls.
5. Write `tern summarize DIR` using `summarize_all`, and make it print a final report: how many files succeeded, how many failed, grouped by failure class, and total cost.
6. Use `with_raw_response` to log the remaining input-token quota after each call in `summarize_all`. Run it over a large directory. How quickly does the quota fall, and how many workers could you run without hitting zero?

## 12. Checkpoint

You should now be able to answer these:

- What are the three kinds of failure, and what should code do for each?
- Why is a spend-cap 429 treated differently from a rate-limit 429?
- What is a retry storm, and how do backoff and jitter each help? What did the simulation show about each?
- What's the difference between a timeout and a deadline, and why does `tern` need both?
- Why is retrying a model call safe while retrying a step with side effects isn't?
- What does the SDK retry on its own, and why does `tern` turn that off for its own client?

This completes Part I. [Chapter 6](06-composing-calls.md) starts composing calls into workflows: chains, routers and parallel fan-out, all driven by your code rather than the model.
