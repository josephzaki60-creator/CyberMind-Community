"""Persistent dependency-aware task graphs for lightweight CyberMind workflows.

The graph manages task state only. It never executes commands, grants scope,
creates approvals, or automatically retries interrupted work.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from typing import Any

from cm_db import connect
from cm_roles import get_role

TASK_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
GRAPH_VERSION = "1.0"
TERMINAL = {"completed", "failed", "cancelled"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 100:
        raise ValueError("tasks must contain 1–100 task definitions")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("each task must be an object")
        task_id = task.get("task_id")
        title = task.get("title")
        role_id = task.get("role_id", "planner")
        deps = task.get("depends_on", [])
        description = task.get("description", "")
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id) or task_id in seen:
            raise ValueError("task_id must be unique lowercase id (1–48 chars)")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
            raise ValueError("task title must be 1–160 characters")
        if not isinstance(description, str) or len(description) > 2000:
            raise ValueError("task description must be at most 2000 characters")
        get_role(role_id)  # fail closed on unknown role
        if not isinstance(deps, list) or any(not isinstance(x, str) for x in deps):
            raise ValueError("depends_on must be a list of task ids")
        if len(deps) != len(set(deps)) or task_id in deps:
            raise ValueError("dependencies must be unique and cannot include the task itself")
        seen.add(task_id)
        normalized.append({"task_id": task_id, "title": title.strip(), "role_id": role_id,
                           "description": description, "depends_on": sorted(deps)})
    if any(dep not in seen for task in normalized for dep in task["depends_on"]):
        raise ValueError("dependency references an unknown task")
    # Use CPython's standard DAG validator; unknown dependencies were rejected above.
    try:
        TopologicalSorter({t["task_id"]: t["depends_on"] for t in normalized}).prepare()
    except CycleError as exc:
        raise ValueError("task dependency cycle detected") from exc
    return sorted(normalized, key=lambda x: x["task_id"])


def _digest(tasks: list[dict[str, Any]]) -> str:
    raw = json.dumps({"version": GRAPH_VERSION, "tasks": tasks}, sort_keys=True,
                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _schema_on(conn) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS task_graphs (
        graph_id TEXT PRIMARY KEY, graph_version TEXT NOT NULL,
        graph_digest TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS task_graph_nodes (
        graph_id TEXT NOT NULL REFERENCES task_graphs(graph_id) ON DELETE CASCADE,
        task_id TEXT NOT NULL, title TEXT NOT NULL, role_id TEXT NOT NULL,
        description TEXT NOT NULL, depends_on_json TEXT NOT NULL,
        status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        result_summary TEXT, last_error TEXT, started_at TEXT,
        completed_at TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY(graph_id, task_id)
    );
    CREATE INDEX IF NOT EXISTS idx_task_graph_nodes_status
        ON task_graph_nodes(graph_id, status);
    CREATE TABLE IF NOT EXISTS task_graph_metadata (
        graph_id TEXT PRIMARY KEY REFERENCES task_graphs(graph_id) ON DELETE CASCADE,
        source_plan_id TEXT, source_core_version TEXT
    );
    """)


def _init(db_path=None) -> None:
    with connect(db_path) as conn:
        _schema_on(conn)


def create_graph(tasks: list[dict[str, Any]], *, db_path=None) -> dict[str, Any]:
    normalized = _canonical_tasks(tasks)
    digest = _digest(normalized)
    graph_id = uuid.uuid4().hex
    now = _now()
    _init(db_path)
    with connect(db_path) as conn:
        conn.execute("INSERT INTO task_graphs VALUES(?,?,?,?,?,?)",
                     (graph_id, GRAPH_VERSION, digest, "pending", now, now))
        for task in normalized:
            conn.execute("""INSERT INTO task_graph_nodes
                (graph_id,task_id,title,role_id,description,depends_on_json,status,updated_at)
                VALUES(?,?,?,?,?,?,'pending',?)""",
                (graph_id, task["task_id"], task["title"], task["role_id"],
                 task["description"], json.dumps(task["depends_on"]), now))
        conn.execute("INSERT INTO audit(created_at,event,details) VALUES(?,?,?)",
                     (now, "task_graph.created", f"graph_id={graph_id};tasks={len(normalized)}"))
    return get_graph(graph_id, db_path=db_path)



def _load(conn, graph_id: str):
    graph = conn.execute("SELECT * FROM task_graphs WHERE graph_id=?", (graph_id,)).fetchone()
    if graph is None:
        raise ValueError("task graph not found")
    rows = conn.execute("SELECT * FROM task_graph_nodes WHERE graph_id=? ORDER BY task_id", (graph_id,)).fetchall()
    tasks = [{"task_id": r["task_id"], "title": r["title"], "role_id": r["role_id"],
              "description": r["description"], "depends_on": sorted(json.loads(r["depends_on_json"]))}
             for r in rows]
    if _digest(tasks) != graph["graph_digest"]:
        raise RuntimeError("task graph integrity check failed; refusing state changes")
    return graph, rows, tasks


def _refresh_status(conn, graph_id: str, now: str) -> str:
    states = [r[0] for r in conn.execute("SELECT status FROM task_graph_nodes WHERE graph_id=?", (graph_id,))]
    if states and all(s == "completed" for s in states):
        status = "completed"
    elif any(s == "running" for s in states):
        status = "running"
    elif any(s == "failed" for s in states):
        status = "paused"
    elif any(s == "interrupted" for s in states):
        status = "interrupted"
    elif all(s in TERMINAL for s in states):
        status = "closed"
    else:
        status = "pending"
    conn.execute("UPDATE task_graphs SET status=?,updated_at=? WHERE graph_id=?", (status, now, graph_id))
    return status


def get_graph(graph_id: str, *, db_path=None) -> dict[str, Any]:
    if not isinstance(graph_id, str) or not re.fullmatch(r"[0-9a-f]{32}", graph_id):
        raise ValueError("invalid graph_id")
    with connect(db_path) as conn:
        _schema_on(conn)
        # Schema setup is complete before beginning the read transaction.
        # Header, validated nodes and metadata must represent one SQLite
        # observation; independent later callers still read fresh state.
        conn.execute("BEGIN")
        graph, rows, _ = _load(conn, graph_id)
        metadata = conn.execute("SELECT source_plan_id,source_core_version FROM task_graph_metadata WHERE graph_id=?", (graph_id,)).fetchone()
    return {"graph_id": graph_id, "version": graph["graph_version"], "digest": graph["graph_digest"],
            "source_plan_id": metadata["source_plan_id"] if metadata else None,
            "source_core_version": metadata["source_core_version"] if metadata else None,
            "status": graph["status"], "created_at": graph["created_at"], "updated_at": graph["updated_at"],
            "parallelism": 1, "tasks": [{"task_id": r["task_id"], "title": r["title"],
            "role_id": r["role_id"], "description": r["description"],
            "depends_on": json.loads(r["depends_on_json"]),
            "status": r["status"], "attempts": r["attempts"], "result_summary": r["result_summary"],
            "last_error": r["last_error"]} for r in rows]}


def ready_tasks(graph_id: str, *, db_path=None) -> list[dict[str, Any]]:
    graph = get_graph(graph_id, db_path=db_path)
    states = {t["task_id"]: t["status"] for t in graph["tasks"]}
    return [{"task_id": t["task_id"], "title": t["title"], "role_id": t["role_id"]}
            for t in graph["tasks"] if t["status"] == "pending" and
            all(states[d] == "completed" for d in t["depends_on"])]


def start_task(graph_id: str, task_id: str, *, retry_interrupted: bool = False, db_path=None) -> dict[str, Any]:
    _init(db_path)
    now = _now()
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, rows, _unused_tasks = _load(conn, graph_id)
        by_id = {r["task_id"]: r for r in rows}
        if task_id not in by_id:
            raise ValueError("task not found")
        row = by_id[task_id]
        allowed = row["status"] == "pending" or (row["status"] == "interrupted" and retry_interrupted)
        if not allowed:
            raise PermissionError("task is not startable; interrupted tasks require explicit retry")
        deps = json.loads(row["depends_on_json"])
        if any(by_id[d]["status"] != "completed" for d in deps):
            raise PermissionError("task dependencies are not complete")
        if any(r["status"] == "running" for r in rows):
            raise PermissionError("parallel execution is disabled; another task is running")
        conn.execute("UPDATE task_graph_nodes SET status='running',attempts=attempts+1,started_at=?,updated_at=?,last_error=NULL WHERE graph_id=? AND task_id=?",
                     (now, now, graph_id, task_id))
        _refresh_status(conn, graph_id, now)
        conn.execute("INSERT INTO audit(created_at,event,details) VALUES(?,?,?)",
                     (now, "task_graph.task_started", f"graph_id={graph_id};task_id={task_id}"))
    return get_graph(graph_id, db_path=db_path)


def complete_task(graph_id: str, task_id: str, result_summary: str, *, db_path=None) -> dict[str, Any]:
    if not isinstance(result_summary, str) or len(result_summary) > 2000:
        raise ValueError("result_summary must be a string of at most 2000 characters")
    _init(db_path)
    now = _now()
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _load(conn, graph_id)
        cur = conn.execute("UPDATE task_graph_nodes SET status='completed',result_summary=?,completed_at=?,updated_at=? WHERE graph_id=? AND task_id=? AND status='running'",
                           (result_summary, now, now, graph_id, task_id))
        if cur.rowcount != 1:
            raise PermissionError("only a running task can be completed")
        _refresh_status(conn, graph_id, now)
        conn.execute("INSERT INTO audit(created_at,event,details) VALUES(?,?,?)",
                     (now, "task_graph.task_completed", f"graph_id={graph_id};task_id={task_id}"))
    return get_graph(graph_id, db_path=db_path)


def fail_task(graph_id: str, task_id: str, error: str, *, db_path=None) -> dict[str, Any]:
    if not isinstance(error, str) or not error.strip() or len(error) > 1000:
        raise ValueError("error must be 1–1000 characters")
    _init(db_path)
    now = _now()
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _load(conn, graph_id)
        cur = conn.execute("UPDATE task_graph_nodes SET status='failed',last_error=?,updated_at=? WHERE graph_id=? AND task_id=? AND status='running'",
                           (error, now, graph_id, task_id))
        if cur.rowcount != 1:
            raise PermissionError("only a running task can be failed")
        _refresh_status(conn, graph_id, now)
        conn.execute("INSERT INTO audit(created_at,event,details) VALUES(?,?,?)",
                     (now, "task_graph.task_failed", f"graph_id={graph_id};task_id={task_id}"))
    return get_graph(graph_id, db_path=db_path)


def interrupt_running(graph_id: str, *, db_path=None) -> dict[str, Any]:
    """Mark in-flight work interrupted; never replay it automatically."""
    _init(db_path)
    now = _now()
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _load(conn, graph_id)
        cur = conn.execute("UPDATE task_graph_nodes SET status='interrupted',last_error='process interruption; explicit retry required',updated_at=? WHERE graph_id=? AND status='running'",
                           (now, graph_id))
        _refresh_status(conn, graph_id, now)
        if cur.rowcount:
            conn.execute("INSERT INTO audit(created_at,event,details) VALUES(?,?,?)",
                         (now, "task_graph.interrupted", f"graph_id={graph_id};tasks={cur.rowcount}"))
    return get_graph(graph_id, db_path=db_path)


def interrupt_task(graph_id: str, task_id: str, *, db_path=None) -> dict[str, Any]:
    """Interrupt only the specified running task; preserve explicit retry policy."""
    _init(db_path)
    now = _now()
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _load(conn, graph_id)
        cur = conn.execute("UPDATE task_graph_nodes SET status='interrupted',last_error='review required; explicit retry required',updated_at=? WHERE graph_id=? AND task_id=? AND status='running'", (now, graph_id, task_id))
        if cur.rowcount != 1:
            raise PermissionError('only a running task can be interrupted')
        _refresh_status(conn, graph_id, now)
        conn.execute('INSERT INTO audit(created_at,event,details) VALUES(?,?,?)', (now, 'task_graph.task_interrupted', f'graph_id={graph_id};task_id={task_id}'))
    return get_graph(graph_id, db_path=db_path)
