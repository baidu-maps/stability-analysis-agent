"""Centralised configuration for the Code Intelligence tool matrix.

Different code-location / code-understanding tools overlap (three symbol
resolvers, two call-edge backends, keyword≈regex≈grep, ...). This config lets a
caller pick which backend is authoritative per capability and which are toggled
off, so each tool plays to its strength instead of running in parallel.

Product-facing profiles are intentionally two for enterprise focus:

- ``fast``: light retrieval for pipeline / non-location debugging
- ``deep``: production analysis that may spend time and cost

Legacy names ``balanced`` / ``precise`` normalize to ``deep``.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

_VALID = {
    "symbol_backend": {"ctags", "rg", "walk"},
    "file_backend": {"index", "walk"},
    "text_search": {"rg", "python"},
    "call_edge": {"auto", "clang", "rg", "both", "off"},
    "semantic": {"on", "off"},
    "lsp": {"auto", "off"},
    "compile_db": {"off", "check", "generate"},
    "subagents": {"auto", "off"},
}


@dataclass(frozen=True)
class CodeIntelConfig:
    """Which backend each code-intelligence capability uses."""

    symbol_backend: str = "ctags"
    file_backend: str = "index"
    text_search: str = "rg"
    call_edge: str = "auto"
    semantic: str = "on"
    lsp: str = "auto"
    compile_db: str = "check"
    subagents: str = "auto"

    def __post_init__(self) -> None:
        for field, allowed in _VALID.items():
            value = getattr(self, field)
            if not isinstance(value, str) or value not in allowed:
                object.__setattr__(self, field, self._default_for(field))

    @staticmethod
    def _default_for(field: str) -> str:
        return CodeIntelConfig.__dataclass_fields__[field].default

    def with_overrides(self, **overrides: Any) -> "CodeIntelConfig":
        """Return a copy with selected fields overridden (validated)."""
        return replace(self, **{k: v for k, v in overrides.items() if k in _VALID})

    def to_dict(self) -> Dict[str, Any]:
        return {field: getattr(self, field) for field in _VALID}


#: Named presets. Only ``fast`` / ``deep`` are product-facing.
PROFILE_PRESETS: Dict[str, Dict[str, str]] = {
    # 调试 / 冒烟：纯 ripgrep，有界局部检索，不建重索引。
    "fast": {
        "symbol_backend": "rg", "file_backend": "walk", "text_search": "rg",
        "call_edge": "off", "semantic": "off", "lsp": "off",
        "compile_db": "off", "subagents": "off",
    },
    # 企业生产：ctags+文件名索引+rg；有库才用 clang；compile_db 只 check 不强制 generate。
    "deep": {
        "symbol_backend": "ctags", "file_backend": "index", "text_search": "rg",
        "call_edge": "auto", "semantic": "on", "lsp": "auto",
        "compile_db": "check", "subagents": "auto",
    },
}

#: Legacy CLI / HTTP names accepted and rewritten to a product profile.
PROFILE_ALIASES: Dict[str, str] = {
    "balanced": "deep",
    "precise": "deep",
}

PROFILE_NAMES = tuple(PROFILE_PRESETS.keys())
# 调试阶段默认 fast；企业生产就绪后可改回 deep。
DEFAULT_INTEL_PROFILE = "fast"


def normalize_intel_profile(value: Any) -> Optional[str]:
    """Return ``fast`` / ``deep``, or ``None`` if empty / unknown."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    text = PROFILE_ALIASES.get(text, text)
    return text if text in PROFILE_PRESETS else None


def is_fast_intel_profile(value: Any) -> bool:
    """True when the effective profile is the light ``fast`` retrieval mode."""
    return normalize_intel_profile(value) == "fast"


def resolve_config(config: Any) -> CodeIntelConfig:
    """Coerce ``None`` / str profile / dict / CodeIntelConfig into a CodeIntelConfig.

    Precedence: profile preset < explicit dict fields. A string is treated as a
    profile name (``fast``/``deep``, plus legacy ``balanced``/``precise``);
    a dict may carry a ``profile`` key plus per-field overrides; ``None`` -> ``fast``.
    """
    if config is None:
        return CodeIntelConfig(**PROFILE_PRESETS[DEFAULT_INTEL_PROFILE])
    if isinstance(config, CodeIntelConfig):
        return config
    if isinstance(config, str):
        profile = normalize_intel_profile(config) or DEFAULT_INTEL_PROFILE
        return CodeIntelConfig(**PROFILE_PRESETS[profile])
    if isinstance(config, dict):
        profile = normalize_intel_profile(config.get("profile")) or DEFAULT_INTEL_PROFILE
        preset = PROFILE_PRESETS[profile]
        overrides = {k: v for k, v in config.items() if k in _VALID}
        return CodeIntelConfig(**{**preset, **overrides})
    return CodeIntelConfig(**PROFILE_PRESETS[DEFAULT_INTEL_PROFILE])


# Above this many source files a repo is treated as "large": semantic index and
# eager background warm are deferred by default to protect latency, while
# demand-driven location/understanding stays fully accurate.
LARGE_REPO_FILE_THRESHOLD = 20000


def estimate_repo_size(code_roots: Iterable[str], *, cap: int = LARGE_REPO_FILE_THRESHOLD + 1) -> int:
    """Fast upper-bounded source-file count across roots (stops at ``cap``)."""
    from core.intelligence.repo.repository_scanner import _EXCLUDE_DIRS

    total = 0
    for root in code_roots:
        base = Path(str(root)).expanduser()
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _EXCLUDE_DIRS and not d.startswith(".")]
            total += len(filenames)
            if total >= cap:
                return total
    return total


def is_large_repo(code_roots: Iterable[str]) -> bool:
    """Whether the roots exceed the large-repo source-file threshold."""
    return estimate_repo_size(code_roots) >= LARGE_REPO_FILE_THRESHOLD


def adaptive_config(code_roots: Iterable[str], config: Any = None) -> CodeIntelConfig:
    """Return a config with large-repo latency defaults applied.

    Explicit ``config`` values always win; only unset knobs are adapted. On large
    repos ``semantic`` defaults to ``off`` (lexical fallback keeps accuracy) unless
    the caller explicitly set ``semantic`` (dict) or the profile already implies it.
    Small repos are unchanged. ``fast`` pins every field and skips the size walk.
    """
    base = resolve_config(config)
    raw_profile = config.get("profile") if isinstance(config, dict) else config
    profile = normalize_intel_profile(raw_profile) if not isinstance(config, CodeIntelConfig) else None
    if (
        isinstance(config, CodeIntelConfig)
        or profile == "fast"
        or (isinstance(config, dict) and "semantic" in config)
    ):
        return base
    if is_large_repo(code_roots):
        return base.with_overrides(semantic="off")
    return base


# Cooperative first-pass budgets, not end-to-end hard timeouts. Source lookup
# starts its own shared clock on the first lookup and allocates dynamic windows.
FAST_CODE_CONTEXT_SECONDS = 60.0
FAST_FIND_SOURCE_SECONDS = 20.0
FAST_SEED_SECONDS = 10.0

# 04b static-analysis ceilings when intel_profile=fast. Lower explicit values win.
# The two expansion knobs accept zero (off); the other provider limits have
# minimums of one result/node or 32 scan files.
FAST_SCAN_CEILINGS: Dict[str, int] = {
    "max_sibling_member_functions": 4,
    "max_direct_callers": 4,
    "max_shared_var_related_functions": 6,
    "max_static_call_chain_depth": 2,
    "max_symbol_only_rescues": 2,
    "max_nearby_module_scan_files": 64,
    "max_crash_caller_search_files": 64,
    "lifecycle_search_max_results": 0,
}

_FAST_SCAN_FLOORS = {
    "max_sibling_member_functions": 0,
    "max_symbol_only_rescues": 0,
    "max_nearby_module_scan_files": 32,
    "max_crash_caller_search_files": 32,
    "lifecycle_search_max_results": 0,
}


def apply_fast_analysis_policy(problem: Dict[str, Any]) -> None:
    """Apply the fast ceiling at CLI and workflow boundaries, including old tools.

    Lower caller budgets win. Zero (unlimited) cannot disable a fast timeout
    ceiling. Scan knobs are clamped to their provider ranges, preserving zero
    where it means disabled. Also disables filename-index lazy build,
    knowledge-pack seed grep, and lifecycle full-repo rg for the first pass.
    LLM model selection, call-count / wall-clock budgets, and failover follow
    the same defaults as other profiles; only retrieval depth is tightened here.

    Legacy ``balanced`` / ``precise`` names are normalized to ``deep`` first.
    """
    if not isinstance(problem, dict):
        return
    normalized = normalize_intel_profile(problem.get("intel_profile"))
    if normalized:
        problem["intel_profile"] = normalized
    if normalized != "fast":
        return
    problem["use_ctags_index"] = False
    problem["use_filename_index"] = False
    problem["skip_knowledge_seed"] = True
    problem["skip_lifecycle_code_search"] = True
    for key, ceiling in (("code_context_timeout_sec", FAST_CODE_CONTEXT_SECONDS),
                         ("find_source_timeout_sec", FAST_FIND_SOURCE_SECONDS)):
        try:
            value = float(problem.get(key, ceiling))
        except (TypeError, ValueError, OverflowError):
            value = ceiling
        problem[key] = min(max(1.0, value), ceiling) if math.isfinite(value) and value > 0 else ceiling
    for key, ceiling in FAST_SCAN_CEILINGS.items():
        try:
            value = int(problem.get(key, ceiling))
        except (TypeError, ValueError, OverflowError):
            value = ceiling
        problem[key] = min(max(_FAST_SCAN_FLOORS.get(key, 1), value), ceiling)
