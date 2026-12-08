"""候选池：挖掘产物先落这里，人工或后续准入再决定是否升级为记忆。

与闭源 ``bd_sa.knowledge.candidates`` 行为一致，只把 pack.yaml 换成
``pack.json``（避免开源侧强依赖 yaml），并去掉向量库/准入耦合。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.knowledge.home import (
    MANIFEST_NAME, append_log, candidates_dir, load_manifest, write_lock,
    write_manifest,
)

CANDIDATE_HINT_LIMIT = 2000


def pool_dir(pack_id: str) -> Path:
    """某个包的候选池目录。"""
    path = candidates_dir() / str(pack_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_pool_manifest(pool: Path, symbols: List[str]) -> None:
    """候选池清单只保留匹配用的 stack_hints，供记忆未命中时定向查找。"""
    manifest_path = pool / MANIFEST_NAME
    manifest = load_manifest(manifest_path) if manifest_path.is_file() else {}
    if not manifest:
        manifest = {
            "id": pool.name,
            "display_name": f"{pool.name}（候选池）",
            "match": {},
            "content_globs": ["*.md"],
            "origin": "knowledge-mining-agent",
        }
    match = manifest.get("match") if isinstance(manifest.get("match"), dict) else {}
    hints = [str(item) for item in match.get("stack_hints") or []]
    hints.extend(item for item in symbols if "::" in item and item not in hints)
    match["stack_hints"] = hints[-CANDIDATE_HINT_LIMIT:]
    manifest["match"] = match
    write_manifest(manifest_path, manifest)


def write_candidate(*, pack_id: str, slug: str, text: str,
                    symbols: List[str], origin: str) -> Dict[str, Any]:
    """把一篇文档写进候选池；同名候选覆盖。"""
    pool = pool_dir(pack_id)
    target = pool / f"{slug}.md"
    with write_lock():
        existed = target.is_file()
        target.write_text(text, encoding="utf-8")
        _ensure_pool_manifest(pool, symbols)
    action = "candidate_updated" if existed else "candidate"
    append_log({"origin": origin, "pack": pack_id, "action": action, "doc": str(target)})
    return {"action": action, "path": str(target)}


def list_candidates(pack_id: str) -> List[Tuple[Path, str]]:
    """候选池里的全部候选：``(路径, 正文)``。"""
    return [(path, path.read_text(encoding="utf-8", errors="ignore"))
            for path in sorted(pool_dir(pack_id).glob("*.md"))]


def pool_pack_ids() -> List[str]:
    """有候选的包 id。"""
    root = candidates_dir()
    return sorted(path.name for path in root.iterdir()
                  if path.is_dir() and any(path.glob("*.md")))


def candidate_count() -> int:
    """候选总数，供指标统计。"""
    return sum(len(list_candidates(pack_id)) for pack_id in pool_pack_ids())


def latest_candidate(pack_id: Optional[str] = None) -> Optional[Path]:
    """最近写入的候选路径。"""
    packs = [pack_id] if pack_id else pool_pack_ids()
    paths = [path for pack in packs for path, _ in list_candidates(pack)]
    return max(paths, key=lambda item: item.stat().st_mtime) if paths else None