"""知识域确定性修复配方（fix recipe）。

命中某个 crash-pattern 的 ``*.fix.json`` 配方后，直接产出精确的 ``old_text→new_text``
edit，不依赖大模型自行推理补丁。配方只做"精确文本替换"（edit_type=member_declaration），
且必须在候选源文件里能精确定位 ``old_text`` 才会产出，避免误改。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.knowledge_plane.api import resolve_pack_dirs


def _load_recipes(pack_dirs: Sequence[Path]) -> List[Dict[str, Any]]:
    """加载 pack 目录下全部 ``*.fix.json`` 配方。"""
    recipes: List[Dict[str, Any]] = []
    for d in pack_dirs:
        try:
            files = list(Path(d).rglob("*.fix.json"))
        except OSError:
            continue
        for fp in files:
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and (
                isinstance(data.get("edits"), list) or isinstance(data.get("variants"), list)
            ):
                recipes.append(data)
    return recipes


def _recipe_variants(recipe: Dict[str, Any]) -> List[List[Dict[str, Any]]]:
    """配方的候选改法列表。``variants`` 按分支各备一组 edits；旧格式 ``edits`` 视为单组。"""
    variants: List[List[Dict[str, Any]]] = []
    for variant in recipe.get("variants") or []:
        edits = variant.get("edits") if isinstance(variant, dict) else None
        if isinstance(edits, list) and edits:
            variants.append([e for e in edits if isinstance(e, dict)])
    if isinstance(recipe.get("edits"), list) and recipe["edits"]:
        variants.append([e for e in recipe["edits"] if isinstance(e, dict)])
    return variants


def _find_target_file(
    suffix: str,
    old: str,
    files: Sequence[str],
    search_roots: Sequence[str],
) -> Optional[str]:
    """按 ``root/suffix`` 优先定位含 ``old`` 的文件，再回落到候选绝对路径。

    优先 ``search_roots``（本次 ``code_roots``），避免 crash-replay / 旧 worktree
    残留绝对路径抢走落盘目标，导致「目标文件不在 code_root 范围内」。
    配方要改的文件常不在崩溃帧上；候选列表与根目录都只做精确匹配，不遍历仓库。
    """
    file_basename = suffix.rsplit("/", 1)[-1]
    for root in search_roots:
        candidate = Path(str(root)) / suffix
        try:
            if candidate.is_file() and old in candidate.read_text(encoding="utf-8", errors="ignore"):
                return str(candidate.resolve())
        except OSError:
            continue
    root_resolved = []
    for root in search_roots:
        try:
            root_resolved.append(Path(str(root)).resolve())
        except OSError:
            continue

    def _under_roots(path: Path) -> bool:
        """候选路径是否落在本次 code_roots 下。"""
        if not root_resolved:
            return True
        try:
            resolved = path.resolve()
        except OSError:
            return False
        for root in root_resolved:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    for f in files:
        nf = f.replace("\\", "/")
        if not nf.endswith(suffix) and not nf.endswith(file_basename):
            continue
        try:
            path = Path(f)
            if not _under_roots(path):
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if old in content:
            return str(path.resolve())
    return None


def collect_recipe_edits(
    trigger_text: str,
    candidate_files: Sequence[str],
    pack_dirs: Optional[Sequence[str]] = None,
    search_roots: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """返回命中配方、且能在候选文件中精确定位 old_text 的 member_declaration edits。

    - ``trigger_text``：路由文本（分析文本 + 候选文件路径），用于 match.require_all /
      match.require_any。
    - ``candidate_files``：本次代码上下文里的真实源文件绝对路径列表（仅回落，且须在 roots 下）。
    - ``search_roots``：代码根目录；优先按 ``root/file_suffix`` 精确定位落盘目标。
    - 配方可声明多组 ``variants``（不同分支的原文不同），取第一组**全部** edit 都能
      精确定位的变体；任一组都不能完整定位时跳过，不做部分落盘。
    - 配方 ``fixed_in`` 里的提交已包含在当前检出时，说明上游已修，直接跳过。
    - 配方声明 ``exclusive: true`` 时，产出的 edit 带 ``exclusive`` 标记，
      调用方应只落盘配方 edit，丢弃大模型自行推理的其它改动。
    """
    from core.knowledge_plane.api import upstream_fixed_commits

    text = str(trigger_text or "")
    files = [str(f) for f in (candidate_files or []) if str(f).strip()]
    roots = [str(r) for r in (search_roots or []) if str(r).strip()]
    if not text or not (files or roots):
        return []
    try:
        dirs = resolve_pack_dirs(pack_dirs)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for recipe in _load_recipes(dirs):
        match = recipe.get("match") or {}
        require_all = match.get("require_all") or []
        if require_all and not all(str(tok) in text for tok in require_all):
            continue
        require_any = match.get("require_any") or []
        if require_any and not any(str(tok) in text for tok in require_any):
            continue
        if roots and upstream_fixed_commits(recipe, roots):
            continue
        exclusive = bool(recipe.get("exclusive"))
        for edits in _recipe_variants(recipe):
            located: List[Dict[str, Any]] = []
            for edit in edits:
                suffix = str(edit.get("file_suffix") or "").strip().replace("\\", "/")
                old = str(edit.get("old_text") or "")
                new = str(edit.get("new_text") or "")
                if not suffix or not old or not new or old == new:
                    located = []
                    break
                target = _find_target_file(suffix, old, files, roots)
                if not target:
                    located = []
                    break
                located.append({
                    "file": target,
                    "edit_type": "member_declaration",
                    "old_text": old,
                    "new_text": new,
                    "reason": str(edit.get("reason") or "knowledge fix recipe"),
                    "source": "knowledge_fix_recipe",
                })
            if not located:
                continue
            for item in located:
                key = f"{item['file']}::{item['old_text']}"
                if key in seen:
                    continue
                seen.add(key)
                if exclusive:
                    item["exclusive"] = True
                out.append(item)
            break
    return out
