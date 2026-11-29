# Designing AI Systems from First Principles in Python

The book's landing page is [`src/README.md`](src/README.md); the plan is in [`PLAN.md`](PLAN.md).

```text
src/          book source (SUMMARY.md, tutorials/, appendices/, diagrams/*.svg)
diagrams/     diagram sources (*.json) and editable *.excalidraw exports
tools/        diagrams.py renders diagrams/*.json -> src/diagrams/*.svg + *.excalidraw
```

```console
$ mdbook serve --open                 # read the book
$ python3 tools/diagrams.py           # re-render diagrams after editing diagrams/*.json
```
