# CyberMind Community

An early, open-source extract of CyberMind's local-first workflow and knowledge processing components. It runs offline using the Python standard library and does not execute task commands or contact AI services.

## Features
- Persistent dependency-aware task graph, explicit task state transitions and interrupted-task recovery.
- Explainable research prioritization, local history and digest checks.
- Static role contracts and handoff validation.
- Bounded offline TXT, Markdown, HTML, DOCX and EPUB text extraction.
- SQLite storage and reusable bounded record validation helpers.

## Quick start
Python 3.11 or newer. No third-party dependencies required for these modules.

```python
from cm_task_graph import create_graph, ready_tasks
from cm_library_formats import extract

graph = create_graph([{"task_id": "review", "title": "Review local notes"}], db_path="community.db")
print(ready_tasks(graph["graph_id"], db_path="community.db"))
print(extract(b"Example note", ".txt"))
```

Run the included tests with `python -m unittest discover -v` from the repository root.

## Scope and provenance
This is a small selected community edition, not the complete CyberMind application. The original's cognitive-plan integration, runtime execution, private history and configuration are not included. The modules are packaged as standalone Python files with adjusted imports. The private cognitive-plan adapter was removed; its three integration tests are likewise excluded. Local database digests and checks are not independently authenticated proofs. Use only owner-controlled local data.

## Contributing
Suggestions, reproducible bug reports, documentation, performance measurements and tests are welcome. Keep all examples synthetic, never include secrets or private data, and do not introduce network or command execution features. See CONTRIBUTING.md.

MIT license. This early project does not claim established external adoption or production readiness.
