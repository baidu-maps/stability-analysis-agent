#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三层规则门禁：A 回复结构、B 证据与方案、C 改动记录。

每个门禁只依赖模型输出与本轮已知上下文，不编译、不运行。缺少判断依据时返回
``skipped``，不会误拦；只有 ``failed`` 才会让多轮循环续一轮。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from core.evaluation.base import EvaluationSubject, GateEvaluator, GateFinding

_FENCE_RE = re.compile(
    r"```(?:cpp|c\+\+|objc|objcpp|objective-c|cc|mm|c|h|hpp|java|kt|kotlin|swift|js|ts)\b[^\n]*\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)
_FENCE_FILE_RE = re.compile(r"^#{2,6}\s*`([^`]+)`\s*$", re.MULTILINE)
_JSON_FIX_RE = re.compile(r"```json\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)

# 提示词里出现这些报告章节时，说明要求模型按报告契约作答。
_REPORT_CONTRACT_MARKERS = ("三级根因定位", "置信度与证据等级")
_REQUIRED_SECTIONS = (
    ("root_cause", ("根因", "root cause", "root_cause"), "缺少根因结论（「三级根因定位」）"),
    ("evidence", ("证据", "evidence"), "缺少证据链（「证据链」）"),
    ("confidence", ("置信度", "confidence"), "缺少置信度与证据等级"),
)
_HIGH_CONFIDENCE_RE = re.compile(r"(?:整体)?置信度[*：:\s]*\**\s*(?:高|high)", re.IGNORECASE)
_FACT_TAG_RE = re.compile(r"【[^】]*(?:日志事实|符号事实|源码事实|寄存器事实)[^】]*】")
_CODE_QUOTE_RE = re.compile(r"`[^`\n]{3,}`")

# 问题类型 → 修复里至少要出现的机制；与诊断不一致的方案按“对症不对因”处理。
_FIX_MECHANISMS = {
    "use_after_free": (
        re.compile(r"shared_ptr|weak_ptr|\.lock\(\)|retain|release|refcount|ref_count|AddRef|"
                   r"=\s*(?:nullptr|NULL|nil)\s*;|\.reset\(|erase\(|unregister|remove(?:Observer|Listener)|"
                   r"std::move|unique_ptr|__weak|__strong", re.IGNORECASE),
        "诊断为释放后使用（UAF），修复必须处理对象生命周期（持有/释放顺序、weak 引用、解注册等），"
        "只加判空不能解决 UAF。",
    ),
    "data_race": (
        re.compile(r"mutex|lock_guard|unique_lock|scoped_lock|std::lock|atomic|@synchronized|"
                   r"dispatch_(?:sync|barrier)|os_unfair_lock|pthread_mutex|synchronized|spin_?lock",
                   re.IGNORECASE),
        "诊断为数据竞争，修复必须包含同步机制（锁、原子变量或串行队列）。",
    ),
    "null_pointer_dereference": (
        re.compile(r"nullptr|NULL\b|\bnil\b|!\s*\w+\s*\)|==\s*0\b|!=\s*0\b|\bif\s*\(\s*\w+(?:->\w+)*\s*\)",
                   re.IGNORECASE),
        "诊断为空指针解引用，修复必须在解引用前判空或保证指针被正确初始化。",
    ),
    "out_of_bounds": (
        re.compile(r"size\(\)|length|count|\bcapacity\b|<\s*\w+|>=\s*\w+|std::min|std::max|\.at\(|"
                   r"bounds|range", re.IGNORECASE),
        "诊断为越界访问，修复必须包含边界检查。",
    ),
}
_PROBLEM_ALIASES = {
    "uaf": "use_after_free",
    "use_after_free": "use_after_free",
    "heap_use_after_free": "use_after_free",
    "dangling_pointer": "use_after_free",
    "race": "data_race",
    "data_race": "data_race",
    "toctou": "data_race",
    "null_pointer_dereference": "null_pointer_dereference",
    "null_pointer": "null_pointer_dereference",
    "nullptr": "null_pointer_dereference",
    "oob": "out_of_bounds",
    "out_of_bounds": "out_of_bounds",
    "buffer_overflow": "out_of_bounds",
    "heap_buffer_overflow": "out_of_bounds",
    "index_out_of_range": "out_of_bounds",
}

# 明确禁止的写法：吞掉异常、注释掉断言、忽略信号、关闭告警。
_FORBIDDEN_PATTERNS = (
    (re.compile(r"catch\s*\([^)]*\)\s*\{\s*\}", re.DOTALL), "空 catch 吞掉异常"),
    (re.compile(r"//\s*(?:assert|NSAssert|CHECK|DCHECK)\s*\("), "注释掉断言"),
    (re.compile(r"signal\s*\(\s*SIG(?:SEGV|BUS|ABRT|ILL|FPE)\s*,\s*SIG_IGN\s*\)"), "用 SIG_IGN 忽略崩溃信号"),
    (re.compile(r"#\s*pragma\s+\w+\s+diagnostic\s+ignored"), "关闭编译告警"),
)

DEFAULT_MAX_FIX_LINES = 600
MIN_CLASSIFICATION_CONFIDENCE = 0.7


def fix_fences(analysis_text: str) -> List[str]:
    """返回修复章节里的源码围栏内容；没有修复章节时看全文。"""
    text = str(analysis_text or "")
    starts = [text.find(marker) for marker in ("修复代码", "修复建议", "直接修复")]
    starts = [pos for pos in starts if pos >= 0]
    scope = text[min(starts):] if starts else text
    return [block for block in _FENCE_RE.findall(scope)]


def fix_target_files(analysis_text: str) -> List[str]:
    """修复涉及的文件名：围栏前的 ### `文件` 标题与 fix_edits JSON 中的 file。"""
    text = str(analysis_text or "")
    names: List[str] = []
    for name in _FENCE_FILE_RE.findall(text):
        if name not in names and "." in name:
            names.append(name.strip())
    for block in _JSON_FIX_RE.findall(text):
        try:
            payload = json.loads(block)
        except ValueError:
            continue
        edits = payload.get("fix_edits") if isinstance(payload, dict) else None
        for edit in edits if isinstance(edits, list) else []:
            name = str((edit or {}).get("file") or "").strip() if isinstance(edit, dict) else ""
            if name and name not in names:
                names.append(name)
    return names


def normalize_problem_type(value: Any) -> str:
    """把诊断里的问题类型归一到门禁支持的几类。"""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _PROBLEM_ALIASES.get(text, "")


_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_OBJC_RE = re.compile(r"[-+]\[\s*\S+\s+([A-Za-z_]\w*)")


def _leaf(symbol: str) -> str:
    """取函数短名：去掉参数表与命名空间；ObjC 取选择子首段。非标识符返回空串。"""
    text = str(symbol or "").strip()
    objc = _OBJC_RE.match(text)
    if objc:
        return objc.group(1)
    text = re.sub(r"<[^<>]*>", "", text.split("(", 1)[0]).strip()
    leaf = text.split("::")[-1].strip("~ ").strip()
    return leaf if _IDENT_RE.match(leaf) else ""


def _known_code_files(code_context: Optional[Dict[str, Any]]) -> Set[str]:
    """从代码上下文收集已知源码文件名（basename）。"""
    if not isinstance(code_context, dict) or not code_context:
        return set()
    try:
        from core.services.code_fixer import extract_candidate_nodes

        nodes = extract_candidate_nodes(code_context)
    except Exception:  # noqa: BLE001 - 代码上下文格式不一时直接跳过该门禁
        return set()
    names: Set[str] = set()
    for node in nodes or []:
        path = str((node or {}).get("file") or (node or {}).get("file_path") or "") if isinstance(node, dict) else ""
        if path:
            names.add(Path(path).name)
    return names


def _finding(gate: str, layer: str, status: str, reason: str = "", feedback: str = "", **kwargs: Any) -> GateFinding:
    """构造门禁结果的简写。"""
    return GateFinding(gate=gate, layer=layer, status=status, reason=reason, feedback=feedback, **kwargs)


class ReportStructureGate:
    """A1：提示词要求报告契约时，最终回复必须含根因、证据、置信度。"""

    name = "report_structure"
    layer = "response"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """检查必需章节是否齐全。"""
        if not any(marker in str(subject.prompt or "") for marker in _REPORT_CONTRACT_MARKERS):
            return _finding(self.name, self.layer, "skipped", "no_report_contract")
        text = str(subject.analysis_text or "").lower()
        missing = [label for key, words, label in _REQUIRED_SECTIONS if not any(w.lower() in text for w in words)]
        if missing:
            return _finding(
                self.name, self.layer, "failed", "missing_sections",
                "最终报告不完整：" + "；".join(missing) + "。请按报告格式补齐。",
                details={"missing": missing},
            )
        return _finding(self.name, self.layer, "passed")


class ConfidenceConsistencyGate:
    """A2：声明高置信度时，必须至少有一条带事实标注或代码引用的证据。"""

    name = "confidence_consistency"
    layer = "response"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """高置信度却没有任何可核对证据时判失败。"""
        text = str(subject.analysis_text or "")
        structured = subject.structured or {}
        declared_high = bool(_HIGH_CONFIDENCE_RE.search(text))
        try:
            declared_high = declared_high or float(structured.get("confidence") or 0.0) >= 0.8
        except (TypeError, ValueError):
            pass
        if not declared_high:
            return _finding(self.name, self.layer, "skipped", "confidence_not_high")
        tiers = subject.evidence_tiers or {}
        strong = int(tiers.get("observed", 0) or 0) + int(tiers.get("verified", 0) or 0)
        if strong or _FACT_TAG_RE.search(text) or len(_CODE_QUOTE_RE.findall(text)) >= 2:
            return _finding(self.name, self.layer, "passed")
        return _finding(
            self.name, self.layer, "failed", "high_confidence_without_evidence",
            "结论声明为高置信度，但没有引用任何日志/符号/源码事实。请为关键结论标注证据来源，"
            "或下调置信度并说明缺失的证据。",
        )


class RootCauseAnchorGate:
    """B1：根因必须落在崩溃栈帧（或其调用方）上。"""

    name = "root_cause_anchor"
    layer = "evidence"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """分析正文里至少要点名一个崩溃栈上的函数。"""
        leaves = [leaf for leaf in (_leaf(s) for s in subject.stack_symbols) if len(leaf) >= 3]
        if not leaves:
            return _finding(self.name, self.layer, "skipped", "no_stack_symbols")
        text = str(subject.analysis_text or "")
        if any(re.search(rf"\b{re.escape(leaf)}\b", text) for leaf in leaves):
            return _finding(self.name, self.layer, "passed")
        shown = "、".join(f"`{leaf}`" for leaf in leaves[:5])
        return _finding(
            self.name, self.layer, "failed", "root_cause_not_on_stack",
            f"根因没有落在崩溃栈上。请说明崩溃栈帧（如 {shown}）与根因的关系，"
            "或解释根因所在函数如何调用到这些栈帧。",
            details={"stack_leaves": leaves[:8]},
        )


class FixMatchesDiagnosisGate:
    """B2：修复机制要与确定性诊断的问题类型一致。"""

    name = "fix_matches_diagnosis"
    layer = "evidence"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """有修复代码且诊断类型已知时，检查是否含对应机制。"""
        fences = fix_fences(subject.analysis_text)
        if not subject.proposes_fix or not fences:
            return _finding(self.name, self.layer, "skipped", "no_fix_code")
        kinds = [k for k in (normalize_problem_type(v) for v in subject.problem_types) if k]
        if not kinds:
            return _finding(self.name, self.layer, "skipped", "unknown_problem_type")
        joined = "\n".join(fences)
        missing = [kind for kind in dict.fromkeys(kinds) if not _FIX_MECHANISMS[kind][0].search(joined)]
        if not missing:
            return _finding(self.name, self.layer, "passed")
        return _finding(
            self.name, self.layer, "failed", f"mechanism_mismatch:{missing[0]}",
            " ".join(_FIX_MECHANISMS[kind][1] for kind in missing),
            details={"problem_types": kinds, "missing": missing},
        )


class PatchApplyabilityGate:
    """C1：声明改码时必须给出可落盘补丁，且 dry-run 提取能通过。"""

    name = "patch_applyability"
    layer = "change"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """先查有没有补丁，再跑不写盘的提取。"""
        if not (subject.apply_ai_fixes and subject.proposes_fix):
            return _finding(self.name, self.layer, "skipped", "fix_not_requested")
        from core.reasoning import agent_context_loop as loop

        if not loop._analysis_has_applyable_fix(subject.analysis_text):
            return _finding(self.name, self.layer, "failed", "missing_patch", loop._build_fix_recovery_feedback())
        gate = loop.should_revise_for_applyability(
            analysis_text=subject.analysis_text,
            turn_next_kind=subject.next_action_kind,
            code_context=subject.code_context,
            code_roots=list(subject.code_roots or []),
            apply_ai_fixes=True,
        )
        if not gate:
            return _finding(self.name, self.layer, "passed")
        from core.evaluation.fix_applyability_gate import build_applyability_revision_feedback

        return _finding(
            self.name, self.layer, "failed", str(gate.get("reason") or "dry_run_failed"),
            build_applyability_revision_feedback(gate),
            details={
                "extracted_count": int(gate.get("extracted_count") or 0),
                "required_target_count": int(gate.get("required_target_count") or 0),
                "missing_count": len(gate.get("missing_required") or []),
            },
        )


class FixFormatGate:
    """C2：修复代码不能是带占位的 class 骨架；新锁须经两行声明块或上下文授权。"""

    name = "fix_format"
    layer = "change"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """沿用 fix_format_completeness 的检查。"""
        from core.reasoning import agent_context_loop as loop

        feedback = loop.should_revise_for_fix_format(prompt=subject.prompt, analysis=subject.analysis_text)
        if not feedback:
            return _finding(self.name, self.layer, "passed" if fix_fences(subject.analysis_text) else "skipped")
        return _finding(self.name, self.layer, "failed", "invalid_fix_format", feedback)


class WritePathCompletenessGate:
    """C3：认定共享状态竞态时，写侧函数也必须给出完整补丁。"""

    name = "write_path_completeness"
    layer = "change"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """沿用 toctou_write_completeness 的检查。"""
        from core.reasoning import agent_context_loop as loop

        if subject.next_action_kind and not subject.proposes_fix:
            return _finding(self.name, self.layer, "skipped", "fix_not_proposed")
        missing = loop.should_revise_for_incomplete_write_fixes(prompt=subject.prompt, analysis=subject.analysis_text)
        if not missing:
            return _finding(self.name, self.layer, "skipped" if not fix_fences(subject.analysis_text) else "passed")
        from core.evaluation.toctou_write_completeness import build_write_path_revision_feedback

        return _finding(
            self.name, self.layer, "failed", "missing_write_path_fix",
            build_write_path_revision_feedback(missing),
            details={"missing_signatures": list(missing)[:8]},
        )


class ForbiddenPatternGate:
    """C4：禁止吞异常、注释断言、忽略崩溃信号、关闭告警等“消除症状”写法。"""

    name = "forbidden_patterns"
    layer = "change"

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """在修复围栏中查找禁止写法。"""
        fences = fix_fences(subject.analysis_text)
        if not fences:
            return _finding(self.name, self.layer, "skipped", "no_fix_code")
        hits: List[str] = []
        for block in fences:
            for pattern, label in _FORBIDDEN_PATTERNS:
                if pattern.search(block) and label not in hits:
                    hits.append(label)
        if not hits:
            return _finding(self.name, self.layer, "passed")
        return _finding(
            self.name, self.layer, "failed", "forbidden_pattern",
            "修复代码包含禁止的写法：" + "；".join(hits) + "。请改为修复根因，而不是掩盖症状。",
            details={"patterns": hits},
        )


class ChangeScopeGate:
    """C5：修复只能改已知源码文件，且规模在上限以内。"""

    name = "change_scope"
    layer = "change"

    def __init__(self, max_fix_lines: int = DEFAULT_MAX_FIX_LINES):
        """设置修复代码总行数上限。"""
        self.max_fix_lines = max(1, int(max_fix_lines))

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """校验目标文件属于代码上下文、改动总行数不超限。"""
        fences = fix_fences(subject.analysis_text)
        if not subject.proposes_fix or not fences:
            return _finding(self.name, self.layer, "skipped", "no_fix_code")
        problems: List[str] = []
        details: Dict[str, Any] = {}
        total_lines = sum(len([ln for ln in block.splitlines() if ln.strip()]) for block in fences)
        details["fix_lines"] = total_lines
        if total_lines > self.max_fix_lines:
            problems.append(f"修复代码共 {total_lines} 行，超过上限 {self.max_fix_lines} 行，请只保留必改函数")
        known = _known_code_files(subject.code_context)
        known_stems = {Path(name).stem for name in known}
        targets = [Path(name).name for name in fix_target_files(subject.analysis_text)]
        prompt = str(subject.prompt or "")
        if known and targets:
            outside = [
                name for name in targets
                if name not in known and Path(name).stem not in known_stems and name not in prompt
            ]
            details["outside_files"] = outside
            if outside:
                problems.append(
                    "修复涉及的文件不在已定位的源码范围内：" + "、".join(f"`{n}`" for n in outside)
                    + "。请只修改崩溃相关、已提供源码的文件，文件名需与源码一致"
                )
        if not problems:
            return _finding(self.name, self.layer, "passed", details=details)
        return _finding(self.name, self.layer, "failed", "change_out_of_scope", "；".join(problems) + "。",
                        details=details)


def default_gates(*, max_fix_lines: int = DEFAULT_MAX_FIX_LINES) -> List[Any]:
    """按 A→B→C 顺序返回默认门禁。"""
    return [
        ReportStructureGate(),
        ConfidenceConsistencyGate(),
        RootCauseAnchorGate(),
        FixMatchesDiagnosisGate(),
        PatchApplyabilityGate(),
        FixFormatGate(),
        WritePathCompletenessGate(),
        ForbiddenPatternGate(),
        ChangeScopeGate(max_fix_lines=max_fix_lines),
    ]


def change_gates(*, max_fix_lines: int = DEFAULT_MAX_FIX_LINES) -> List[Any]:
    """只含改动记录层（C）的门禁：用于模型尚未给出最终结论的回合。"""
    return [gate for gate in default_gates(max_fix_lines=max_fix_lines) if gate.layer == "change"]


def build_default_evaluator(*, layers: Iterable[str] = ("response", "evidence", "change"),
                            max_fix_lines: int = DEFAULT_MAX_FIX_LINES) -> GateEvaluator:
    """构造默认的 L0 门禁评估器。"""
    wanted = set(layers)
    return GateEvaluator([g for g in default_gates(max_fix_lines=max_fix_lines) if g.layer in wanted])


def stack_symbols_from_prepare(prepare: Optional[Dict[str, Any]], anchors: Optional[Dict[str, Any]] = None
                               ) -> List[str]:
    """从确定性诊断与锚点中收集崩溃栈函数名。"""
    symbols: List[str] = []

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in symbols and not text.startswith("0x"):
            symbols.append(text)

    diagnosis = (prepare or {}).get("crash_diagnosis") if isinstance(prepare, dict) else None
    summary = diagnosis.get("stack_summary") if isinstance(diagnosis, dict) else None
    if isinstance(summary, dict):
        _add(summary.get("crash_function"))
        for frame in summary.get("top_frames") or []:
            if isinstance(frame, dict):
                _add(frame.get("function"))
    for value in (anchors or {}).get("stack_symbols") or []:
        _add(value)
    return symbols[:12]


def problem_types_from_prepare(prepare: Optional[Dict[str, Any]], problem: Optional[Dict[str, Any]] = None
                               ) -> List[str]:
    """从确定性诊断中取问题类型（只信诊断，不从模型正文猜）。"""
    values: List[str] = []
    diagnosis = (prepare or {}).get("crash_diagnosis") if isinstance(prepare, dict) else None
    if isinstance(diagnosis, dict):
        classification = diagnosis.get("crash_classification")
        if isinstance(classification, dict):
            try:
                confidence = float(classification.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            # 只信确定性诊断里置信度足够的分类，避免启发式分类把模型拉偏。
            if confidence >= MIN_CLASSIFICATION_CONFIDENCE:
                values.append(str(classification.get("primary_pattern") or ""))
        values.append(str(diagnosis.get("problem_type") or ""))
    if isinstance(problem, dict):
        values.append(str(problem.get("problem_type") or ""))
    return [v for v in values if normalize_problem_type(v)]


def evidence_tier_counts(items: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """统计证据分级（domain.EVIDENCE_TIERS）。"""
    counts: Dict[str, int] = {}
    for item in items or []:
        tier = str((item or {}).get("tier") or "") if isinstance(item, dict) else ""
        if tier:
            counts[tier] = counts.get(tier, 0) + 1
    return counts
