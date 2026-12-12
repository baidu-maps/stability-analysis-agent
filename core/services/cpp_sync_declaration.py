"""Plan standard ``std::mutex`` member + ``#include <mutex>`` edits from analysis text.

Only binds a new lock when the model shows an explicit two-line declaration block
and the anchor member already exists uniquely in a reachable header. Does not
write files or invent members from prose alone.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


class UnboundSyncDeclaration(ValueError):
    """Functions use a new lock name, but the declaration block could not be bound."""


_MUTEX_TYPES = ("std::mutex", "std::recursive_mutex", "std::timed_mutex", "std::recursive_timed_mutex")
_DECL_LINE = re.compile(
    r"^\s*(?:mutable\s+)?(?P<type>std::(?:recursive_)?(?:timed_)?mutex)\s+"
    r"(?P<name>m_\w*(?:Mutex|Lock))\s*;\s*$"
)
# 简单模板可走完整类型前缀；嵌套模板（如 unordered_map<K, shared_ptr<T>>）用宽松回退。
_ANCHOR_LINE = re.compile(
    r"^\s*(?P<head>(?:[\w:]+(?:\s*<[^;{}>]*>)?\s+)+)(?P<name>m_\w+)\s*;\s*$"
)
_ANCHOR_LINE_LOOSE = re.compile(r"^\s*(?P<head>.+?)\s+(?P<name>m_\w+)\s*;\s*$")
_FENCE = re.compile(r"```(?:cpp|c\+\+|cc|cxx)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_INCLUDE_MUTEX = re.compile(r'^\s*#\s*include\s*[<"]mutex[>"]\s*$', re.MULTILINE)


def _match_member_decl_line(line: str):
    """匹配成员声明行；优先严格模板，失败时回退以支持嵌套 ``<>``。"""
    text = str(line or "").rstrip()
    if not text or text.lstrip().startswith(("#", "//", "*", "{", "}")):
        return None
    matched = _ANCHOR_LINE.match(text)
    if matched:
        return matched
    matched = _ANCHOR_LINE_LOOSE.match(text)
    if not matched:
        return None
    head = matched.group("head")
    # 宽松回退仅接受看起来像类型声明的行，避免误吃赋值/调用语句。
    if "(" in head or "=" in head:
        return None
    if not re.search(r"[\w:>\]]$", head.rstrip()):
        return None
    return matched


def plan_standard_mutex_edits(
    analysis_text: str,
    functions: Sequence[Dict[str, Any]],
    code_context: Optional[Dict[str, Any]],
    code_roots: Sequence[str],
) -> List[Dict[str, Any]]:
    """Return ``member_declaration`` / ``include_directive`` edits for bound locks.

    Raises ``UnboundSyncDeclaration`` when function replacements introduce a new
    ``m_*Mutex`` / ``m_*Lock`` that no bound declaration can authorize.
    """
    roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root or "").strip()]
    used = _mutex_names_in_functions(functions)
    proposals = _declaration_proposals(analysis_text)
    if not used and not proposals:
        return []

    headers = _candidate_headers(functions, code_context, roots)
    edits: List[Dict[str, Any]] = []
    authorized: Set[str] = set()
    for proposal in proposals:
        edit = _bind_proposal(proposal, headers, roots)
        if edit is None:
            continue
        authorized.add(str(edit["sync_member"]))
        member_edit = {
            "file": edit["file"],
            "edit_type": "member_declaration",
            "old_text": edit["old_text"],
            "new_text": edit["new_text"],
            "reason": edit["reason"],
        }
        edits.append(member_edit)
        include_edit = _include_edit_for(Path(edit["file"]), edit["type_name"])
        if include_edit is not None:
            edits.append(include_edit)

    unbound = sorted(name for name in used if name not in authorized and not _already_declared(name, headers))
    if unbound:
        raise UnboundSyncDeclaration(
            "函数补丁引用了新锁成员 {}，但未能绑定到可验证的类声明".format(", ".join(unbound))
        )
    return _dedupe(edits)


def _mutex_names_in_functions(functions: Sequence[Dict[str, Any]]) -> Set[str]:
    names: Set[str] = set()
    for edit in functions:
        if not isinstance(edit, dict):
            continue
        if str(edit.get("edit_type") or "function_replacement") not in ("", "function_replacement"):
            continue
        body = str(edit.get("replacement_code") or "")
        names.update(re.findall(r"\b(m_\w*(?:Mutex|Lock))\b", body))
    return names


def _declaration_proposals(analysis_text: str) -> List[Dict[str, str]]:
    found: List[Dict[str, str]] = []
    seen: Set[str] = set()
    for block in _FENCE.findall(str(analysis_text or "")):
        lines = [line.rstrip() for line in block.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            matched = _DECL_LINE.match(line)
            if not matched:
                continue
            lock_name = matched.group("name")
            lock_type = matched.group("type")
            if lock_type not in _MUTEX_TYPES or lock_name in seen:
                continue
            anchor = ""
            for previous in reversed(lines[:index]):
                am = _match_member_decl_line(previous)
                if am and am.group("name") != lock_name:
                    anchor = am.group("name")
                    break
            if not anchor:
                continue
            seen.add(lock_name)
            found.append(
                {
                    "anchor": anchor,
                    "name": lock_name,
                    "type_name": lock_type,
                    "mutable": "mutable" in line.split(lock_type, 1)[0],
                    "line": line.strip(),
                }
            )
    return found


def _candidate_headers(
    functions: Sequence[Dict[str, Any]],
    code_context: Optional[Dict[str, Any]],
    roots: Sequence[str],
) -> List[Path]:
    paths: List[Path] = []
    for edit in functions:
        if not isinstance(edit, dict):
            continue
        raw = str(edit.get("file") or "").strip()
        if not raw:
            continue
        path = Path(raw)
        if path.suffix.lower() in {".h", ".hh", ".hpp", ".hxx", ".h++"} and path.is_file():
            paths.append(path.resolve())
        elif path.suffix.lower() in {".c", ".cc", ".cpp", ".cxx", ".mm"} and path.is_file():
            sibling = path.with_suffix(".h")
            if sibling.is_file():
                paths.append(sibling.resolve())
            for alt in (path.with_suffix(".hpp"), path.with_suffix(".hh")):
                if alt.is_file():
                    paths.append(alt.resolve())
    if isinstance(code_context, dict):
        for key in ("file", "definition_file", "path", "source_file"):
            for value in _walk_strings(code_context, key):
                path = Path(value)
                if path.suffix.lower() in {".h", ".hh", ".hpp", ".hxx", ".h++"} and path.is_file():
                    paths.append(path.resolve())
    unique: List[Path] = []
    seen: Set[str] = set()
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        if roots and not _within_roots(path, roots):
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _walk_strings(node: Any, key: str) -> Iterable[str]:
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            yield value.strip()
        for child in node.values():
            yield from _walk_strings(child, key)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_strings(item, key)


def _within_roots(path: Path, roots: Sequence[str]) -> bool:
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(Path(root).resolve())
            return True
        except ValueError:
            continue
    return False


def _bind_proposal(
    proposal: Dict[str, str],
    headers: Sequence[Path],
    roots: Sequence[str],
) -> Optional[Dict[str, str]]:
    anchor = proposal["anchor"]
    lock_name = proposal["name"]
    matches: List[Tuple[Path, str, str]] = []
    for header in headers:
        try:
            text = header.read_text(encoding="utf-8")
        except OSError:
            continue
        if re.search(rf"\b{re.escape(lock_name)}\b", text):
            # Already present: no member edit needed for this header.
            continue
        occurrences = [
            line.rstrip()
            for line in text.splitlines()
            if re.search(rf"\b{re.escape(anchor)}\b", line) and line.rstrip().endswith(";")
        ]
        if len(occurrences) != 1:
            continue
        # Require the anchor to look like a member declaration, not a random statement.
        # 嵌套模板成员（unordered_map<K, shared_ptr<T>>）必须走宽松匹配。
        if not _match_member_decl_line(occurrences[0]):
            continue
        indent = re.match(r"^(\s*)", occurrences[0]).group(1) if occurrences[0] else "    "
        mutable = "mutable " if proposal.get("mutable") in (True, "True", "true") else ""
        # Prefer model spacing after stripping leading whitespace from the fence line.
        decl = f"{indent}{mutable}{proposal['type_name']} {lock_name};"
        matches.append((header, occurrences[0], decl))
    if len(matches) != 1:
        return None
    header, old_text, new_decl = matches[0]
    if roots and not _within_roots(header, roots):
        return None
    return {
        "file": str(header),
        "old_text": old_text,
        "new_text": old_text + "\n" + new_decl,
        "reason": f"新增同步成员 {lock_name}，插在 {anchor} 之后",
        "sync_member": lock_name,
        "type_name": proposal["type_name"],
    }


def _include_edit_for(header: Path, type_name: str) -> Optional[Dict[str, Any]]:
    if not type_name.startswith("std::"):
        return None
    try:
        text = header.read_text(encoding="utf-8")
    except OSError:
        return None
    if _INCLUDE_MUTEX.search(text):
        # Present somewhere in the file (including under #if) — do not add another.
        return None
    return {
        "file": str(header),
        "edit_type": "include_directive",
        "include": "#include <mutex>",
        "reason": "补充 <mutex> 头文件依赖",
    }


def _already_declared(name: str, headers: Sequence[Path]) -> bool:
    for header in headers:
        try:
            text = header.read_text(encoding="utf-8")
        except OSError:
            continue
        if re.search(rf"\b{re.escape(name)}\b", text):
            return True
    return False


def _dedupe(edits: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, str]] = set()
    for edit in edits:
        key = (
            str(edit.get("edit_type") or ""),
            str(edit.get("file") or ""),
            str(edit.get("include") or edit.get("new_text") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(edit))
    return out
