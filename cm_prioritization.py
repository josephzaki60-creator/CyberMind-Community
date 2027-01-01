"""Explainable, deterministic task prioritization with local immutable history.

This module ranks supplied task proposals only. It does not execute tasks,
validate claims, alter permissions, or expand research scope.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from cm_db import connect

VERSION = "adaptive-prioritization/1.0"
DEFAULT_WEIGHTS = {"priority": 25, "evidence_gap": 20, "quality_gap": 15, "blocked_age": 10, "stagnation": 15, "retry_penalty": 10, "freshness": 10}
_ALLOWED = {"low", "medium", "high", "critical"}

def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _digest(value): return hashlib.sha256(_canonical(value).encode()).hexdigest()
def _norm(value): return " ".join(re.findall(r"[a-z0-9]+", str(value).casefold()))
def _schema(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS adaptive_priority_runs(
      run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, input_sha256 TEXT NOT NULL,
      result_json TEXT NOT NULL, result_sha256 TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS adaptive_priority_events(
      event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
      event TEXT NOT NULL, detail_json TEXT NOT NULL, created_at TEXT NOT NULL);
    """)

def prioritize(tasks: list[dict[str, Any]], *, weights: dict[str, int] | None = None,
               db_path=None, run_id: str | None = None) -> dict[str, Any]:
    if not isinstance(tasks, list) or not tasks or len(tasks) > 500:
        raise ValueError("tasks must be a non-empty list of at most 500 items")
    chosen = dict(DEFAULT_WEIGHTS)
    if weights is not None:
        if not isinstance(weights, dict) or set(weights) - set(DEFAULT_WEIGHTS):
            raise ValueError("weights contain unsupported factors")
        for key, value in weights.items():
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError("weights must be integers from 0 to 100")
            chosen[key] = value
    seen_ids = set(); normalized = {}
    prepared = []
    for index, raw in enumerate(tasks):
        if not isinstance(raw, dict): raise ValueError(f"task {index} must be an object")
        task = dict(raw); tid = str(task.get("id", "")).strip(); title = str(task.get("title", "")).strip()
        if not tid or len(tid) > 100 or tid in seen_ids or not title or len(title) > 500:
            raise ValueError(f"task {index} requires a unique id and title (max 500 chars)")
        seen_ids.add(tid)
        priority = str(task.get("priority", "medium")).lower()
        if priority not in _ALLOWED: raise ValueError(f"invalid priority for task {tid}")
        status = str(task.get("status", "proposed")).lower()
        if status not in {"proposed", "pending", "active", "blocked", "stalled", "completed", "cancelled", "failed"}:
            raise ValueError(f"invalid status for task {tid}")
        age = task.get("age_days", 0); retries = task.get("retry_count", 0); stalled = task.get("no_progress_count", 0)
        if any(type(x) is not int or x < 0 or x > 100000 for x in (age, retries, stalled)):
            raise ValueError(f"age_days, retry_count and no_progress_count must be bounded non-negative integers for {tid}")
        evidence_gap = task.get("evidence_gap", False)
        if type(evidence_gap) is not bool: raise ValueError("evidence_gap must be boolean")
        quality = task.get("quality_score")
        if quality is not None and (type(quality) not in (int, float) or not 0 <= quality <= 100):
            raise ValueError("quality_score must be a number from 0 to 100")
        norm = _norm(title); duplicate_of = normalized.get(norm) if norm else None
        if norm and norm not in normalized: normalized[norm] = tid
        prepared.append((task, tid, title, priority, status, age, retries, stalled, evidence_gap, quality, duplicate_of))
    priority_base = {"low": 25, "medium": 50, "high": 75, "critical": 100}
    scored = []
    for task, tid, title, priority, status, age, retries, stalled, gap, quality, duplicate_of in prepared:
        factors = {
            "priority": priority_base[priority], "evidence_gap": 100 if gap else 0,
            "quality_gap": (100 - quality) if quality is not None else 0,
            "blocked_age": min(100, age * 4) if status in {"blocked", "stalled"} else 0,
            "stagnation": min(100, stalled * 20), "retry_penalty": -min(100, retries * 20),
            "freshness": min(100, age * 2) if status not in {"completed", "cancelled"} else 0,
        }
        denominator = sum(chosen.values()) or 1
        score = round(sum(factors[k] * chosen[k] for k in chosen) / denominator, 2)
        if status in {"completed", "cancelled"}: score = 0.0
        reasons = [f"priority={priority}"]
        if gap: reasons.append("evidence gap flagged")
        if quality is not None: reasons.append(f"reported result quality {quality}/100; low quality increases review priority")
        if status in {"blocked", "stalled"}: reasons.append(f"{age} days in blocked/stalled state" if age else "blocked/stalled state")
        if stalled: reasons.append(f"{stalled} no-progress observations")
        if retries: reasons.append(f"{retries} retries reduce priority")
        if duplicate_of: reasons.append(f"possible duplicate of {duplicate_of}; preserve both tasks")
        scored.append({"id": tid, "title": title, "status": status, "score": score,
                       "factors": factors, "reasons": reasons, "duplicate_of": duplicate_of,
                       "disposition": "review_duplicate_candidate" if duplicate_of else "rank_only"})
    scored.sort(key=lambda x: (-x["score"], x["id"]))
    for i, item in enumerate(scored, 1): item["rank"] = i
    result = {"engine": VERSION, "generated_at": datetime.now(timezone.utc).isoformat(),
              "run_id": run_id or ("apr-" + uuid.uuid4().hex), "weights": chosen,
              "tasks": scored, "policy": {"execution": False, "claim_validation": False,
              "scope_expansion": False, "permission_changes": False,
              "duplicates_are_candidates_only": True, "completed_tasks_rank_last": True,
              "quality_score_is_user_supplied_signal_not_verified_truth": True}}
    result["result_sha256"] = _digest(result)
    raw_input = {"tasks": tasks, "weights": chosen}; now = result["generated_at"]
    with connect(db_path) as c:
        _schema(c)
        c.execute("INSERT INTO adaptive_priority_runs VALUES(?,?,?,?,?)",
                  (result["run_id"], now, _digest(raw_input), _canonical(result), result["result_sha256"]))
        c.execute("INSERT INTO adaptive_priority_events(run_id,event,detail_json,created_at) VALUES(?,?,?,?)",
                  (result["run_id"], "priority_assessment_saved", _canonical({"task_count": len(scored), "result_sha256": result["result_sha256"]}), now))
    return result

def history(*, db_path=None):
    with connect(db_path) as c:
        _schema(c)
        return {"runs": [dict(r) for r in c.execute("SELECT run_id,created_at,input_sha256,result_sha256 FROM adaptive_priority_runs ORDER BY created_at")],
                "events": [dict(r) for r in c.execute("SELECT event_id,run_id,event,detail_json,created_at FROM adaptive_priority_events ORDER BY event_id")]}

def verify(*, db_path=None):
    with connect(db_path) as c:
        _schema(c); rows = [dict(r) for r in c.execute("SELECT run_id,result_json,result_sha256 FROM adaptive_priority_runs ORDER BY created_at")]
    checks = []
    for r in rows:
        payload = json.loads(r["result_json"]); stored = payload.pop("result_sha256", None)
        checks.append({"run_id": r["run_id"], "valid": stored == r["result_sha256"] and _digest(payload) == stored})
    return {"valid": all(x["valid"] for x in checks), "checks": checks}
