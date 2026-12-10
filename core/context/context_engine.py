"""Per-run context engineering for the bounded analyze agent loop."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

from core.reasoning.agent_output_parser import parse_agent_decision
from core.reasoning.agent_schema import CONTEXT_INTELLIGENCE_REQUEST_TYPES, CONTEXT_REQUEST_TYPES
from core.context.context_loop_contract import assemble_loop_prompt
from core.context.context_request_contract import (
    all_context_requests_blocked,
    build_pre_round_add_res,
)
from core.context.context_compactor import ContextCompactor
from core.context.context_parts import ContextPart, parts_from_evidence
from core.context.evidence_graph import EvidenceGraph
from core.intelligence.knowledge.provider import FACT, UNVERIFIED
from core.intelligence.knowledge.views import view_for


TERMINATION_REASONS = frozenset({
    "model_final",
    "max_rounds",
    "all_requests_blocked",
    "invalid_schema",
    "llm_budget_exhausted",
    "llm_error",
    "ready_to_fix",
    "insufficient_evidence",
    "prompt_capacity_exceeded",
})

# 上一轮分析最多占本轮 prompt 预算的 1/N，超过时交给 history_summarizer 压缩。
HISTORY_BUDGET_DIVISOR = 4


def estimate_tokens(chars: int) -> int:
    """字符数粗估 token（4 字符 / token），与预算换算保持一致。"""
    return (max(0, int(chars)) + 3) // 4


# 未配置上下文窗口时，按常见模型窗口减去输出预留。字符按 4 字/token 估算。
DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000
DEFAULT_OUTPUT_RESERVE_TOKENS = 8192
PROMPT_CAPACITY_STOP = (
    "提示容量不足：契约与崩溃摘要无法完整放入模型上下文，已停止发送，避免提交残缺内容。"
)

# ── Agent 上下文循环（context loop）的轮数 / 每轮请求数阈值（集中定义，避免散落的魔数）──
# scope=full 或 prompt_mode=analysis 时的默认轮数。
DEFAULT_AGENT_ROUNDS = 6
# 其它 scope 的默认轮数，同时作为显式 max_agent_rounds 的下限。
MIN_AGENT_ROUNDS = 1
# 显式 max_agent_rounds 的硬上限，防止轮数失控导致耗时 / 成本放大。
MAX_AGENT_ROUNDS_HARD_CAP = 10
# ContextEngineConfig 未显式指定时每轮上下文请求数的回退默认。
# 注意：真实运行入口 analyze_pipeline 目前另有默认 8，两者尚未统一（见该文件注释）。
DEFAULT_CONTEXT_REQUESTS_PER_ROUND = 5
# 每轮上下文请求数硬上限。
MAX_CONTEXT_REQUESTS_PER_ROUND_HARD_CAP = 16

# 不在崩溃栈或写路径上的函数，超过该长度只留签名。崩溃函数本身再长也整段保留。
_OVERSIZED_FUNCTION_CHARS = 6000
_QUALIFIED_SYMBOL_RE = re.compile(
    r"\b((?:~?[A-Za-z_][A-Za-z0-9_]*)(?:::(?:~?[A-Za-z_][A-Za-z0-9_]*))+)"
)
_LONG_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{7,})\s*\(")


def default_prompt_char_budget(config: Optional[Dict[str, Any]] = None) -> int:
    """模型上下文去掉输出预留后的字符上限。

    调用方显式传入 ``evidence_max_chars`` 时使用该上限；否则用上下文窗口。
    """
    raw = config if isinstance(config, dict) else {}
    # 实验用覆盖：环境变量 SA_EVIDENCE_MAX_CHARS 置为正整数时直接作为每轮字符预算上限，
    # 便于在不改配置管线的情况下验证「发给 LLM 的上下文容量」对耗时的影响。
    env_override = os.environ.get("SA_EVIDENCE_MAX_CHARS")
    if env_override:
        try:
            value = int(env_override)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    window = int(raw.get("context_window_tokens") or DEFAULT_CONTEXT_WINDOW_TOKENS)
    reserve = int(raw.get("output_reserve_tokens") or DEFAULT_OUTPUT_RESERVE_TOKENS)
    usable = max(1024, window - max(0, reserve))
    capacity = usable * 4
    explicit = raw.get("evidence_max_chars")
    if explicit:
        return max(1, int(explicit))
    return capacity


def resolve_agent_loop(
    problem: Optional[Dict[str, Any]] = None,
    *,
    explicit: Optional[str] = None,
) -> str:
    """Default: ``scope=full`` uses bounded ``context_loop`` unless explicitly ``single``."""
    if explicit in {"single", "context_loop"}:
        return explicit
    value = problem if isinstance(problem, dict) else {}
    raw = str(value.get("agent_loop") or "").strip().lower()
    if raw in {"single", "context_loop"}:
        return raw
    scope = str(value.get("scope") or "full").strip().lower()
    prompt_mode = str(value.get("prompt_mode") or "fix").strip().lower()
    if scope == "full" or prompt_mode in {"analysis", "fix"}:
        return "context_loop"
    return "single"


def resolve_max_agent_rounds(problem: Optional[Dict[str, Any]]) -> int:
    value = problem if isinstance(problem, dict) else {}
    try:
        configured = int(value.get("max_agent_rounds") or 0)
    except (TypeError, ValueError):
        configured = 0
    if configured > 0:
        return max(MIN_AGENT_ROUNDS, min(configured, MAX_AGENT_ROUNDS_HARD_CAP))
    scope = str(value.get("scope") or "full").strip().lower()
    prompt_mode = str(value.get("prompt_mode") or "fix").strip().lower()
    from core.intelligence.config import is_fast_intel_profile

    if is_fast_intel_profile(value.get("intel_profile")):
        return 3
    if scope == "full" or prompt_mode == "analysis":
        return DEFAULT_AGENT_ROUNDS
    return MIN_AGENT_ROUNDS


def extract_stack_priority_classes(problem: Optional[Dict[str, Any]]) -> List[str]:
    value = problem if isinstance(problem, dict) else {}
    classes: List[str] = []
    seen: set[str] = set()

    def _add(name: Any) -> None:
        token = str(name or "").strip()
        if token and token not in seen:
            seen.add(token)
            classes.append(token)

    for key in ("stack_priority_classes", "crash_priority_classes"):
        raw = value.get(key)
        if isinstance(raw, list):
            for item in raw:
                _add(item)
    for blob_key in ("parsed_stack", "symbolized_stack", "resolve_stack"):
        blob = value.get(blob_key)
        if not isinstance(blob, dict):
            continue
        for thread in blob.get("threads", []) or []:
            if not isinstance(thread, dict):
                continue
            for frame in thread.get("frames", []) or []:
                if not isinstance(frame, dict):
                    continue
                for token_key in ("function", "symbol", "raw_symbol"):
                    text = str(frame.get(token_key) or "")
                    for match in re.finditer(r"\b([A-Z][A-Za-z0-9_]*(?:::[A-Za-z0-9_~]+)*)\b", text):
                        head = match.group(1).split("::")[0]
                        if head.endswith("Layer") or head.endswith("Control") or head.startswith("C"):
                            _add(head)
    return classes[:12]


@dataclass(frozen=True)
class ContextEngineConfig:
    max_requests: int = DEFAULT_CONTEXT_REQUESTS_PER_ROUND
    max_chars: int = 24000
    max_tokens: int = 0
    supported_request_types: frozenset[str] = CONTEXT_REQUEST_TYPES

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "max_requests",
            max(1, min(int(self.max_requests), MAX_CONTEXT_REQUESTS_PER_ROUND_HARD_CAP)),
        )
        object.__setattr__(self, "max_chars", max(4000, int(self.max_chars)))
        object.__setattr__(self, "max_tokens", max(0, int(self.max_tokens)))

    @property
    def effective_max_chars(self) -> int:
        if self.max_tokens:
            return min(self.max_chars, max(4000, self.max_tokens * 4))
        return self.max_chars


@dataclass
class ContextTurn:
    round_index: int
    kind: str
    prompt: str = ""
    analysis: str = ""
    decision: Dict[str, Any] = field(default_factory=dict)
    context_requests: List[Dict[str, Any]] = field(default_factory=list)
    invalid_context_requests: List[Dict[str, Any]] = field(default_factory=list)
    resolved_context: List[Dict[str, Any]] = field(default_factory=list)
    evidence_delta: List[Dict[str, Any]] = field(default_factory=list)
    pre_round_add_res: Optional[Dict[str, Any]] = None
    termination_reason: Optional[str] = None
    hypotheses: List[Dict[str, Any]] = field(default_factory=list)
    next_action: Dict[str, Any] = field(default_factory=dict)
    #: Uniform action requests derived from context_requests, for Runtime
    #: dispatch.  Each entry is an ActionRequest.to_dict() payload.
    action_requests: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        value = asdict(self)
        value["schema_version"] = 2
        value["round"] = self.round_index
        return value


@dataclass
class ContextSession:
    mode: str = "single"
    #: 任务标识，多任务并行时用于归属证据与报告。
    task_id: str = ""
    #: 本次崩溃的关键信息（日志摘要、栈顶符号等），跨轮固定不变。
    crash_info: Dict[str, Any] = field(default_factory=dict)
    #: 已生成的最终报告；未生成时为空。
    final_report: Dict[str, Any] = field(default_factory=dict)
    status: str = "running"
    termination_reason: Optional[str] = None
    turns: List[ContextTurn] = field(default_factory=list)
    request_ledger: List[Dict[str, Any]] = field(default_factory=list)
    budget: Dict[str, Any] = field(default_factory=dict)
    stats: Dict[str, int] = field(default_factory=lambda: {
        "model_turns": 0,
        "valid_requests": 0,
        "invalid_requests": 0,
        "resolved_requests": 0,
        # 成本控制：轮数、LLM 调用、耗时与 token 一起统计，便于评估多轮收益。
        "llm_calls": 0,
        "empty_evidence_streak": 0,
        "elapsed_ms": 0,
        "prompt_chars": 0,
        "total_tokens": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
    })
    hypotheses: List[Dict[str, Any]] = field(default_factory=list)
    investigation_actions: List[Dict[str, Any]] = field(default_factory=list)
    evidence_confidence: Dict[str, float] = field(default_factory=lambda: {
        "deterministic": 0.0,
        "repository": 0.0,
        "executable": 0.0,
    })
    repo_map: Dict[str, Any] = field(default_factory=dict)
    compaction: Dict[str, Any] = field(default_factory=dict)
    focus_chain: List[Dict[str, Any]] = field(default_factory=list)
    parts: List[Dict[str, Any]] = field(default_factory=list)
    verification_claim: Dict[str, Any] = field(default_factory=dict)
    verification_capabilities: List[Dict[str, Any]] = field(default_factory=list)
    reproduction_plan: Dict[str, Any] = field(default_factory=dict)
    verification_plan_fingerprint: str = ""
    evidence_graph: Dict[str, Any] = field(default_factory=dict)
    evaluation: Dict[str, Any] = field(default_factory=dict)
    plan_execution: Dict[str, Any] = field(default_factory=dict)
    reasoning_trace: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": 2,
            "mode": self.mode,
            "task_id": self.task_id,
            "crash_info": dict(self.crash_info),
            "final_report": dict(self.final_report),
            "status": self.status,
            "termination_reason": self.termination_reason,
            "rounds": [turn.to_dict() for turn in self.turns],
            "request_ledger": list(self.request_ledger),
            "budget": dict(self.budget),
            "stats": dict(self.stats),
            "hypotheses": list(self.hypotheses),
            "investigation_actions": list(self.investigation_actions),
            "evidence_confidence": dict(self.evidence_confidence),
            "repo_map": dict(self.repo_map),
            "compaction": dict(self.compaction),
            "focus_chain": list(self.focus_chain),
            "context_parts": list(self.parts),
            "verification_claim": dict(self.verification_claim),
            "verification_capabilities": list(self.verification_capabilities),
            "reproduction_plan": dict(self.reproduction_plan),
            "verification_plan_fingerprint": self.verification_plan_fingerprint,
            "evidence_graph": dict(self.evidence_graph),
            "evaluation": dict(self.evaluation),
            "plan_execution": dict(self.plan_execution),
            "reasoning_trace": list(self.reasoning_trace),
        }


class ContextResolver(Protocol):
    request_type: str

    def resolve(self, request: Dict[str, Any]) -> Dict[str, Any]: ...


@dataclass
class CallableContextResolver:
    request_type: str
    callback: Callable[[Dict[str, Any]], Dict[str, Any]]

    def resolve(self, request: Dict[str, Any]) -> Dict[str, Any]:
        return self.callback(request)


class ContextResolverRegistry:
    def __init__(self, resolvers: Optional[Iterable[ContextResolver]] = None):
        self._resolvers: Dict[str, ContextResolver] = {}
        for resolver in resolvers or ():
            self.register(resolver)

    def register(self, resolver: ContextResolver) -> None:
        request_type = str(resolver.request_type or "").strip().lower()
        if not request_type:
            raise ValueError("context resolver request_type is required")
        self._resolvers[request_type] = resolver

    @property
    def request_types(self) -> frozenset[str]:
        return frozenset(self._resolvers)

    def resolve(self, request: Dict[str, Any]) -> Dict[str, Any]:
        request_type = str(request.get("type") or "function").strip().lower()
        resolver = self._resolvers.get(request_type)
        if resolver is None:
            return {
                "request": dict(request),
                "success": False,
                "rejected": True,
                "reject_reason": "unsupported_request_type",
                "error": f"unsupported context request type: {request_type}",
            }
        result = resolver.resolve(dict(request))
        if not isinstance(result, dict):
            result = {"success": False, "error": "context resolver returned a non-object"}
        result.setdefault("request", dict(request))
        content = str(result.get("content") or result.get("source_content") or "")
        result.setdefault("provider", request_type)
        result.setdefault("source", "context_resolver")
        result.setdefault("evidence_type", "repository")
        result.setdefault("confidence", 0.7 if result.get("success") else 0.0)
        result.setdefault("cost", {"chars": len(content), "tokens": max(1, len(content) // 4) if content else 0})
        result.setdefault("provenance", {
            "file": result.get("file") or request.get("file"),
            "line_start": result.get("line_start") or result.get("line_number") or request.get("line_number"),
            "line_end": result.get("line_end"),
        })
        return result


class RequestLedger:
    def __init__(self):
        self._entries: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def key(request: Dict[str, Any]) -> str:
        request_type = str(request.get("type") or "function").strip().lower()
        symbol = " ".join(str(request.get("symbol") or "").strip().split())
        file_path = str(request.get("file") or "").strip()
        line = int(request.get("line_number") or request.get("line") or 0)
        return f"{request_type}:{file_path}:{line}:{symbol}"

    def get(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        value = self._entries.get(self.key(request))
        return dict(value) if value is not None else None

    def record(self, request: Dict[str, Any], resolution: Dict[str, Any], round_index: int) -> Dict[str, Any]:
        if resolution.get("success"):
            status = "success"
        elif resolution.get("rejected"):
            status = "rejected"
        elif resolution.get("skipped"):
            status = "duplicate"
        elif resolution.get("lookup_exhausted"):
            status = "exhausted"
        else:
            status = "failed"
        entry = {
            "key": self.key(request),
            "type": str(request.get("type") or "function"),
            "symbol": str(request.get("symbol") or ""),
            "file": str(resolution.get("file") or request.get("file") or ""),
            "line_number": int(request.get("line_number") or request.get("line") or 0),
            "status": status,
            "round": int(round_index),
            "error": str(resolution.get("error") or "") or None,
            "attempts": [{
                "round": int(round_index),
                "status": status,
                "error": str(resolution.get("error") or "") or None,
            }],
        }
        self._entries[entry["key"]] = entry
        return dict(entry)

    def record_duplicate(self, request: Dict[str, Any], round_index: int) -> Dict[str, Any]:
        key = self.key(request)
        entry = self._entries[key]
        attempts = list(entry.get("attempts") or [])
        attempts.append({
            "round": int(round_index),
            "status": "duplicate",
            "error": "duplicate context request",
        })
        entry["attempts"] = attempts
        entry["duplicate_count"] = int(entry.get("duplicate_count") or 0) + 1
        return dict(entry)

    def record_rejected(self, request: Dict[str, Any], round_index: int, error: str) -> Dict[str, Any]:
        resolution = {"success": False, "rejected": True, "error": error}
        prior = self._entries.get(self.key(request))
        if prior is None:
            return self.record(request, resolution, round_index)
        attempts = list(prior.get("attempts") or [])
        attempts.append({"round": int(round_index), "status": "rejected", "error": error})
        prior["attempts"] = attempts
        prior["rejected_count"] = int(prior.get("rejected_count") or 0) + 1
        return dict(prior)

    def entries(self) -> List[Dict[str, Any]]:
        return [dict(value) for value in self._entries.values()]

    def markdown(self, *, max_chars: int = 3000) -> str:
        if not self._entries:
            return ""
        lines = ["## 已处理的上下文请求", "以下请求不得在后续轮次重复提出："]
        for item in self._entries.values():
            target = item.get("symbol") or item.get("file") or item.get("key")
            line = f"- `{item.get('type')}: {target}`：{item.get('status')}"
            if item.get("error"):
                line += f"；{item.get('error')}"
            lines.append(line)
        return "\n".join(lines)


class ContextEngine:
    """Own context state and request fulfillment without invoking the model."""

    def __init__(
        self,
        config: ContextEngineConfig,
        resolver_registry: ContextResolverRegistry,
        *,
        format_resolution: Optional[Callable[[Dict[str, Any]], str]] = None,
        decision_parser: Optional[Callable[[str], Dict[str, Any]]] = None,
        observation_store: Any = None,
        repo_map: Optional[Dict[str, Any]] = None,
        trace: Any = None,
        evidence_retriever: Any = None,
        investigation_plan: Any = None,
        verification_profile: Any = None,
        apply_ai_fixes: bool = False,
        code_context: Optional[Dict[str, Any]] = None,
        code_roots: Optional[List[str]] = None,
        history_summarizer: Optional[Callable[[str], str]] = None,
        code_intelligence: Any = None,
    ):
        self.config = config
        # 上一轮分析过长时用它压缩；失败或未配置时退回按规则截断。
        self.history_summarizer = history_summarizer
        self.resolvers = resolver_registry
        self.format_resolution = format_resolution or (lambda item: str(item))
        self.decision_parser = decision_parser
        self.observation_store = observation_store
        self.trace = trace
        self.evidence_retriever = evidence_retriever
        self.investigation_plan = investigation_plan
        self.apply_ai_fixes = bool(apply_ai_fixes)
        # 供多轮循环在 propose_fix 前做 dry-run 提取门禁（不写盘）。
        self.code_context = code_context if isinstance(code_context, dict) else None
        self.code_roots = [str(p) for p in (code_roots or []) if str(p or "").strip()]
        #: Optional code intelligence facade; when provided, code-type
        #: context requests are delegated to it instead of the raw resolver
        #: registry.  Falls back to the registry when None.
        self.code_intelligence = code_intelligence
        self.ledger = RequestLedger()
        self.session = ContextSession(mode="context_loop")
        if verification_profile is not None:
            try:
                from core.evaluation.verification_plan import capabilities_from_profile
                from core.evaluation.verification_profile import VerificationProfile
                parsed_profile = verification_profile if isinstance(verification_profile, VerificationProfile) else VerificationProfile.from_mapping(verification_profile)
                self.session.verification_capabilities = [item.to_dict() for item in capabilities_from_profile(parsed_profile)]
            except Exception:
                self.session.verification_capabilities = []
        self.session.budget = {
            "max_requests_per_round": config.max_requests,
            "max_chars_per_prompt": config.effective_max_chars,
            "max_tokens_per_prompt": config.max_tokens,
            "prompt_chars": 0,
        }
        self.session.repo_map = dict(repo_map or {})
        self.compactor = ContextCompactor()
        self._retained_source: List[Dict[str, Any]] = []
        self.prompt_capacity_exceeded = False
        self.evidence_graph = EvidenceGraph()
        if isinstance(self.session.repo_map.get("evidence_graph"), dict):
            self.evidence_graph = EvidenceGraph.from_dict(self.session.repo_map["evidence_graph"])

    #: Request types resolved by the Code Intelligence Engine.  Legacy types
    #: stay on the resolver registry because those return snippets directly.
    _INTELLIGENCE_REQUEST_TYPES = CONTEXT_INTELLIGENCE_REQUEST_TYPES | frozenset({"fix_presence"})

    def resolve_via_intelligence(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Resolve a knowledge-type request through CodeIntelligence.

        Returns a resolution dict compatible with the resolver registry
        output, or None when the request type is not supported or
        code_intelligence is not configured.
        """
        if self.code_intelligence is None:
            return None
        request_type = str(request.get("type") or "").strip().lower()
        if request_type not in self._INTELLIGENCE_REQUEST_TYPES:
            return None
        symbol = str(request.get("symbol") or "").strip()
        file_path = str(request.get("file") or "").strip()
        config = getattr(self.code_intelligence, "config", None)
        if (getattr(config, "call_edge", None) == "off"
                and request_type in {"thread_affinity", "call_path", "lock_coverage"}):
            # A fast request must not build the global thread/call graph through
            # this alternative entry point. Return bounded textual evidence,
            # explicitly leaving thread ownership and lock coverage unproven.
            from core.intelligence.coding.code_request_executor import CodeRequestExecutor
            from core.intelligence.coding.llm_code_request import LLMCodeRequest
            executor = getattr(self.code_intelligence, "_code_request_executor", None)
            if executor is None:
                executor = CodeRequestExecutor(self.code_intelligence)
                self.code_intelligence._code_request_executor = executor
            result = executor.execute(LLMCodeRequest(type="references", symbol=symbol, file=file_path))
            return {
                "request": dict(request), "success": False, "degraded": True,
                "context_type": request_type, "symbol": symbol, "file": result.file,
                "provider": "code-request-fast", "source": "code-request-fast",
                "content": result.content, "evidence_level": UNVERIFIED,
                "error": "global graph disabled; local references only; request complete reader/caller/writer functions to verify locks and threads",
            }
        try:
            view = view_for(self.code_intelligence.knowledge(), "crash")
            if request_type == "lsp":
                lsp = self.code_intelligence.lsp()
                status = lsp.capabilities()
                if not status.get("available"):
                    return {
                        "request": dict(request), "success": False,
                        "context_type": request_type, "symbol": symbol, "file": file_path,
                        "provider": "lsp", "source": "lsp", "degraded": True,
                        "error": status.get("reason", "LSP unavailable"),
                    }
                method = str(request.get("lsp_method") or "definition").strip().lower()
                query = lsp.definition if method == "definition" else lsp.references
                payload = query(symbol or file_path, file_path=file_path,
                                line=int(request.get("line") or 0))
                return {
                    "request": dict(request), "success": True,
                    "context_type": request_type, "symbol": symbol, "file": file_path,
                    "content": json.dumps(payload, ensure_ascii=False, default=str)[:8000],
                    "structured": payload,
                    "evidence_level": FACT if payload.get("result") else UNVERIFIED,
                    "provider": "lsp", "source": "lsp",
                    "confidence": 0.8 if payload.get("result") else 0.3,
                }
            if request_type == "fix_presence":
                from core.intelligence.history.fix_presence import analyze_fix_presence

                payload = analyze_fix_presence(
                    code_roots=self.code_intelligence.code_roots,
                    symbol=symbol,
                    commit=str(request.get("commit") or request.get("fix_commit") or ""),
                    file_path=file_path,
                )
                return {
                    "request": dict(request), "success": True,
                    "context_type": request_type, "symbol": symbol, "file": file_path,
                    "content": json.dumps(payload, ensure_ascii=False, default=str)[:4000],
                    "structured": payload,
                    "fix_status": payload.get("status"),
                    "evidence_level": FACT if payload.get("status") in {"merged", "missing"} else UNVERIFIED,
                    "provider": "code_intelligence", "source": "code_intelligence",
                    "confidence": 0.8 if payload.get("status") in {"merged", "missing"} else 0.3,
                }
            if request_type in {"thread_affinity", "call_path"} and symbol:
                model = self.code_intelligence.thread_model()
                model.build()
                if request_type == "thread_affinity":
                    rows = [
                        row for row in model.threads_report()
                        if any(symbol in str(fn) for fn in row.get("executed_functions") or [])
                    ]
                    payload = {"threads": rows, "coverage": model.coverage()}
                else:
                    payload = {"chains": self.code_intelligence.graph().ancestors(symbol)["chains"]}
                evidence_level = UNVERIFIED
            elif request_type == "lock_coverage" and symbol:
                sync = self.code_intelligence.thread_model().synchronizations(variable=symbol)
                payload = sync
                evidence_level = sync.get("confidence", UNVERIFIED)
            else:
                payload = view.query(symbol or file_path)
                evidence_level = FACT if payload.get("derived") else UNVERIFIED
            resolution: Dict[str, Any] = {
                "request": dict(request), "success": True,
                "context_type": request_type,
                "symbol": symbol, "file": file_path,
                "content": json.dumps(payload, ensure_ascii=False, default=str)[:8000],
                "structured": payload,
                "evidence_level": evidence_level,
                "stale": bool(payload.get("stale")) if isinstance(payload, dict) else False,
                "provider": "code_intelligence",
                "source": "code_intelligence",
                "confidence": 0.7 if evidence_level == FACT else 0.4,
            }
            if request_type in CONTEXT_INTELLIGENCE_REQUEST_TYPES - {"thread_affinity", "lock_coverage", "call_path"}:
                # 知识视图没查到派生知识：交给上层触发异步定向挖掘。
                resolution["knowledge_miss"] = not (
                    isinstance(payload, dict) and (payload.get("derived") or payload.get("nodes")))
            return resolution
        except Exception:
            return None
        return None

    def retrieve_evidence(self, anchors: Optional[Dict[str, Any]] = None, *, limit: int = 12) -> List[Dict[str, Any]]:
        """Return ranked repository candidates without invoking an LLM."""
        if self.evidence_retriever is None:
            return []
        try:
            values = self.evidence_retriever.retrieve(anchors or {}, limit=limit)
            return [dict(item) for item in values if isinstance(item, dict)]
        except Exception:
            return []

    def tool_specs(self) -> List[Dict[str, Any]]:
        """只读上下文工具描述；类型清单由当前可用能力生成。"""
        from core.actions.catalog import CONTEXT_TOOL_NAME, context_tool_schema

        available = set(self.config.supported_request_types) - set(self._INTELLIGENCE_REQUEST_TYPES)
        if self.code_intelligence is not None:
            available |= set(self._INTELLIGENCE_REQUEST_TYPES)
        return [{"name": CONTEXT_TOOL_NAME,
                 "description": "按需读取崩溃相关源码与代码智能证据（只调用本轮需要的类型）。",
                 "input_schema": context_tool_schema(available)}]

    def merge_tool_call_requests(self, parsed: Dict[str, Any], tool_calls: Any) -> Dict[str, Any]:
        """把模型原生 tool_call 翻译并合并进本轮 context_requests（去重）。"""
        from core.actions.catalog import context_requests_from_tool_calls

        extra = context_requests_from_tool_calls(tool_calls)
        if not extra:
            return parsed
        merged = dict(parsed)
        seen = {(r.get("type"), r.get("symbol"), r.get("file"), r.get("line_number"))
                for r in merged.get("context_requests") or []}
        requests = list(merged.get("context_requests") or [])
        for request in extra:
            key = (request.get("type"), request.get("symbol"), request.get("file"), request.get("line_number"))
            if key not in seen:
                requests.append(request)
                seen.add(key)
        merged["context_requests"] = requests
        merged["tool_call_requests"] = len(extra)
        return merged

    def parse_decision(self, analysis_text: str) -> Dict[str, Any]:
        if self.decision_parser is not None:
            parsed = self.decision_parser(analysis_text)
        else:
            parsed = parse_agent_decision(
                analysis_text,
                allowed_types=set(self.config.supported_request_types),
            )
        raw = parsed.get("raw_payload") if isinstance(parsed.get("raw_payload"), dict) else {}
        requests = list(parsed.get("context_requests") or [])[: self.config.max_requests]
        invalid = list(parsed.get("invalid_context_requests") or [])
        wants_more = (
            raw.get("agent_can_fetch_more") is True
            if raw
            else parsed.get("agent_can_fetch_more") is True
        )
        self.session.stats["valid_requests"] += len(requests)
        self.session.stats["invalid_requests"] += len(invalid)
        if self.trace is not None:
            self.trace.emit("agent.decision", kind="agent", name="context_engine", status="success",
                            request_count=len(requests), invalid_count=len(invalid))
        verification_claim = self._normalize_verification_claim(raw.get("verification_claim"))
        if verification_claim:
            self.session.verification_claim = verification_claim
        reproduction_plan = self._normalize_reproduction_plan(raw.get("reproduction_plan"))
        if reproduction_plan:
            capabilities = self.session.verification_capabilities
            allowed = {str(item.get("check_id")) for item in capabilities if isinstance(item, dict)}
            if reproduction_plan.get("check_id") not in allowed:
                reproduction_plan = {}
            else:
                self.session.reproduction_plan = reproduction_plan
                self.session.verification_plan_fingerprint = str(raw.get("verification_plan_fingerprint") or "")
        return {
            **parsed,
            "agent_can_fetch_more": bool(wants_more and requests),
            "requested_more": wants_more,
            "has_control_contract": isinstance(raw.get("agent_can_fetch_more"), bool),
            "context_requests": requests,
            "invalid_context_requests": invalid,
            "hypotheses": self._normalize_hypotheses(raw.get("hypotheses")),
            "next_action": self._normalize_next_action(raw.get("next_action")),
            "verification_claim": verification_claim,
            "reproduction_plan": reproduction_plan,
        }

    @staticmethod
    def _normalize_reproduction_plan(value: Any) -> Dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        check_id = str(value.get("check_id") or "").strip()
        purpose = str(value.get("purpose") or "").strip()
        if not check_id or purpose not in {"pre_fix_reproduce", "post_fix_verify", "compile", "static_check", "test", "reproduce"}:
            return {}
        # Commands are never accepted from the model decision.
        return {"check_id": check_id, "purpose": purpose}

    @staticmethod
    def _normalize_verification_claim(value: Any) -> Dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        statement = str(value.get("statement") or value.get("claim") or "").strip()
        if not statement:
            return {}
        evidence = value.get("required_evidence") or []
        if not isinstance(evidence, list):
            evidence = []
        level = str(value.get("minimum_level") or "L1").upper()
        if level not in {"L0", "L1", "L2", "L3", "L4"}:
            level = "L1"
        return {"statement": statement[:1000],
                "required_evidence": [str(x)[:120] for x in evidence if isinstance(x, str)][:16],
                "minimum_level": level}

    @staticmethod
    def _normalize_hypotheses(value: Any) -> List[Dict[str, Any]]:
        if not isinstance(value, list):
            return []
        result: List[Dict[str, Any]] = []
        for index, item in enumerate(value[:8]):
            if not isinstance(item, dict):
                continue
            statement = str(item.get("statement") or item.get("hypothesis") or "").strip()
            if not statement:
                continue
            try:
                confidence = max(0.0, min(1.0, float(item.get("confidence") or 0.0)))
            except (TypeError, ValueError):
                confidence = 0.0
            result.append({
                "id": str(item.get("id") or f"h{index + 1}"),
                "statement": statement[:1000],
                "status": str(item.get("status") or "open").lower(),
                "confidence": confidence,
                "supporting_evidence": list(item.get("supporting_evidence") or [])[:20],
                "contradicting_evidence": list(item.get("contradicting_evidence") or [])[:20],
                "missing_evidence": list(item.get("missing_evidence") or [])[:20],
                "next_action": str(item.get("next_action") or "")[:200],
                "refutation": str(item.get("refutation") or item.get("refute_if") or "")[:500],
            })
        return result

    @staticmethod
    def _normalize_next_action(value: Any) -> Dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        kind = str(value.get("kind") or "").strip().lower()
        allowed = {
            "inspect", "search", "test", "reproduce", "final",
            "explore", "propose_fix", "insufficient_evidence",
        }
        if kind not in allowed:
            return {}
        return {
            "kind": kind,
            "target": str(value.get("target") or "")[:500],
            "reason": str(value.get("reason") or "")[:1000],
        }

    #: 假设状态：open 待验证，supported 有支持证据，refuted 有反证，
    #: unverifiable 静态证据无法判定。
    HYPOTHESIS_STATES = frozenset({"open", "testing", "supported", "refuted", "unverifiable"})

    @classmethod
    def _merge_hypotheses(cls, current: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按 id 合并假设，保留已排除项与已累积的证据，不被单轮输出覆盖。"""
        merged: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        for item in list(current) + list(incoming):
            if not isinstance(item, dict):
                continue
            key = str(item.get("id") or "").strip()
            if not key:
                continue
            if key not in merged:
                merged[key] = dict(item)
                order.append(key)
                continue
            prior = merged[key]
            prior["supporting_evidence"] = list(prior.get("supporting_evidence") or [])
            prior["contradicting_evidence"] = list(prior.get("contradicting_evidence") or [])
            for field in ("statement", "status", "refutation", "next_action"):
                value = item.get(field)
                if value not in (None, "", "open"):
                    prior[field] = value
            try:
                prior["confidence"] = max(
                    float(prior.get("confidence") or 0.0),
                    float(item.get("confidence") or 0.0),
                )
            except (TypeError, ValueError):
                pass
            for field in ("supporting_evidence", "contradicting_evidence", "missing_evidence"):
                for value in item.get(field) or []:
                    if value not in prior.setdefault(field, []):
                        prior[field].append(value)
            if str(item.get("status") or "").lower() in cls.HYPOTHESIS_STATES:
                prior["status"] = str(item.get("status")).lower()
        return [merged[key] for key in order]

    def _current_hypothesis(self) -> Optional[Dict[str, Any]]:
        """当前焦点假设：优先未验证的，其次有支持证据的。"""
        for state in ("open", "testing", "supported"):
            for item in self.session.hypotheses:
                if isinstance(item, dict) and str(item.get("status") or "open").lower() == state:
                    return item
        return self.session.hypotheses[0] if self.session.hypotheses else None

    def next_unverified_hypothesis(self) -> Optional[Dict[str, Any]]:
        """切换方向用：返回下一个尚未验证的假设。"""
        current = self._current_hypothesis()
        current_id = str((current or {}).get("id") or "")
        for item in self.session.hypotheses:
            if not isinstance(item, dict):
                continue
            if str(item.get("id") or "") != current_id and str(item.get("status") or "open").lower() in {"open", "testing"}:
                return item
        return None

    def update_investigation(self, decision: Dict[str, Any], *, round_index: int, resolved: Sequence[Dict[str, Any]] = ()) -> None:
        hypotheses = self._normalize_hypotheses(decision.get("hypotheses"))
        if hypotheses:
            self.session.hypotheses = self._merge_hypotheses(self.session.hypotheses, hypotheses)
            for hypothesis in self.session.hypotheses:
                self.evidence_graph.add_node("hypothesis", hypothesis, round=round_index)
        action = self._normalize_next_action(decision.get("next_action"))
        if action:
            self.session.investigation_actions.append({"round": int(round_index), **action})
            self.session.investigation_actions = self.session.investigation_actions[-32:]
        # Keep one explicit, replayable focus for the current investigation.
        if action or hypotheses:
            goal = (action.get("reason") or action.get("target") or
                    (self._current_hypothesis() or {}).get("statement") or
                    "investigate crash root cause")
            focus = self.session.focus_chain[-1] if self.session.focus_chain else None
            if not focus or focus.get("status") != "open" or focus.get("goal") != goal:
                focus = {"id": f"f{len(self.session.focus_chain) + 1}", "goal": str(goal)[:500],
                         "status": "open", "hypothesis_ids": [h.get("id") for h in hypotheses],
                         "focus_hypothesis_id": (self._current_hypothesis() or {}).get("id", ""),
                         "evidence_ids": [], "next_actions": [action.get("kind")] if action else [],
                         "last_updated_round": int(round_index)}
                self.session.focus_chain.append(focus)
            else:
                focus["hypothesis_ids"] = [h.get("id") for h in hypotheses] or focus.get("hypothesis_ids", [])
                current = self._current_hypothesis()
                if current:
                    focus["focus_hypothesis_id"] = str(current.get("id") or "")
                focus["next_actions"] = [action.get("kind")] if action else focus.get("next_actions", [])
                focus["last_updated_round"] = int(round_index)
            self.session.focus_chain = self.session.focus_chain[-16:]
        # New hypotheses and focus goals are retrieval signals.  Refresh only
        # the bounded candidate list; source content is still fetched through
        # explicit ContextRequests, so this cannot inflate the prompt or
        # bypass the normal resolver/permission path.
        if self.evidence_retriever is not None and (hypotheses or action):
            try:
                anchors = dict(self.session.repo_map.get("investigation_anchors") or {})
                anchors["hypotheses"] = self.session.hypotheses
                anchors["next_actions"] = [action.get("kind")] if action else []
                anchors["focus_goal"] = self.session.focus_chain[-1] if self.session.focus_chain else ""
                anchors["recent_observations"] = self.session.parts[-8:]
                refreshed = self.retrieve_evidence(anchors, limit=12)
                existing = self.session.repo_map.get("retrieval_candidates") or []
                merged: Dict[str, Dict[str, Any]] = {}
                for item in list(existing) + list(refreshed):
                    if not isinstance(item, dict) or not item.get("file"):
                        continue
                    key = "%s:%s:%s" % (item.get("file"), item.get("line_start", 0), item.get("symbol", ""))
                    prior = merged.get(key)
                    if prior is None or float(item.get("score") or 0) > float(prior.get("score") or 0):
                        merged[key] = dict(item)
                ordered = sorted(merged.values(), key=lambda item: (-float(item.get("score") or 0), str(item.get("file") or "")))[:24]
                self.session.repo_map["retrieval_candidates"] = ordered
            except Exception:
                pass
        if resolved:
            successes = sum(1 for item in resolved if isinstance(item, dict) and item.get("success"))
            total = sum(1 for item in resolved if isinstance(item, dict))
            if total:
                prior = float(self.session.evidence_confidence.get("repository") or 0.0)
                current = float(successes) / float(total)
                self.session.evidence_confidence["repository"] = round(prior * 0.6 + current * 0.4, 4)
            for item in resolved:
                if not isinstance(item, dict):
                    continue
                request = item.get("request") if isinstance(item.get("request"), dict) else {}
                hypothesis_id = str(request.get("hypothesis_id") or "").strip()
                source_id = self.evidence_graph.add_node(
                    "observation", {"request": request, "success": bool(item.get("success"))},
                    round=round_index,
                )
                # 取到证据只说明“已取得”，是否支持假设由模型下一轮引用后判定。
                relation = "retrieved_for" if item.get("success") else "informs"
                targets = [hypothesis_id] if hypothesis_id else []
                for target in targets:
                    target_id = self.evidence_graph.add_node("hypothesis", {"id": target})
                    self.evidence_graph.add_edge(source_id, relation, target_id, round=round_index)
            self.session.evidence_graph = self.evidence_graph.to_dict()
            if self.investigation_plan is not None:
                try:
                    anchors = dict(self.session.repo_map.get("investigation_anchors") or {})
                    anchors["hypotheses"] = self.session.hypotheses
                    candidates = self.session.repo_map.get("retrieval_candidates") or []
                    self.investigation_plan.observe(
                        resolved, round_index=round_index, anchors=anchors, candidates=candidates,
                    )
                    self.sync_plan()
                except Exception:
                    # Planning is advisory and must never break evidence resolution.
                    pass
        self.session.evidence_graph = self.evidence_graph.to_dict()

    def sync_plan(self) -> None:
        """把计划会话的建议与执行状态写回 session（提示词与报告读取这里）。"""
        if self.investigation_plan is None:
            return
        self.session.repo_map["investigation_plan"] = self.investigation_plan.suggestions()
        self.session.plan_execution = self.investigation_plan.to_dict()

    def ingest_observation(self, observation: Dict[str, Any], *, round_index: int = 0) -> None:
        """Feed executable/runtime feedback into open hypotheses without treating it as proof."""
        if not isinstance(observation, dict):
            return
        self.session.parts.extend(p.to_dict() for p in parts_from_evidence([{**observation, "round": round_index}]))
        self.session.parts = self.session.parts[-256:]
        if self.observation_store is not None and hasattr(self.observation_store, "add"):
            try:
                from core.memory.observations import Observation
                self.observation_store.add(Observation(
                    kind=str(observation.get("kind") or "runtime_event"),
                    source=str(observation.get("source") or "context_engine"),
                    status=str(observation.get("status") or "unknown"),
                    summary=str(observation.get("summary") or observation.get("error") or ""),
                    round=int(round_index), details=dict(observation), actionable=True,
                ))
            except Exception:
                pass
        status = str(observation.get("status") or "").lower()
        failure_class = str(observation.get("failure_class") or "").lower()
        contradiction_classes = {"compile_error", "test_failure", "reproduce_failure"}
        evidence = {"round": int(round_index), "source": observation.get("source", "runtime"),
                    "summary": str(observation.get("summary") or observation.get("error") or "")[:1000]}
        observation_id = self.evidence_graph.add_node("observation", evidence)
        for hypothesis in self.session.hypotheses:
            if not isinstance(hypothesis, dict) or hypothesis.get("status") not in {"open", "testing"}:
                continue
            if status == "passed":
                hypothesis.setdefault("supporting_evidence", []).append(evidence)
                relation = "supports"
            elif status in {"failed", "timeout", "rejected"} and (not failure_class or failure_class in contradiction_classes):
                hypothesis.setdefault("contradicting_evidence", []).append(evidence)
                relation = "contradicts"
            else:
                relation = "informs"
            hypothesis_id = self.evidence_graph.add_node("hypothesis", hypothesis)
            self.evidence_graph.add_edge(observation_id, relation, hypothesis_id, round=round_index)
            hypothesis["supporting_evidence"] = list(hypothesis.get("supporting_evidence") or [])[-20:]
            hypothesis["contradicting_evidence"] = list(hypothesis.get("contradicting_evidence") or [])[-20:]
        self.session.evidence_graph = self.evidence_graph.to_dict()

    def resolve_requests(self, requests: Sequence[Dict[str, Any]], *, round_index: int) -> List[Dict[str, Any]]:
        resolved: List[Dict[str, Any]] = []
        for request in list(requests)[: self.config.max_requests]:
            prior = self.ledger.get(request)
            if prior is not None:
                item = {
                    "request": dict(request),
                    "success": False,
                    "skipped": True,
                    "skip_reason": "duplicate_request",
                    "prior_status": prior.get("status"),
                    "lookup_exhausted": prior.get("status") != "success",
                    "error": f"duplicate context request; prior status={prior.get('status')}",
                }
                self.ledger.record_duplicate(request, round_index)
            else:
                item = self.resolve_via_intelligence(request)
                if item is None:
                    item = self.resolvers.resolve(request)
                self.ledger.record(request, item, round_index)
            if self.trace is not None:
                self.trace.emit("context.observation", kind="observation", name=str(request.get("type") or "context"),
                                status="success" if item.get("success") else "failed", round=round_index,
                                output_hash=str(item.get("output_hash") or ""))
            resolved.append(item)
            if item.get("success"):
                self.session.parts.extend(p.to_dict() for p in parts_from_evidence([{**item, "round": round_index}]))
        self.session.parts = self.session.parts[-256:]
        self.session.request_ledger = self.ledger.entries()
        self.session.stats["resolved_requests"] += len(resolved)
        return resolved

    def record_invalid_requests(
        self,
        invalid_requests: Sequence[Dict[str, Any]],
        *,
        round_index: int,
    ) -> None:
        for index, invalid in enumerate(invalid_requests):
            value = dict(invalid) if isinstance(invalid, dict) else {"value": invalid}
            raw_request = value.get("request") if isinstance(value.get("request"), dict) else value
            request = dict(raw_request)
            request.setdefault("type", str(request.get("type") or "invalid"))
            if not request.get("symbol") and not request.get("file"):
                request["symbol"] = f"invalid_request_{round_index}_{index}"
            error = str(value.get("error") or value.get("reason") or "invalid context request")
            self.ledger.record_rejected(request, round_index, error)
        self.session.request_ledger = self.ledger.entries()

    @staticmethod
    def all_requests_blocked(resolved: Sequence[Dict[str, Any]]) -> bool:
        return all_context_requests_blocked(list(resolved))

    @staticmethod
    def build_pre_round_add_res(
        *,
        source_round: int,
        target_round: int,
        resolved_context: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        return build_pre_round_add_res(
            source_round=source_round,
            target_round=target_round,
            resolved_context=list(resolved_context),
        )

    def _remember_source(self, item: Dict[str, Any]) -> None:
        """保留已定位的完整源码，供后续轮次在容量允许时整段重发。"""
        content = str(item.get("content") or "")
        if not content:
            return
        symbol = str(item.get("symbol") or "")
        if symbol:
            self._retained_source = [
                prior for prior in self._retained_source if str(prior.get("symbol") or "") != symbol
            ]
        elif any(str(prior.get("content") or "") == content for prior in self._retained_source):
            return
        self._retained_source.append(dict(item))

    def evidence_delta(self, resolved: Sequence[Dict[str, Any]], *, round_index: int) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for resolution in resolved:
            content = str(self.format_resolution(resolution) or "").strip()
            if not content:
                continue
            request = resolution.get("request") if isinstance(resolution.get("request"), dict) else {}
            symbol = str(request.get("symbol") or resolution.get("function_signature") or "")
            item = {
                "kind": "source_code" if resolution.get("success") else "context_result",
                "content": content,
                "source": "context_loop",
                "file": resolution.get("file"),
                "symbol": symbol,
                "round": int(round_index),
            }
            items.append(item)
            if item["kind"] == "source_code":
                self._remember_source(item)
        ledger = self.ledger.markdown()
        if ledger:
            items.append({
                "kind": "request_ledger",
                "content": ledger,
                "source": "context_engine",
                "round": int(round_index),
            })
        if self.observation_store is not None and hasattr(self.observation_store, "markdown"):
            observation_text = self.observation_store.markdown(since_round=max(0, int(round_index) - 1))
            if observation_text:
                items.append({
                    "kind": "runtime_observation",
                    "content": observation_text,
                    "source": "observation_store",
                    "round": int(round_index),
                })
        return items

    @staticmethod
    def _compact_class_skeleton_pin(text: str) -> str:
        """从类骨架段提取可压缩保活的同步/成员摘要（避免巨大骨架挤掉锁名）。"""
        body = str(text or "")
        marker_re = re.compile(r"### (?:崩溃所属|相关)类骨架")
        match = marker_re.search(body)
        if not match:
            return ""
        rest = body[match.start():]
        # 截到下一主要章节（其它上下文 / 分析任务），避免吞进后续规则全文
        end = len(rest)
        for pat in (r"\n## 其它代码上下文", r"\n# 崩溃分析任务", r"\n## 分析指导"):
            m = re.search(pat, rest)
            if m:
                end = min(end, m.start())
        section = rest[:end].strip()
        if not section:
            return ""
        lines = section.splitlines()
        kept: List[str] = []
        in_fence = False
        fence_kind = ""  # "sync" | "full" | ""
        sync_fence_done = False
        for ln in lines:
            stripped = ln.strip()
            if stripped.startswith("```"):
                if not in_fence:
                    in_fence = True
                    # 第一段代码围栏视为同步声明摘录；其后为完整骨架，跳过
                    fence_kind = "full" if sync_fence_done else "sync"
                    if fence_kind == "sync":
                        kept.append(ln)
                    continue
                # 关闭围栏
                if fence_kind == "sync":
                    kept.append(ln)
                    sync_fence_done = True
                in_fence = False
                fence_kind = ""
                continue
            if in_fence:
                if fence_kind == "sync":
                    kept.append(ln)
                continue
            # 元信息与成员列表；跳过「完整骨架」说明后的冗余行已由 fence 处理
            kept.append(ln)
            if len(kept) >= 80:
                kept.append("...[class skeleton pin truncated]...")
                break
        pin = "\n".join(kept).strip()
        if "m_" not in pin and "同步" not in pin and "成员" not in pin:
            return section[:4000]
        return pin

    _HEAP_DELETE_HINT_RE = re.compile(
        r"operator_delete|invalid\s+chunk|Scudo|heap\s+allocator\s+abort|"
        r"use-after-free|double[\s_-]?free",
        re.IGNORECASE,
    )
    # 容器拷贝竞态：展开成员写路径须在预算压缩时单独保活，不能被同步段吞掉或挤掉。
    # 注意：不要用「写路径函数源码」标题本身作触发条件，以免 heap/lifetime 案误抬写路径。
    _CONTAINER_COPY_RACE_HINT_RE = re.compile(
        r"箭头展开容器成员|已定位展开成员的写|container_copy_write|"
        r"expanded_container_member|"
        r"(?:Array|Vector|List)\s*::\s*Copy|std\s*::\s*vector|operator\s*=.*容器|容器拷贝",
        re.IGNORECASE,
    )

    @classmethod
    def _slice_section_until(cls, body: str, start: int, stop_pats: Sequence[str]) -> str:
        rest = body[start:]
        end = len(rest)
        for pat in stop_pats:
            m = re.search(pat, rest)
            if m:
                end = min(end, m.start())
        return rest[:end].strip()

    @classmethod
    def _extract_pinned_stable_sections(cls, text: str) -> List[Tuple[int, str]]:
        """预算压缩时优先保留的稳定上下文片段。

        返回 ``(priority, block)``，数值越小越优先保活。
        默认：崩溃行/参数求值源码优先于写路径，避免 heap/lifetime 案被 TOCTOU 写路径挤掉。
        若证据指向容器拷贝竞态（展开成员写路径），则抬高写路径 pin，避免被同步段吞并或挤掉。
        """
        pins: List[Tuple[int, str]] = []
        body = str(text or "")
        prefer_write_path = bool(cls._CONTAINER_COPY_RACE_HINT_RE.search(body))
        stop_common = (
            r"\n# 崩溃分析任务",
            r"\n## 分析指导",
            r"\n## 输出格式",
        )
        stop_peers = (
            r"\n### 同文件旁路候选源码",
            r"\n### 关键同步与共享成员",
            r"\n### 写路径函数源码",
            r"\n### 崩溃行关键源码",
            r"\n### 崩溃所属类骨架",
            r"\n### 相关类骨架",
        )

        crash_line_marker = "### 崩溃行关键源码"
        crash_line_pos = body.find(crash_line_marker)
        if crash_line_pos >= 0:
            block = cls._slice_section_until(
                body,
                crash_line_pos,
                stop_common + stop_peers,
            )
            if block:
                # 容器拷贝竞态时写路径与崩溃行同档；heap 案仍让崩溃行独占最高优。
                pins.append((1 if prefer_write_path else 0, block))

        bypass_marker = "### 同文件旁路候选源码"
        bypass_pos = body.find(bypass_marker)
        if bypass_pos >= 0:
            block = cls._slice_section_until(
                body,
                bypass_pos,
                stop_common + stop_peers,
            )
            if block:
                pins.append((2, block))

        sync_marker = "### 关键同步与共享成员"
        sync_pos = body.find(sync_marker)
        if sync_pos >= 0:
            # 必须在写路径标题处截断，禁止把「写路径函数源码」吞进同步 pin。
            block = cls._slice_section_until(
                body,
                sync_pos,
                stop_common + stop_peers,
            )
            if block:
                pins.append((3, block))

        write_marker = "### 写路径函数源码"
        write_pos = body.find(write_marker)
        if write_pos >= 0:
            already = any(write_marker in (p or "") for _prio, p in pins)
            if not already:
                block = cls._slice_section_until(
                    body,
                    write_pos,
                    stop_common + stop_peers,
                )
                if block:
                    # 容器拷贝竞态：写路径提到最高优先（0）；否则保持次于崩溃行/旁路。
                    pins.append((0 if prefer_write_path else 4, block))

        skel_pin = cls._compact_class_skeleton_pin(body)
        if skel_pin and not any(skel_pin == p for _prio, p in pins):
            # 已有同步保活且含锁名时，不再附加大块类骨架，省预算给崩溃行/写路径
            if any("关键同步与共享成员" in (p or "") and "m_" in (p or "") for _prio, p in pins):
                pass
            else:
                pins.append((5, skel_pin))
        pins.sort(key=lambda item: (item[0], -len(item[1])))
        return pins

    @classmethod
    def _pack_pinned_sections(
        cls,
        pinned_parts: Sequence[Tuple[int, str]],
        pinned_budget: int,
        *,
        prefer_crash_line: bool,
        prefer_write_path: bool = False,
    ) -> str:
        """按优先级装箱 pin 段；超预算时截断低优先级，而不是从拼接末尾一刀切。"""
        if pinned_budget <= 0 or not pinned_parts:
            return ""
        # priority 语义见 _extract_pinned_stable_sections；share 按场景倾斜预算。
        if prefer_write_path:
            share_by_prio = {
                0: 0.42,  # 写路径（容器拷贝竞态）
                1: 0.28,  # 崩溃行
                2: 0.12,  # 旁路
                3: 0.12,  # 同步
                4: 0.05,
                5: 0.03,
            }
        elif prefer_crash_line:
            share_by_prio = {
                0: 0.55,  # 崩溃行
                1: 0.08,
                2: 0.22,  # 旁路
                3: 0.10,  # 同步
                4: 0.08,  # 写路径
                5: 0.05,
            }
        else:
            share_by_prio = {
                0: 0.45,
                1: 0.10,
                2: 0.15,
                3: 0.12,
                4: 0.22,  # 写路径
                5: 0.05,
            }
        selected: List[str] = []
        used = 0
        for prio, block in pinned_parts:
            if not block:
                continue
            frac = share_by_prio.get(int(prio), 0.10)
            # 至少给高优 pin 留出可读窗口；剩余预算可被后续段使用
            soft_cap = max(1200, int(pinned_budget * frac))
            room = pinned_budget - used
            if room <= 0:
                break
            allow = min(room, soft_cap if used > 0 or prio > 0 else room)
            # 最高优段尽量吃满本档预算
            if prio == 0:
                allow = min(room, max(soft_cap, int(pinned_budget * frac)))
            if len(block) <= allow:
                selected.append(block)
                used += len(block)
                continue
            if allow < 400:
                continue
            if int(prio) == 0 and "崩溃行关键源码" in block:
                trimmed = cls._truncate_crash_line_pin(block, allow)
            else:
                trimmed = block[: allow - 40].rstrip() + "\n...[pinned section truncated]...\n"
            selected.append(trimmed)
            used += len(trimmed)
        if not selected:
            return ""
        joined = "\n\n".join(selected).strip()
        if len(joined) > pinned_budget:
            joined = joined[: max(0, pinned_budget - 48)].rstrip() + "\n...[pinned sync context truncated]...\n"
        return joined

    @classmethod
    def _truncate_crash_line_pin(cls, block: str, allow: int) -> str:
        """截断崩溃行保活段时优先保留 g_str / c_str 等生命周期风险窗口。"""
        if len(block) <= allow:
            return block
        lines = block.splitlines()
        hit_idx = next(
            (
                i
                for i, ln in enumerate(lines)
                if ("g_strShader" in ln)
                or ("lifetime-risk" in ln)
                or ("c_str()" in ln and i > 0)
            ),
            None,
        )
        head_n = min(20, len(lines))
        head = lines[:head_n]
        if hit_idx is None:
            text = "\n".join(head)
            if len(text) > allow - 40:
                text = text[: allow - 40]
            return text.rstrip() + "\n...[pinned section truncated]...\n"
        window = lines[max(head_n, hit_idx - 2) : min(len(lines), hit_idx + 50)]
        out_lines = head + ["// ... pinned lifetime-risk window ..."] + window
        text = "\n".join(out_lines)
        if len(text) > allow - 40:
            # 保命中窗口：从头部再压缩
            keep_hit = "\n".join(
                lines[max(0, hit_idx - 2) : min(len(lines), hit_idx + 50)]
            )
            prefix = "\n".join(lines[:8])
            text = (
                prefix
                + "\n// ... pinned lifetime-risk window ...\n"
                + keep_hit
            )
            if len(text) > allow - 40:
                text = text[: allow - 40]
        return text.rstrip() + "\n...[pinned section truncated]...\n"

    @classmethod
    @staticmethod
    def _split_atomic_sections(text: str) -> List[Tuple[str, str]]:
        """按标题把提示切成完整段落，不在段落内部断开。"""
        sections: List[Tuple[str, str]] = []
        title = ""
        buf: List[str] = []
        heading = re.compile(r"^#{1,3} ")
        for line in str(text or "").splitlines(keepends=True):
            if heading.match(line) and buf:
                sections.append((title, "".join(buf)))
                title = line.strip()
                buf = [line]
                continue
            if heading.match(line) and not buf:
                title = line.strip()
            buf.append(line)
        if buf:
            sections.append((title, "".join(buf)))
        return sections

    @staticmethod
    def _section_is_mandatory(title: str) -> bool:
        """契约、身份、崩溃摘要和任务节必须整段保留。"""
        mandatory = (
            "Evidence Contract",
            "Source Identity",
            "崩溃摘要",
            "崩溃分析任务",
            "本轮任务",
            "输出契约",
            "已发送源码索引",
            "上一轮分析",
        )
        return any(token in title for token in mandatory)

    @classmethod
    def _section_priority(cls, title: str, full_text: str) -> int:
        """可选段落的装箱优先级。数值越小越优先。"""
        match = re.search(r"优先源码 P([0-6]):", title)
        if match:
            return int(match.group(1))
        prefer_write = bool(cls._CONTAINER_COPY_RACE_HINT_RE.search(full_text))
        if "写路径函数源码" in title and prefer_write:
            return 0
        if "崩溃行关键源码" in title:
            return 0 if not prefer_write else 1
        if "写路径函数源码" in title:
            return 1
        if "旁路" in title:
            return 2
        if "关键同步" in title:
            return 3
        if "类骨架" in title:
            return 5
        return 6

    @staticmethod
    def _omission_note(titles: Sequence[str]) -> str:
        """说明哪些完整段落因为超出容量没有发送。"""
        labels = [str(title or "").strip() or "未命名段落" for title in titles]
        if not labels:
            return ""
        lines = ["## 未放入的上下文", "以下内容未放入，因为超出容量："]
        lines.extend(f"- {label}：未放入，因为超出容量" for label in labels)
        return "\n".join(lines)

    @classmethod
    def _compress_stable_context(cls, text: str, limit: int) -> str:
        """只保留放得下的完整段落；放不下的整段不发。"""
        if len(text) <= limit:
            return text
        sections: List[Dict[str, Any]] = []
        for index, (title, body) in enumerate(cls._split_atomic_sections(text)):
            piece = body.strip()
            if not piece:
                continue
            sections.append({
                "index": index,
                "title": title,
                "body": piece,
                "mandatory": cls._section_is_mandatory(title),
                "priority": cls._section_priority(title, text),
            })
        mandatory_text = "\n\n".join(item["body"] for item in sections if item["mandatory"])
        if len(mandatory_text) > limit:
            return PROMPT_CAPACITY_STOP
        kept = set(range(len(sections)))
        drop_order = sorted(
            (item for item in sections if not item["mandatory"]),
            key=lambda item: (-int(item["priority"]), -int(item["index"])),
        )
        for victim in [None, *drop_order]:
            if victim is not None:
                kept.discard(int(victim["index"]))
            chosen = [item for item in sections if int(item["index"]) in kept]
            omitted = [str(item["title"]) for item in sections if int(item["index"]) not in kept]
            note = cls._omission_note(omitted)
            parts = [str(item["body"]) for item in chosen]
            if note:
                parts.append(note)
            packed = "\n\n".join(part for part in parts if part).strip()
            if len(packed) <= limit:
                return packed
        return PROMPT_CAPACITY_STOP

    @staticmethod
    def _function_source_span(text: str) -> Optional[Tuple[int, int]]:
        """定位「## 函数源码」整节，不含后面的其它二级标题。"""
        marker = "## 函数源码"
        start = text.find(marker)
        if start < 0:
            return None
        rest = text[start + len(marker):]
        nxt = re.search(r"\n## ", rest)
        end = len(text) if nxt is None else start + len(marker) + nxt.start()
        return start, end

    @staticmethod
    def _anchor_symbols(text: str) -> set:
        """从崩溃摘要和写路径清单抽出必须保留全文的函数名。

        只认后面紧跟 ``(`` 的符号，避免把 ``CVMapControl*`` 这种类型名当成锚点，
        从而把同类里的 Draw、Update 整段留下。
        """
        source = text or ""
        names: set = set()
        for match in _QUALIFIED_SYMBOL_RE.finditer(source):
            qualified = match.group(1)
            if not source[match.end():].lstrip().startswith("("):
                continue
            names.add(qualified)
            tail = qualified.split("::")[-1].lstrip("~")
            if len(tail) >= 8:
                names.add(tail)
        for match in _LONG_CALL_RE.finditer(source):
            names.add(match.group(1))
        return names

    @staticmethod
    def _function_block_anchored(title: str, anchors: set) -> bool:
        """标题里出现崩溃栈或写路径符号时保留全文。"""
        return any(name and name in title for name in anchors)

    @classmethod
    def _abbreviate_function_block(cls, block: str) -> str:
        """超长且无关的函数只留文件、标签和签名。"""
        lines = str(block or "").splitlines()
        title = lines[0] if lines else "#### 函数源码"
        meta: List[str] = []
        signature = ""
        for line in lines[1:]:
            if line.startswith("- 代码片段"):
                continue
            if line.startswith("- "):
                meta.append(line)
                continue
            if line.strip():
                signature = line.strip()
                break
        kept = [title, *meta]
        kept.append(
            "- 未放入函数体：不在崩溃栈或写路径上，且全文过长。"
            "需要全文时用 context_request 指定该符号。"
        )
        if signature:
            kept.append("- 签名: `" + signature + "`")
        return "\n".join(kept).rstrip() + "\n"

    @classmethod
    def _slim_function_blocks(cls, section: str, anchors: set) -> str:
        """压缩「## 函数源码」里与本次崩溃无关的超长函数。"""
        parts = re.split(r"(?=^#### 函数源码:)", section, flags=re.M)
        if len(parts) <= 1:
            return section
        rendered = [parts[0]]
        for block in parts[1:]:
            title = block.splitlines()[0] if block.splitlines() else ""
            anchored = cls._function_block_anchored(title, anchors)
            if anchored or len(block) <= _OVERSIZED_FUNCTION_CHARS:
                rendered.append(block if block.endswith("\n") else block + "\n")
                continue
            rendered.append(cls._abbreviate_function_block(block))
        return "".join(rendered)

    @classmethod
    def _slim_unanchored_function_source(cls, text: str) -> str:
        """第一轮保留崩溃相关全文，其余超长函数改成签名。"""
        span = cls._function_source_span(text)
        if span is None:
            return text
        start, end = span
        anchors = cls._anchor_symbols(text[:start])
        slimmed = cls._slim_function_blocks(text[start:end], anchors)
        return text[:start] + slimmed + text[end:]

    @classmethod
    def _index_function_source(cls, text: str) -> str:
        """后续轮用符号索引替换已经发过的函数全文。"""
        span = cls._function_source_span(text)
        if span is None:
            return text
        start, end = span
        section = text[start:end]
        if "### 优先源码 P" in section:
            # Requests are stateless. Keep the bounded source pack available for
            # patch generation instead of claiming the model remembers bodies.
            return text
        titles = re.findall(r"^#### 函数源码:\s*(.+)$", section, flags=re.M)
        lines = [
            "## 已发送源码索引",
            "下列符号已在上一轮提示中出现，本轮不重复粘贴函数体。",
            "上一轮分析里已经引用过的代码、行号和结论仍然有效。",
            "若上一轮只给了签名，或需要重读全文，用 context_request 指定符号。",
            "",
        ]
        lines.extend(f"- `{title.strip()}`" for title in titles)
        return text[:start] + "\n".join(lines).rstrip() + "\n" + text[end:]

    @classmethod
    def _fold_prior_analysis(
        cls,
        text: str,
        prior_analysis: str,
        *,
        apply_ai_fixes: bool = False,
    ) -> str:
        """后续轮只追加新证据和上一轮分析，不再重发函数全文。"""
        folded = cls._index_function_source(text)
        memory = (
            "\n\n## 上一轮分析（工作记忆，请延续）\n"
            "下面是上一轮已经写过的分析。本轮只根据新增反馈修正，"
            "不要推翻已用源码引用确认的事实。\n"
            "分析正文不必重贴已经看过的函数全文。\n"
        )
        if apply_ai_fixes:
            memory += (
                "若本轮输出最终报告且 `next_action.kind` 为 `propose_fix`，"
                "「修复代码」仍须写出每个待改函数的完整定义；"
                "不能只延续上一轮的步骤说明。\n"
            )
        memory += "\n" + str(prior_analysis or "").strip() + "\n"
        return folded.rstrip() + memory

    def build_prompt(
        self,
        stable_context: str,
        *,
        evidence_delta: Sequence[Dict[str, Any]] = (),
        is_final_round: bool = False,
        early_final_reason: Optional[str] = None,
        prior_analysis: str = "",
    ) -> str:
        max_chars = self.config.effective_max_chars
        self.prompt_capacity_exceeded = False
        evidence_delta = list(evidence_delta)
        stable_context = str(stable_context or "")
        if str(prior_analysis or "").strip():
            stable_context = self._fold_prior_analysis(
                stable_context,
                self._summarize_history(prior_analysis, budget=max_chars // HISTORY_BUDGET_DIVISOR),
                apply_ai_fixes=self.apply_ai_fixes,
            )
        else:
            stable_context = self._slim_unanchored_function_source(stable_context)
        if not evidence_delta and self.observation_store is not None and hasattr(self.observation_store, "markdown"):
            observation_text = self.observation_store.markdown(max_chars=4000)
            if observation_text:
                evidence_delta.append({
                    "kind": "runtime_observation",
                    "content": observation_text,
                    "source": "observation_store",
                    "round": 0,
                })
        from core.context.context_loop_contract import format_evidence_items_markdown

        delta_items = [
            item for item in evidence_delta
            if str(item.get("kind") or "") != "request_ledger"
        ]
        focus = self.session.focus_chain[-1] if self.session.focus_chain else {}
        investigation_state = {
            "hypotheses": self.session.hypotheses,
            "focus_hypothesis_id": focus.get("focus_hypothesis_id", ""),
            "next_action": self.session.investigation_actions[-1] if self.session.investigation_actions else {},
            "focus_chain": self.session.focus_chain[-4:],
            "verification_claim": self.session.verification_claim,
            "verification_capabilities": self.session.verification_capabilities,
            "reproduction_plan": self.session.reproduction_plan,
            "investigation_plan": self.session.repo_map.get("investigation_plan") or [],
        }
        control_only = str(assemble_loop_prompt(
            "",
            evidence_package={"items": []},
            is_final_round=is_final_round,
            early_final_reason=early_final_reason,
            include_json_reminder=True,
            investigation_state=investigation_state,
            apply_ai_fixes=self.apply_ai_fixes,
        )["content"])
        stable_limit = max(0, max_chars - len(control_only) - 64)
        bounded_stable = self._compress_stable_context(str(stable_context or ""), stable_limit)
        if bounded_stable == PROMPT_CAPACITY_STOP or bounded_stable.startswith("提示容量不足"):
            self.prompt_capacity_exceeded = True
            self.session.budget["last_prompt_chars"] = len(PROMPT_CAPACITY_STOP)
            self.session.budget["last_prompt_overflow_chars"] = 0
            return PROMPT_CAPACITY_STOP

        def _assemble(items: Sequence[Dict[str, Any]]) -> str:
            return str(assemble_loop_prompt(
                bounded_stable,
                evidence_package={"items": list(items)},
                is_final_round=is_final_round,
                early_final_reason=early_final_reason,
                include_json_reminder=True,
                investigation_state=investigation_state,
                apply_ai_fixes=self.apply_ai_fixes,
            )["content"])

        base_prompt = _assemble([])
        remaining = max_chars - len(base_prompt)
        candidates = self._source_candidates(delta_items)
        included, omitted = self._pack_whole_evidence(candidates, remaining)
        while included:
            preview = self._source_omission_item(omitted)
            extras = [preview] if preview else []
            if self._rendered_len([*included, *extras]) <= remaining:
                break
            omitted.append(included.pop())
        included_symbols = {
            str(item.get("symbol") or "") for item in included if str(item.get("symbol") or "")
        }
        omitted_symbols = {
            str(item.get("symbol") or "") for item in omitted if str(item.get("symbol") or "")
        }
        packed_items = list(included)
        omission = self._source_omission_item(omitted)
        ledger = self._prompt_ledger(included_symbols, omitted_symbols)
        for extra in (omission, ledger):
            if not extra:
                continue
            rendered = format_evidence_items_markdown([extra])
            if len(rendered) <= remaining - self._rendered_len(packed_items):
                packed_items.append(extra)
        assembled = _assemble(packed_items)
        self.session.compaction = {
            "schema_version": 1,
            "round": len(self.session.turns),
            "chars_before": sum(len(str(item.get("content") or "")) for item in candidates),
            "chars_after": sum(len(str(item.get("content") or "")) for item in included),
            "dropped_duplicates": len(omitted),
            "retained_sections": len(included),
            "atomic_groups": len(candidates),
            "max_tokens": int(self.config.max_tokens or 0),
            "summary_provider_used": 0,
        }
        self.session.budget["last_prompt_chars"] = len(assembled)
        self.session.budget["last_prompt_overflow_chars"] = max(0, len(assembled) - max_chars)
        self._account_prompt(
            stable=len(bounded_stable),
            control=len(control_only),
            evidence=self._rendered_len(packed_items),
            total=len(assembled),
        )
        return str(assembled)

    def _summarize_history(self, prior_analysis: str, *, budget: int) -> str:
        """上一轮分析超出预算时摘要；摘要失败或更长时保留原文，由后续压缩兜底。"""
        text = str(prior_analysis or "")
        if self.history_summarizer is None or len(text) <= max(1000, budget):
            return text
        try:
            summary = str(self.history_summarizer(text) or "").strip()
        except Exception:
            summary = ""
        stats = self.session.compaction.setdefault("history_summaries", [])
        accepted = bool(summary) and len(summary) < len(text)
        stats.append({"round": len(self.session.turns), "chars_before": len(text),
                      "chars_after": len(summary) if accepted else len(text), "used": accepted})
        return summary if accepted else text

    def _account_prompt(self, **parts: int) -> None:
        """记录本轮 prompt 各部分的字符数与估算 token。"""
        ledger = self.session.budget.setdefault("rounds", [])
        entry = {"round": len(self.session.turns)}
        for name, chars in parts.items():
            entry[f"{name}_chars"] = int(chars)
            entry[f"{name}_tokens"] = estimate_tokens(chars)
        ledger.append(entry)
        del ledger[:-32]

    def _source_candidates(self, delta_items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """先前已定位的完整源码在前，本轮新增在后，按内容去重。"""
        ordered = list(self._retained_source) + [
            item for item in delta_items if str(item.get("kind") or "") != "request_ledger"
        ]
        chosen: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for item in ordered:
            symbol = str(item.get("symbol") or "")
            content = str(item.get("content") or "")
            key = symbol or content
            if not content or key in seen:
                continue
            seen.add(key)
            chosen.append(item)
        return chosen

    def _rendered_len(self, items: Sequence[Dict[str, Any]]) -> int:
        """估算证据块写进提示后的长度。"""
        from core.context.context_loop_contract import format_evidence_items_markdown

        return len(format_evidence_items_markdown(list(items)))

    def _pack_whole_evidence(
        self, items: Sequence[Dict[str, Any]], budget: int
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """按完整证据块装箱。放不下的整块留在 omitted。"""
        included: List[Dict[str, Any]] = []
        omitted: List[Dict[str, Any]] = []
        for item in items:
            trial = included + [item]
            if self._rendered_len(trial) <= budget:
                included.append(item)
            else:
                omitted.append(item)
        return included, omitted

    @staticmethod
    def _source_omission_item(omitted: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """为未发送的完整源码生成说明，不附带残缺函数体。"""
        labels: List[str] = []
        for item in omitted:
            label = str(item.get("symbol") or item.get("file") or item.get("kind") or "").strip()
            if label:
                labels.append(label)
        if not labels:
            return None
        lines = ["以下源码已定位，但未放入，因为超出容量："]
        lines.extend(f"- `{label}`：未放入，因为超出容量" for label in labels)
        return {
            "kind": "capacity_omission",
            "content": "\n".join(lines),
            "source": "context_engine",
        }

    def _prompt_ledger(self, included_symbols: set[str], omitted_symbols: set[str]) -> Optional[Dict[str, Any]]:
        """已放入提示的请求才算模型看见；未放入的不标成 success。"""
        if not self.ledger.entries():
            return None
        lines = [
            "## 已处理的上下文请求",
            "已放入本轮提示的请求不得重复提出。未放入的源码本轮不可见。",
        ]
        for item in self.ledger.entries():
            target = str(item.get("symbol") or item.get("file") or item.get("key") or "")
            kind = str(item.get("type") or "function")
            status = str(item.get("status") or "")
            if target and target in omitted_symbols:
                lines.append(f"- `{kind}: {target}`：未放入，因为超出容量")
                continue
            if status == "success" and target in included_symbols:
                lines.append(f"- `{kind}: {target}`：已放入提示")
                continue
            line = f"- `{kind}: {target}`：{status}"
            if item.get("error"):
                line += f"；{item.get('error')}"
            lines.append(line)
        return {
            "kind": "request_ledger",
            "content": "\n".join(lines),
            "source": "context_engine",
        }

    def add_turn(self, turn: ContextTurn) -> None:
        self.session.turns.append(turn)
        self.session.stats["model_turns"] = len(self.session.turns)
        self.session.budget["prompt_chars"] = int(self.session.budget.get("prompt_chars") or 0) + len(turn.prompt)

    def finish(self, reason: str, *, degraded: bool = False) -> None:
        if reason not in TERMINATION_REASONS:
            raise ValueError(f"unsupported context-loop termination reason: {reason}")
        self.session.status = "degraded" if degraded else "completed"
        self.session.termination_reason = reason
        if self.session.turns:
            self.session.turns[-1].termination_reason = reason
        if self.trace is not None:
            self.trace.emit("agent.termination", kind="agent", name="context_engine",
                            status="degraded" if degraded else "success", termination_reason=reason)
