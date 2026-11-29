# 7. Retrieval

## 1. Why This Exists

So far, `tern` has worked on one file the user names. Real questions don't come with the right file attached. "Where do we expire sessions?" or "how does the retry logic work?" are about a codebase of thousands of files, and the answer is in a few dozen lines somewhere among them. Sending everything isn't an option: even when it fits in the context window, chapter 2's arithmetic makes it absurdly expensive per question, and models answer less reliably when the relevant lines are buried in a million tokens of irrelevant ones.

**Retrieval** is the step that finds the few pieces of text worth showing the model. It's also the step most often responsible for bad answers: when a retrieval-augmented system gets something wrong, the usual cause isn't the model misreading good context, but the right context never reaching it.

This chapter builds retrieval from first principles, measures it on a real codebase (Python's own standard library), finds where it fails, and then fixes those failures in layers: better chunking, lexical search, embeddings, hybrid ranking and reranking. At the end, `tern ask` can answer questions about a whole repository, citing the code it used.

## 2. Mental Model

### Retrieve, then read

![Retrieval-augmented generation: find candidates, rank them, show the best to the model](../diagrams/ch07-pipeline.svg)

The pipeline has an offline half and an online half:

- **Offline (indexing):** split the corpus into **chunks**, the units you'll retrieve, and build an index over them.
- **Online (per question):** search the index for candidate chunks, rank them, put the best few into the prompt, and ask the model to answer from them, citing what it used.

Each stage can lose the answer. A chunk boundary can cut the relevant code in half. The search can rank the right chunk 165th. The ranker can push it below the cut. Only after all three succeed does the model's ability to read code matter. So retrieval quality is measured separately from answer quality, with its own metric: **recall@k**, the fraction of questions for which the right chunk is somewhere in the top *k* results.

### Chunks are the unit of retrieval

What you retrieve is what the model sees, so chunks should be meaningful units on their own. For prose, that's paragraphs or sections. For code, the natural unit is a **function or class**: it has a name, a clear start and end, and usually answers "how does X work" by itself. Chunking code by fixed line counts slices functions in half and glues unrelated ones together.

A chunk also needs **context** it doesn't contain: which file it's in, which class it belongs to. A method called `decode` means little alone; `json/decoder.py: JSONDecoder.decode` means a lot. Prepending that context to each chunk before indexing it costs a few tokens and helps every search method.

### Two ways to match

**Lexical search** matches words. A query and a chunk are similar if they share terms, especially rare ones. The standard scoring function, **BM25**, rewards a chunk for containing the query's terms, more so for rare terms (a match on `cookie` is worth more than a match on `get`), with diminishing returns for repeats and a penalty for long chunks that match by sheer size. It's fast, needs no model, and is excellent when the query uses the same words as the code. It fails when it doesn't: "turn a date into a string" shares no words with `strftime`.

**Semantic search** matches meaning. An **embedding model** maps each text to a vector (a list of a few hundred numbers) such that texts with similar meanings land close together. You embed every chunk once, embed the query at search time, and return the chunks whose vectors are nearest the query's. It finds `strftime` for "turn a date into a string" because the meanings are close, even though the words aren't. It's weaker at exact identifiers, error codes and rare names, which lexical search handles well.

The two fail differently, so combining them (**hybrid search**) is usually better than either alone.

### Ranking: cheap and broad, then expensive and precise

Search returns candidates ordered by a fast, rough score. A **reranker** then looks at the top few dozen candidates more carefully, reading each one against the question, and reorders them. Rerankers are too slow to run over the whole corpus, but over 30 candidates they can afford to be smart. A language model makes a good reranker; so do small models built for the job.

## 3. The Interface

Retrieval needs no special API: chunking, indexing and search are your code. The model enters at two points.

**Showing retrieved chunks with citations.** Retrieved chunks can be sent as `search_result` content blocks, each with a source and title, with citations enabled. The model's answer then comes back split into text blocks, and the ones based on a chunk carry `citations` pointing at it:

```python
from anthropic.types import SearchResultBlockParam

def as_search_result(path: str, name: str, start: int, text: str) -> SearchResultBlockParam:
    return {
        "type": "search_result",
        "source": f"{path}:{start}",
        "title": f"{path}: {name}",
        "content": [{"type": "text", "text": text}],
        "citations": {"enabled": True},
    }
```

<!-- check: with 1 -->
```python
def cited_answer(question: str, results: list[SearchResultBlockParam]) -> Message:
    return client.messages.create(
        model=MODEL,
        max_tokens=8000,
        output_config={"effort": "medium"},
        system="Answer questions about a codebase using only the search results provided. "
               "If they don't contain the answer, say so and say what you'd search for next.",
        messages=[{"role": "user", "content": [*results, {"type": "text", "text": question}]}],
    )
```

Each citation in the response identifies which search result it came from and the exact text cited. Citations are generated by the API, not typed by the model as free text, so they always refer to a real result you sent. (They can't be combined with structured outputs, so a cited answer is prose.)

**Reranking**, if you use the model for it, is an ordinary structured-output call (chapter 4).

**Embeddings** come from a separate model. This book uses a small open-source embedding model that runs locally, so indexing works offline and costs nothing per query. Hosted embedding APIs work the same way: text in, vector out.

## 4. Small Example

The heart of lexical search is about thirty lines. First, tokenization that understands code: split identifiers on underscores and case changes, so `parse_http_header` and `HTTPServer` match queries about "parse", "header" and "server":

```python
import math
import re
from collections import Counter

TOKEN = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+")

def tokenize(text: str) -> list[str]:
    """parse_http_header -> parse, http, header;  HTTPServer -> http, server."""
    return [t.lower() for t in TOKEN.findall(text)]
```

Then BM25 itself:

<!-- check: with 3 -->
```python
class BM25:
    def __init__(self, docs: list[str], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tf = [Counter(tokenize(d)) for d in docs]           # term counts per document
        self.lengths = [sum(c.values()) for c in self.tf]
        self.avg_length = sum(self.lengths) / len(self.lengths)
        df: Counter[str] = Counter()                             # documents containing each term
        for counts in self.tf:
            df.update(counts.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[tuple[float, int]]:
        terms = [t for t in tokenize(query) if t in self.idf]
        out: list[tuple[float, int]] = []
        for i, counts in enumerate(self.tf):
            s = 0.0
            for t in terms:
                if f := counts.get(t, 0):
                    norm = 1 - self.b + self.b * self.lengths[i] / self.avg_length
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * norm)
            if s > 0:
                out.append((s, i))
        return sorted(out, reverse=True)
```

Read the scoring line as three ideas. `idf[t]` is large for rare terms and near zero for terms in almost every document. `f * (k1 + 1) / (f + k1 * …)` grows with the term count but saturates, so the tenth `cookie` adds far less than the first. And `norm` makes long documents need more matches to score as highly as short ones. `k1` and `b` are the conventional defaults.

## 5. Build and Run

### Chunk by function and class

Python's `ast` module gives exact function and class boundaries, so there's no guessing:

```python
import ast
from dataclasses import dataclass

@dataclass(frozen=True)
class Chunk:
    path: str        # relative to the repository root
    name: str        # qualified: "CookieJar.clear_expired_cookies"
    start: int       # first line, 1-based
    end: int
    text: str

    def indexed_text(self) -> str:
        """What the index sees: location and name first, then the code."""
        return f"{self.path} {self.name}\n{self.text}"

def chunk_file(path: Path, root: Path) -> list[Chunk]:
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    chunks: list[Chunk] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = prefix + child.name
            start = min([d.lineno for d in child.decorator_list] + [child.lineno])
            end = child.end_lineno or child.lineno
            if isinstance(child, ast.ClassDef):
                visit(child, name + ".")             # each method becomes its own chunk
                methods = [c.lineno for c in child.body if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef))]
                end = max(start, min(methods, default=end + 1) - 1)   # the class chunk is its header
            chunks.append(Chunk(str(path.relative_to(root)), name, start, end,
                                "\n".join(lines[start - 1:end])))
    visit(tree, "")
    return chunks
```

Classes are split: each method is its own chunk, and the class chunk keeps the header (the `class` line, docstring and class attributes). Module-level code outside functions isn't chunked here; exercise 1 adds it.

### Measure on a real codebase

To see how this behaves on real code, index the Python 3.14 standard library (excluding tests): 595 files, which become **16,314 chunks**. On an Apple M5 laptop, chunking takes 0.7 s, building the BM25 index 0.2 s, and each search about 4 ms. Some queries:

```text
query: 'where are cookies expired'
  1  22.19  http/cookiejar.py:1735  CookieJar.clear_expired_cookies
  2  15.09  http/cookiejar.py:851   CookiePolicy.set_ok
  3  13.98  http/cookiejar.py:1681  CookieJar.extract_cookies

query: 'how does json decode a string'
  1  18.04  json/decoder.py:351  JSONDecoder.raw_decode
  2  16.61  json/decoder.py:70   py_scanstring
  3  16.14  json/decoder.py:340  JSONDecoder.decode
```

Good results, when the question uses the code's words. To measure properly, label a set of questions with the chunk that answers each, and compute **recall@k**: for how many questions is the right chunk in the top *k*? Twelve labelled questions over the standard library:

| Question | Answering chunk | BM25 rank |
|---|---|---|
| remove expired cookies from the jar | `CookieJar.clear_expired_cookies` | 1 |
| run a shell command and capture its output | `subprocess.run` | 1 |
| split a URL into scheme, host and path | `urlsplit` | 2 |
| make a temporary directory that deletes itself | `TemporaryDirectory` | 2 |
| parse HTTP response headers | `parse_headers` | 3 |
| decode a JSON document from a string | `JSONDecoder.decode` | 3 |
| copy a whole directory tree | `shutil.copytree` | 6 |
| compute the SHA-256 digest of a file | `hashlib.file_digest` | 12 |
| read a CSV file into dictionaries | `csv.DictReader` | 21 |
| find files matching a wildcard pattern | `glob.glob` | 32 |
| turn a date into a string | `date.strftime` | 165 |
| stop waiting on a coroutine after some seconds | `asyncio.timeout` | 254 |

```text
recall@1: 2/12    recall@5: 6/12    recall@10: 7/12    recall@20: 8/12
```

![BM25 rank of the answering chunk for each question](../diagrams/ch07-ranks.svg)

If `tern` shows the model the top 5 chunks, half these questions can't be answered correctly, whatever the model does. (Twelve questions is far too few to trust these numbers precisely; chapter 8 explains how far. They're enough to see the pattern.) The failures aren't random: they're the questions phrased in different words from the code. "Turn a date into a string" has no word in common with `strftime`'s code. "Wildcard pattern" matches lots of code about patterns before it reaches `glob`.

### Add semantic search

An embedding model closes the vocabulary gap. The index stores one vector per chunk; search embeds the query and takes the nearest chunks by cosine similarity:

<!-- check: with 5 -->
```python
from typing import Protocol
import numpy as np
import numpy.typing as npt

class Embedder(Protocol):
    def embed(self, texts: list[str]) -> npt.NDArray[np.float32]: ...   # one row per text

class VectorIndex:
    def __init__(self, chunks: list[Chunk], embedder: Embedder) -> None:
        self.chunks, self.embedder = chunks, embedder
        vectors = embedder.embed([c.indexed_text() for c in chunks])
        self.vectors = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)   # unit length

    def search(self, query: str, k: int = 50) -> list[tuple[float, Chunk]]:
        q = self.embedder.embed([query])[0]
        q = q / np.linalg.norm(q)
        sims = self.vectors @ q                  # cosine similarity with every chunk at once
        top = np.argsort(-sims)[:k]
        return [(float(sims[i]), self.chunks[i]) for i in top]
```

An implementation of `Embedder` with a local open-source model, through the `sentence-transformers` library:

<!-- check: skip -->
```python
from sentence_transformers import SentenceTransformer

class LocalEmbedder:
    def __init__(self, model_name: str = "all-MiniLM-L6-v2") -> None:
        self.model = SentenceTransformer(model_name)       # downloaded once, then runs locally

    def embed(self, texts: list[str]) -> npt.NDArray[np.float32]:
        return self.model.encode(texts, batch_size=64, convert_to_numpy=True)
```

For 16,000 chunks, the vectors are a matrix of 16,000 rows, and `self.vectors @ q` scores them all in one matrix multiplication. A plain NumPy array is enough up to hundreds of thousands of chunks; beyond that, a vector database or an approximate nearest-neighbour index trades a little accuracy for a lot of speed.

### Combine them: reciprocal rank fusion

BM25 scores and cosine similarities are on different scales, so don't add them. Combine *ranks* instead. **Reciprocal rank fusion** gives each chunk a score of 1/(60 + rank) from each list and sums them:

<!-- check: with 5 -->
```python
def fuse(*rankings: list[Chunk], k: int = 60) -> list[Chunk]:
    scores: dict[Chunk, float] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, 1):
            scores[chunk] = scores.get(chunk, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda c: scores[c], reverse=True)
```

A chunk ranked highly by either method rises; one ranked highly by both rises furthest. The constant 60 is the conventional choice, and damps the difference between, say, first and fifth place. (`Chunk` is a frozen dataclass, so it can be a dictionary key.)

### Rerank the top candidates

Take the top 30 fused candidates and ask the model which ones actually help answer the question:

<!-- check: with 5 -->
```python
from pydantic import BaseModel, Field

class Relevance(BaseModel):
    index: int
    relevant: bool = Field(description="True if this code helps answer the question")

class Judgments(BaseModel):
    judgments: list[Relevance]

def rerank(question: str, candidates: list[Chunk], keep: int = 6) -> list[Chunk]:
    listing = "\n\n".join(
        f'<candidate index="{i}" location="{c.path}:{c.start}">\n{c.text[:1500]}\n</candidate>'
        for i, c in enumerate(candidates)
    )
    parsed = client.messages.parse(
        model=MODEL,
        max_tokens=4000,
        output_config={"effort": "low"},
        system="Judge which code snippets help answer a question about a codebase. "
               "Judge every candidate.",
        messages=[{"role": "user", "content": f"Question: {question}\n\n{listing}"}],
        output_format=Judgments,
    )
    judged = parsed.parsed_output.judgments if parsed.parsed_output else []
    relevant = [j.index for j in judged if j.relevant and 0 <= j.index < len(candidates)]
    chosen = [candidates[i] for i in dict.fromkeys(relevant)]            # dedupe, keep order
    rest = [c for c in candidates if c not in chosen]
    return (chosen + rest)[:keep]
```

Candidates are truncated to keep the reranking call cheap; indexes from the model are validated and deduplicated; and if the model judges fewer than `keep` relevant, the remaining slots fall back to the fused order rather than returning nothing.

### Put it together

<!-- check: with 1 2 5 8 9 -->
```python
def ask_repo(question: str, bm25_rank: list[Chunk], vector_rank: list[Chunk]) -> Message:
    candidates = fuse(bm25_rank, vector_rank)[:30]
    best = rerank(question, candidates)
    results = [as_search_result(c.path, c.name, c.start, c.text) for c in best]
    return cited_answer(question, results)
```

and print the answer with its citations:

```python
def print_cited(response: Message) -> None:
    for block in response.content:
        if block.type == "text":
            print(block.text, end="")
            for cite in block.citations or []:
                if cite.type == "search_result_location":
                    print(f" [{cite.source}]", end="")
    print()
```

**Try it.** Index a repository you know, write ten questions you'd genuinely ask about it along with the function that answers each, and measure recall@5 and recall@20 for BM25 alone, vectors alone, and the fused ranking. What to look for: which questions each method misses. Does semantic search rescue the vocabulary-mismatch questions? Does it lose any that BM25 got right, especially ones involving exact identifiers or error messages? Then check how often reranking moves the right chunk into the top 6.

## 6. What the Model Saw

For `ask_repo`, the model saw six search results, each with a title like `http/cookiejar.py: CookieJar.clear_expired_cookies` and a source like `http/cookiejar.py:1735`, followed by the question. It didn't see the other 16,308 chunks, or know they exist. Its answer can only be as good as those six.

That's the central fact of retrieval-augmented systems: **the model can't cite what it wasn't shown, and it can't tell you what's missing.** If the right chunk was ranked 165th, the model sees six plausible-looking functions about dates and formatting, and may well construct a confident answer from them. This is why the system prompt asks it to say so when the results don't contain the answer. That instruction, like all instructions, works most of the time.

Look at the token cost, too. Six function-sized chunks are typically a few thousand tokens. The reranking call read 30 truncated candidates, more tokens but at low effort. Compare that with sending the whole standard library, which would be tens of millions of tokens and wouldn't fit in any context window.

## 7. What the Code Guarantees

**Guaranteed by the code:**

- **Chunks are whole functions, methods or class headers**, with exact boundaries from the parser, never a function cut in half.
- **Every chunk carries its location** (path, qualified name and line), so every result is traceable.
- **Search is deterministic.** BM25 and vector search return the same results for the same query and index, so retrieval can be tested and measured exactly, unlike generation.
- **Citations always point at a search result that was actually sent**, because the API generates them.
- **Reranking can't invent candidates**: indexes outside the candidate list are dropped, and the result is always a subset of real chunks.

**Not guaranteed: depends on the data, the query and the model.**

- **That the right chunk is retrieved.** On the standard library, BM25's recall@5 was 6 out of 12. Hybrid search and reranking should raise it; only measurement says by how much.
- **That the model says "not found" when the answer isn't in the results.**
- **That a cited passage supports the claim it's attached to.** The citation is real; whether the sentence follows from it is the model's judgment.
- **That the index is current.** Code changes; an index built yesterday describes yesterday's code (section 10).

## 8. Observe

**Measure retrieval separately from answers.** Keep a labelled set of questions, each with the chunk (or chunks) that answer it, and compute recall@k for every retrieval change. It's cheap: no generation, just searches. It's also deterministic, so a change in recall is real, not noise. This is the most valuable test in a retrieval system.

**Log what was retrieved for every question.** Record the top candidates, their scores from each method, and which ones the model cited. When an answer is wrong, the first question is always "was the right chunk in the results?" With the log, it takes seconds to answer.

**Watch for empty or low-scoring results.** Queries whose best BM25 score is near zero matched almost nothing. Track their frequency; they're the questions your corpus (or your tokenization) doesn't cover.

## 9. Break It

### Lexical search, wrong words

Run the query "stop a function from running too long" against the standard library index. BM25's top result is `LineTooLong`, an exception class in `http/client.py`, because it matched "too" and "long". The `asyncio.timeout` machinery a person would want isn't in the top 200. What to look for, if you try it with semantic search too: does the embedding model find the timeout code? Lexical search isn't wrong here; it's matching exactly what it was built to match.

### Chunk by line count

Rechunk the corpus into fixed 40-line windows and rerun the twelve labelled questions (count a hit if the right function's first line falls inside a retrieved window). What to look for: windows that start mid-function, contain the end of one function and the start of the next, and match queries on whichever half has more matching words. Recall should drop. The model, shown a window that starts on line 23 of a function, also loses the signature and docstring that explain it.

### Drop the location from the index

Index `chunk.text` instead of `chunk.indexed_text()`, so the path and qualified name aren't searchable. What to look for: queries that relied on module names ("cookie", "json") losing rank, because a method body often never mentions its own class or module. Then check how short methods (a three-line property) fare: without their names, there's almost nothing left to match.

### Let the index go stale

Build the index, then rename a function in the repository, and ask about it. What to look for: the result points at a line that no longer contains that function. The model is shown old code, and cites it confidently.

## 10. Improve It

**Keep the index fresh.** Re-chunk only files whose modification time or content hash changed since the last build, and replace their chunks. For `tern`, check freshness before each question and re-index changed files then; it takes milliseconds per file.

**Add more structure to chunks.** Prepend a chunk's signature and its class's docstring, include module-level constants as their own chunks, and keep import lines with the file header. Each one helps a different class of question.

**Expand queries.** Ask the model to rewrite the user's question into two or three search queries using the words code would use ("turn a date into a string" becomes "strftime", "format date", "date to str"). Search with all of them and fuse the results. This is a cheap, low-effort call that attacks vocabulary mismatch directly.

**Use the structure of code.** Retrieval doesn't have to be only text search. "Where is `parse_headers` called?" is answered exactly by searching for the identifier, not by ranking. Chapter 10 gives the agent a `grep` tool for exactly this: let the model search the way a developer would, and keep ranked retrieval for questions phrased in natural language.

**Evaluate end to end, too.** Recall measures retrieval. Whether the final answer is right also depends on the model's reading of what it's shown. Chapter 8 builds the harness that measures both.

## 11. Exercises

1. Extend `chunk_file` to emit a chunk for module-level code: imports, constants and top-level statements, grouped. Which kinds of question does that help?
2. Write the twelve-question recall evaluation as a function taking any `search(query) -> list[Chunk]`, and use it to compare BM25 with `k1` and `b` set to different values. How sensitive is recall to them?
3. Implement query expansion: one low-effort model call producing three search queries in a structured output, each searched with BM25, fused with `fuse`. Measure recall@5 before and after on your own labelled set.
4. Count tokens for the six search results that `ask_repo` sends for a typical question, and estimate the cost of answering 1,000 questions a day at Opus 5.5 prices, including the reranking call.
5. Make `tern` re-index only files that changed since the last run, using a JSON file of content hashes. How long does a no-change check take on a large repository?
6. Find a question about your codebase where all three retrieval methods fail. What would a person do to find the answer, and can you turn that into a tool (chapter 10)?

## 12. Checkpoint

You should now be able to answer these:

- What are the stages of a retrieval pipeline, and where can each lose the answer?
- Why chunk code by function, and why prepend the location to each chunk?
- What does each part of the BM25 formula do, and when does lexical search fail?
- How do embeddings find matches that BM25 misses, and what are they weaker at?
- Why combine rankings by rank instead of by score?
- What is recall@k, and why measure it separately from answer quality?

Next, [chapter 8](08-evals-measuring-a-non-deterministic-system.md) builds the harness this chapter kept pointing at: how to measure a system whose outputs vary, how many examples you need, and how to tell a real improvement from noise.
