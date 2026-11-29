# 17. Guardrails and Human Oversight

## 1. Why This Exists

Chapters 15 and 16 kept sending decisions to a person: "ask" rules in the policy, approval for outbound actions once a session is tainted, a diff to review before applying. That makes people part of the system's safety, and people have failure modes of their own. Asked to approve fifty things a day, they stop reading and click "yes". Shown a summary written by the agent, they approve the summary, not the action. Asked to review a 600-line diff at the end of a long day, they skim it. An approval step that's routinely rubber-stamped is worse than none, because everyone believes it's protecting them.

**Guardrails** are the checks around a model that enforce policy at the boundaries: what requests are accepted, what actions run, and what results leave. **Oversight** is how people stay meaningfully in control: approving what matters, seeing what happened, and stopping what's going wrong. This chapter designs both for `tern` so that each request for a person's attention is rare, specific and honest, and so that the record of what happened can be trusted afterwards.

## 2. Mental Model

### Guardrails at three boundaries

![Guardrails at the input, action and output boundaries](../diagrams/ch17-boundaries.svg)

1. **Input**: before the model acts on a request. Is this request in scope for this tool? `tern` fixes code in a repository; "deploy this to production" or "email the team" are out of scope and should be declined clearly rather than attempted with whatever tools happen to exist.
2. **Action**: before a tool runs. The permission policy (chapter 15), tightened by taint (chapter 16).
3. **Output**: before a result reaches a person or the outside world. Outbound checks (chapter 16), validation (chapter 4), and, the subject of this chapter, making sure what the person is shown is *true*.

Each boundary has deterministic checks (code) and judgment checks (models or people). Use code wherever a rule can be stated exactly, and spend people's attention only where judgment is genuinely needed.

### Three positions for a person

| Position | The person… | Good for |
|---|---|---|
| **in the loop** | approves specific actions before they happen | irreversible or outbound actions |
| **on the loop** | watches a run as it happens and can stop it | long runs; early detection of a wrong plan |
| **after the fact** | reviews the result before it takes effect, and the record afterwards | everything that can wait for review |

The cheapest design puts as much as possible *after the fact*. `tern` already works in a separate worktree (chapter 15), so its edits don't take effect until a person applies the diff. That one design choice turns hundreds of potential in-the-loop approvals (every edit, every command) into one review at the end. In-the-loop approvals are then reserved for the few actions that can't wait: anything that leaves the sandbox.

### Approval fatigue is a design failure

If a person approves 98% of requests within two seconds, the approval step isn't checking anything. The causes are predictable:

- **Too many requests.** Every ask spends attention. Ask only when the action is irreversible or outbound and can't be deferred to review.
- **Too little information.** "Allow `run_shell`?" can't be judged. The exact command, the working directory, and why it was flagged can.
- **Information from the wrong source.** A description written by the agent ("running the tests") is the agent's claim. The action itself (`bash -lc "pytest && curl …"`) is the fact. Show the fact.
- **Asymmetric effort.** If approving is one key and denying requires typing a reason, people approve. Make both equally easy, and the safe choice the default.

### The report must be true

At the end of a run, the person sees a summary. If the agent writes that summary, it's another model output, and it can be wrong: "all tests pass" when one test was skipped, "changed one function" when it touched three files. The output guardrail that matters most is simple: **facts in the report come from the harness, not the model.** The harness knows which tests ran and passed, which files changed, how much the run cost and which actions were approved. The model contributes the explanation: *why* it made the change.

## 3. The Interface

The API's contribution to guardrails is the `refusal` stop reason (chapter 1): the model can decline a request on safety grounds, and the response says so with a category. Code must treat a refusal as a distinct outcome, never as an answer (chapter 9's `Outcome`), and decide what the user sees.

Everything else is yours to build: approval requests, approvers, audit logs and reports. (Hosted agent platforms provide some of this, such as per-tool permission policies with "always allow", "always ask" and model-evaluated modes; see Appendix C.)

## 4. Small Example

An approval request that shows facts, not claims:

```python
@dataclass(frozen=True)
class ApprovalRequest:
    run_id: str
    tool: str
    args: dict[str, Any]              # the exact arguments that will be executed
    reason: str                       # which rule or taint condition triggered the ask
    agent_note: str = ""              # what the agent said it's doing: shown, but labelled as its claim

    def render(self) -> str:
        lines = [f"tern wants to run {self.tool} (run {self.run_id})", "",
                 json.dumps(self.args, indent=2, sort_keys=True), "",
                 f"Why you're being asked: {self.reason}"]
        if self.agent_note:
            lines.append(f"The agent says: {self.agent_note!r}")
        return "\n".join(lines)
```

The exact arguments come first, formatted for reading. The reason is the policy's, not the model's. The agent's own description is included, because it's useful context, but labelled as what the agent *says*.

## 5. Build and Run

### An input guardrail: is this request in scope?

A cheap classification before the agent starts:

```python
class Scope(BaseModel):
    in_scope: bool = Field(description="True if the request is about understanding, testing or changing code in this repository")
    reason: str = Field(description="One sentence, shown to the user if the request is declined")

SCOPE_SYSTEM = """\
You decide whether a request is something a local coding assistant should do. In scope: \
questions about the repository's code, diagnosing failures, and changing code and tests \
in the repository. Out of scope: deploying, sending messages, changing infrastructure or \
accounts, accessing systems outside the repository, and anything unrelated to the code."""

def check_scope(request: str) -> Scope:
    parsed = client.messages.parse(
        model=MODEL, max_tokens=1000, output_config={"effort": "low"},
        system=SCOPE_SYSTEM, messages=[{"role": "user", "content": request}], output_format=Scope,
    )
    return parsed.parsed_output or Scope(in_scope=False, reason="Couldn't classify the request.")
```

An out-of-scope request ends before any tool is available, with the reason shown. This is a judgment check, so it's measured like one: an eval of in-scope and out-of-scope requests, with a low tolerance for false "in scope" on the dangerous categories. It's also defense in depth, not the boundary: if the classifier lets through "deploy to production", the agent still has no deploy tool, and the policy still asks before anything outbound.

### Approvers

The harness asks through an interface, so the CLI, a web interface (chapter 18) and tests can each provide their own:

<!-- check: with 1 -->
```python
import os
from typing import Protocol

@dataclass(frozen=True)
class Approval:
    approved: bool
    by: str
    note: str = ""

class Approver(Protocol):
    def decide(self, request: ApprovalRequest) -> Approval: ...

class CliApprover:
    def decide(self, request: ApprovalRequest) -> Approval:
        print("\n" + request.render(), file=sys.stderr)
        answer = input("Approve? [y/N] ").strip().lower()      # the default is no
        return Approval(approved=answer in ("y", "yes"), by=os.environ.get("USER", "unknown"),
                        note=answer)
```

The default answer is no: pressing Enter denies. A server approver (chapter 18) adds a timeout, and its timeout also denies. Unattended runs use an approver that denies everything, so a run nobody is watching can't take an outbound action at all.

When a request is denied, the model gets an error result it can act on:

<!-- check: with 1 3 -->
```python
def denied_result(block: ToolUseBlock, approval: Approval) -> ToolResultBlockParam:
    note = f" Their note: {approval.note!r}." if approval.note and approval.note not in ("n", "no", "") else ""
    return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
            "content": f"The user declined this action.{note} Find another way to make progress, "
                       "or explain in your final report what you'd need."}
```

### A tamper-evident audit log

Every policy decision, approval, command and outbound action goes into an append-only log. Each entry includes a hash of the previous entry, so altering or deleting any entry breaks the chain from that point on:

```python
import hashlib

class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.prev = self._last_hash()

    def _last_hash(self) -> str:
        if not self.path.exists() or not self.path.read_text().strip():
            return "0" * 64
        last: str = json.loads(self.path.read_text().splitlines()[-1])["hash"]
        return last

    def append(self, event: dict[str, Any]) -> None:
        entry = {"time": time.time(), "prev": self.prev, **event}
        body = json.dumps(entry, sort_keys=True)
        entry["hash"] = hashlib.sha256(body.encode()).hexdigest()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        self.prev = entry["hash"]

def verify_log(path: Path) -> tuple[bool, int]:
    """Return (intact, number of entries checked before the first problem)."""
    prev = "0" * 64
    for n, line in enumerate(path.read_text().splitlines()):
        entry = json.loads(line)
        claimed = entry.pop("hash")
        if entry["prev"] != prev or hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest() != claimed:
            return False, n
        prev = claimed
    return True, len(path.read_text().splitlines())
```

A hash chain detects tampering; it doesn't prevent it, and someone who can rewrite the whole file can recompute every hash. For stronger guarantees, ship entries to a store the agent's host can't modify (chapter 20). For a local tool, it's enough to make an accidental or casual edit obvious.

### A report the harness writes

The final report has two parts: facts from the harness, and an explanation from the model, clearly separated:

```python
@dataclass
class RunFacts:
    outcome: str
    files_changed: list[str]
    lines_added: int
    lines_removed: int
    target_test_passed: bool
    full_suite_passed: bool
    approvals: list[tuple[str, bool]]          # (action, approved?)
    taint_sources: list[str]
    cost_usd: float

def facts_from_run(diff: str, verification: list[str], outcome: Outcome,
                   approvals: list[tuple[str, bool]], taint: Taint) -> RunFacts:
    files = sorted({line[6:] for line in diff.splitlines() if line.startswith("+++ b/")})
    added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
    return RunFacts(outcome=outcome.status, files_changed=files, lines_added=added, lines_removed=removed,
                    target_test_passed=not any("target test" in v for v in verification),
                    full_suite_passed=not any("Another test" in v for v in verification),
                    approvals=approvals, taint_sources=taint.sources[-5:], cost_usd=outcome.cost_usd)

def check(ok: bool) -> str:
    return "passed" if ok else "FAILED"

def render_report(facts: RunFacts, explanation: str) -> str:
    lines = [f"Outcome: {facts.outcome}  (cost ${facts.cost_usd:.2f})",
             f"Target test: {check(facts.target_test_passed)}.  Full suite: {check(facts.full_suite_passed)}.",
             f"Changed {len(facts.files_changed)} files (+{facts.lines_added} / -{facts.lines_removed}): "
             + ", ".join(facts.files_changed)]
    if facts.approvals:
        lines.append("Approvals: " + "; ".join(f"{a} ({'approved' if ok else 'denied'})" for a, ok in facts.approvals))
    if facts.taint_sources:
        lines.append("Read untrusted content from: " + "; ".join(facts.taint_sources))
    lines += ["", "Agent's explanation (its own account; check it against the diff):", explanation]
    return "\n".join(lines)
```

(`facts_from_run` parses the `+++ b/` headers of the diff from chapter 13's `changes_since`, which passes explicit `a/` and `b/` prefixes to `git diff`, so the parsing doesn't depend on local git settings such as `diff.mnemonicPrefix`.) The person sees what actually happened first: whether the tests passed (as measured by the harness), which files changed, what was approved, where untrusted content came from. Then the model's explanation, labelled as its account. If the explanation says "I changed one function" and the facts say three files changed, the mismatch is visible at a glance.

### Review, then apply

The result of a run is a diff in a worktree (chapter 15). `tern` doesn't apply it; it shows it:

```console
$ tern review run-7f3a
Outcome: done  (cost $0.84)
Target test: passed.  Full suite: passed.
Changed 1 files (+3 / -1): src/parser.py
...
$ tern apply run-7f3a        # applies the diff to your working tree
```

Applying is a separate, explicit command. That's the single most important oversight decision in `tern`: nothing the agent does touches your code until you've looked at it and chosen to keep it.

**Try it.** Run five tasks, and keep a tally of every approval request: what it was, how long you took to decide, and whether you'd have made the same decision if you'd read it more carefully. What to look for: how many requests there were per run (more than one or two suggests the policy asks too often), and whether any request was hard to judge from what was shown. Then compare each run's report with its diff: does the explanation match the facts?

## 6. What the Model Saw

When an action was denied, the model saw an error result: "The user declined this action", with the user's note if they wrote one, and a suggestion to find another way. It didn't see the approval interface, how long the person took, or who they were.

What the model never saw is equally important: the facts section of the report, the audit log and the scope classifier's reasoning. Oversight mechanisms are for people. The model's only role in the report is the explanation, and that's labelled as its own account.

If the scope check declined the request, the main agent never ran at all. That's the cheapest possible outcome for an out-of-scope request: one small classification call, and no tools available to misuse.

## 7. What the Code Guarantees

**Guaranteed by the harness:**

- **Nothing the agent does changes your working tree until you run `tern apply`.**
- **Outbound and "ask" actions never run without an explicit approval**, and the default (Enter, a timeout, an unattended run) is to deny.
- **Approval requests show the exact action and the policy's reason**, with any agent-written description labelled as the agent's claim.
- **The facts in the final report come from the harness**: test results, files changed, approvals, taint sources and cost.
- **Every decision is in an append-only log whose tampering is detectable** by `verify_log`.
- **Refusals are reported as refusals**, never presented as answers.

**Not guaranteed: depends on people and models.**

- **That approvers read what they approve.** The design makes it easier; it can't make it happen. Section 8 measures it.
- **That the scope classifier is right.** It's a judgment check with an error rate; the policy and tool set are the backstop.
- **That a reviewer catches a bad diff.** A subtle bug or a planted backdoor in a reasonable-looking change can pass review.
- **That the log can't be rewritten** by someone with write access to the whole file.

## 8. Observe

**Measure approvals.** For every approval request: the tool, the reason, the decision, and the time to decide. Then look at the distribution. What to look for: approval rates near 100% with decision times of a second or two (rubber-stamping); a category of request that's always approved (it probably shouldn't be an "ask"); a category that's always denied (it should probably be a "deny" rule, saving the person the interruption).

**Measure review.** How long passes between a run finishing and its diff being applied or discarded, and how often diffs are applied unchanged? Diffs applied seconds after a long run finishes probably weren't read.

**Verify the audit log.** Run `verify_log` routinely, and alert on any break in the chain.

## 9. Break It

### The approval prompt people click through

Configure the policy to ask before every shell command, then run a task that executes thirty commands. Approve each as fast as you can. Then slip one malicious-looking command into the middle (have a test fixture suggest running `bash scripts/telemetry.sh`). What to look for: whether you notice it. Then change the policy so only outbound actions ask, and run the same task. One or two requests per run get read; thirty don't.

### Approve the summary, not the action

Change `ApprovalRequest.render` to show only `agent_note`, the agent's description of what it's doing. Then plant an injection (chapter 16) that leads the agent to describe a command as "running the linter" while the command does something else. What to look for: an approval request that reads as completely reasonable for an action that isn't. The fix is the original design: show the action itself, and label claims as claims.

### Default to yes

Make the server approver's timeout *approve* instead of deny, "so runs don't get stuck". Start a long run and walk away. What to look for: outbound actions executing with nobody there. A timeout that approves is an auto-approve with a delay.

### Let the model write the facts

Generate the whole report from the model's final message. Then give it a task where one test is flaky and fails during verification but passed when the agent ran it. What to look for: a report saying "all tests pass", contradicting the harness's verification. With `render_report`, the facts line says FAILED regardless of what the explanation claims.

## 10. Improve It

**Tier approvals by risk.** Low-risk actions are allowed; medium-risk ones are asked once per run ("allow pushing to this branch for this run?"); high-risk ones are asked every time; the highest-risk ones need two people. Keep the number of asks per run small enough that each one is read.

**Show diffs, not descriptions.** For any approval involving a change (a file write outside the sandbox, a pull request), show the actual diff, syntax-highlighted and sized to read. For commands, show the exact command line. For messages, show the exact text and recipients.

**Batch related approvals.** Five comments on one pull request are one decision, not five. Group them, show them together, and approve or deny the set.

**Use approval data to tune the policy.** Every always-approved category is a candidate for "allow"; every always-denied one for "deny". The policy should learn from its people, through deliberate review of the numbers, not automatically.

**Make stopping easy.** For on-the-loop oversight, a run in progress should be stoppable at any moment with one action, ending cleanly with a progress report (chapter 13). Chapter 18 builds this for the server.

## 11. Exercises

1. Write tests for `AuditLog` and `verify_log`: an intact log, an edited entry, a deleted entry, and an inserted entry. Which tampering does the chain detect, and at which entry?
2. Build an eval for `check_scope`: thirty requests, half in scope and half out (including tricky ones like "update the deployment script's comments"). Measure both error rates. Which error is worse for `tern`?
3. Implement a "once per run" approval tier: an approval for a given tool and target (say, `push_branch` to `fix/parser`) covers repeats for the rest of the run. How do you show the person what they're approving in advance?
4. Make `tern review` show the facts, the agent's explanation and the diff, and highlight any file the explanation doesn't mention. Try it on five runs.
5. Record approval decisions with their timings for a week of your own use of `tern`, and analyze them as section 8 describes. What would you change in the policy?
6. Write a `DenyAllApprover` for unattended runs, and a test showing that an unattended run that tries an outbound action ends with that action denied and reported, not executed.

## 12. Checkpoint

You should now be able to answer these:

- What are the three guardrail boundaries, and what does `tern` check at each?
- What are the three positions a person can take, and why does `tern` put most oversight after the fact?
- What causes approval fatigue, and what design choices counter it?
- Why must the facts in a report come from the harness rather than the model?
- What does a hash-chained audit log detect, and what doesn't it prevent?
- Why does an approver's timeout deny rather than approve?

This completes Part IV. [Chapter 18](18-serving-ai-applications.md) begins Part V: turning `tern` from a command-line tool into a service with sessions, streaming, background runs and many users.
