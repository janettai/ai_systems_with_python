# 18. Serving AI Applications

## 1. Why This Exists

`tern` has been a command-line tool: one user, one process, one run at a time, a person at the terminal to watch it and answer approval prompts. Turning it into a service, a web app a team uses or an API other tools call, changes the shape of almost everything around the agent loop, because agent runs don't fit the way web requests normally work.

A normal web request takes milliseconds to a few seconds, and the connection stays open until the response is sent. An agent run takes minutes, sometimes much longer. It produces output gradually, wants to ask a person questions partway through, costs real money, and needs a sandbox for its whole lifetime. The user may close their laptop halfway through and expect to see the result in the morning. Many users run agents at once, sharing one API rate limit and one budget.

This chapter is the system design for that: runs as background jobs with their own lifecycle, a durable stream of events that clients can disconnect from and reconnect to, approvals that work when nobody's watching, cancellation, and quotas. It builds a working server around `tern`'s agent, and tests it end to end with a stand-in agent.

## 2. Mental Model

### A run is a job, not a request

![The run outlives any connection: clients start, watch, approve and cancel it](../diagrams/ch18-architecture.svg)

The core decision: **an agent run's lifetime is independent of any HTTP connection.** A request *starts* a run and returns its ID immediately. The run executes in the background. Clients connect to a stream of the run's events, disconnect, reconnect and pick up where they left off. Other requests approve actions or cancel the run. The run ends when the agent finishes, fails, is cancelled or hits a limit, never because a browser tab closed.

The opposite design, running the agent inside the request handler, fails in both directions. If the connection drops, the server cancels the handler, which stops the agent wherever it happens to be, perhaps halfway through a multi-file change. Or the handler keeps running with nobody connected to answer its approval prompts, holding a sandbox and an API slot indefinitely.

### Events are the interface

Everything a client needs to know about a run is an **event**: started, a tool was called, text was generated, an approval is needed, an approval was decided, done, failed, cancelled. The server keeps every event of a run, in order, with an increasing ID. That one structure supports:

- **Live viewing**: stream new events as they happen.
- **Reconnection**: a client that disconnected after event 41 asks for everything after 41.
- **Several viewers**: a second person can open the same run and see the same history.
- **After-the-fact review**: the event log *is* the run's record.

The transport for streaming events to browsers is **server-sent events** (SSE): a long-lived HTTP response with `Content-Type: text/event-stream`, carrying lines like `id: 42`, `event: tool_call` and `data: {...}`. Browsers reconnect automatically and send the last ID they saw in a `Last-Event-ID` header. It's simpler than WebSockets, works through proxies, and fits a one-way stream exactly.

### Approvals without a terminal

On the command line, an approval was a blocking `input()` call. In a server, it's a **pending decision**: the run emits an `approval_requested` event and waits; any authorized client can answer through an endpoint; if nobody answers within a time limit, the request is **denied** (chapter 17's rule: a timeout never approves). The run then continues, with the denial reported to the model.

### Shared limits

Every run draws on shared resources: the API's rate limits (chapter 5), the organization's budget, sandbox capacity. So the server needs limits at three levels:

- **per run**: turns, time and cost (chapters 9 and 13);
- **per user**: concurrent runs, and spend per day;
- **global**: total concurrent runs, sized to what the API rate limits and the sandbox hosts can sustain.

Excess load is rejected early with a clear error (`429 Too Many Requests`), not queued until it times out (chapter 5's load shedding).

## 3. The Interface

The server's API, as a client sees it:

| Method and path | Does |
|---|---|
| `POST /runs` | start a run; returns `{"run_id": ...}` immediately |
| `GET /runs/{id}/events` | stream the run's events as SSE; honours `Last-Event-ID` |
| `POST /runs/{id}/approvals/{approval_id}` | answer a pending approval: `{"approved": true}` |
| `POST /runs/{id}/cancel` | cancel the run |

On the model side, the agent uses the async client (Appendix A) so that many runs share one event loop, and streams responses (chapter 2) so it can forward text to viewers as it's generated:

```python
from anthropic import AsyncAnthropic

aclient = AsyncAnthropic()

async def stream_turn(request: dict[str, Any], on_text: Callable[[str], Awaitable[None]]) -> Message:
    async with aclient.messages.stream(**request) as stream:
        async for text in stream.text_stream:
            await on_text(text)
        message: Message = await stream.get_final_message()
    return message
```

The server in this chapter uses FastAPI, a popular Python web framework built on `asyncio`. The design doesn't depend on it.

## 4. Small Example

The heart of the server is the event log: an ordered list of events, plus a way for any number of readers to follow it from any point, waiting for new events as they arrive:

```python
@dataclass(frozen=True)
class Event:
    id: int
    type: str
    data: dict[str, Any]

    def sse(self) -> str:
        return f"id: {self.id}\nevent: {self.type}\ndata: {json.dumps(self.data)}\n\n"

class EventLog:
    def __init__(self) -> None:
        self.events: list[Event] = []
        self.closed = False
        self._changed = asyncio.Condition()

    async def emit(self, type: str, **data: Any) -> None:
        async with self._changed:
            self.events.append(Event(len(self.events) + 1, type, data))
            self._changed.notify_all()

    async def close(self) -> None:
        async with self._changed:
            self.closed = True
            self._changed.notify_all()

    async def follow(self, after: int = 0) -> AsyncIterator[Event]:
        """Yield events with id > after, then new ones as they arrive, until the run ends."""
        sent = after
        while True:
            async with self._changed:
                await self._changed.wait_for(lambda: len(self.events) > sent or self.closed)
                batch = self.events[sent:]
                done = self.closed
            for event in batch:
                yield event
            sent += len(batch)
            if done and sent == len(self.events):
                return
```

`follow` is an async generator (Appendix A). A reader that starts with `after=0` gets the whole history and then live events; one that starts with `after=41` gets event 42 onwards. `asyncio.Condition` wakes every waiting reader when an event is emitted, and the log's `closed` flag ends every reader's iteration when the run is over.

## 5. Build and Run

### Runs and their context

A run holds its event log, its pending approvals and the task executing it. The agent never touches the run directly. It gets a small context object with exactly two abilities, emitting events and asking for approval:

<!-- check: with 2 -->
```python
import uuid

Status = Literal["queued", "running", "waiting", "done", "failed", "cancelled"]

@dataclass
class Run:
    id: str
    user: str
    task: str
    status: Status = "queued"
    log: EventLog = field(default_factory=EventLog)
    approvals: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
    handle: asyncio.Task[None] | None = None

class RunContext:
    def __init__(self, run: Run, approval_timeout: float) -> None:
        self.run, self.approval_timeout = run, approval_timeout

    async def emit(self, type: str, **data: Any) -> None:
        await self.run.log.emit(type, **data)

    async def ask(self, action: dict[str, Any], reason: str) -> bool:
        approval_id = uuid.uuid4().hex[:8]
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.run.approvals[approval_id] = future
        self.run.status = "waiting"
        await self.emit("approval_requested", approval_id=approval_id, action=action, reason=reason,
                        timeout_s=self.approval_timeout)
        try:
            approved = await asyncio.wait_for(future, self.approval_timeout)
        except TimeoutError:
            approved = False                                  # nobody answered: deny
        finally:
            self.run.approvals.pop(approval_id, None)
            self.run.status = "running"
        await self.emit("approval_decided", approval_id=approval_id, approved=approved)
        return approved
```

An approval is an `asyncio.Future`: the agent awaits it, and the approval endpoint resolves it. `asyncio.wait_for` turns silence into a denial after the timeout, and the decision, either way, is itself an event, so every viewer (and the record) sees what was decided.

### The run manager

The manager starts runs as background tasks, enforces quotas, and guarantees that every run ends with exactly one terminal event and releases everything it held:

<!-- check: with 2 3 -->
```python
from fastapi import HTTPException

Agent = Callable[[RunContext], Awaitable[str]]

class Quota:
    def __init__(self, per_user: int, total: int) -> None:
        self.per_user = per_user
        self.active: dict[str, int] = {}
        self.total = asyncio.Semaphore(total)

    def admit(self, user: str) -> None:
        if self.active.get(user, 0) >= self.per_user:
            raise HTTPException(429, f"at most {self.per_user} concurrent runs per user")
        self.active[user] = self.active.get(user, 0) + 1

    def release(self, user: str) -> None:
        self.active[user] -= 1

class RunManager:
    def __init__(self, agent: Agent, quota: Quota, approval_timeout: float = 300.0) -> None:
        self.agent, self.quota, self.approval_timeout = agent, quota, approval_timeout
        self.runs: dict[str, Run] = {}

    def start(self, user: str, task: str) -> Run:
        self.quota.admit(user)                                # may raise 429 before anything starts
        run = Run(id=uuid.uuid4().hex[:12], user=user, task=task)
        self.runs[run.id] = run
        run.handle = asyncio.create_task(self._execute(run))
        return run

    async def _execute(self, run: Run) -> None:
        try:
            async with self.quota.total:                      # global concurrency limit
                run.status = "running"
                await run.log.emit("started", task=run.task)
                answer = await self.agent(RunContext(run, self.approval_timeout))
                run.status = "done"
                await run.log.emit("done", answer=answer)
        except asyncio.CancelledError:
            run.status = "cancelled"
            await run.log.emit("cancelled")
        except Exception as e:
            run.status = "failed"
            await run.log.emit("failed", error=f"{type(e).__name__}: {e}")
        finally:
            for future in run.approvals.values():
                future.cancel()
            self.quota.release(run.user)
            await run.log.close()

    def cancel(self, run_id: str) -> None:
        run = self.runs[run_id]
        if run.handle and not run.handle.done():
            run.handle.cancel()
```

Cancellation uses `asyncio`'s own mechanism: `task.cancel()` raises `CancelledError` inside the agent at whatever it's awaiting (a model call, a sandbox command, an approval). The agent's `finally` blocks run (chapter 15's `sandboxed_run` removes the container), and the manager records the cancellation. Here the manager deliberately doesn't re-raise the `CancelledError`, because it's the top of this task, and recording the outcome *is* the cleanup. Everywhere below it, the rule from Appendix A holds: clean up, then re-raise.

The global semaphore queues runs beyond the limit rather than rejecting them; the per-user limit rejects immediately. Those are two different policies on purpose: a burst across many users waits briefly for capacity, while one user can't take more than their share.

### The HTTP API

<!-- check: with 2 3 4 -->
```python
from fastapi import FastAPI, Header, Request
from fastapi.responses import StreamingResponse

class StartRun(BaseModel):
    task: str

class DecisionBody(BaseModel):
    approved: bool

def create_app(manager: RunManager) -> FastAPI:
    app = FastAPI()

    def get_run(run_id: str, user: str) -> Run:
        run = manager.runs.get(run_id)
        if run is None or run.user != user:
            raise HTTPException(404, "no such run")
        return run

    @app.post("/runs")
    async def start(body: StartRun, x_user: str = Header()) -> dict[str, str]:
        return {"run_id": manager.start(x_user, body.task).id}

    @app.get("/runs/{run_id}/events")
    async def events(run_id: str, request: Request, x_user: str = Header(),
                     last_event_id: int = Header(0)) -> StreamingResponse:
        run = get_run(run_id, x_user)

        async def stream() -> AsyncIterator[str]:
            async for event in run.log.follow(after=last_event_id):
                if await request.is_disconnected():
                    return                                    # the viewer left; the run carries on
                yield event.sse()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/runs/{run_id}/approvals/{approval_id}")
    async def decide(run_id: str, approval_id: str, body: DecisionBody, x_user: str = Header()) -> dict[str, bool]:
        future = get_run(run_id, x_user).approvals.get(approval_id)
        if future is None or future.done():
            raise HTTPException(409, "no pending approval with that id")
        future.set_result(body.approved)
        return {"ok": True}

    @app.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str, x_user: str = Header()) -> dict[str, str]:
        get_run(run_id, x_user)
        manager.cancel(run_id)
        return {"status": "cancelling"}

    return app
```

The `x-user` header stands in for real authentication: in a deployment it would come from a verified session or token, never from a header the client chooses. Every endpoint looks runs up through `get_run`, which returns 404 for another user's run, not 403, so run IDs don't reveal which runs exist. When a viewer disconnects, only its stream generator stops. The run doesn't notice.

### Plugging in the agent

The agent is any async function taking a `RunContext`. `tern`'s loop from chapters 9–17 becomes one by making its model calls async, running blocking work in threads, and routing events and approvals through the context:

<!-- check: with 1 2 3 stub build_agent_request:dict[str,Any] needs_approval:bool approval_reason:str denied:ToolResultBlockParam dispatch:ToolResultBlockParam -->
```python
async def tern_agent(ctx: RunContext) -> str:
    messages: list[MessageParam] = [{"role": "user", "content": ctx.run.task}]
    for turn in range(1, 81):
        async def forward(text: str) -> None:
            await ctx.emit("text", turn=turn, delta=text)
        response = await stream_turn(build_agent_request(messages), forward)
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason != "tool_use":
            return text_of(response)
        results: list[ToolResultBlockParam] = []
        for block in (b for b in response.content if b.type == "tool_use"):
            await ctx.emit("tool_call", turn=turn, tool=block.name, args=block.input)
            if needs_approval(block):
                if not await ctx.ask({"tool": block.name, "args": block.input}, approval_reason(block)):
                    results.append(denied(block))
                    continue
            results.append(await asyncio.to_thread(dispatch, block))     # sandbox calls block: use a thread
        messages.append({"role": "user", "content": results})
    return "Stopped: turn limit reached."
```

(The budget, verification, taint and audit logic from earlier chapters slot in exactly where they did before; they're left out here to show the shape.)

### Watching it work

The server's behavior doesn't depend on what the agent does, so it can be tested end to end with a stand-in agent that makes no model calls: it reports three tool calls, half a second apart, then asks to push a branch. A test client starts a run, reads two events and disconnects, waits, reconnects with `Last-Event-ID`, and approves the push when asked. Then it starts a run whose approval nobody answers, tries a third concurrent run for one user, cancels runs, and asks for another user's run. The output, from a real run of the server on a laptop:

```text
first connection: [(1, 'started'), (2, 'tool_call')]
status while nobody watches: running
approve -> {'ok': True}
reconnected from 2 : [(3, 'tool_call'), (4, 'tool_call'), (5, 'approval_requested'),
                      (6, 'approval_decided'), (7, 'tool_result'), (8, 'done')]
final: {'answer': 'pushed'}
unanswered approval: [{'approval_id': 'a2454433', 'approved': False}, {'answer': 'not pushed'}]
third concurrent run for bo: 429 {'detail': 'at most 2 concurrent runs per user'}
after cancel: cancelled cancelled active for bo: 0
another user's run: 404
```

Each line is one of the guarantees in section 7, observed: the run kept going while nobody watched, reconnection resumed at exactly event 3 with nothing lost or repeated, the approval went through, silence became a denial, the per-user limit held, cancellation freed both slots, and another user saw nothing.

**Try it.** Run the server with the real `tern_agent` and open the event stream in a browser (`new EventSource("/runs/<id>/events")` in the console, with a proxy adding the user header). What to look for: text arriving token by token, tool calls appearing as they happen, an approval prompt you can answer from a second tab, and the stream resuming correctly after you put your machine to sleep and wake it.

## 6. What the Model Saw

Nothing about serving. The model saw the same requests it would have seen on the command line: the same prefix, the same tools, the same history. Streaming changed when its output reached a person, not what it saw or produced. An approval that was answered from a browser instead of a terminal looked identical in the transcript: a tool result saying the action was approved and its result, or that the user declined.

That separation is deliberate. The serving layer is transport and lifecycle. Keeping it out of the model's context means the agent can be developed and evaluated on the command line (chapter 8's harness) and deployed behind the server without behaving differently.

## 7. What the Code Guarantees

**Guaranteed by the server:**

- **A run's lifetime is independent of any connection.** Disconnecting stops only that viewer's stream.
- **Reconnecting with `Last-Event-ID` resumes exactly after that event**, with nothing lost or duplicated.
- **Every run ends with exactly one terminal event** (`done`, `failed` or `cancelled`), and releases its quota slot and pending approvals.
- **An unanswered approval is denied after its timeout**; a run can't wait forever, and silence never approves.
- **No user can have more than the per-user limit of concurrent runs**; excess requests get a 429 before anything starts.
- **The total number of executing runs never exceeds the global limit.**
- **Users can see and act only on their own runs.**
- **Cancellation reaches the agent at its next await**, and its cleanup code runs.

**Not guaranteed by this version:**

- **Durability.** Runs and events live in memory. A server restart loses them (section 10).
- **Horizontal scale.** Everything is in one process.
- **That cancellation is instant.** A blocking call in a thread (a sandbox command) runs until it finishes or times out; cancelling the task stops awaiting it, but the thread's command still runs to its own timeout.

## 8. Observe

**Watch run states as a time series.** How many runs are queued, running, waiting for approval, and finished each minute. What to look for: a growing queue (global capacity too low, or runs too long), many runs sitting in `waiting` (approvals going unanswered: maybe the timeout is too long, or notifications aren't reaching people), and a high cancelled share (users giving up: runs too slow, or going wrong visibly).

**Track time to first event and time to first text.** These are what a user feels: how long between clicking "run" and seeing anything happen. A long queue or a slow sandbox start shows up here first.

**Count disconnects and reconnects.** Frequent reconnects from the same client suggest a proxy timing out idle streams. Sending a comment line (`: keep-alive`) every 15 seconds keeps intermediaries from closing quiet connections.

## 9. Break It

### Run the agent inside the request

Write a version where `POST /runs` runs the agent to completion and streams its events in the same response. Start a run, then close the connection halfway. What to look for: depending on the framework, either the handler is cancelled at an arbitrary point (perhaps between editing two files) or it keeps running with no way for anyone to see it or answer its approvals. Either way, the run is now tied to a TCP connection, the least reliable part of the system.

### Approvals with no timeout

Remove the timeout from `ask`. Start a run that needs an approval, and don't answer it. What to look for: the run waiting forever, holding its quota slot, its sandbox and its place under the global limit. With enough of these, new runs queue behind runs that will never finish.

### No per-user limit

Remove `Quota.admit`. Start twenty runs as one user. What to look for: one user's runs filling the global limit, everyone else's runs queueing behind them, and a burst of rate-limit errors from the API as twenty agents call it at once (chapter 5).

### Restart the server

Start a long run, then restart the server process. What to look for: the run is gone, along with its events, its pending approval and any record that it existed. Its sandbox container may still be running, orphaned. That's the gap section 10 closes.

## 10. Improve It

**Make runs durable.** Store events in a database (an append-only table keyed by run ID and event ID) instead of memory, and store each run's conversation after every turn. A worker that restarts can resume a run from its last completed turn, because the conversation *is* the agent's state (chapter 9). Sandboxes need the same care: label containers with their run ID, and on startup, reconcile the containers that exist with the runs that do.

**Separate the API from the workers.** Put runs on a queue (a database table claimed with `SELECT … FOR UPDATE SKIP LOCKED`, or a message broker), and run agents in separate worker processes. The API servers stay fast and stateless; workers scale with load; a crashed worker's runs are picked up by another.

**Notify people about approvals.** A pending approval nobody knows about will time out. Send a notification (chat, email, mobile) with a link to the approval, and show how long is left.

**Budget per user per day.** Track each user's spend across runs (chapter 2's accounting, summed), and refuse new runs, or require approval, past a daily limit.

**Use batch processing for work nobody's waiting for.** Nightly reviews of every open pull request, or re-running an eval suite, don't need streaming or fast responses. Chapter 19 shows how the Batches API cuts their cost in half.

## 11. Exercises

1. Write the end-to-end test from section 5 as a pytest test using a stand-in agent, `httpx`, and the server started in-process. Assert on the event IDs after reconnection, the denial on timeout and the 429.
2. Add a keep-alive: while a stream is open and no event has been sent for 15 seconds, send a `: keep-alive` comment line. How do you do that without disturbing `follow`?
3. Persist events to SQLite: an `events` table with `(run_id, id, type, data)`, written on `emit`, read by `follow`. Restart the server mid-run and check that the event history survives.
4. Implement a daily spend limit per user: record each run's cost when it ends, and reject `POST /runs` once the user's spend for the day passes the limit.
5. Make `tern_agent` emit `text` events only every 100 milliseconds (batching deltas), and measure how many events a typical run produces with and without batching.
6. Design (on paper) the changes needed to run API servers and agent workers as separate processes on separate machines. What moves out of memory, and what becomes a message between them?

## 12. Checkpoint

You should now be able to answer these:

- Why should an agent run's lifetime be independent of any HTTP connection?
- What does an event log give you, and how does `Last-Event-ID` reconnection work?
- How do approvals work without a terminal, and why does the timeout deny?
- What limits does the server enforce per run, per user and globally, and why are the per-user and global limits enforced differently?
- How does cancellation reach an agent, and what runs when it does?
- What would you change to make runs survive a server restart?

Next, [chapter 19](19-cost-and-latency-engineering.md) turns to what all those runs cost and how long they take, and how to bring both down without making the agent worse.
