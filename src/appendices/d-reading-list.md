# D. Reading List

Each part of this book compresses material that has much more written about it. These are the sources worth your time, grouped by the part they extend, with a note on what each adds. The starred entry in each group is the one to read first.

The field moves quickly, and blog posts from model providers and practitioners are often the best current writing on it. Check dates, and prefer sources that show measurements over ones that only state opinions.

## Models as components (Part I)

- ★ **Chip Huyen, *AI Engineering: Building Applications with Foundation Models*** (O'Reilly, 2025). The broadest single book on building with models: evaluation, prompting, retrieval, agents, fine-tuning, inference cost and latency. A good companion to every part of this one.
- **Stephen Wolfram, *What Is ChatGPT Doing … and Why Does It Work?*** (Wolfram Media, 2023). An accessible explanation of next-token prediction and sampling, the mental model behind chapter 1.
- **Ashish Vaswani et al., "Attention Is All You Need"** (NeurIPS 2017). The transformer paper. Not needed to build systems, but worth reading once to know what's inside the component.
- **The Anthropic documentation** (platform.claude.com/docs), especially the prompt engineering guides, prompt caching, structured outputs and token counting pages. The source of truth for the API details in chapters 1–5, and updated as the API changes.
- **Marc Brooker, "Exponential Backoff and Jitter"** (AWS Architecture Blog, 2015). The simulation-driven case for jitter that chapter 5's experiment reproduces.

## Workflows, retrieval and evals (Part II)

- ★ **Anthropic, "Building Effective Agents"** (2024). The workflow patterns of chapter 6 (chaining, routing, parallelization, orchestrator-workers, evaluator-optimizer) and the argument for starting simple before building agents.
- **Christopher Manning, Prabhakar Raghavan and Hinrich Schütze, *Introduction to Information Retrieval*** (Cambridge University Press, 2008; free online). Indexing, ranking and evaluation from first principles: the textbook behind chapter 7.
- **Stephen Robertson and Hugo Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond"** (Foundations and Trends in Information Retrieval, 2009). Where BM25's formula comes from, and why each part is there.
- **Patrick Lewis et al., "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks"** (NeurIPS 2020). The paper that named retrieval-augmented generation.
- **Gordon Cormack, Charles Clarke and Stefan Büttcher, "Reciprocal Rank Fusion Outperforms Condorcet and Individual Rank Learning Methods"** (SIGIR 2009). The origin of chapter 7's `fuse`.
- **Anthropic, "Introducing Contextual Retrieval"** (2024). Prepending context to chunks before indexing, measured.
- **Evan Miller, "Adding Error Bars to Evals: A Statistical Approach to Language Model Evaluations"** (2024). Confidence intervals, paired comparisons and sample sizes for evals, in more depth than chapter 8.
- **Lianmin Zheng et al., "Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena"** (NeurIPS 2023). Position, verbosity and self-preference biases in model judges, measured.
- **Eugene Yan, Bryan Bischof, Charles Frye, Hamel Husain, Jason Liu and Shreya Shankar, "What We Learned from a Year of Building with LLMs"** (2024). Practitioners' lessons on evals, retrieval and operations.
- **Hamel Husain, "Your AI Product Needs Evals"** (2024). A short, practical argument for building evals before anything else.

## Agents (Part III)

- ★ **Anthropic, "Effective Context Engineering for AI Agents"** (2025). Context as a finite resource for agents: the ideas behind chapter 11.
- **Shunyu Yao et al., "ReAct: Synergizing Reasoning and Acting in Language Models"** (ICLR 2023). The interleaved reason-act loop that tool-using agents grew from.
- **John Yang et al., "SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering"** (NeurIPS 2024). Designing tools for models as interfaces in their own right, with measurements: chapter 10's subject.
- **Anthropic, "Writing Effective Tools for Agents — with Agents"** (2025). Tool naming, descriptions, output size and evaluation, from practice.
- **Anthropic, "How We Built Our Multi-Agent Research System"** (2025). When multi-agent designs pay off, what they cost, and how they fail.
- **Nelson Liu et al., "Lost in the Middle: How Language Models Use Long Contexts"** (TACL 2024). Measurements of how position in a long context affects what models use.

## Safety and control (Part IV)

- ★ **Simon Willison's writing on prompt injection** (simonwillison.net), starting with "Prompt Injection Attacks against GPT-3" (2022) and "The Lethal Trifecta for AI Agents" (2025). The clearest ongoing account of the problem chapter 16 is about, and the source of the trifecta framing.
- **Kai Greshake et al., "Not What You've Signed Up For: Compromising Real-World LLM-Integrated Applications with Indirect Prompt Injection"** (AISec 2023). Injection through retrieved and tool-provided content, demonstrated.
- **OWASP, "Top 10 for Large Language Model Applications"**. A checklist of common vulnerability classes, useful for reviews.
- **Jerome Saltzer and Michael Schroeder, "The Protection of Information in Computer Systems"** (Proceedings of the IEEE, 1975). Least privilege, fail-safe defaults and the other design principles chapter 15 applies to agents. Old, short and still right.
- **Norm Hardy, "The Confused Deputy"** (ACM SIGOPS Operating Systems Review, 1988). The classic description of a privileged program tricked into misusing its authority: an injected agent is a confused deputy.

## AI systems in production (Part V)

- ★ **Betsy Beyer et al. (eds.), *Site Reliability Engineering*** (O'Reilly, 2016; free online). Service-level objectives, handling overload, cascading failures and monitoring: the operational foundation under chapters 18–20.
- **Martin Kleppmann, *Designing Data-Intensive Applications*** (O'Reilly, 2017). Queues, durability and the system-design background for making chapter 18's runs durable and scalable.
- **John D. C. Little, "A Proof for the Queuing Formula: L = λW"** (Operations Research, 1961). The law behind chapter 22's capacity estimate.
- **The OpenTelemetry documentation**, including the semantic conventions for generative AI (opentelemetry.io). The standard names chapter 20 uses.
- **Mark Chen et al., "Evaluating Large Language Models Trained on Code"** (2021). Introduced pass@k for code generation.
- **Shunyu Yao et al., "τ-bench: A Benchmark for Tool-Agent-User Interaction in Real-World Domains"** (2024). Introduced pass^k to measure agents' consistency across repeated trials, chapter 21's reliability metric.
- **Carlos Jimenez et al., "SWE-bench: Can Language Models Resolve Real-World GitHub Issues?"** (ICLR 2024). Real repository issues with hidden tests as an agent benchmark: the model for chapter 21's eval tasks.

## The protocol and the platform (appendices B and C)

- ★ **The Model Context Protocol specification and documentation** (modelcontextprotocol.io). Every method, the versioning rules, transports and authorization.
- **The JSON-RPC 2.0 specification** (jsonrpc.org). Two pages that define the message format underneath MCP.
- **The Claude Managed Agents documentation** (platform.claude.com/docs). Agents, environments, sessions, tools, permissions, vaults and budgets, for appendix C.

## Python (appendix A)

- ★ **Luciano Ramalho, *Fluent Python*** (2nd ed., O'Reilly, 2022). Concurrency, `asyncio`, type hints and the data model, in depth.
- **Harry Percival and Bob Gregory, *Architecture Patterns with Python*** (O'Reilly, 2020; free online). Dependency inversion, ports and adapters, and testing with fakes: the style behind `tern`'s protocols and test doubles.
- **Brett Slatkin, *Effective Python*** (3rd ed., Addison-Wesley). Short, specific items of professional practice, many of which A.1–A.6 compress.
- **Micha Gorelick and Ian Ozsvald, *High Performance Python*** (2nd ed., O'Reilly, 2020). Profiling, data structures, NumPy, compiling and parallelism, in depth: the long version of A.8 and A.9.
- **The *Python Packaging User Guide*** (packaging.python.org) and the **uv documentation** (docs.astral.sh/uv). Project layout, `pyproject.toml`, building and publishing (A.10).
- **The Hypothesis documentation** (hypothesis.readthedocs.io), especially the articles on choosing properties. Property-based testing beyond A.10's example.
- **The Python documentation** (docs.python.org), especially "Coroutines and Tasks" in the `asyncio` docs, the `typing` module, and the PEPs behind 3.14's features: PEP 649 (deferred annotations), PEP 750 (template strings) and PEP 779 (free-threaded Python).
