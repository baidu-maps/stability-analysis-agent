#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""规则 + 向量库检索 + 故障模式匹配 + 证据分级，生成供 05 提示词使用的 memory_context。"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

from core.rag.feature_extractor import build_pattern_query, extract_features, extract_module_list
from core.rag.runtime import RAG_INSTALL_HINT, get_ai_stability_analyzer_class, rag_stack_available

logger = logging.getLogger(__name__)

# 部署方可用逗号分隔的 source_type 屏蔽向量库里不该参与召回的案例（如 demo/种子数据）。
EXCLUDE_SOURCE_TYPES_ENV = "STABILITY_AGENT_VECTOR_EXCLUDE_SOURCE_TYPES"


def _env_excluded_source_types() -> List[str]:
    """读取环境变量里要排除的向量案例来源。"""
    raw = os.environ.get(EXCLUDE_SOURCE_TYPES_ENV, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def render_memory_context(
    rule_hits: List[Dict[str, Any]],
    pattern_hits: List[Dict[str, Any]],
    evidence_map: Dict[str, Any],
    strategy_hits: List[Dict[str, Any]],
    fault_mode_context: str = "",
    evidence_grade_context: str = "",
    stack_layers_context: str = "",
) -> str:
    """将检索结果渲染为可拼入 05 的 Markdown 文本。"""
    parts: List[str] = []

    # 故障模式匹配结果（三级根因）
    if fault_mode_context:
        parts.append(fault_mode_context)

    # 证据分级
    if evidence_grade_context:
        parts.append(evidence_grade_context)

    # 调用栈分层
    if stack_layers_context:
        parts.append(stack_layers_context)

    if rule_hits:
        lines = []
        for item in rule_hits[:3]:
            payload = item.get("conclusion_payload") or {}
            hint = payload.get("hint") or payload.get("pattern") or json.dumps(
                payload, ensure_ascii=False
            )
            lines.append(f"- {item.get('rule_name') or item.get('rule_id')}: {hint}")
        if lines:
            parts.append("规则命中:\n" + "\n".join(lines))
    if pattern_hits:
        lines = []
        for item in pattern_hits[:3]:
            lines.append(f"- {item.get('pattern_summary') or item.get('pattern_id')}")
        if lines:
            parts.append("经验模式召回:\n" + "\n".join(lines))
    if strategy_hits:
        lines = []
        for item in strategy_hits[:3]:
            lines.append(f"- {item.get('fix_intent') or item.get('strategy_id')}")
        if lines:
            parts.append("可参考修复策略:\n" + "\n".join(lines))
    if evidence_map:
        evidence_count = sum(len(v or []) for v in evidence_map.values())
        if evidence_count > 0:
            parts.append(f"证据片段: 共 {evidence_count} 条")
    return "\n\n".join(parts).strip()


def collect_memory_context(
    *,
    parse_result: Dict[str, Any],
    resolved_stack: Dict[str, Any],
    code_context: Dict[str, Any],
    vector_db_path: str = "./vector_db",
    rule_confidence_threshold: float = 0.85,
    vector_db_max_results: int = 3,
    vector_db_readonly: bool = True,
    crash_log_content: str = "",
    include_domain_knowledge: bool = True,
) -> Dict[str, Any]:
    """
    增强检索流程：故障模式匹配→证据分级→选择性知识加载→渲染增强。
    RAG 栈不可用时返回 skipped 结果（不抛异常）。
    """
    base: Dict[str, Any] = {
        "success": True,
        "skipped": False,
        "skip_reason": None,
        "memory_context": "",
        "rule_hits": [],
        "pattern_hits": [],
        "evidence_map": {},
        "strategy_hits": [],
        "decision_trace": [],
        "vector_used": False,
        "vector_db_readonly": bool(vector_db_readonly),
        # 新增字段
        "fault_mode_matches": [],
        "evidence_grade": None,
        "stack_layers": None,
        "knowledge_domains": [],
    }
    analyzer_cls = get_ai_stability_analyzer_class()
    if not rag_stack_available() or analyzer_cls is None:
        base["skipped"] = True
        base["skip_reason"] = "rag_stack_unavailable"
        base["user_message"] = (
            f"未安装或无法加载 RAG 向量栈，已跳过经验检索。安装: {RAG_INSTALL_HINT}"
        )
        return base

    try:
        analyzer = analyzer_cls(vector_db_path=str(vector_db_path or "./vector_db"))
        features = extract_features(parse_result, resolved_stack, code_context)
        rule_hits = analyzer.match_rules(features, min_confidence=float(rule_confidence_threshold))
        high_conf_hits = [h for h in rule_hits if h.get("is_high_confidence")]
        decision_trace: List[Dict[str, Any]] = []
        pattern_hits: List[Dict[str, Any]] = []
        evidence_map: Dict[str, Any] = {}
        strategy_hits: List[Dict[str, Any]] = []
        vector_used = False

        # === 新增：三级故障模式匹配 ===
        fault_mode_context = ""
        fault_mode_matches_raw: List[Dict[str, Any]] = []
        try:
            from core.rag.fault_mode_matcher import FaultModeMatcher
            fm_matcher = FaultModeMatcher(analyzer)
            fm_matches = fm_matcher.match(features, max_results=3)
            if fm_matches:
                fault_mode_context = fm_matcher.render_fault_mode_context(fm_matches)
                fault_mode_matches_raw = [
                    {
                        "rule_id": m.rule_id,
                        "root_cause_l1": m.root_cause_l1,
                        "root_cause_l2": m.root_cause_l2,
                        "root_cause_l3": m.root_cause_l3,
                        "pattern": m.pattern,
                        "evidence_tier": m.evidence_tier,
                        "fix_direction": m.fix_direction,
                        "responsibility": m.responsibility,
                        "confidence_score": m.confidence_score,
                    }
                    for m in fm_matches
                ]
                decision_trace.append({
                    "stage": "fault_mode",
                    "result": "hit",
                    "matched_count": len(fm_matches),
                })
        except Exception as e:
            logger.debug("Fault mode matching skipped: %s", e)

        # === 新增：选择性知识加载（模块路由） ===
        knowledge_domains: List[str] = []
        vector_filter: Optional[Dict[str, Any]] = None
        try:
            from core.rag.module_knowledge_router import ModuleKnowledgeRouter
            from pathlib import Path
            mapping_file = str(Path(__file__).parent / "seed_data" / "module_knowledge_mapping.json")
            router = ModuleKnowledgeRouter(mapping_file=mapping_file)
            modules = extract_module_list(resolved_stack, parse_result)
            route_result = router.route(modules)
            knowledge_domains = route_result.get("domains", [])
            vector_filter = router.get_vector_filter(route_result)
        except Exception as e:
            logger.debug("Module knowledge routing skipped: %s", e)

        # 分工：Knowledge Pack 文档由 knowledge_plane 直接检索并进提示词；向量库只负责
        # 历史案例相似召回。向量库里若残留 Pack 分片（旧版 ingest 写入），一律排除，
        # 避免同一文档两路召回、重复占用预算。
        excluded_types = ["knowledge_pack_chunk", *_env_excluded_source_types()]
        source_exclusion = {"source_type": {"$nin": excluded_types}}
        vector_filter = (
            {"$and": [vector_filter, source_exclusion]}
            if vector_filter
            else source_exclusion
        )
        decision_trace.append(
            {
                "stage": "vector_source_filter",
                "excluded_source_types": excluded_types,
            }
        )
        if not include_domain_knowledge:
            decision_trace.append({"stage": "domain_knowledge", "result": "disabled"})

        # 规则与向量均参与统一融合；规则命中不再短路历史案例/Pack 向量召回。
        if high_conf_hits:
            decision_trace.append(
                {
                    "stage": "rule",
                    "result": "hit",
                    "rule_ids": [h.get("rule_id") for h in high_conf_hits if h.get("rule_id")],
                }
            )
        query_text, _signature = build_pattern_query(parse_result, resolved_stack, code_context)
        pattern_hits = analyzer.retrieve_patterns(
            query_text,
            n_results=int(vector_db_max_results),
            filters=vector_filter,
            record_usage=not vector_db_readonly,
        )
        vector_used = bool(pattern_hits)
        pattern_ids = [p.get("pattern_id") for p in pattern_hits if p.get("pattern_id")]
        for pid in pattern_ids:
            evidence_map[pid] = analyzer.get_evidence(pid)
        strategy_hits = analyzer.get_fix_strategies(pattern_ids)
        decision_trace.append(
            {
                "stage": "vector",
                "result": "hit" if pattern_hits else "miss",
                "pattern_ids": pattern_ids,
                "filter": vector_filter,
            }
        )

        # === 新增：证据分级 ===
        evidence_grade_context = ""
        evidence_grade_raw: Optional[Dict[str, Any]] = None
        try:
            from core.rag.evidence_grader import EvidenceGrader
            grader = EvidenceGrader()
            grade = grader.grade(features, rule_hits, pattern_hits, crash_log_content)
            evidence_grade_context = grader.render_evidence_grade(grade)
            evidence_grade_raw = {
                "tier": grade.tier,
                "confidence_label": grade.confidence_label,
                "tier_description": grade.tier_description,
                "reasoning": grade.reasoning,
                "evidence_chain": [
                    {"source": e.source, "description": e.description, "tier": e.tier}
                    for e in grade.evidence_chain
                ],
            }
        except Exception as e:
            logger.debug("Evidence grading skipped: %s", e)

        # === 新增：调用栈分层 ===
        stack_layers_context = ""
        stack_layers_raw: Optional[Dict[str, Any]] = None
        try:
            from core.rag.stack_layer_classifier import StackLayerClassifier
            from tools.resolve_stack_errors import flatten_resolved_frames_from_stack
            classifier = StackLayerClassifier()
            frames = (
                flatten_resolved_frames_from_stack(resolved_stack)
                if isinstance(resolved_stack, dict)
                else []
            )
            layers = classifier.classify(frames)
            stack_layers_context = classifier.render_stack_layers(layers)
            stack_layers_raw = {
                "crash_frame": layers.crash_frame,
                "first_non_runtime": layers.first_non_runtime,
                "first_app_frame": layers.first_app_frame,
                "summary": layers.summary,
                "annotations": [
                    {"index": a.frame_index, "function": a.function, "module": a.module, "layer": a.layer}
                    for a in layers.annotations[:20]
                ],
            }
        except Exception as e:
            logger.debug("Stack layer classification skipped: %s", e)

        # === 统一融合参考知识，确定性诊断上下文保持独立、优先展示 ===
        from core.rag.retrieval_fusion import fuse_retrieval_hits

        fusion = fuse_retrieval_hits(
            rule_hits=rule_hits,
            pack_hits=[],
            vector_hits=pattern_hits,
            strategy_hits=strategy_hits,
        )
        diagnostic_context = "\n\n".join(
            item
            for item in (
                fault_mode_context,
                evidence_grade_context,
                stack_layers_context,
            )
            if item
        )
        strategy_context = ""
        if strategy_hits:
            strategy_context = "可参考修复策略:\n" + "\n".join(
                f"- {item.get('fix_intent') or item.get('strategy_id')}"
                for item in strategy_hits[:3]
            )
        reference_context = str(fusion.get("context") or "")
        memory_context = "\n\n".join(
            item
            for item in (
                diagnostic_context,
                "融合知识参考:\n" + reference_context if reference_context else "",
                strategy_context,
            )
            if item
        )
        base.update(
            {
                "memory_context": memory_context,
                "rule_hits": rule_hits,
                "pattern_hits": pattern_hits,
                "evidence_map": evidence_map,
                "strategy_hits": strategy_hits,
                "decision_trace": decision_trace,
                "vector_used": vector_used,
                "fault_mode_matches": fault_mode_matches_raw,
                "evidence_grade": evidence_grade_raw,
                "stack_layers": stack_layers_raw,
                "knowledge_domains": knowledge_domains,
                "diagnostic_context": diagnostic_context,
                "strategy_context": strategy_context,
                "retrieval_fusion": fusion,
                "user_message": (
                    "已从向量库只读检索规则/经验参考"
                    if memory_context and vector_db_readonly
                    else (
                        "已检索规则/经验参考"
                        if memory_context
                        else "规则与向量检索均无命中"
                    )
                ),
            }
        )
        return base
    except Exception as exc:
        logger.warning("vector memory retrieval failed: %s", exc)
        base["skipped"] = True
        base["skip_reason"] = "retrieval_error"
        base["error"] = str(exc)
        base["user_message"] = f"经验检索失败，已跳过: {exc}"
        return base
