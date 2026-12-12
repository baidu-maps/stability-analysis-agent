#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提出改码后、退出多轮循环前的廉价可落盘门禁（dry-run 提取，不写盘）。

最终落盘后的静态/安全检查仍由 repair_pipeline 负责；本模块只把
「提取失败 / schema 不合规 / 必改函数缺失」提前反馈进下一轮分析。

命中 exclusive 知识配方（``fix_source=knowledge_recipe``）且已产出 edits 时，
视为可落盘通过，不再用 LLM 点名函数的 missing_required 拦住落盘。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def dry_run_extract_fix(
    analysis_text: str,
    code_context: Optional[Dict[str, Any]],
    code_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """对分析文本跑 ``fix_code_extractor`` + ``RepairPlan`` 校验，不写工作树。

    无 ``code_context`` 时跳过（``ok=True, skipped=True``），避免误拦测试与非 crash 流程。
    """
    text = str(analysis_text or "").strip()
    if not text:
        return {
            "ok": False,
            "skipped": False,
            "reason": "extracted_count_zero",
            "detail": "分析正文为空，无法提取补丁",
            "missing_required": [],
            "extracted_count": 0,
            "required_target_count": 0,
            "candidate_count": 0,
            "schema_violations": [],
        }
    if not isinstance(code_context, dict) or not code_context:
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_code_context",
            "detail": "",
            "missing_required": [],
            "extracted_count": 0,
            "required_target_count": 0,
            "candidate_count": 0,
            "schema_violations": [],
        }

    from tools.fix_code_extractor_tool import FixCodeExtractorTool
    from core.reasoning.agent_schema import RepairPlan
    from core.services.code_fixer import (
        _ensure_owner_class_methods_in_targets,
        _extract_required_function_names_from_analysis,
        _select_required_targets,
        extract_candidate_nodes,
    )

    candidate_nodes = extract_candidate_nodes(code_context)
    required_names = _extract_required_function_names_from_analysis(text)
    required_targets = _select_required_targets(candidate_nodes, required_names)
    required_targets = _ensure_owner_class_methods_in_targets(
        code_context, required_names, required_targets
    )
    extract_out = FixCodeExtractorTool().execute(
        {
            "analysis_text": text,
            "code_context": code_context,
            "required_targets": required_targets,
            "strict_required": False,
            "code_roots": [str(p) for p in (code_roots or []) if str(p or "").strip()],
        }
    )
    missing_required = [
        item
        for item in (extract_out.get("missing_required") or [])
        if isinstance(item, dict)
    ]
    extracted_count = int(extract_out.get("extracted_count") or 0)
    fix_source = str(extract_out.get("fix_source") or "")
    base = {
        "skipped": False,
        "missing_required": missing_required,
        "extracted_count": extracted_count,
        "required_target_count": int(extract_out.get("required_target_count") or 0),
        "candidate_count": int(extract_out.get("candidate_count") or 0),
        "schema_violations": [],
        "fix_source": fix_source,
    }
    if not bool(extract_out.get("success")):
        reason = "missing_required" if missing_required else "extracted_count_zero"
        return {
            **base,
            "ok": False,
            "reason": reason,
            "detail": str(extract_out.get("error") or "未能从分析文本提取可执行 edits"),
        }
    if extracted_count <= 0:
        return {
            **base,
            "ok": False,
            "reason": "extracted_count_zero",
            "detail": "提取成功标记为真但 edits 为空",
        }
    # exclusive 知识配方已产出可落盘 member_declaration edits 时，不再要求 LLM
    # 点名函数也提取到完整函数体（配方本身就是人工确认的完整改法）。
    if fix_source == "knowledge_recipe":
        return {
            **base,
            "ok": True,
            "reason": "ok",
            "detail": "knowledge_fix_recipe",
            "schema_violations": [],
            "missing_required": [],
        }
    if required_targets and missing_required:
        return {
            **base,
            "ok": False,
            "reason": "missing_required",
            "detail": f"{len(missing_required)} 个必改函数未提取到完整可替换代码",
        }

    raw_plan = extract_out.get("fix_plan")
    repair_plan, schema_violations = RepairPlan.from_mapping(
        raw_plan if isinstance(raw_plan, dict) else {}
    )
    if repair_plan is None:
        return {
            **base,
            "ok": False,
            "reason": "schema_violation",
            "detail": "修复计划未通过 schema 校验",
            "schema_violations": list(schema_violations or []),
        }
    return {
        **base,
        "ok": True,
        "reason": "ok",
        "detail": "",
        "schema_violations": [],
    }


def build_applyability_revision_feedback(gate: Dict[str, Any]) -> str:
    """把 dry-run 失败原因写成续轮反馈，要求模型重发完整可落盘补丁。"""
    reason = str(gate.get("reason") or "extracted_count_zero")
    detail = str(gate.get("detail") or "").strip()
    lines = [
        "上一轮虽声明要改码（`propose_fix`），但自动改码 dry-run 提取未通过，"
        "本轮必须补齐可落盘补丁后再结束。",
        f"门禁原因：`{reason}`"
        + (f"（{detail}）" if detail else "")
        + "。",
    ]
    missing = gate.get("missing_required") if isinstance(gate.get("missing_required"), list) else []
    if missing:
        lines.append("未覆盖的必改函数：")
        for item in missing[:8]:
            if not isinstance(item, dict):
                continue
            file_name = str(item.get("file") or "").strip()
            signature = str(item.get("function_signature") or item.get("function") or "").strip()
            if file_name and signature:
                lines.append(f"- `{signature}` @ `{file_name}`")
            elif signature:
                lines.append(f"- `{signature}`")
            elif file_name:
                lines.append(f"- `{file_name}`")
    violations = gate.get("schema_violations") if isinstance(gate.get("schema_violations"), list) else []
    if violations:
        lines.append(f"schema 问题数：{len(violations)}（请保证每个 edit 含 file、function_signature、完整 replacement_code）。")
    lines.append(
        "请同时输出：\n"
        "(a) 独立 ```json 块，形如 "
        "{\"fix_edits\": [{\"file\": \"源文件名\", \"function_signature\": \"完整函数签名\", "
        "\"replacement_code\": \"完整函数定义\"}]}；\n"
        "(b) 每个要改的函数各用一个独立源码围栏，围栏前单独一行写 \"### `文件名`\"。\n"
        "函数体必须完整，签名与源码一致，禁止 `...`、`// ...`、`省略`、`其他逻辑保持不变` 等占位。"
    )
    return "\n".join(lines)


def should_revise_for_applyability(
    *,
    analysis_text: str,
    turn_next_kind: str,
    code_context: Optional[Dict[str, Any]],
    code_roots: Optional[List[str]] = None,
    apply_ai_fixes: bool,
) -> Optional[Dict[str, Any]]:
    """若声明改码且 dry-run 失败，返回 gate 结果；否则返回 None。"""
    if not apply_ai_fixes:
        return None
    kind = str(turn_next_kind or "").strip().lower()
    proposed = kind == "propose_fix" or ("修复代码" in str(analysis_text or ""))
    if not proposed:
        return None
    gate = dry_run_extract_fix(analysis_text, code_context, code_roots=code_roots)
    if gate.get("skipped") or gate.get("ok"):
        return None
    return gate
