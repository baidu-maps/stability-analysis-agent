"""知识域：候选池、知识根目录与历史提交挖掘。

挖掘流水线由闭源 ``bd_sa.knowledge`` 迁入，平台层（知识根目录、LLM 工厂）在
:mod:`core.knowledge.home` / :mod:`core.knowledge.llm` 中替换。
"""
from core.knowledge.home import (
    candidates_dir, home_state_dir, knowledge_home, memories_dir, write_lock,
)

__all__ = [
    "candidates_dir",
    "home_state_dir",
    "knowledge_home",
    "memories_dir",
    "write_lock",
]