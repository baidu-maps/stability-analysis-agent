"""LLM 工厂（闭源 ``bd_sa.knowledge.llm`` 的开源替身）。

挖掘/起草只需要 ``prompt -> text`` 一个函数，这里用 Agent 当前的
``agent_config.local.json`` 构造适配器，模型不可用时抛错由调用方降级。
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

LlmFn = Callable[[str], str]


def _adapter() -> Any:
    """按当前配置构造 LLM 适配器。"""
    from cli.main import _load_agent_config_file
    from core.orchestration.llm.llm_adapter import LLMAdapterFactory

    config: Dict[str, Any] = _load_agent_config_file() or {}
    llm_config = config.get("llm_config")
    if not isinstance(llm_config, dict) or not llm_config:
        raise RuntimeError("agent_config.local.json 缺少 llm_config")
    return LLMAdapterFactory.create(llm_config)


def build_llm(*, max_chars: int = 12000) -> LlmFn:
    """返回 ``prompt -> text``；调用失败向上抛，由挖掘流程记为 llm_failed。"""

    def call(prompt: str) -> str:
        adapter = _adapter()
        response = adapter.chat([{"role": "user", "content": str(prompt)[:max_chars]}])
        usage = getattr(response, "usage", None)
        if isinstance(usage, dict):
            logger.debug("knowledge llm usage: %s", usage)
        return str(getattr(response, "content", "") or "")

    return call


def optional_llm(llm: Optional[LlmFn] = None) -> Optional[LlmFn]:
    """未注入时尝试构造；构造失败返回 None（挖掘退化为 dry-run 语义）。"""
    if llm is not None:
        return llm
    try:
        return build_llm()
    except Exception as exc:  # noqa: BLE001 - 无模型配置时降级
        logger.info("知识挖掘无可用 LLM，跳过判断: %s", exc)
        return None