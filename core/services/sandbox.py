"""沙箱机制：把「改码/构建」这类有副作用的阶段关进可收敛的隔离环境。

设计约束：
- 默认走 Git worktree 隔离（写隔离），容器沙箱需要显式开启且运行时可用；
- 运行时缺失时**显式不可用**，不假装已隔离；
- 隔离失败不再自动降级为原地改码，必须由调用方走审批；
- 命令统一经 :func:`wrap_command` 包装，验证阶段只接受 argv（无 shell）。
"""
from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Sequence

logger = logging.getLogger(__name__)

#: 沙箱模式。
MODE_WORKTREE = "worktree"
MODE_CONTAINER = "container"
MODE_IN_PLACE = "in_place"

#: 选择沙箱的环境变量：worktree（默认）/ container / in_place。
SANDBOX_ENV = "STABILITY_AGENT_SANDBOX"
#: 容器运行时探测顺序。
CONTAINER_RUNTIMES = ("docker", "podman")


class SandboxUnavailable(Exception):
    """沙箱不可用：调用方必须改为审批或终止，不得静默降级。"""


@dataclass
class SandboxHandle:
    """一次隔离运行的句柄，供改码与验证阶段共用。"""

    mode: str
    workspace: Path
    provider: str = ""
    read_only_roots: List[str] = field(default_factory=list)
    network: str = "deny"
    capabilities: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "workspace": str(self.workspace),
            "provider": self.provider,
            "read_only_roots": list(self.read_only_roots),
            "network": self.network,
            "capabilities": dict(self.capabilities),
        }


class SandboxProvider(Protocol):
    """沙箱提供者：准备隔离工作区并声明自身能力。"""

    name: str

    def capabilities(self) -> Dict[str, Any]:
        ...

    def prepare(self, workspace_id: str, code_roots: Sequence[str], *,
                needed_paths: Optional[Sequence[str]] = None) -> SandboxHandle:
        ...


class WorktreeSandboxProvider:
    """默认沙箱：Git worktree 写隔离（非独立权限域，能力如实标注）。"""

    name = MODE_WORKTREE

    def capabilities(self) -> Dict[str, Any]:
        return {
            "available": True,
            "mode": MODE_WORKTREE,
            "write_isolation": True,
            "os_level_isolation": False,
            "network_isolation": False,
            "reason": "worktree 只隔离写入，不是 OS 级安全边界",
        }

    def prepare(self, workspace_id: str, code_roots: Sequence[str], *,
                needed_paths: Optional[Sequence[str]] = None) -> SandboxHandle:
        from core.services.git_worktree_manager import prepare_isolated_workspace

        workspace = prepare_isolated_workspace(
            workspace_id, code_roots, needed_paths=needed_paths)
        return SandboxHandle(
            mode=MODE_WORKTREE, workspace=Path(workspace.root),
            provider=self.name, network="host",
            capabilities=self.capabilities())


class ContainerSandboxProvider:
    """容器沙箱：需要容器运行时；缺失时显式不可用。"""

    name = MODE_CONTAINER

    def __init__(self, runtime: Optional[str] = None) -> None:
        self._runtime = runtime or self._detect()

    @staticmethod
    def _detect() -> Optional[str]:
        for candidate in CONTAINER_RUNTIMES:
            if shutil.which(candidate):
                return candidate
        return None

    def capabilities(self) -> Dict[str, Any]:
        available = bool(self._runtime)
        return {
            "available": available,
            "mode": MODE_CONTAINER,
            "runtime": self._runtime or "",
            "write_isolation": available,
            "os_level_isolation": available,
            "network_isolation": available,
            "reason": "" if available else "未找到容器运行时（docker/podman）",
        }

    def prepare(self, workspace_id: str, code_roots: Sequence[str], *,
                needed_paths: Optional[Sequence[str]] = None) -> SandboxHandle:
        del needed_paths
        status = self.capabilities()
        if not status["available"]:
            raise SandboxUnavailable(status["reason"])
        raise SandboxUnavailable(
            "容器沙箱尚未接入具体镜像与挂载策略；请使用 worktree 沙箱或显式审批原地改码")


def resolve_provider(config: Optional[Dict[str, Any]] = None) -> SandboxProvider:
    """按配置/环境变量选择沙箱提供者。"""
    values = dict(config or {})
    mode = str(values.get("mode") or os.environ.get(SANDBOX_ENV) or MODE_WORKTREE).strip().lower()
    if mode in {"", MODE_WORKTREE, "auto"}:
        return WorktreeSandboxProvider()
    if mode == MODE_CONTAINER:
        return ContainerSandboxProvider(str(values.get("runtime") or "") or None)
    if mode == MODE_IN_PLACE:
        raise SandboxUnavailable(
            "in_place 不是沙箱：原地改码必须走 isolate_worktree=false + allow_unisolated 审批")
    raise SandboxUnavailable(f"未知沙箱模式: {mode}")


def wrap_command(handle: Optional[SandboxHandle], argv: Sequence[str]) -> List[str]:
    """把验证命令包装进沙箱；无句柄时原样返回（兼容旧调用）。"""
    command = [str(item) for item in argv]
    if handle is None or handle.mode != MODE_CONTAINER:
        return command
    runtime = handle.capabilities.get("runtime") or "docker"
    return [runtime, "run", "--rm", "--network", str(handle.network),
            "-v", f"{handle.workspace}:/workspace", "-w", "/workspace", *command]


def command_env(handle: Optional[SandboxHandle]) -> Dict[str, str]:
    """沙箱内的环境变量覆盖；无句柄时返回空字典。"""
    if handle is None:
        return {}
    return {"STABILITY_AGENT_SANDBOX": str(handle.mode)}