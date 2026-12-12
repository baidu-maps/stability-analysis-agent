#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 AI 分析文本提取可应用修复代码（edits）的工具。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.actions.tool import BaseTool, ToolDefinition
from core.services.code_fixer import (
    CodeFixer,
    extract_candidate_nodes,
    extract_analysis_file_hint_edits,
    promote_read_file_function_candidates,
    _extract_include_directive_edits,
    _extract_member_declaration_edits,
    _extract_global_declaration_edits,
    _extract_required_function_names_from_analysis,
    _extract_simple_function_name,
    _normalize_code_for_equivalence,
    _ensure_owner_class_methods_in_targets,
    _select_required_targets,
    _contains_placeholder_code,
)


class FixCodeExtractorTool(BaseTool):
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="fix_code_extractor",
            description="从 AI 分析文本中提取结构化修复 edits，并输出覆盖率统计。",
            input_schema={
                "type": "object",
                "properties": {
                    "analysis_text": {"type": "string", "description": "AI 分析文本（通常是 06_ai_gen_res.md 内容）"},
                    "code_context": {"type": "object", "description": "03_code_content_provider.json 对应对象"},
                    "required_targets": {
                        "type": "array",
                        "description": "可选，显式指定目标函数列表 [{file,function_signature}]",
                    },
                    "strict_required": {
                        "type": "boolean",
                        "description": "为 true 时要求 required_targets 全覆盖，否则返回错误",
                        "default": False,
                    },
                },
                "required": ["analysis_text", "code_context"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "fix_plan": {"type": "object"},
                    "candidate_count": {"type": "integer"},
                    "required_target_count": {"type": "integer"},
                    "extracted_count": {"type": "integer"},
                    "missing_required": {"type": "array"},
                    "fix_source": {"type": "string"},
                    "error": {"type": "string"},
                },
            },
            category="provider",
            version="1.0.0",
            risk="read_only",
            side_effect=False,
            idempotent=True,
            requires_approval=False,
            cost_class="medium",
        )

    def validate_input(self, input_data: Dict[str, Any]) -> "tuple[bool, Optional[str]]":
        if "analysis_text" not in input_data:
            return False, "缺少 required 字段: analysis_text"
        if "code_context" not in input_data:
            return False, "缺少 required 字段: code_context"
        return True, None

    @staticmethod
    def _normalize_required_targets(raw_targets: Any) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        if not isinstance(raw_targets, list):
            return out
        for t in raw_targets:
            if not isinstance(t, dict):
                continue
            f = str(t.get("file") or "").strip()
            s = str(t.get("function_signature") or "").strip()
            if f and s:
                out.append({"file": f, "function_signature": s})
        return out

    @staticmethod
    def _resolve_structured_edit_file(file_name: str, code_roots: List[str]) -> str:
        """把 fix_edits 里的相对路径解析到唯一的 code root 文件。"""
        text = str(file_name or "").strip()
        if not text or Path(text).is_absolute():
            return text
        matches = [
            (Path(root) / text)
            for root in code_roots
            if str(root or "").strip() and (Path(root) / text).is_file()
        ]
        if len(matches) == 1:
            return str(matches[0].resolve())
        return text

    @staticmethod
    def _scan_structured_fix_edits(
        analysis_text: str,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
        """扫描 ```json 围栏里的权威 fix_edits（机器可读修复通道）。

        缺 file/replacement_code 的条目丢弃。含截断占位的条目不进入 edits，
        但带回调用方，记入 missing_required。
        """
        kept: List[Dict[str, str]] = []
        dropped: List[Dict[str, str]] = []
        markers = ("省略", "其他逻辑保持不变", "// ...", "/* ...")
        for match in re.finditer(r"```json\s*(.*?)```", analysis_text, re.DOTALL | re.IGNORECASE):
            block = match.group(1).strip()
            if '"fix_edits"' not in block:
                continue
            try:
                payload = json.loads(block)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            fix_edits = payload.get("fix_edits")
            if not isinstance(fix_edits, list):
                continue
            for entry in fix_edits:
                if not isinstance(entry, dict):
                    continue
                file_name = str(entry.get("file") or "").strip()
                replacement = str(entry.get("replacement_code") or "").strip()
                signature = str(entry.get("function_signature") or "").strip()
                if not file_name or not replacement:
                    continue
                if any(m in replacement for m in markers) or _contains_placeholder_code(replacement):
                    if signature:
                        dropped.append(
                            {
                                "file": file_name,
                                "function_signature": signature,
                                "reason": "replacement 含省略占位，已拒绝提取",
                            }
                        )
                    continue
                kept.append(
                    {
                        "file": file_name,
                        "function_signature": signature,
                        "replacement_code": replacement,
                        "reason": "structured_fix_edits",
                    }
                )
        return kept, dropped

    @staticmethod
    def _merge_dropped_required(
        missing: List[Dict[str, str]],
        dropped: List[Dict[str, str]],
        edits: List[Any],
    ) -> List[Dict[str, str]]:
        """把被占位规则丢掉、且没有成功提取的 fix_edits 记入缺失项。"""
        merged = [item for item in missing if isinstance(item, dict)]
        extracted_names = {
            _extract_simple_function_name(str(edit.get("function_signature") or ""))
            for edit in edits
            if isinstance(edit, dict)
        }
        for item in dropped:
            name = _extract_simple_function_name(str(item.get("function_signature") or ""))
            if name and name in extracted_names:
                continue
            same = any(
                str(existing.get("file") or "") == str(item.get("file") or "")
                and str(existing.get("function_signature") or "") == str(item.get("function_signature") or "")
                for existing in merged
            )
            if not same:
                merged.append(item)
        return merged

    def execute(self, input_data: Dict[str, Any]) -> Dict[str, Any]:
        analysis_text = str(input_data.get("analysis_text") or "").strip()
        code_context = input_data.get("code_context") or {}
        strict_required = bool(input_data.get("strict_required", False))
        if not analysis_text:
            return {"success": False, "error": "analysis_text 为空"}
        if not isinstance(code_context, dict):
            return {"success": False, "error": "code_context 必须为 object"}

        code_roots = [
            str(p) for p in (input_data.get("code_roots") or []) if str(p or "").strip()
        ]
        # 必改点名但图节点缺失时（常见于写路径仅进了提示词完整签名、未进 graph.nodes），
        # 按 code_roots 定位定义并补候选，否则 required_targets 会静默缩成只剩读侧。
        promote_read_file_function_candidates(
            code_context,
            analysis_text=analysis_text,
            context_session=(
                input_data.get("context_session")
                if isinstance(input_data.get("context_session"), dict)
                else None
            ),
            code_roots=code_roots,
        )
        candidate_nodes = extract_candidate_nodes(code_context)
        if not candidate_nodes:
            return {"success": False, "error": "code_context 未提供可替换函数候选", "candidate_count": 0}

        explicit_targets = self._normalize_required_targets(input_data.get("required_targets"))
        if explicit_targets:
            required_targets = explicit_targets
        else:
            required_names = _extract_required_function_names_from_analysis(analysis_text)
            required_targets = _select_required_targets(candidate_nodes, required_names)
            required_targets = _ensure_owner_class_methods_in_targets(
                code_context, required_names, required_targets
            )
        fixer = CodeFixer(llm_adapter=None)
        # 机器可读通道优先：先解析 ```json {"fix_edits": [...]} ```，作为权威修复来源。
        structured_edits, dropped_structured = self._scan_structured_fix_edits(analysis_text)
        for edit in structured_edits:
            edit["file"] = self._resolve_structured_edit_file(str(edit.get("file") or ""), code_roots)
        # 带文件提示的代码围栏：头文件内联默认虚函数不在 04b 候选里时，靠它精确定位。
        hinted_edits = extract_analysis_file_hint_edits(
            analysis_text,
            candidate_nodes=candidate_nodes,
            code_roots=code_roots,
        )
        text_fix_plan = fixer._try_extract_fix_plan_from_analysis(
            analysis_text=analysis_text,
            candidate_nodes=candidate_nodes,
            required_targets=required_targets,
            code_roots=code_roots,
        )
        text_edits = (
            text_fix_plan.get("edits")
            if isinstance(text_fix_plan, dict) and isinstance(text_fix_plan.get("edits"), list)
            else []
        )
        primary_edits: List[Dict[str, Any]] = []
        seen_keys: set = set()

        def _append_edit(edit: Any) -> bool:
            """按 (file, signature) 去重后加入 primary。"""
            if not isinstance(edit, dict):
                return False
            key = (str(edit.get("file") or ""), str(edit.get("function_signature") or ""))
            if key in seen_keys:
                return False
            seen_keys.add(key)
            primary_edits.append(edit)
            return True

        for edit in structured_edits:
            _append_edit(edit)
        hinted_added = 0
        for edit in hinted_edits:
            if _append_edit(edit):
                hinted_added += 1
        hinted_names = {
            _extract_simple_function_name(str(e.get("function_signature") or ""))
            for e in hinted_edits
            if str(e.get("function_signature") or "").strip()
        }
        hinted_files_by_name: Dict[str, set] = {}
        for edit in hinted_edits:
            name = _extract_simple_function_name(str(edit.get("function_signature") or ""))
            if name:
                hinted_files_by_name.setdefault(name, set()).add(str(edit.get("file") or ""))
        hinted_replacement_texts = {
            _normalize_code_for_equivalence(str(edit.get("replacement_code") or ""))
            for edit in hinted_edits
        }
        text_added = 0
        for edit in text_edits:
            if not isinstance(edit, dict):
                continue
            name = _extract_simple_function_name(str(edit.get("function_signature") or ""))
            file_path = str(edit.get("file") or "")
            if name in hinted_names and file_path not in hinted_files_by_name.get(name, set()):
                # 同一段头文件代码块被误分配给同名 .cpp 目标时跳过；
                # 若模型另给了不同的 .cpp 代码块，仍保留。
                replacement_norm = _normalize_code_for_equivalence(
                    str(edit.get("replacement_code") or "")
                )
                if replacement_norm in hinted_replacement_texts:
                    continue
            if _append_edit(edit):
                text_added += 1
        if primary_edits:
            summary = (
                str(text_fix_plan.get("summary", ""))
                if isinstance(text_fix_plan, dict)
                else ""
            )
            default_summary = (
                "structured_fix_edits"
                if structured_edits and not hinted_added and not text_added
                else "analysis_file_hint"
            )
            fix_plan: Any = {
                "summary": summary or default_summary,
                "edits": primary_edits,
            }
            if structured_edits and (hinted_added or text_added):
                fix_source = "mixed"
            elif structured_edits:
                fix_source = "structured"
            elif hinted_added:
                fix_source = "analysis_file_hint" if not text_added else "mixed"
            else:
                fix_source = "text"
        else:
            fix_plan = text_fix_plan
            fix_source = "text"
        # 声明级/头文件级的 edit（include、成员/全局限定符）不依赖函数体，
        # 先于函数 fix_plan 的空判断计算，使“只有声明级改动”的分析也能成功。
        extra_edits = _extract_include_directive_edits(analysis_text, code_context)
        extra_edits.extend(_extract_member_declaration_edits(analysis_text, code_context))
        extra_edits.extend(_extract_global_declaration_edits(analysis_text, code_context))
        # 知识域确定性修复配方：命中即产出精确 old_text→new_text 的声明级 edit，
        # 不依赖大模型自行推理；候选文件里无法精确定位 old_text 时自动跳过。
        exclusive_recipe_edits: List[Dict[str, Any]] = []
        try:
            from core.knowledge_plane.fix_recipe import collect_recipe_edits as _collect_recipe
            from core.services.code_fixer import _collect_code_context_source_files as _cc_files
            recipe_files = [str(p) for p in _cc_files(code_context)]
            recipe_edits = _collect_recipe(
                trigger_text="\n".join([analysis_text, "\n".join(recipe_files)]),
                candidate_files=recipe_files,
                search_roots=[str(r) for r in (input_data.get("code_roots") or []) if r],
            )
            extra_edits.extend(recipe_edits)
            exclusive_recipe_edits = [e for e in recipe_edits if e.get("exclusive")]
        except Exception as _recipe_exc:
            pass

        # 配方声明 exclusive 时，根因与改法已由人工确认：只落盘配方 edit，
        # 不再混入大模型针对其它调用方推理出的补丁。
        if exclusive_recipe_edits:
            fix_plan = {
                "summary": "knowledge fix recipe (exclusive)",
                "edits": [],
            }
            extra_edits = list(exclusive_recipe_edits)
            fix_source = "knowledge_recipe"
            dropped_structured = []

        # 标准 std::mutex 成员（含 mutable）+ #include <mutex>：
        # 旧的同类型前置校验会漏掉「头文件里尚无 mutex」的新增场景。
        if fix_source != "knowledge_recipe":
            try:
                from core.services.cpp_sync_declaration import (
                    UnboundSyncDeclaration,
                    plan_standard_mutex_edits,
                )

                primary = (
                    list(fix_plan.get("edits") or [])
                    if isinstance(fix_plan, dict)
                    else []
                )
                sync_edits = plan_standard_mutex_edits(
                    analysis_text,
                    [e for e in primary + list(extra_edits) if isinstance(e, dict)],
                    code_context,
                    [str(r) for r in (input_data.get("code_roots") or []) if r],
                )
                extra_edits.extend(sync_edits)
            except UnboundSyncDeclaration as unbound_exc:
                return {
                    "success": False,
                    "error": str(unbound_exc),
                    "candidate_count": len(candidate_nodes),
                    "required_target_count": len(required_targets),
                    "extracted_count": 0,
                    "missing_required": self._merge_dropped_required(
                        required_targets, dropped_structured, []
                    ),
                    "fix_source": fix_source,
                }

        if not fix_plan and not extra_edits:
            return {
                "success": False,
                "error": "未能从分析文本中提取到可执行 edits",
                "candidate_count": len(candidate_nodes),
                "required_target_count": len(required_targets),
                "extracted_count": 0,
                "missing_required": self._merge_dropped_required(required_targets, dropped_structured, []),
                "fix_source": fix_source,
            }
        if not isinstance(fix_plan, dict):
            fix_plan = {"edits": []}

        edits = fix_plan.get("edits", []) if isinstance(fix_plan, dict) else []
        edits_list = edits if isinstance(edits, list) else []
        if extra_edits:
            edits_list.extend(extra_edits)
        # 合并后按 (file, function_signature) 去重（仅对带签名的函数级 edit，
        # 声明级 edit 无签名、保持原样）。结构化条目在前，故优先保留。
        deduped: List[Dict[str, Any]] = []
        seen_sig = set()
        for e in edits_list:
            if not isinstance(e, dict):
                continue
            sig = str(e.get("function_signature") or "").strip()
            if sig:
                key = (str(e.get("file") or ""), sig)
                if key in seen_sig:
                    continue
                seen_sig.add(key)
            deduped.append(e)
        fix_plan["edits"] = deduped
        edits = deduped
        extracted_count = len(edits) if isinstance(edits, list) else 0

        missing_required: List[Dict[str, str]] = []
        if required_targets:
            for t in required_targets:
                matched = False
                for e in edits:
                    if not isinstance(e, dict):
                        continue
                    if str(e.get("file") or "") == t["file"] and str(e.get("function_signature") or "") == t["function_signature"]:
                        matched = True
                        break
                if not matched:
                    missing_required.append(t)
        missing_required = self._merge_dropped_required(missing_required, dropped_structured, edits)
        # exclusive 知识配方以 old_text→new_text 落盘，不按 LLM 点名的函数签名对齐；
        # 清空 missing_required，避免 dry-run / 门禁把已确认配方判成不可落盘。
        if fix_source == "knowledge_recipe":
            missing_required = []

        if strict_required and missing_required:
            return {
                "success": False,
                "error": "strict_required=true 且 required_targets 未全覆盖",
                "fix_plan": fix_plan,
                "candidate_count": len(candidate_nodes),
                "required_target_count": len(required_targets),
                "extracted_count": extracted_count,
                "missing_required": missing_required,
                "fix_source": fix_source,
            }

        return {
            "success": True,
            "fix_plan": fix_plan,
            "candidate_count": len(candidate_nodes),
            "required_target_count": len(required_targets),
            "extracted_count": extracted_count,
            "missing_required": missing_required,
            "fix_source": fix_source,
        }

