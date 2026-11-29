# 4. Structured Output and Validation

## 1. Why This Exists

So far `tern` prints its answers for a person to read. People are forgiving: they skim past an odd phrase, notice when something looks wrong, and ask again. Programs aren't. The moment a model's output feeds into code, such as a router choosing a path, a dashboard counting categories, or an agent deciding which file to open, the output has to have a shape the code can rely on.

The old way was to ask nicely ("respond with JSON only") and parse what came back with regular expressions and retry loops. It mostly worked, which is the worst kind of working: it fails rarely, unpredictably, and in production. Current APIs can instead **constrain** the model's output to a JSON schema, so the response always parses and always has the declared shape.

That solves half the problem. Output can match a schema perfectly and still be wrong: a confident category for an ambiguous report, a file name that doesn't exist, a "quote" that isn't in the source. This chapter builds both halves: structured outputs for shape, and validation code for meaning. `tern` gains a `triage` command that turns a failing test's output into a structured diagnosis, and a validator that checks the diagnosis against reality before anything acts on it.

## 2. Mental Model

### Three layers of "valid"

![Three layers: the API guarantees the first two, your code owns the third](../diagrams/ch04-layers.svg)

1. **Syntax.** Is it parseable JSON? An unclosed brace or a trailing comment breaks everything downstream.
2. **Shape.** Does it match the schema? Required fields present, types right, enum values from the allowed set, no unexpected fields.
3. **Meaning.** Is it *true* and *consistent*? Does the cited file exist? Is the quoted line really in the log? Does "severity: low" fit a crash that loses data? Do the fields agree with each other?

Structured outputs guarantee layers 1 and 2. Layer 3 can't be guaranteed by any API, because it depends on facts about your world that only your code can check. Most of this chapter is about layer 3.

### How a schema constrains generation

Chapter 1 described generation as a loop: predict a distribution over the next token, sample one, append, repeat. **Constrained decoding** adds a step: before sampling, every token that would make the output violate the schema is removed from the distribution. If the schema says the next thing must be one of `"bug"`, `"flaky"` or `"environment"`, tokens that would start anything else simply can't be sampled.

![At each step, tokens that would break the schema are masked out](../diagrams/ch04-constrained.svg)

That's why the guarantee is real (it's enforced at generation, not checked afterwards) and it explains the most important consequence:

**A schema can force an answer the model wouldn't have given.** If the category field must be one of three values, the model must pick one, even when the honest answer is "I can't tell from this log". The constraint doesn't make the model more certain; it hides the uncertainty. So every schema that asks a judgment question needs a way to say "unknown", "not enough information" or "none of these", and code that handles that answer.

### Field order is generation order

The model writes JSON fields in schema order, one token at a time, and each field is generated with all earlier fields already in its context. A field can depend on the ones before it but not on the ones after. Put fields that gather evidence (quotes from the input, the files involved) before the fields that draw conclusions from them (category, severity). That way, the conclusion is written with its evidence already on the page.

One caution: don't add a field asking the model to write out its reasoning or "chain of thought". Current models already reason before answering (chapter 1's thinking blocks), and asking them to reproduce that reasoning as output duplicates work and can trigger a refusal. Quoting evidence *from the input* is different: it's checkable, and section 5 checks it.

## 3. The Interface

### JSON outputs

`output_config.format` constrains the response text to a JSON schema:

```python
response = client.messages.create(
    model=MODEL,
    max_tokens=4000,
    messages=[{"role": "user", "content": "Classify: 'App crashes when I upload a PNG over 10 MB.'"}],
    output_config={
        "format": {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["bug", "feature_request", "question", "unclear"]},
                    "component": {"type": ["string", "null"]},
                },
                "required": ["category", "component"],
                "additionalProperties": False,
            },
        }
    },
)
text = next(b.text for b in response.content if b.type == "text")
data = json.loads(text)        # parses: guaranteed when stop_reason is end_turn
```

With Pydantic, the SDK's `parse` method builds the schema from a model class and validates the response into an instance:

```python
from typing import Literal
from pydantic import BaseModel

class Classification(BaseModel):
    category: Literal["bug", "feature_request", "question", "unclear"]
    component: str | None

parsed = client.messages.parse(
    model=MODEL,
    max_tokens=4000,
    messages=[{"role": "user", "content": "Classify: 'App crashes when I upload a PNG over 10 MB.'"}],
    output_format=Classification,
)
result = parsed.parsed_output       # a Classification instance, or None
```

### Strict tool inputs

When the model calls a tool (chapter 9), `"strict": true` on the tool definition applies the same constraint to the tool's arguments. Same schema rules, same guarantee: the arguments always match `input_schema`.

### What a schema can say

Structured outputs support a subset of JSON Schema. Supported: the basic types, `enum`, `const`, `anyOf`, `allOf`, `$ref` and definitions, and common string formats (`date`, `date-time`, `email`, `uri`, `uuid` and others). Every object must have `"additionalProperties": false`. **Not** supported: recursive schemas, numeric bounds (`minimum`, `maximum`), string lengths (`minLength`, `maxLength`) and complex array constraints.

The Python SDK handles the unsupported parts for you when you use Pydantic: it removes constraints the API can't enforce from the schema it sends, appends them to that field's description as text (so `Field(max_length=200)` becomes a description ending in `{maxLength: 200}`), and checks them itself when validating the response. So the model is *told* about the limit, and the limit is still enforced, but **by validation after generation, not by constrained decoding**. The model can still produce a 300-character string, and you'll get a validation error rather than a guarantee. Know which of your constraints are which.

### When the guarantee doesn't apply

Check `stop_reason` first, as always:

- **`max_tokens`**: generation stopped mid-JSON. The output is truncated and won't parse.
- **`refusal`**: the model declined, and the output may not match the schema.

Two practical notes. The first request with a new schema is slower, because the schema is compiled into a constraint; compiled schemas are cached for 24 hours, so this is a one-time cost per schema. And structured outputs can't be combined with citations (chapter 7) or with prefilled responses.

## 4. Small Example

Extract a structured bug report from a user's free-text complaint, with honest room for "I don't know":

<!-- check: with 2 -->
```python
from pydantic import BaseModel, Field

class BugReport(BaseModel):
    summary: str = Field(description="One sentence, in the reporter's terms")
    steps_to_reproduce: list[str] = Field(description="Empty if the report doesn't give any")
    expected: str | None = Field(description="What the reporter expected, if stated")
    actual: str | None = Field(description="What happened instead, if stated")
    severity: Literal["blocker", "major", "minor", "unknown"] = Field(
        description="unknown if the report doesn't say how much it affects the reporter"
    )

def extract(report: str) -> BugReport:
    parsed = client.messages.parse(
        model=MODEL,
        max_tokens=4000,
        output_config={"effort": "low"},
        system="Extract a structured bug report from the user's message. Use only what the "
               "message says; leave fields empty or null rather than inferring.",
        messages=[{"role": "user", "content": f"<report>\n{report}\n</report>"}],
        output_format=BugReport,
    )
    if parsed.stop_reason != "end_turn" or parsed.parsed_output is None:
        raise ValueError(f"no usable output (stop_reason={parsed.stop_reason})")
    return parsed.parsed_output
```

Every field that might be absent from the input is optional or allows an empty list, and `severity` has `"unknown"`. The field descriptions go into the schema the model sees, so they're part of the prompt: use them to say exactly what each field means.

## 5. Build and Run

`tern triage` reads a failing test run and produces a diagnosis that later chapters' agent will act on:

```console
$ pytest -q tests/test_parser.py 2>&1 | tern triage --repo .
```

The schema puts evidence first and conclusions last:

<!-- check: with 2 3 -->
```python
class Evidence(BaseModel):
    quote: str = Field(description="An exact line copied from the test output")
    meaning: str = Field(description="What this line tells us, in one sentence")

class Triage(BaseModel):
    evidence: list[Evidence] = Field(description="1 to 5 lines from the output that matter most")
    files: list[str] = Field(description="Repository paths mentioned in the output that are likely involved")
    category: Literal["assertion", "exception", "import_error", "timeout", "flaky", "environment", "unclear"]
    summary: str = Field(description="What failed and the most likely cause, in two sentences at most")
    confidence: Literal["high", "medium", "low"]
    needs_human: bool = Field(description="True if the output doesn't contain enough to act on")

TRIAGE_SYSTEM = """\
You diagnose failing test runs for a developer tool. The test output is in <output> \
tags. Quote evidence exactly as it appears, because the tool checks every quote \
against the output. List only files whose paths appear in the output. If the output \
doesn't show why the test failed (for example, it was cut off), use category \
"unclear" and set needs_human, rather than guessing a cause."""
```

The API guarantees the shape. Now validate the meaning, against the actual test output and the actual repository:

<!-- check: with 2 3 4 -->
```python
from dataclasses import dataclass, field

@dataclass
class Problems:
    errors: list[str] = field(default_factory=list)

    def check(self, ok: bool, message: str) -> None:
        if not ok:
            self.errors.append(message)

def validate(t: Triage, output: str, repo: Path) -> list[str]:
    p = Problems()
    lines = {line.strip() for line in output.splitlines()}
    for ev in t.evidence:
        p.check(ev.quote.strip() in lines, f"quote not found in output: {ev.quote!r}")
    p.check(1 <= len(t.evidence) <= 5, f"expected 1-5 evidence lines, got {len(t.evidence)}")
    root = repo.resolve()
    for f in t.files:
        path = (root / f).resolve()
        p.check(path.is_relative_to(root), f"path escapes the repository: {f}")
        p.check(path.exists(), f"file does not exist: {f}")
    p.check(not (t.category == "unclear" and t.confidence == "high"), "unclear category with high confidence")
    p.check(not (t.needs_human and t.confidence == "high"), "needs_human with high confidence")
    return p.errors
```

These checks are cheap, deterministic and specific to this tool. Each one turns a "the model usually does this" into "the code guarantees this": every quote really appears in the output, every file really exists inside the repository, and the fields don't contradict each other.

When validation fails, give the model one chance to fix it, telling it exactly what was wrong, then give up:

<!-- check: with 2 3 4 5 -->
```python
def triage(output: str, repo: Path, attempts: int = 2) -> Triage:
    messages: list[MessageParam] = [{"role": "user", "content": f"<output>\n{output}\n</output>"}]
    errors: list[str] = []
    for _ in range(attempts):
        parsed = client.messages.parse(
            model=MODEL,
            max_tokens=8000,
            output_config={"effort": "medium"},
            system=TRIAGE_SYSTEM,
            messages=messages,
            output_format=Triage,
        )
        if parsed.stop_reason != "end_turn" or parsed.parsed_output is None:
            raise ValueError(f"no usable output (stop_reason={parsed.stop_reason})")
        result = parsed.parsed_output
        errors = validate(result, output, repo)
        if not errors:
            return result
        messages += [
            {"role": "assistant", "content": parsed.content},
            {"role": "user", "content": "Your diagnosis failed these checks:\n- " + "\n- ".join(errors)
                                        + "\nCorrect it using only what's in the output."},
        ]
    raise ValueError("triage failed validation: " + "; ".join(errors))
```

The retry sends back the model's previous answer and the specific errors, so it isn't sampling blind. And the loop is bounded: if two attempts can't produce a diagnosis that survives the checks, the right output is an error that a human sees, not a third, fourth and fifth roll of the dice.

**Try it.** Feed `tern triage` the output of a real failing test, then three degenerate inputs: output cut off before the error, output from a test that passed, and output containing a path that doesn't exist in your repository. What to look for: on the cut-off output, does it choose `unclear` and `needs_human`, or invent a cause? How often does the first attempt fail validation, and which check catches it? Does the retry fix it, or produce a different error?

## 6. What the Model Saw

The schema is part of the request, so the model sees it, and it costs tokens on every call. Look at what Pydantic generates:

<!-- check: with 2 3 4 -->
```python
print(json.dumps(Triage.model_json_schema(), indent=2))
```

The output has a `$defs` section for `Evidence`, a `properties` object with each field's type and the `description` strings you wrote, an `enum` for each `Literal`, and a `required` list. Those descriptions are instructions in the most precise position possible: attached to the exact field they govern. "An exact line copied from the test output" next to `quote` is more effective than the same sentence buried in a system prompt.

Notice what the model *didn't* see: the validation rules. It was told quotes would be checked, but the checks themselves (set membership, `exists()`, `is_relative_to`) run in your code, on your machine, against facts the model has no access to. That asymmetry is the point. The prompt asks for good behavior; the validator verifies it.

On a retry, the model sees its own previous output followed by the list of failures, which is precise feedback about what to change.

## 7. What the Code Guarantees

**Guaranteed by the API (when `stop_reason` is `end_turn`):**

- **The output parses** as JSON.
- **It matches the schema's shape**: required fields present, types right, enum values from the declared set, no extra fields.

**Guaranteed by `tern`'s code:**

- **Every quoted evidence line appears verbatim in the test output.**
- **Every listed file exists and is inside the repository.** Nothing downstream will open `../../etc/passwd` because a model wrote it.
- **The fields don't contradict each other** in the ways the validator checks.
- **Unenforced Pydantic constraints are still enforced**, by validation after generation.
- **A diagnosis that fails validation twice is never returned.** The caller gets an error instead.

**Not guaranteed: the model only usually does it.**

- **That the category and summary are right.** A schema-valid, quote-backed diagnosis can still blame the wrong cause.
- **That "unclear" is used when it should be.** The option exists and the prompt asks for it; the model chooses.
- **That the evidence chosen is the most important.** The quotes are real; whether they're the right ones is judgment.
- **That confidence means anything calibrated.** "high" is the model's self-report, not a probability. Whether it correlates with being right is something to measure (chapter 8), not assume.

## 8. Observe

**Count validation failures by kind.** Log every failed check with its message type ("quote not found", "file does not exist", "contradiction"). The distribution tells you where to improve: frequent missing quotes suggest the model paraphrases, so strengthen the field description; frequent missing files suggest it guesses paths from module names, so tell it to list only paths that appear verbatim.

**Watch the enum distribution.** Over a hundred triages, how often is each category chosen? What to look for: a category that's never chosen (maybe the description is unclear, or it's not needed); `unclear` chosen almost never (suspicious: are some inputs really ambiguous?) or very often (the inputs may be bad, or the threshold too cautious).

**Check confidence against outcomes.** When a developer confirms or corrects a diagnosis, record it. After enough cases, group by confidence: are "high" diagnoses right more often than "low" ones? If not, the field is decoration, and nothing should branch on it.

## 9. Break It

### Take away "unclear"

Remove `"unclear"` from the category enum and `needs_human` from the schema. Feed it output that's been cut off before the failure. What to look for: every response now has a confident-looking category, because the schema left no other option. Compare with the full schema on the same input. The constraint didn't make the model know more; it removed its way of saying it didn't know.

### Truncate the JSON

Set `max_tokens` to 300 and triage a long, noisy test output. What to look for: `stop_reason` is `max_tokens`, `parsed_output` is `None` (or the raw JSON doesn't parse), and the code raises instead of using half a diagnosis. Without the `stop_reason` check, code that does `json.loads` on the text would crash with an error that points nowhere near the cause.

### Trust a constraint the API doesn't enforce

Add `Field(max_length=80)` to `summary` and ask for a diagnosis of a complicated failure. What to look for: an occasional `ValidationError` from the SDK, because the length limit was moved from the schema into the field's description, where it's guidance the model usually follows, and checked only afterwards. If your code assumed the constraint was enforced during generation, it treats a predictable outcome as an exception. Express length as guidance in the description, or handle the validation error as a retryable failure.

### Use a free-form string for a category

Change `category` to plain `str` with the description "the kind of failure". Triage twenty failures. What to look for: synonyms. "assertion", "AssertionError", "assertion failure" and "failed assert" all mean the same thing to a person and four different things to a `Counter`. Enums aren't just validation; they define the vocabulary.

## 10. Improve It

**Design schemas for honesty.** Every judgment field gets an explicit way out: `unknown`, `unclear`, `none`, a nullable value or an empty list. Then make sure code handles that answer as a first-class outcome, not an error.

**Prefer enums to strings, and booleans to prose.** Anything code branches on should come from a closed set. Keep free text for what a human reads.

**Make evidence checkable.** Ask for quotes, line numbers or identifiers that code can verify against the input, and verify them. A claim with a verifiable anchor is worth far more than a claim with an eloquent justification.

**Put semantic checks in one function per schema.** `validate(result, inputs, world) -> list[str]` is easy to test with hand-written good and bad examples, without any model call, and easy to extend when you find a new failure.

**Bound retries and feed back specifics.** One or two retries with the exact errors, then fail loudly. Unbounded retries hide a broken prompt behind a growing bill.

**Don't parse prose.** If code needs a value, get it through a schema. If you find yourself writing a regular expression over model output, that's the sign.

## 11. Exercises

1. Write the schema for a code review comment: file, line, severity, the problem, a suggested fix. Which fields need an escape hatch? Which can code verify, and how?
2. Add a check to `validate` that every file in `files` actually appears, as a string, somewhere in the test output. What does this catch that the `exists()` check doesn't?
3. Add `Field(max_length=80)` to `summary`, then compare `Triage.model_json_schema()` with what the SDK actually sends (`anthropic.lib._parse._transform.transform_schema` does the conversion). Where did the constraint go, and what does that mean for how reliably it's followed?
4. Reorder `Triage` so `category` and `summary` come before `evidence`. Triage the same ten failures with each order. Do the conclusions change? Does the evidence start to look like it was chosen to fit the conclusion?
5. Build a tiny test suite for `validate` with no model calls: five hand-written `Triage` objects (one good, four each breaking a different rule) and assertions about the errors returned.
6. Use strict tool input instead of `output_config.format`: define a `report_triage` tool with `"strict": True` and `Triage`'s schema as `input_schema`. When would you choose a tool over a response format? (Chapter 9 revisits this.)

## 12. Checkpoint

You should now be able to answer these:

- What are the three layers of "valid" output, and which can an API guarantee?
- How does constrained decoding enforce a schema, and why can it force an answer the model wouldn't have given?
- Why does field order matter, and what should come first?
- Which JSON Schema constraints are enforced during generation, and which only by validation afterwards?
- What did `tern`'s validator turn from "usually" into "guaranteed"?
- Why are retries bounded, and what should a retry send back?

Next, [chapter 5](05-reliability-at-the-api-boundary.md) turns to the other way calls fail: not wrong output, but no output at all. Timeouts, rate limits, overload and the retries that can make them worse.
