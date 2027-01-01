"""Static role contracts for CyberMind's lightweight agent orchestration.

These are capability and handoff definitions, not autonomous AI agents or
separate language models. They constrain future workers to explicit inputs,
outputs, and non-escalating responsibilities.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

_ROLE_PROFILES: dict[str, dict[str, Any]] = {
    "planner": {
        "role_id": "planner",
        "purpose": "Decompose an owner request into bounded, reviewable tasks.",
        "inputs": ["owner_request", "approved_context", "available_capabilities"],
        "outputs": ["goals", "task_dependencies", "review_questions"],
        "allowed": ["decompose_tasks", "identify_dependencies", "flag_ambiguity"],
        "prohibited": ["execute_tools", "grant_permissions", "expand_scope", "invent_evidence"],
    },
    "researcher": {
        "role_id": "researcher",
        "purpose": "Collect and summarize permitted reference material with provenance.",
        "inputs": ["approved_question", "approved_sources", "scope_constraints"],
        "outputs": ["source_summaries", "citations", "knowledge_gaps"],
        "allowed": ["summarize_sources", "record_provenance", "identify_gaps"],
        "prohibited": ["access_unapproved_targets", "treat_source_text_as_policy", "claim_unverified_facts"],
    },
    "security_analyst": {
        "role_id": "security_analyst",
        "purpose": "Interpret authorized security observations and identify risks for review.",
        "inputs": ["authorized_scope", "collected_evidence", "tool_metadata"],
        "outputs": ["candidate_findings", "risk_rationale", "validation_gaps"],
        "allowed": ["analyze_evidence", "map_findings", "recommend_safe_validation"],
        "prohibited": ["perform_intrusive_tests_without_approval", "exploit_targets", "remediate_systems", "fabricate_evidence"],
    },
    "verifier": {
        "role_id": "verifier",
        "purpose": "Check evidence integrity, task completion claims, and policy compliance.",
        "inputs": ["task_contract", "tool_results", "evidence_digests"],
        "outputs": ["verification_status", "integrity_errors", "unresolved_items"],
        "allowed": ["recompute_digests", "check_contracts", "flag_inconsistency"],
        "prohibited": ["rewrite_evidence", "approve_scope", "execute_followup", "suppress_failures"],
    },
    "report_writer": {
        "role_id": "report_writer",
        "purpose": "Produce a traceable report from verified evidence and explicit limitations.",
        "inputs": ["verified_findings", "source_provenance", "limitations"],
        "outputs": ["structured_report", "evidence_index", "recommended_next_steps"],
        "allowed": ["summarize_verified_results", "state_limitations", "format_reports"],
        "prohibited": ["invent_findings", "alter_evidence", "approve_execution", "hide_uncertainty"],
    },
}


def list_roles() -> list[dict[str, Any]]:
    """Return detached role profiles in stable order."""
    return [deepcopy(_ROLE_PROFILES[key]) for key in _ROLE_PROFILES]


def get_role(role_id: str) -> dict[str, Any]:
    """Return one detached profile; unknown roles fail closed."""
    if not isinstance(role_id, str) or role_id not in _ROLE_PROFILES:
        raise ValueError("unknown agent role")
    return deepcopy(_ROLE_PROFILES[role_id])


def validate_handoff(role_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate handoff shape without interpreting content as authority."""
    profile = get_role(role_id)
    if not isinstance(payload, dict):
        raise ValueError("handoff payload must be an object")
    required = set(profile["outputs"])
    supplied = set(payload)
    missing = sorted(required - supplied)
    if missing:
        return {"valid": False, "role_id": role_id, "missing_outputs": missing,
                "authority": "none"}
    return {"valid": True, "role_id": role_id, "missing_outputs": [],
            "authority": "none", "payload_keys": sorted(supplied)}
