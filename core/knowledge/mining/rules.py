#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可扩展的提交筛选规则。

规则配置分三组（见同目录 ``rules.yaml``）：

- ``exclude``：任一命中即排除；
- ``require``：全部满足才继续；
- ``include``：任一命中即进入候选。

每种规则类型是一个注册函数 ``fn(commit, value) -> Optional[str]``，返回命中说明或 None。
新增规则类型时用 ``@register_rule("名字")`` 注册即可；也可以写在外部 Python 文件里，
通过 ``mine.py --rules-plugin 文件.py`` 加载，无需改本目录代码。
"""

from __future__ import annotations

import fnmatch
import importlib.util
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .commits import Commit

RuleFn = Callable[[Commit, Any], Optional[str]]
_REGISTRY: Dict[str, RuleFn] = {}
# 需要读 diff 的规则类型；其余规则只看提交信息和文件列表，先跑便宜的。
DIFF_RULES = {"diff_patterns"}


def register_rule(name: str) -> Callable[[RuleFn], RuleFn]:
    """把函数注册为一种规则类型。"""

    def deco(fn: RuleFn) -> RuleFn:
        """注册装饰器本体。"""
        _REGISTRY[name] = fn
        return fn

    return deco


def available_rules() -> List[str]:
    """已注册的规则类型名。"""
    return sorted(_REGISTRY)


def _as_list(value: Any) -> List[str]:
    """把配置值统一成字符串列表。"""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [str(value)] if str(value or "").strip() else []


@register_rule("message_keywords")
def _message_keywords(commit: Commit, value: Any) -> Optional[str]:
    """提交信息包含任一关键词（不区分大小写；英文关键词要求词首边界，避免 race 命中 trace）。"""
    text = commit.message.lower()
    hits = []
    for keyword in _as_list(value):
        word = keyword.lower()
        if word.isascii():
            found = re.search(r"(?<![a-z0-9_])" + re.escape(word), text)
        else:
            found = word in text
        if found:
            hits.append(keyword)
    return "message_keywords=" + ",".join(hits) if hits else None


@register_rule("message_regex")
def _message_regex(commit: Commit, value: Any) -> Optional[str]:
    """提交信息匹配任一正则（不区分大小写）。"""
    for pattern in _as_list(value):
        if re.search(pattern, commit.message, re.IGNORECASE):
            return f"message_regex={pattern}"
    return None


@register_rule("path_globs")
def _path_globs(commit: Commit, value: Any) -> Optional[str]:
    """任一改动文件匹配任一 glob。"""
    for pattern in _as_list(value):
        for change in commit.files:
            if fnmatch.fnmatch(change.path, pattern):
                return f"path_globs={pattern}"
    return None


@register_rule("only_paths")
def _only_paths(commit: Commit, value: Any) -> Optional[str]:
    """全部改动文件都匹配给定 glob（用于排除只改测试、文档的提交）。"""
    patterns = _as_list(value)
    if commit.files and all(any(fnmatch.fnmatch(c.path, p) for p in patterns) for c in commit.files):
        return "only_paths"
    return None


@register_rule("source_suffixes")
def _source_suffixes(commit: Commit, value: Any) -> Optional[str]:
    """至少改动一个指定后缀的文件。"""
    suffixes = tuple(s.lower() for s in _as_list(value))
    for change in commit.files:
        if change.path.lower().endswith(suffixes):
            return "source_suffixes"
    return None


@register_rule("max_source_files")
def _max_source_files(commit: Commit, value: Any) -> Optional[str]:
    """改动的源码文件数不超过上限（过滤大合入、重构提交）。"""
    count = len(commit.source_files())
    return f"source_files={count}" if count <= int(value) else None


@register_rule("diff_patterns")
def _diff_patterns(commit: Commit, value: Any) -> Optional[str]:
    """新增代码行匹配任一正则。"""
    added = commit.added_lines()
    for pattern in _as_list(value):
        regex = re.compile(pattern)
        if any(regex.search(line) for line in added):
            return f"diff_patterns={pattern}"
    return None


@dataclass
class RuleResult:
    """一个提交的筛选结果。"""

    included: bool
    hits: List[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class RuleSet:
    """从配置加载的一组规则。"""

    include: Dict[str, Any] = field(default_factory=dict)
    exclude: Dict[str, Any] = field(default_factory=dict)
    require: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: Dict[str, Any]) -> "RuleSet":
        """从字典构造并校验规则类型名。"""
        ruleset = cls(
            include=dict(data.get("include") or {}),
            exclude=dict(data.get("exclude") or {}),
            require=dict(data.get("require") or {}),
        )
        unknown = [k for group in (ruleset.include, ruleset.exclude, ruleset.require) for k in group
                   if k not in _REGISTRY]
        if unknown:
            raise SystemExit(f"未知规则类型: {', '.join(unknown)}；可用: {', '.join(available_rules())}")
        return ruleset

    @classmethod
    def load(cls, path: Path) -> "RuleSet":
        """读取 YAML 或 JSON 规则文件。"""
        import yaml

        return cls.from_mapping(yaml.safe_load(path.read_text(encoding="utf-8")) or {})

    def evaluate(self, commit: Commit) -> RuleResult:
        """按 exclude → require → include 顺序判定；读 diff 的规则放在最后。"""
        for name, value in self.exclude.items():
            hit = _REGISTRY[name](commit, value)
            if hit:
                return RuleResult(False, reason=f"exclude:{hit}")
        for name, value in self.require.items():
            if not _REGISTRY[name](commit, value):
                return RuleResult(False, reason=f"require:{name}")
        hits = []
        ordered = sorted(self.include.items(), key=lambda kv: kv[0] in DIFF_RULES)
        for name, value in ordered:
            hit = _REGISTRY[name](commit, value)
            if hit:
                hits.append(hit)
        return RuleResult(bool(hits), hits=hits, reason="" if hits else "no_include_hit")


def load_plugins(paths: List[str]) -> None:
    """加载外部规则插件文件；插件内用 ``register_rule`` 注册新规则类型。"""
    for index, raw in enumerate(paths):
        path = Path(raw).expanduser().resolve()
        spec = importlib.util.spec_from_file_location(f"knowledge_mining_plugin_{index}", path)
        if spec is None or spec.loader is None:
            raise SystemExit(f"无法加载规则插件: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
