#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一记忆接口：工作记忆、情景记忆、语义记忆，以及可插拔的存储后端。

- 工作记忆（WorkingMemory）：一次运行内的状态与观察，随运行结束而失效。
- 情景记忆（EpisodicMemory）：历史运行快照与崩溃复用缓存，按运行/证据检索。
- 语义记忆（SemanticMemory）：从已验证案例沉淀的经验，底层接 RAG 向量库。

具体实现仍在 ``core.memory`` 下各模块；这里只给出统一入口，调用方不必知道
数据落在 JSON 文件、SQLite 还是向量库。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Protocol, Tuple


class MemoryBackend(Protocol):
    """键值存储后端协议：命名空间 + 键 → JSON 值。"""

    def put(self, namespace: str, key: str, value: Dict[str, Any]) -> None:
        """写入（覆盖）一条记录。"""
        ...

    def get(self, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        """读取一条记录，不存在返回 None。"""
        ...

    def items(self, namespace: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """遍历命名空间内的记录。"""
        ...

    def delete(self, namespace: str, key: str) -> bool:
        """删除一条记录，返回是否存在。"""
        ...


class InMemoryBackend:
    """进程内后端：用于工作记忆与测试。"""

    def __init__(self) -> None:
        """初始化空存储。"""
        self._data: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def put(self, namespace: str, key: str, value: Dict[str, Any]) -> None:
        """写入一条记录（深拷贝为 JSON 往返，避免共享可变对象）。"""
        with self._lock:
            self._data.setdefault(namespace, {})[key] = json.loads(json.dumps(value, default=str))

    def get(self, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        """读取一条记录。"""
        with self._lock:
            value = self._data.get(namespace, {}).get(key)
            return json.loads(json.dumps(value)) if value is not None else None

    def items(self, namespace: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """遍历命名空间（快照）。"""
        with self._lock:
            snapshot = list(self._data.get(namespace, {}).items())
        for key, value in snapshot:
            yield key, json.loads(json.dumps(value))

    def delete(self, namespace: str, key: str) -> bool:
        """删除一条记录。"""
        with self._lock:
            return self._data.get(namespace, {}).pop(key, None) is not None


class JsonDirBackend:
    """目录后端：每条记录一个 JSON 文件，原子写入。与现有 run_store 布局兼容。"""

    def __init__(self, root: Path):
        """``root`` 下每个命名空间一个子目录；命名空间为空时直接用 root。"""
        self.root = Path(root).expanduser()

    def _dir(self, namespace: str) -> Path:
        """命名空间对应的目录。"""
        return self.root / namespace if namespace else self.root

    def put(self, namespace: str, key: str, value: Dict[str, Any]) -> None:
        """先写临时文件再替换，避免崩溃时留下半个 JSON。"""
        directory = self._dir(namespace)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{key}.json"
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        temp.replace(target)

    def get(self, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        """读取并解析，损坏或不存在返回 None。"""
        path = self._dir(namespace) / f"{key}.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def items(self, namespace: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """按文件名排序遍历。"""
        directory = self._dir(namespace)
        if not directory.is_dir():
            return
        for path in sorted(directory.glob("*.json")):
            value = self.get(namespace, path.stem)
            if value is not None:
                yield path.stem, value

    def delete(self, namespace: str, key: str) -> bool:
        """删除文件。"""
        path = self._dir(namespace) / f"{key}.json"
        if not path.is_file():
            return False
        path.unlink()
        return True


class SqliteBackend:
    """SQLite 后端：单文件、多进程安全，适合 daemon 长期运行。"""

    def __init__(self, path: Path):
        """打开（必要时创建）数据库。"""
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS memory ("
                "namespace TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at REAL NOT NULL, "
                "PRIMARY KEY (namespace, key))"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """每次操作新建连接并在结束时提交、关闭，避免跨线程共享与句柄泄漏。"""
        conn = sqlite3.connect(str(self.path), timeout=10)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def put(self, namespace: str, key: str, value: Dict[str, Any]) -> None:
        """插入或覆盖。"""
        payload = json.dumps(value, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO memory (namespace, key, value, updated_at) VALUES (?, ?, ?, ?)",
                (namespace, key, payload, time.time()),
            )

    def get(self, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        """按主键读取。"""
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM memory WHERE namespace=? AND key=?", (namespace, key)).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row[0])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def items(self, namespace: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """按键排序遍历。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM memory WHERE namespace=? ORDER BY key", (namespace,)).fetchall()
        for key, raw in rows:
            try:
                value = json.loads(raw)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield key, value

    def delete(self, namespace: str, key: str) -> bool:
        """删除一条记录。"""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM memory WHERE namespace=? AND key=?", (namespace, key))
        return cursor.rowcount > 0


def backend_from_config(config: Optional[Dict[str, Any]] = None, *,
                        default_root: Optional[Path] = None) -> MemoryBackend:
    """按配置选择后端：``{"backend": "json" | "sqlite" | "memory", "path": ...}``。"""
    value = dict(config or {})
    kind = str(value.get("backend") or "json").strip().lower()
    if kind == "memory":
        return InMemoryBackend()
    path = Path(str(value.get("path") or default_root or "reports/.memory")).expanduser()
    if kind == "sqlite":
        return SqliteBackend(path if path.suffix else path / "memory.sqlite3")
    return JsonDirBackend(path)


class WorkingMemory:
    """一次运行内的工作记忆：键值状态 + 观察账本。"""

    NAMESPACE = "working"

    def __init__(self, run_id: str = "", *, observations: Any = None, backend: Optional[MemoryBackend] = None):
        """``observations`` 为该运行的 ObservationStore；不传则新建。"""
        from core.memory.observations import ObservationStore

        self.run_id = str(run_id or "")
        self.backend = backend or InMemoryBackend()
        self.observations = observations if observations is not None else ObservationStore()

    def _ns(self) -> str:
        """按运行隔离命名空间。"""
        return f"{self.NAMESPACE}:{self.run_id}"

    def remember(self, key: str, value: Dict[str, Any]) -> None:
        """记住一项状态。"""
        self.backend.put(self._ns(), key, value)

    def recall(self, key: str) -> Optional[Dict[str, Any]]:
        """取回一项状态。"""
        return self.backend.get(self._ns(), key)

    def observe(self, **payload: Any) -> Any:
        """登记一条观察（转给 ObservationStore.record）。"""
        return self.observations.record(**payload)

    def snapshot(self) -> Dict[str, Any]:
        """导出工作记忆，写进报告。"""
        state = {key: value for key, value in self.backend.items(self._ns())}
        observations = self.observations.snapshot() if hasattr(self.observations, "snapshot") else {}
        return {"run_id": self.run_id, "state": state, "observations": observations}


class EpisodicMemory:
    """历史运行记忆：daemon 运行快照 + 崩溃复用缓存。"""

    def __init__(self, backend: Optional[MemoryBackend] = None, *, namespace: str = "runs"):
        """默认沿用 run_store 的目录与布局（根目录下每次运行一个 JSON）。"""
        if backend is None:
            from core.memory.run_store import store_root

            backend, namespace = JsonDirBackend(store_root()), ""
        self.backend = backend
        self.namespace = namespace

    def save_run(self, run_id: str, snapshot: Dict[str, Any]) -> None:
        """保存一次运行快照。"""
        self.backend.put(self.namespace, run_id, snapshot)

    def load_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """读取一次运行快照。"""
        return self.backend.get(self.namespace, run_id)

    def runs(self) -> List[Dict[str, Any]]:
        """列出所有运行快照。"""
        return [value for _, value in self.backend.items(self.namespace)]

    @staticmethod
    def find_replay(request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """按崩溃证据查找可复用的历史报告。"""
        from core.memory.crash_replay_cache import lookup_crash_replay

        return lookup_crash_replay(request)

    @staticmethod
    def remember_replay(report_dir: Path, request: Dict[str, Any],
                        applied_fix: Optional[Dict[str, Any]] = None) -> Optional[Path]:
        """把本次运行登记到复用索引。"""
        from core.memory.crash_replay_cache import remember_crash_replay

        return remember_crash_replay(Path(report_dir), request, applied_fix)


class SemanticMemory:
    """经验记忆：从已验证案例学到的模式，底层是 RAG 向量库。"""

    def __init__(self, vector_db_path: Optional[str] = None):
        """``vector_db_path`` 为空时使用各调用的默认路径。"""
        self.vector_db_path = vector_db_path

    def retrieve(self, *, parse_result: Dict[str, Any], resolved_stack: Dict[str, Any],
                 code_context: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        """检索相关经验；RAG 栈不可用时返回 skipped，不抛异常。"""
        from core.rag.memory_retriever import collect_memory_context

        if self.vector_db_path and "vector_db_path" not in kwargs:
            kwargs["vector_db_path"] = self.vector_db_path
        return collect_memory_context(
            parse_result=parse_result, resolved_stack=resolved_stack, code_context=code_context, **kwargs,
        )

    def record(self, result: Dict[str, Any], *, report_dir: Optional[str] = None) -> Dict[str, Any]:
        """运行结束后沉淀经验（只有验证通过的才会写入案例库）。"""
        from core.memory.memory_feedback import record_run_memory

        return record_run_memory(result, report_dir=report_dir, vector_db_path=self.vector_db_path)


class AgentMemory:
    """一次运行可见的三类记忆的组合入口。"""

    def __init__(self, *, run_id: str = "", observations: Any = None,
                 episodic: Optional[EpisodicMemory] = None, semantic: Optional[SemanticMemory] = None):
        """工作记忆按运行新建；情景与语义记忆跨运行共享。"""
        self.working = WorkingMemory(run_id, observations=observations)
        self.episodic = episodic or EpisodicMemory()
        self.semantic = semantic or SemanticMemory()
