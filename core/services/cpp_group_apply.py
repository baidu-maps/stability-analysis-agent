"""All-or-nothing helpers for repair plans that introduce sync members."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Set


_NOOP_MARKERS = (
    "已存在，无需修改",
    "old_text 与 new_text 相同，无需修改",
    "与原函数等价",
)


def is_sync_member_group(introduced_members: Sequence[str]) -> bool:
    """True when the plan adds at least one ``m_*Mutex`` / ``m_*Lock`` declaration."""
    for name in introduced_members:
        text = str(name or "")
        if text.endswith("Mutex") or text.endswith("Lock"):
            return True
    return False


def order_declaration_edits_first(edits: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Apply includes, then member declarations, then the rest (functions etc.)."""
    includes: List[Dict[str, Any]] = []
    members: List[Dict[str, Any]] = []
    rest: List[Dict[str, Any]] = []
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        edit_type = str(edit.get("edit_type") or "")
        if edit_type == "include_directive":
            includes.append(edit)
        elif edit_type == "member_declaration":
            members.append(edit)
        else:
            rest.append(edit)
    return includes + members + rest


def _simple_function_name(signature: str) -> str:
    text = str(signature or "")
    match = re.search(r"([A-Za-z_]\w*)\s*\(", text)
    if match:
        return match.group(1)
    match = re.search(r"::([A-Za-z_]\w*)\s*(?:\{|$)", text)
    return match.group(1) if match else ""


def is_noop_skip(record: Dict[str, Any], applied: Sequence[Dict[str, Any]] = ()) -> bool:
    """Skips that leave the tree unchanged and must not trigger group rollback."""
    if not isinstance(record, dict):
        return False
    if str(record.get("status") or "") == "applied":
        return False
    error = str(record.get("error") or "")
    if any(marker in error for marker in _NOOP_MARKERS):
        return True
    # Duplicate function edits (e.g. one-liner signature vs clean signature): if the
    # same simple name already applied, a later skip must not unwind the group.
    edit_type = str(record.get("edit_type") or "function_replacement")
    if edit_type in ("", "function_replacement"):
        name = _simple_function_name(str(record.get("function_signature") or ""))
        if name:
            for item in applied:
                if not isinstance(item, dict) or item.get("status") != "applied":
                    continue
                other_type = str(item.get("edit_type") or "function_replacement")
                if other_type not in ("", "function_replacement"):
                    continue
                if _simple_function_name(str(item.get("function_signature") or "")) == name:
                    return True
    return False


def members_introduced_by_text(old_text: str, new_text: str) -> Set[str]:
    old_names = set(re.findall(r"\bm_\w+\b", str(old_text or "")))
    new_names = set(re.findall(r"\bm_\w+\b", str(new_text or "")))
    return new_names - old_names


def hard_group_failures(applied: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Failures that should unwind a sync-member group."""
    failures: List[Dict[str, Any]] = []
    for item in applied:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "") == "applied":
            continue
        if is_noop_skip(item, applied):
            continue
        edit_type = str(item.get("edit_type") or "function_replacement")
        # Declaration-level misses are always hard; function misses are hard only when
        # no function body that references a new lock was applied successfully.
        if edit_type in {"include_directive", "member_declaration"}:
            failures.append(item)
            continue
        failures.append(item)
    if not failures:
        return []
    sync_fn_applied = any(
        isinstance(item, dict)
        and item.get("status") == "applied"
        and str(item.get("edit_type") or "function_replacement") in ("", "function_replacement")
        and re.search(r"\bm_\w*(?:Mutex|Lock)\b", str(item.get("replaced_preview") or ""))
        for item in applied
    )
    decl_applied = any(
        isinstance(item, dict)
        and item.get("status") == "applied"
        and str(item.get("edit_type") or "") in {"include_directive", "member_declaration"}
        for item in applied
    )
    hard: List[Dict[str, Any]] = []
    for item in failures:
        edit_type = str(item.get("edit_type") or "function_replacement")
        if edit_type in {"include_directive", "member_declaration"}:
            hard.append(item)
        elif decl_applied and not sync_fn_applied:
            hard.append(item)
        elif not decl_applied:
            # Member never landed; keep reporting the function failure.
            hard.append(item)
        # else: declaration + at least one locked function applied → tolerate
        # remaining function skips (duplicates / unrelated no-ops).
    return hard


def sync_group_failure_message(applied: Sequence[Dict[str, Any]]) -> str:
    failures = hard_group_failures(applied)
    if not failures:
        return "同步成员补丁组未完整落盘，已回滚"
    first = failures[0]
    return "同步成员补丁组未完整落盘，已回滚: " + str(
        first.get("error") or first.get("status") or "failed"
    )
