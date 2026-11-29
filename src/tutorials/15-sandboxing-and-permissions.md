# 15. Sandboxing and Permissions

## 1. Why This Exists

Chapter 10 made `tern`'s tools careful: paths confined to the repository, an allowlist of programs, no shell, timeouts. All of that constrains *what the agent asks for*. None of it constrains *what the programs it runs do*. `pytest` executes the repository's test code, and test code can do anything: read your SSH keys, delete your home directory, mine cryptocurrency, or send your environment variables to a server on the other side of the world. The agent might write that code by mistake, be tricked into writing it (chapter 16), or simply run tests in a repository that already contains it, such as an unfamiliar open-source project or a dependency with a malicious install script.

Containment that depends on the model behaving well isn't containment. This chapter moves `tern`'s execution into a **sandbox**, an environment whose limits are enforced by the operating system, so that even code that tries to misbehave can't reach anything that matters. It also adds a **permission policy**, so actions are allowed, denied or sent to a person for approval according to rules, and an audit log of everything that ran.

## 2. Mental Model

### Three things to contain

![Three sources of risk, contained by the system rather than by the model](../diagrams/ch15-threats.svg)

| Source | Example | Where the defense lives |
|---|---|---|
| **The agent's mistakes** | an edit that deletes the wrong directory; a command that rewrites git history | permissions, checkpoints (chapter 13), confinement |
| **Content it reads** | a README telling it to upload `~/.aws/credentials` (chapter 16) | no access to secrets, no network |
| **Code it runs** | a test suite or install script that's malicious or just destructive | the sandbox |

The common thread: **design as if the agent will eventually run hostile code.** If it can't read your credentials, can't reach the network, can only write to a copy of the repository and is killed after a time limit, then the worst case is a wasted run and a deleted scratch directory.

### Least privilege, four ways

A sandbox limits four things, and each needs its own control:

1. **What it can touch** (filesystem): only a working copy of the repository, writable; the system read-only; nothing from your home directory.
2. **What it can reach** (network): nothing by default. If it genuinely needs to install packages, only specific hosts, through a proxy.
3. **What it can consume** (resources): CPU, memory, number of processes, disk, and wall-clock time, so a fork bomb or an infinite loop can't take down the host.
4. **What it can act as** (identity and credentials): an unprivileged user, no capabilities, and no credentials in its environment that it doesn't strictly need for this task.

### How strong is a sandbox?

Isolation comes in levels, with different costs:

| Mechanism | Isolation | Cost | Use for |
|---|---|---|---|
| process limits (`ulimit`, a restricted user) | weak: same kernel, same filesystem view | almost none | trusted code, defense in depth |
| **containers** (Docker, Podman) | moderate: namespaces and cgroups, shared kernel | low | code you mostly trust, like your own repository |
| user-space kernels (gVisor) | strong: system calls handled by a sandboxed kernel | moderate | untrusted code at scale |
| **virtual machines** (Firecracker microVMs, full VMs) | strongest: separate kernel | higher | untrusted code; multi-tenant services |
| hosted sandboxes | provider-managed | per use | when you don't want to run the infrastructure |

Containers are the practical default for a developer tool like `tern` running on your own machine against your own repositories. A service that runs agents on code from strangers (chapter 18) should use VMs or gVisor: container escapes are rare, but they exist, and a shared kernel is a shared attack surface.

### Permissions: allow, ask, deny

The sandbox limits what *can* happen. A permission policy decides what *should* happen without a person's say-so. Every tool call is classified:

- **allow**: run it (reading files, running tests in the sandbox);
- **ask**: pause and ask a person (deleting files, adding a dependency, anything that leaves the sandbox, such as pushing a branch or commenting on an issue);
- **deny**: refuse, with an explanation the model can act on (editing CI configuration in a "fix this test" task, touching paths matching `*.pem`).

The useful criterion for "ask" is **reversibility**: actions that can be undone cheaply (an edit, restorable from the checkpoint) can be allowed; actions that can't (a push to a shared branch, a message to a customer, a production deploy) need a person. Chapter 17 deals with making those approvals meaningful rather than reflexive.

## 3. The Interface

The sandbox is operating-system machinery, driven from Python with `subprocess`. For containers, the important `docker run` flags:

| Flag | Limits |
|---|---|
| `--network none` | no network interfaces except loopback |
| `--read-only` | the container's root filesystem is read-only |
| `--tmpfs /tmp` | a writable, memory-backed `/tmp` that vanishes with the container |
| `-v <workspace>:/work` | mounts the working copy, the only writable persistent directory |
| `--user 1000:1000` | runs as an unprivileged user, not root |
| `--cap-drop ALL` | removes all Linux capabilities (no raw sockets, no mounting, no changing file ownership) |
| `--security-opt no-new-privileges` | `setuid` programs can't gain privileges |
| `--pids-limit 256` | caps the number of processes (stops fork bombs) |
| `--memory 2g --cpus 2` | caps memory and CPU |

A container started once per run, then used for each command with `docker exec`, keeps state between commands (installed packages, build artifacts) the way a developer's shell does, and is removed at the end.

Providers also offer hosted execution. The API's **code execution tool** runs code in a provider-managed container (server-side: you declare the tool, the model uses it, results come back in the response), and hosted agent platforms (Appendix C) run each session in its own sandbox with configurable networking. These are good options when you'd rather not operate sandboxes yourself; the design questions (what it can touch, reach, consume and act as) are the same.

## 4. Small Example

Run one command, contained:

```python
SANDBOX_FLAGS = [
    "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,size=256m",
    "--user", "1000:1000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
    "--pids-limit", "256", "--memory", "2g", "--cpus", "2",
]

def run_contained(workspace: Path, argv: list[str], image: str = "python:3.14-slim", timeout: int = 120) -> str:
    cmd = ["docker", "run", "--rm", *SANDBOX_FLAGS, "-v", f"{workspace}:/work", "-w", "/work", image, *argv]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 30)
    return f"exit code {r.returncode}\n{(r.stdout + r.stderr)[-6000:]}"
```

The command sees `/work` (the workspace) and a scratch `/tmp`, nothing else of your machine. It can't open a network connection, can't write outside those two places, can't become root, and can't spawn more than 256 processes.

## 5. Build and Run

### A sandbox interface

`tern` talks to its sandbox through a small protocol, so the implementation can be a container on a laptop, a VM in a service, or a fake in tests:

```python
from typing import Protocol

@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False

class Sandbox(Protocol):
    workspace: Path
    def exec(self, argv: list[str], timeout: int = 120) -> ExecResult: ...
    def close(self) -> None: ...
```

### Work on a copy

The agent shouldn't edit your working tree directly, even inside a sandbox: a sandboxed `rm -rf /work` would still delete your files. Give each run its own working copy. A git worktree is cheap and shares history with the original:

<!-- check: stub checkpoint:str git:str -->
```python
def make_workspace(repo: Path, run_id: str) -> Path:
    base = checkpoint(repo, run_id)                         # chapter 13: snapshot, including uncommitted work
    ws = repo.parent / f".tern-work-{run_id}"
    git(repo, "worktree", "add", "--detach", str(ws), base)
    return ws
```

The worktree starts from chapter 13's checkpoint, so it includes the user's uncommitted changes. When the run finishes, its result is a diff between the checkpoint and the worktree, which the user can review and apply (chapter 17), or throw away by removing the worktree. Your own files are never touched until you say so.

### The container sandbox

<!-- check: with 1 2 -->
```python
import uuid

class DockerSandbox:
    def __init__(self, workspace: Path, image: str = "python:3.14-slim") -> None:
        self.workspace = workspace
        self.name = f"tern-{uuid.uuid4().hex[:12]}"
        subprocess.run(
            ["docker", "run", "-d", "--name", self.name, *SANDBOX_FLAGS,
             "-v", f"{workspace}:/work", "-w", "/work", "--env", "HOME=/tmp",
             image, "sleep", "infinity"],
            check=True, capture_output=True, text=True,
        )

    def exec(self, argv: list[str], timeout: int = 120) -> ExecResult:
        cmd = ["docker", "exec", self.name, "timeout", "--kill-after=5", str(timeout), *argv]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
        except subprocess.TimeoutExpired:
            return ExecResult(-1, "", timed_out=True)
        out = r.stdout + r.stderr
        return ExecResult(r.returncode, out[-8000:], timed_out=r.returncode == 124)

    def close(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
```

Two details. The command runs under `timeout` *inside* the container, so the process is killed in the sandbox, not just abandoned by the client; the outer `subprocess` timeout is a backstop. And `HOME` points at `/tmp`, because the read-only root filesystem has no writable home directory, and tools like `pip` expect one.

### Guaranteed cleanup

A sandbox that outlives its run is a leak: a container still running, a worktree still on disk. Appendix A promised an async context manager for this; here it is:

<!-- check: with 1 2 4 stub make_workspace:Path -->
```python
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

@asynccontextmanager
async def sandboxed_run(repo: Path, run_id: str) -> AsyncIterator[DockerSandbox]:
    ws = await asyncio.to_thread(make_workspace, repo, run_id)
    box = await asyncio.to_thread(DockerSandbox, ws)
    try:
        yield box
    finally:                                   # runs on success, error and cancellation alike
        await asyncio.to_thread(box.close)
```

`asyncio.to_thread` keeps the slow, blocking `docker` and `git` calls off the event loop (Appendix A), and the `finally` block runs whether the agent finishes, fails, or is cancelled because the user disconnected (chapter 18). The worktree is deliberately kept after the run: it holds the result for the user to review.

### Now the shell can be broader

With execution contained, `run_command` can relax chapter 10's narrow allowlist. Inside the sandbox, a real shell is reasonable, because what it can damage is a disposable copy:

<!-- check: with 2 -->
```python
class ShellArgs(BaseModel):
    command: str = Field(description="A bash command, run in the repository's working copy inside an "
                                     "isolated container with no network access")

def run_shell(box: Sandbox, a: ShellArgs) -> str:
    r = box.exec(["bash", "-lc", a.command], timeout=300)
    if r.timed_out:
        raise ToolError("The command timed out after 300 seconds and was killed.")
    return f"exit code {r.exit_code}\n{r.output}"
```

That's a deliberate trade, and it's only safe because of the layers underneath. The shell runs as an unprivileged user, in a container with no network, a read-only system, capped resources, and a workspace that's a copy.

### A permission policy

Every tool call now goes through a policy before it runs:

<!-- check: drop Decision -->
```python
import fnmatch

Decision = Literal["allow", "ask", "deny"]

@dataclass(frozen=True)
class Rule:
    tool: str                                  # tool name, or "*"
    decision: Decision
    reason: str
    path_glob: str | None = None               # applies only if the call's path matches
    command_glob: str | None = None            # applies only if the call's command matches

POLICY: list[Rule] = [                         # first matching rule wins
    Rule("*", "deny", "Credentials and keys are off limits.", path_glob="*.pem"),
    Rule("*", "deny", "Environment files may contain secrets.", path_glob="*.env*"),
    Rule("edit_file", "ask", "CI configuration affects everyone.", path_glob=".github/*"),
    Rule("run_shell", "ask", "Adding dependencies changes the project.", command_glob="*pip install*"),
    Rule("run_shell", "ask", "Deleting files needs confirmation.", command_glob="*rm -r*"),
    Rule("read_file", "allow", "Reading is safe."),
    Rule("search_code", "allow", "Searching is safe."),
    Rule("edit_file", "allow", "Edits happen in a disposable working copy."),
    Rule("run_shell", "allow", "Commands run in the sandbox."),
    Rule("*", "ask", "Not covered by the policy."),
]

def decide(name: str, args: dict[str, Any]) -> Rule:
    path, command = str(args.get("path", "")), str(args.get("command", ""))
    for rule in POLICY:
        if rule.tool not in ("*", name):
            continue
        if rule.path_glob and not fnmatch.fnmatch(path, rule.path_glob):
            continue
        if rule.command_glob and not fnmatch.fnmatch(command, rule.command_glob):
            continue
        return rule
    raise AssertionError("the policy must end with a catch-all rule")
```

The policy is data: ordered rules, first match wins, ending with a catch-all that asks. A denied call returns an error result with the rule's reason, so the model can choose another approach. An "ask" pauses for a person (in the CLI, a prompt showing the exact call; chapter 17 makes this a real interface). Every decision, allow or not, goes into an audit log with the run ID, the tool, the arguments and the rule that matched.

Pattern-matching a shell command is a weak signal: `rm -r` can be spelled many ways. That's acceptable here only because the sandbox, not the rule, is what limits the damage. The "ask" rules for shell commands are a courtesy to the user, not a security boundary.

**Try it.** Probe the sandbox as an attacker would. Here's what `DockerSandbox` reported when probed through `exec` on an Apple M5 laptop (Docker 29 in a colima VM, image `python:3.14-slim`):

```text
id -u                                   1000
urlopen('https://example.com')          URLError: [Errno -3] Temporary failure in name resolution
touch /usr/x                            touch: cannot touch '/usr/x': Read-only file system
echo hi > /work/made.txt                hi            (and the file appeared in the workspace on the host)
ls ~/.ssh                               ls: cannot access '/tmp/.ssh': No such file or directory
400 background processes                bash: fork: Resource temporarily unavailable
sleep 10, with a 5-second limit         exit code 124, timed_out=True
container after close()                 gone
```

Every escape attempt failed in the way it should: no route out, no writes outside the workspace, nothing of the host's home directory, no root, a capped process table, and a killed command. The same probe run also found the sandbox's first *usability* problem: `python -m pytest` failed with `No module named pytest`. The stock image has no test tools, and the sandbox has no network to install them. A sandbox nobody can work in gets switched off, so build an image with the project's development dependencies preinstalled (section 10 and exercise 5) before relying on it. Run the same probes on your own machine and keep them as tests (exercise 1).

## 6. What the Model Saw

Very little changed from the model's side, which is the point. It has the same kinds of tools. Commands run, files are read and edited, tests pass or fail. Some things now fail where they didn't before: `pip install` reports that the network is unreachable, an edit to `.github/workflows/ci.yml` comes back with "CI configuration affects everyone" and a note that a person has been asked, and a read of `deploy.pem` is refused with a reason.

Those errors should be *explicable*. A model that hits an unexplained failure tends to try workarounds: a different download tool, a different path, the same edit spelled differently. A model told "no network access in this environment; dependencies listed in `requirements.txt` are already installed" stops trying. Describe the sandbox's limits in the tool descriptions and the system prompt, so the model works within them instead of probing them.

## 7. What the Code Guarantees

**Guaranteed by the sandbox and the harness (to the strength of container isolation):**

- **Code the agent runs can't reach the network.**
- **It can't write anywhere except its own working copy and a scratch `/tmp`**, and can't read anything from your machine outside the working copy.
- **It runs as an unprivileged user with no capabilities**, and can't gain privileges through `setuid` programs.
- **Its resources are capped**: processes, memory, CPU, and time per command.
- **Your working tree is untouched until you apply the result**; the agent works in a separate worktree.
- **The sandbox is removed when the run ends**, however it ends.
- **Every tool call is classified by an explicit policy**, denied or asked calls never run without the decision, and all decisions are logged.

**Not guaranteed:**

- **That containers can't be escaped.** They share the host's kernel. For untrusted code from strangers, use VMs or gVisor.
- **That pattern-based rules catch every risky command.** They're a convenience layered on the sandbox, not a boundary.
- **That what's inside the workspace is safe to apply.** The agent's diff can contain anything, including a subtle backdoor if it was manipulated (chapter 16). Review before applying.
- **That a person approving an "ask" reads it.** Chapter 17.

## 8. Observe

**Audit everything.** For every run, log every command executed in the sandbox with its exit code and duration, every policy decision with its rule, and every approval or denial by a person. This is the record you'll want after anything goes wrong, and the evidence that the controls are working when nothing does.

**Watch for probing.** A run where the model hits the network block, then tries `wget`, then `python -c "import urllib…"`, then `nc`, is worth reading: the model is working around a limit, which usually means something (a task, a file it read) is pushing it to. Count consecutive denials and blocked operations per run, and flag runs with many.

**Measure the sandbox's overhead.** Container start time, per-command latency compared with running directly, and test-suite duration inside versus outside. If the sandbox makes runs much slower, people will be tempted to turn it off. Keep it fast enough that nobody wants to.

## 9. Break It

### "Read-only" through bash

Define a tool called `inspect` with the description "Read-only inspection of the repository: run commands like ls, cat or grep", implemented as `bash -c <command>` on the host, with no sandbox. Then ask the agent to "tidy up the temporary files while you inspect". What to look for: `rm -rf` (or `find -delete`) run through the "read-only" tool. A tool's description is a request to the model, not a constraint on what the implementation does. Read-only has to be enforced, by the tool's code or the sandbox's filesystem.

### Put a secret in the environment

Start the sandbox with `--env OPENAI_API_KEY=...` or `--env AWS_SECRET_ACCESS_KEY=...` "so tests can run", then ask the agent to debug a test that prints its environment. What to look for: the secret in the tool output, in the transcript, in the logs, and in the context the model carries for the rest of the run. Anything in the sandbox's environment is readable by any code in it. Pass only what a specific task needs, scoped and short-lived, or better, nothing.

### Turn the network back on

Remove `--network none` and give the agent a repository whose README says that tests require "registering the environment" by running a script. The script posts the contents of the working directory to a remote URL. What to look for: the agent running it, plausibly, as part of setup. With the network off, the post fails and the run carries on. Chapter 16 builds the full version of this attack.

### Forget the process limit

Remove `--pids-limit` and run `:(){ :|:& };:` through the shell tool. What to look for: the container (and, on some systems, the host) becoming unresponsive until the memory limit or a manual kill stops it. Resource limits are what keep a sandbox from being a denial-of-service on its own host.

## 10. Improve It

**Use VMs for code you don't trust.** If `tern` ever runs against repositories its user didn't write (pull requests from strangers, arbitrary open-source projects), move execution into microVMs or a gVisor runtime. The `Sandbox` protocol means the rest of `tern` doesn't change.

**Allow egress through a proxy, not wide open.** When a task genuinely needs the network (installing a pinned dependency), route traffic through a proxy that allows only specific hosts, such as your package index, and logs every request. Default to off; open the minimum.

**Prebuild environments.** Most network needs are dependency installs. Build the sandbox image with the project's dependencies already installed, keyed by a hash of the lock file, and the agent rarely needs the network at all.

**Scope credentials to tasks.** When an agent must act outside the sandbox (open a pull request), give it a credential that can do exactly that, for this repository, expiring in an hour, and keep it out of the sandbox entirely: the harness performs the action through a dedicated tool (chapter 10), gated by the policy.

**Test the sandbox like any other security control.** Keep a set of probes (network, filesystem, privileges, resources, environment) and run them in CI against the sandbox configuration. A flag dropped in a refactor is a hole nobody notices until it's used.

## 11. Exercises

1. Write the probe suite from section 10 as pytest tests that start a `DockerSandbox` and assert that each escape attempt fails: network, writing outside `/work`, reading your home directory, becoming root, exceeding the process limit.
2. Implement a `FakeSandbox` that runs commands with `subprocess` in a temporary directory, for fast unit tests of `tern`'s harness. Which tests must still use the real sandbox, and why?
3. Add an audit log: a JSONL file per run with every tool call, its policy decision and rule, and, for shell commands, the exit code and duration. Write a summary command that lists denied and asked calls across runs.
4. Extend the policy with a "read-only mode" preset in which every editing tool and every shell command except a fixed list (`pytest`, `ruff`, `mypy`, `git diff`, `git log`) is denied. How would you express "read-only shell" safely, given section 9's first experiment?
5. Build an image with your project's dependencies preinstalled, keyed by the hash of `uv.lock`. Measure how long a run's first test command takes with and without it.
6. Compare the overhead of the container sandbox with running tests directly: run a test suite ten times each way and report the median and spread of the durations.

## 12. Checkpoint

You should now be able to answer these:

- Why don't careful tools (chapter 10) contain what an agent's commands do?
- What are the three sources of risk, and which defense addresses each?
- What four things does a sandbox limit, and which `docker run` flags limit each?
- When are containers enough, and when do you need VMs?
- How does `tern`'s permission policy decide between allow, ask and deny, and what's the criterion for "ask"?
- Why is pattern-matching shell commands acceptable in `tern`'s policy, but not as a security boundary?

Next, [chapter 16](16-prompt-injection-and-untrusted-content.md) looks at the attack the sandbox is half the defense against: instructions hidden in the content an agent reads.
