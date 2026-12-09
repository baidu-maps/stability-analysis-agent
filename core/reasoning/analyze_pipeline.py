"""Analyze-stage pipeline: prepare + context loop under AgentRuntime."""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.reasoning.agent_context_loop import (
    CallableContextLoopHooks,
    ContextLoopConfig,
    ContextLoopResult,
    run_agent_context_loop,
)
from core.reasoning.analyze_llm import call_analyze_llm_with_phase
from core.reasoning.fast_apply_policy import AnalysisAllocation, fast_apply
from core.context.context_engine import (
    ContextEngine,
    ContextEngineConfig,
    extract_stack_priority_classes,
    resolve_agent_loop,
    resolve_max_agent_rounds,
)
from core.context.crash_repo_map import CrashRepoMap, render_repo_map
from core.services.repo_scan_limits import collapse_nested_roots
from core.context.code_evidence_index import CodeEvidenceIndex
from core.context.crash_evidence_retriever import CrashEvidenceRetriever
from core.planning.session import InvestigationPlan
from core.context.context_request_contract import (
    attach_return_form_metadata,
    format_context_resolution,
    parse_context_requests,
)
from core.context.context_observation_resolver import build_context_resolver_registry
from core.context.context_source_resolver import CodeContextRequestResolver
from core.output.stage_artifacts import save_analyze_round_artifact

logger = logging.getLogger(__name__)

# 进入上下文循环时每轮上下文请求数的默认值。
# 注意：与 context_engine.DEFAULT_CONTEXT_REQUESTS_PER_ROUND(=5) 存在历史分歧，尚未统一；
# 真实运行走本入口，故生效默认为 8。统一前改动需同步评估两处与相关 harness 测试。
PIPELINE_DEFAULT_CONTEXT_REQUESTS = 8


HISTORY_SUMMARY_PROMPT = (
    "把下面这段崩溃分析压缩成要点，供下一轮继续分析时参考。\n"
    "必须保留：已确认的事实及来源、当前根因假设、仍缺的证据、已提出的修复函数名。\n"
    "不要保留函数源码全文，不要新增结论，不超过 800 字。\n\n"
)


def build_history_summarizer(
    context: Any, problem: Optional[Dict[str, Any]], *, reserve_llm_calls: int = 1,
) -> Optional[Any]:
    """``summarize_history=true`` 且有 LLM 时，返回用模型压缩上一轮分析的函数。"""
    value = problem if isinstance(problem, dict) else {}
    if not value.get("summarize_history") or getattr(context, "llm", None) is None:
        return None

    def _summarize(text: str) -> str:
        response = context.call_llm(HISTORY_SUMMARY_PROMPT + text, temperature=0, reserve_llm_calls=reserve_llm_calls)
        return str(getattr(response, "content", "") or "")

    return _summarize


def should_run_context_loop(problem: Optional[Dict[str, Any]], prepare: Dict[str, Any]) -> bool:
    if not isinstance(prepare, dict):
        return False
    if prepare.get("skip_context_loop"):
        return False
    scope = str((problem or {}).get("scope") or "full").strip()
    if scope != "full":
        return False
    return bool(prepare.get("initial_prompt"))


def build_analyze_context_loop_hooks(
    context: Any,
    problem: Optional[Dict[str, Any]],
    *,
    step: int = 5,
    total_steps: int = 5,
    runtime_state: Any = None,
    report_dir: Optional[str] = None,
    trace: Any = None,
    prepare: Optional[Dict[str, Any]] = None,
    allocation: Optional[AnalysisAllocation] = None,
) -> CallableContextLoopHooks:
    from cli.phase_spinner import PhaseSpinner

    @contextmanager
    def _around_resolve(round_index: int):
        labels = ("第一轮", "第二轮", "第三轮", "第四轮", "第五轮", "第六轮", "第七轮", "第八轮")
        round_label = labels[round_index] if 0 <= round_index < len(labels) else f"第{round_index + 1}轮"
        with PhaseSpinner(
            f"{round_label}：补充代码上下文",
            step=step,
            total_steps=total_steps,
        ):
            yield

    def _checkpoint_round(round_index: int, round_payload: Dict[str, Any]) -> None:
        if report_dir:
            save_analyze_round_artifact(Path(report_dir), round_index, round_payload)
        if runtime_state is not None and hasattr(runtime_state, "checkpoint"):
            artifact_path = None
            if report_dir:
                artifact_path = str(
                    Path(report_dir) / "artifacts" / f"analyze_round_{int(round_index)}.json"
                )
            runtime_state.checkpoint(
                state={
                    "schema_version": 2,
                    "round_index": round_index,
                    "agent_loop": "context_loop",
                    "request_count": len(round_payload.get("context_requests") or []),
                    "termination_reason": round_payload.get("termination_reason"),
                },
                status="running",
                idempotency_key=f"analyze:round:{round_index}",
                output_artifact=artifact_path,
            )
        if trace is not None:
            trace.emit(
                "analyze.round_checkpoint",
                kind="stage",
                name="analyze",
                status="running",
                round_index=round_index,
            )

    run_budget = getattr(trace or getattr(context, "trace", None), "budget", None)
    if allocation is None:
        allocation = AnalysisAllocation.for_run(problem, run_budget, resolve_max_agent_rounds(problem))

    def _call_llm(prompt: str, *, round_index: int):
        bounded = context.select_prompt(prompt)
        reserve = 0
        if allocation is not None:
            reserve = allocation.repair_reserve
        elif run_budget is not None and run_budget.max_llm_calls > 0:
            # Same mid-run holdback as non-fast: keep one slot for a later turn
            # when the budget is finite; do not freeze two slots just for fast.
            remaining = run_budget.max_llm_calls - run_budget.llm_calls
            if remaining > 1 and round_index < min(resolve_max_agent_rounds(problem), run_budget.max_llm_calls) - 1:
                reserve = 1
        return call_analyze_llm_with_phase(
            context,
            bounded,
            problem,
            step=step,
            total_steps=total_steps,
            round_index=round_index,
            reserve_llm_calls=reserve,
        )

    def _on_evidence(resolved_context, round_index: int):
        evidence_store = getattr(context, "evidence", None)
        if evidence_store is not None:
            for item in resolved_context:
                if isinstance(item, dict):
                    request = item.get("request") or {}
                    req_type = request.get("type")
                    evidence_store.add_dict({
                        "kind": "memory_pattern" if req_type == "memory_pattern" else (
                            "source_code" if item.get("success") else "context_result"),
                        "content": format_context_resolution(item),
                        "source": item.get("source") or "context_loop",
                        "layer": "inference" if req_type == "memory_pattern" or not item.get("success") else "fact",
                        "revision": revision,
                        "hypothesis_id": str(request.get("hypothesis_id") or ""),
                        "file": item.get("file"),
                        "line_start": item.get("line_start") or item.get("line"),
                        "line_end": item.get("line_end") or item.get("line"),
                        "relevance": 1.0 if item.get("success") else 0.6,
                        "round": round_index,
                    })
        # 记忆未命中：异步定向挖掘，挖到后由主循环注入后续轮次。
        notify_miss = getattr(subagent_hook, "on_knowledge_miss", None)
        if notify_miss is not None:
            for item in resolved_context:
                if not isinstance(item, dict) or not item.get("knowledge_miss"):
                    continue
                symbol = str(item.get("symbol") or "")
                try:
                    notify_miss(symbol)
                except Exception as exc:  # noqa: BLE001 - 挖掘失败不影响主链路
                    logger.info("knowledge targeted mining skipped: %s", exc)
        # 缺失代码证据：用崩溃锚点局部搜索自动补全（写端函数体/类声明等），
        # 把结果作为下一轮证据注入，避免 LLM 因缺证据不修码。
        _auto_complete_missing_code(context, resolved_context)

    from core.agents.agents.knowledge_agent import KnowledgeMiningAgent
    from core.agents.loop_hook import build_subagent_hook

    prepare = prepare or {}
    code_roots = list((problem or {}).get("code_roots") or prepare.get("code_roots") or [])
    revision = ""
    if code_roots:
        from core.services.workspace_revision import workspace_revisions
        _, revision = workspace_revisions(code_roots)

    def _shared_llm(prompt):
        reserve = allocation.auxiliary_reserve if allocation else 1
        response = context.call_llm(context.select_prompt(prompt), reserve_llm_calls=reserve)
        return str(getattr(response, "content", "") or "")

    def _record_reports(reports, round_index):
        for report in reports:
            report_revision = (report.get("metrics") or {}).get("revision") or revision
            context.evidence.add_dict({
                "kind": "subagent_report", "source": report.get("agent") or "unknown",
                "content": json.dumps(report, ensure_ascii=False, default=str),
                "layer": "inference", "revision": report_revision, "round": max(0, round_index),
            })
            for item in report.get("evidence") or []:
                context.evidence.add_dict({
                    "kind": "subagent_evidence", "source": item.get("source") or report.get("agent"),
                    "content": str(item.get("detail") or "") + "\n" + str(item.get("quote") or ""),
                    "layer": "fact" if item.get("grade") == "fact" else "inference",
                    "references": (item.get("ref"),), "hypothesis_id": item.get("hypothesis_id", ""),
                    "revision": report_revision, "round": max(0, round_index),
                })
            context.observations.record(
                kind="subagent_report", source=report.get("agent") or "unknown",
                status=report.get("status") or "unavailable", summary=report.get("summary") or "",
                details={"report": report, "revision": report_revision, "round": round_index})

    aux_llm = _shared_llm if getattr(context, "llm", None) is not None else None
    if allocation and run_budget.max_llm_calls - run_budget.llm_calls <= allocation.auxiliary_reserve:
        aux_llm = None
    knowledge_agent = KnowledgeMiningAgent(
        code_roots, llm=aux_llm,
        home=(problem or {}).get("knowledge_home"))
    subagent_hook = build_subagent_hook(
        code_intelligence=getattr(context, "code_intelligence", None),
        code_roots=code_roots,
        # 子 Agent 与主循环共用一本预算账。
        runtime_budget=getattr(trace or getattr(context, "trace", None), "budget", None),
        knowledge_agent=knowledge_agent,
        llm=aux_llm,
        model_config={"provider": getattr(getattr(context, "llm", None), "provider", ""),
                      "model": getattr(getattr(context, "llm", None), "model", "")},
        on_reports=_record_reports, revision=revision,
    )
    # Optional input understanding comes before root-cause reasoning. Existing
    # deterministic parser output is reused and never reparsed by an LLM.
    if (problem or {}).get("input_understanding"):
        from core.agents.agents.log_agent import LogNormalizationAgent
        from core.agents.contract import Task
        raw = str((problem or {}).get("crash_log") or "")
        report = LogNormalizationAgent(
            llm=aux_llm
        ).run(Task("input", "log_agent", "理解输入结构与材料缺口",
                   context={"raw_log": raw, "parse_result": prepare.get("parse_result") or {}}))
        report.metrics["revision"] = revision
        subagent_hook.push(report)

    return CallableContextLoopHooks(
        call_llm=_call_llm,
        on_evidence=_on_evidence,
        around_resolve=_around_resolve,
        on_round_complete=_checkpoint_round,
        on_subagents=subagent_hook,
    )


def _auto_complete_missing_code(context: Any, resolved_context: List[Dict[str, Any]]) -> None:
    """缺失代码证据时用崩溃锚点局部搜索自动补全，注入下一轮证据。

    当某轮请求失败/未取到源码（success 为假）时，用已实现的 anchor_local_search
    在崩溃文件同目录树里补一次，把结果作为 source_code 证据加入 evidence_store，
    让下一轮 LLM 能看到写端函数体/类声明等，而不是因缺证据不修码。
    """
    evidence_store = getattr(context, "evidence", None)
    ci = getattr(context, "code_intelligence", None)
    if evidence_store is None or ci is None:
        return
    anchors = list(getattr(ci, "_crash_anchor_files", []) or [])
    if not anchors:
        return
    try:
        from core.intelligence.scope.anchor_local_search import anchor_local_search
        from core.services.code_locator import LocatorConfig, LocatorContext

        rg_lines = LocatorContext(LocatorConfig()).rg_grep_lines
    except Exception:  # noqa: BLE001
        return
    for item in resolved_context:
        if not isinstance(item, dict) or item.get("success"):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        try:
            hits = anchor_local_search(
                symbol, anchors=anchors, code_roots=list(ci.code_roots),
                rg_lines_fn=rg_lines, max_depth=4, max_hits=1,
            )
        except Exception:  # noqa: BLE001
            hits = []
        if not hits:
            continue
        hit = hits[0]
        evidence_store.add_dict({
            "kind": "source_code",
            "content": f"{hit.get('file')}:{hit.get('line')}\n{hit.get('line_text','')}",
            "source": "anchor_local_search",
            "layer": "fact",
            "file": hit.get("file"),
            "line_start": hit.get("line"),
            "line_end": hit.get("line"),
            "relevance": 0.8,
        })


def run_analyze_context_loop(
    *,
    context: Any,
    prepare: Dict[str, Any],
    problem: Optional[Dict[str, Any]],
    trace: Any = None,
    runtime_state: Any = None,
    report_dir: Optional[str] = None,
) -> ContextLoopResult:
    max_rounds = resolve_max_agent_rounds(problem)
    if fast_apply(problem) and trace is None:
        trace = getattr(context, "trace", None)
    allocation = AnalysisAllocation.for_run(problem, getattr(trace, "budget", None), max_rounds)
    if allocation is not None:
        max_rounds = allocation.rounds
    elif trace is not None and getattr(getattr(trace, "budget", None), "max_llm_calls", 0) > 0:
        max_rounds = min(max_rounds, max(1, trace.budget.max_llm_calls))
    agent_loop = resolve_agent_loop(problem)
    max_requests = PIPELINE_DEFAULT_CONTEXT_REQUESTS
    if isinstance(problem, dict):
        try:
            max_requests = int(
                problem.get("max_context_requests_per_round")
                or PIPELINE_DEFAULT_CONTEXT_REQUESTS
            )
        except (TypeError, ValueError):
            max_requests = PIPELINE_DEFAULT_CONTEXT_REQUESTS
    hooks = build_analyze_context_loop_hooks(
        context,
        problem,
        step=int(prepare.get("step") or 5),
        total_steps=int(prepare.get("total_steps") or 5),
        runtime_state=runtime_state,
        report_dir=report_dir,
        trace=trace,
        prepare=prepare,
        allocation=allocation,
    )
    initial = str(prepare.get("initial_prompt") or "")
    repo_map_payload: Dict[str, Any] = {}
    repo_map_text = ""
    evidence_retriever = None
    index_snapshot = None
    investigation_plan = InvestigationPlan()
    context_config = getattr(context, "config", {}) if context is not None else {}
    max_chars = int(context_config.get("evidence_max_chars", 24000) or 24000) if isinstance(context_config, dict) else 24000
    code_roots = collapse_nested_roots(
        list(prepare.get("code_roots") or []) if isinstance(prepare, dict) else []
    )
    prefer_terms: List[str] = []
    resolved_for_scope = prepare.get("resolved_stack") if isinstance(prepare, dict) else None
    if isinstance(resolved_for_scope, dict):
        scope_blob = json.dumps(resolved_for_scope, ensure_ascii=False, default=str)
        for found in re.findall(
            r"(?:^|[\"'])((?:/|[A-Za-z]:[\\/])[^\"']+\.(?:c|cc|cpp|cxx|h|hpp|m|mm|swift))",
            scope_blob,
        ):
            prefer_terms.append(Path(found).name)
            parent_name = Path(found).parent.name
            if parent_name and parent_name not in {".", ""}:
                prefer_terms.append(parent_name)
    if code_roots and not (isinstance(problem, dict) and problem.get("disable_repo_map")):
        try:
            repo_map = CrashRepoMap(code_roots)
            snapshot = repo_map.build(prefer_terms=prefer_terms)
            anchors: Dict[str, Any] = {
                "stack_files": [],
                "stack_symbols": [],
                "fields": [],
                "callers": [],
            }
            resolved_stack = prepare.get("resolved_stack") if isinstance(prepare, dict) else None
            if isinstance(resolved_stack, dict):
                stack_blob = json.dumps(resolved_stack, ensure_ascii=False, default=str)
                anchors["stack_files"] = re.findall(r"(?:^|[\"'])((?:/|[A-Za-z]:[\\/])[^\"']+\.(?:c|cc|cpp|cxx|h|hpp|m|mm|swift))", stack_blob)
                anchors["stack_symbols"] = re.findall(r"\b[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+\b", stack_blob)
            diagnosis = prepare.get("crash_diagnosis") if isinstance(prepare, dict) else None
            if isinstance(diagnosis, dict):
                anchors["fields"] = re.findall(r"\b(?:m_|this->)([A-Za-z_]\w*)", json.dumps(diagnosis, ensure_ascii=False, default=str))
            entries = repo_map.rank(snapshot, anchors, max_files=20, max_tokens=max(256, max_chars // 20))
            repo_map_payload = {
                "schema_version": 1,
                "fingerprint": snapshot.fingerprint,
                "roots": snapshot.roots,
                "entries": [entry.to_dict() for entry in entries],
                "cache_hit": repo_map.cache_hit,
            }
            repo_map_text = render_repo_map(entries, max_chars=min(7000, max_chars // 3))
            # Keep source retrieval independent from the prompt skeleton.  The
            # ContextEngine consumes these candidates as structured evidence;
            # only the existing repo-map rendering remains in the prompt.
            evidence_index = CodeEvidenceIndex()
            revision = None
            try:
                from core.services.workspace_revision import workspace_revisions
                revision, _ = workspace_revisions(code_roots)
            except Exception:
                pass
            index_snapshot = evidence_index.update(
                code_roots,
                revision=revision,
                prefer_terms=prefer_terms,
            )
            evidence_retriever = CrashEvidenceRetriever(
                evidence_index,
                repo_map=snapshot,
            )
            repo_map_payload["index_fingerprint"] = index_snapshot.fingerprint
            repo_map_payload["index_revision"] = index_snapshot.revision
        except Exception as exc:
            if trace is not None:
                trace.emit("repo_map.failed", kind="context", name="repo_map", status="degraded", error=str(exc))
    if repo_map_text:
        initial = initial.rstrip() + "\n\n" + repo_map_text
    if agent_loop == "context_loop":
        from core.context.context_loop_contract import build_json_format_reminder, prompt_has_json_contract

        if not prompt_has_json_contract(initial):
            initial = initial.rstrip() + "\n\n" + build_json_format_reminder(is_final_round=False)
    if hasattr(context, "select_prompt"):
        initial = context.select_prompt(initial)
    outcomes: Dict[str, str] = {}

    def _resolve_code_context_budget(problem: Optional[Dict[str, Any]]) -> Optional[float]:
        """单次代码上下文解析的墙钟预算（秒），来自 code_context_timeout_sec。"""
        if not isinstance(problem, dict):
            return None
        raw = problem.get("code_context_timeout_sec")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    _budget = _resolve_code_context_budget(problem)
    import time as _time

    _resolve_remaining = _budget if _budget is not None else float("inf")

    def _resolve_one(request: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal _resolve_remaining
        # 大库下逐帧提取可能极慢：跨请求的墙钟预算，超预算后其余请求直接结构化
        # 降级，避免整轮被拖死。单次调用内部耗时由 code_content_provider 自身的
        # code_context_timeout 控制（不在此另起线程，避免线程泄漏）。
        if _resolve_remaining <= 0:
            return {
                "request": request, "success": False, "degraded": True,
                "error": "code context budget exhausted (timeout)",
            }
        started = _time.monotonic()
        try:
            resolved = CodeContextRequestResolver.resolve_requests(
                [request],
                list(prepare.get("code_roots") or []),
                context=context,
                max_requests=1,
                request_outcomes=outcomes,
                stack_priority_classes=extract_stack_priority_classes(problem),
                code_intelligence=getattr(context, "code_intelligence", None),
            )
        except Exception as exc:  # noqa: BLE001 - 单次解析失败降级不打断
            return {"request": request, "success": False, "degraded": True, "error": str(exc)}
        finally:
            # Only retrieval consumes this budget. Model/network time between
            # rounds is governed separately by the overall runtime budget.
            _resolve_remaining -= max(0.0, _time.monotonic() - started)
        item = resolved[0] if resolved else {
            "request": request,
            "success": False,
            "error": "context resolver returned no result",
        }
        return attach_return_form_metadata(item) if isinstance(item, dict) else item

    registry = build_context_resolver_registry(
        prepare=prepare,
        problem=problem,
        context=context,
        trace=trace,
        code_resolver=_resolve_one,
        code_roots=list(prepare.get("code_roots") or []),
    )
    context_config = getattr(context, "config", {}) if context is not None else {}
    from core.context.context_engine import default_prompt_char_budget

    config_dict = context_config if isinstance(context_config, dict) else {}
    max_chars = default_prompt_char_budget(config_dict)
    max_tokens = int(context_config.get("evidence_max_tokens", 0) or 0) if isinstance(context_config, dict) else 0
    verification_profile = None
    problem_value = problem if isinstance(problem, dict) else {}
    profile_value = problem_value.get("verification_profile") or problem_value.get("verification")
    if isinstance(profile_value, dict) and (profile_value.get("checks") or profile_value.get("command") or profile_value.get("verification")):
        try:
            from core.evaluation.verification_profile import VerificationProfile
            verification_profile = VerificationProfile.from_mapping(profile_value)
        except ValueError:
            verification_profile = None
    context_engine = ContextEngine(
        ContextEngineConfig(
            max_requests=max_requests,
            max_chars=max_chars,
            max_tokens=max_tokens,
        ),
        registry,
        format_resolution=format_context_resolution,
        decision_parser=parse_context_requests,
        observation_store=getattr(context, "observations", None),
        repo_map=repo_map_payload,
        trace=trace,
        evidence_retriever=evidence_retriever,
        investigation_plan=investigation_plan,
        verification_profile=verification_profile,
        apply_ai_fixes=bool(problem_value.get("apply_ai_fixes")),
        code_context=(
            prepare.get("code_context")
            if isinstance(prepare.get("code_context"), dict)
            else None
        ),
        code_roots=list(prepare.get("code_roots") or []),
        history_summarizer=build_history_summarizer(
            context, problem_value,
            reserve_llm_calls=allocation.auxiliary_reserve if allocation else 1),
        code_intelligence=getattr(context, "code_intelligence", None),
    )
    if allocation is not None:
        context_engine.session.budget.update(
            analysis_round_limit=allocation.rounds,
            reserved_repair_llm_calls=allocation.repair_reserve,
        )
    # Persist retrieval metadata for replay and diagnostics.  This is additive
    # and intentionally does not alter round_0/06_ai_prompt.md.
    if index_snapshot is not None:
        context_engine.session.repo_map["index_fingerprint"] = index_snapshot.fingerprint
        context_engine.session.repo_map["index_revision"] = index_snapshot.revision
        try:
            resolved_stack = prepare.get("resolved_stack") if isinstance(prepare, dict) else {}
            anchors = {"stack_files": [], "stack_symbols": [], "fields": [], "callers": []}
            if isinstance(resolved_stack, dict):
                blob = json.dumps(resolved_stack, ensure_ascii=False, default=str)
                anchors["stack_symbols"] = re.findall(r"\b[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+\b", blob)
            if not anchors["stack_symbols"]:
                # C 函数没有 ``::``，退回确定性诊断里的栈帧函数名。
                from core.evaluation.gates import stack_symbols_from_prepare

                anchors["stack_symbols"] = [
                    name.split("(", 1)[0].strip() for name in stack_symbols_from_prepare(prepare)
                ]
            candidates = context_engine.retrieve_evidence(anchors, limit=12)
            context_engine.session.repo_map["retrieval_candidates"] = candidates
            context_engine.session.repo_map["investigation_anchors"] = anchors
            # Seed provenance with deterministic crash anchors.  Later source,
            # hypothesis, edit and verification nodes can therefore be traced
            # back to the original stack instead of forming an orphan graph.
            graph = context_engine.evidence_graph
            frame_ids = []
            for symbol in anchors.get("stack_symbols") or []:
                frame_ids.append(graph.add_node("crash_frame", str(symbol), round=0))
            for path in anchors.get("stack_files") or []:
                frame_ids.append(graph.add_node("crash_location", str(path), round=0))
            for candidate in candidates:
                if not isinstance(candidate, dict) or not candidate.get("file"):
                    continue
                candidate_id = graph.add_node("source_candidate", {
                    "file": candidate.get("file"), "symbol": candidate.get("symbol", ""),
                    "line_start": candidate.get("line_start", 0),
                }, score=candidate.get("score"), ranking_reasons=candidate.get("ranking_reasons"))
                for frame_id in frame_ids:
                    graph.add_edge(frame_id, "candidate", candidate_id)
            context_engine.session.evidence_graph = graph.to_dict()
            from core.evaluation.gates import problem_types_from_prepare

            planned = investigation_plan.start(
                {**anchors, "hypotheses": [], "problem_types": problem_types_from_prepare(prepare, problem)},
                candidates,
            )
            context_engine.sync_plan()
            context_engine.session.investigation_actions = [
                {"round": 0, "kind": item.kind, "target": item.target,
                 "reason": item.reason, "priority": item.priority,
                 "expected_return_form": item.expected_return_form}
                for item in planned
            ]
        except Exception:
            pass
    from core.evaluation.gates import problem_types_from_prepare, stack_symbols_from_prepare

    gate_anchors = context_engine.session.repo_map.get("investigation_anchors") or {}
    try:
        return run_agent_context_loop(
            config=ContextLoopConfig(
                max_rounds=max_rounds,
                max_requests=max_requests,
                agent_loop_mode=agent_loop,
                fast_apply=fast_apply(problem),
                repair_reserve=allocation.repair_reserve if allocation else 0,
                function_calling=bool(problem_value.get("function_calling")),
                gate_context={
                    "stack_symbols": stack_symbols_from_prepare(prepare, gate_anchors),
                    "problem_types": problem_types_from_prepare(prepare, problem_value),
                    "parse_result": prepare.get("parse_result") or {},
                    "raw_log": problem_value.get("crash_log") or "",
                    "evidence_review_llm": problem_value.get("evidence_review_llm", True),
                },
            ),
            hooks=hooks,
            initial_prompt=initial,
            trace=trace,
            context_engine=context_engine,
        )
    finally:
        hook = getattr(hooks, "on_subagents", None)
        close = getattr(hook, "close", None)
        if close:
            close()
        drain = getattr(hook, "drain", None)
        if drain:
            drain()


def merge_analyze_prepare_result(
    base: Dict[str, Any],
    loop_out: ContextLoopResult,
) -> Dict[str, Any]:
    out = dict(base)
    out.pop("_analyze_prepare", None)
    out["analysis"] = loop_out.analysis_text
    out["final_prompt"] = loop_out.prompt_used
    out["agent_rounds"] = loop_out.rounds
    out["context_session"] = loop_out.context_session or {
        "schema_version": 2,
        "mode": "single",
        "status": "completed",
        "termination_reason": loop_out.termination_reason or "model_final",
        "rounds": loop_out.rounds,
        "request_ledger": [],
        "budget": {},
        "stats": {},
    }
    out["termination_reason"] = loop_out.termination_reason
    if loop_out.repo_map:
        out["repo_map"] = loop_out.repo_map
    # Responses belong to the in-process loop, not the public/report payload.
    # Content and usage are already recorded in analysis and per-round artifacts.
    out.pop("_llm_response", None)
    if loop_out.structured_analysis:
        metadata = out.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata["structured_analysis"] = loop_out.structured_analysis
    if loop_out.evaluation:
        out["evaluation_gates"] = loop_out.evaluation
        out.setdefault("metadata", {})["evaluation_gates"] = loop_out.evaluation
    return out
