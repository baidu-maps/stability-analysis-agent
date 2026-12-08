"""知识根目录解析（闭源 ``bd_sa.knowledge.home`` 的开源替身）。

目录布局::

    <home>/candidates/<pack>/<slug>.md   # 候选池
    <home>/memories/<pack>/*.md          # 已准入记忆
    <home>/state/mining/<pack>.json      # 挖掘台账
    <home>/state/*.jsonl                 # 各类日志

``STABILITY_AGENT_KNOWLEDGE_HOME`` 可覆盖根目录；写操作用 ``flock`` 串行化。

根目录解析顺序（与闭源一致：源码树优先，安装包退回用户目录）：

1. 运行/线程局部覆盖（``use_knowledge_home``）；
2. ``STABILITY_AGENT_KNOWLEDGE_HOME``；
3. 源码树 ``<repo>/knowledge/runtime``——顶层 ``knowledge/`` 是纳入版本管理的
   人工整理知识（fault_modes 等），运行期产物单独放 ``runtime/`` 并 gitignore；
4. 安装 CLI ``~/.stability-analysis-agent/knowledge``（site-packages 只读，不能写）。
"""
from __future__ import annotations

import json
import os
import fcntl
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

DEFAULT_HOME = Path.home() / ".stability-analysis-agent" / "knowledge"
#: 源码树里运行期知识所在的子目录（顶层 knowledge/ 是跟踪的人工知识）。
SOURCE_TREE_SUBDIR = Path("knowledge") / "runtime"
#: 候选池清单文件名（闭源用 pack.yaml，开源用 json 避免依赖 yaml）。
MANIFEST_NAME = "pack.json"
#: 运行/线程局部的知识根目录，避免污染进程环境。
_RUN_HOME = ContextVar("knowledge_run_home", default=None)


@contextmanager
def use_knowledge_home(home: Path) -> Iterator[None]:
    """Run/thread-local override, never mutate the process environment."""
    token = _RUN_HOME.set(Path(home))
    try:
        yield
    finally:
        _RUN_HOME.reset(token)


def source_tree_home() -> Optional[Path]:
    """源码树里的运行期知识目录；不在源码树时返回 None。"""
    marker = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if not marker.is_file():
        return None
    return marker.parent / SOURCE_TREE_SUBDIR


def knowledge_home() -> Path:
    """知识根目录。"""
    local = _RUN_HOME.get()
    if local is not None:
        return Path(local)
    override = str(os.environ.get("STABILITY_AGENT_KNOWLEDGE_HOME") or "").strip()
    if override:
        return Path(override).expanduser()
    source = source_tree_home()
    return source if source is not None else DEFAULT_HOME


def home_state_dir() -> Path:
    """``<home>/state``。"""
    path = knowledge_home() / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def candidates_dir() -> Path:
    """``<home>/candidates``。"""
    path = knowledge_home() / "candidates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def memories_dir() -> Path:
    """``<home>/memories``。"""
    path = knowledge_home() / "memories"
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def write_lock() -> Iterator[None]:
    """知识根目录级别的排他锁，避免并发挖掘写坏候选池。"""
    home_state_dir()
    lock_path = knowledge_home() / ".lock"
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def append_log(payload: Dict[str, Any], name: str = "publish_log") -> Path:
    """追加一条 JSONL 日志，返回文件路径。"""
    path = home_state_dir() / f"{name}.jsonl"
    record = {**payload, "at": datetime.now(timezone.utc).isoformat()}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return path


def load_manifest(path: Path) -> Dict[str, Any]:
    """读取候选池/记忆包清单。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 首次运行或损坏
        return {}
    return data if isinstance(data, dict) else {}


def write_manifest(path: Path, manifest: Dict[str, Any]) -> None:
    """写回清单。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pack_dir(pack_id: str, *, kind: str = "candidates") -> Optional[Path]:
    """某个包的目录（不存在时返回 None）。"""
    root = candidates_dir() if kind == "candidates" else memories_dir()
    path = root / str(pack_id)
    return path if path.is_dir() else None