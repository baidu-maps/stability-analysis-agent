"""Crash-safe JSON snapshots for daemon runs and resumable verification."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

from core.memory.run_snapshot import HarnessRunSnapshot


def store_root() -> Path:
    return Path(os.environ.get("STABILITY_AGENT_RUN_STORE", "reports/.daemon_runs")).expanduser().resolve()


def save_snapshot(run: Any) -> Path:
    """Persist one daemon run through the episodic memory backend."""
    from core.memory.store import EpisodicMemory

    EpisodicMemory().save_run(run.run_id, HarnessRunSnapshot.from_daemon_run(run).to_dict())
    return store_root() / f"{run.run_id}.json"


def load_snapshots() -> list[Dict[str, Any]]:
    """Load every readable run snapshot."""
    from core.memory.store import EpisodicMemory

    return EpisodicMemory().runs()


def restore_snapshot_to_run(snapshot: Dict[str, Any], run: Any) -> None:
    HarnessRunSnapshot.from_dict(snapshot).apply_to_daemon_run(run)
