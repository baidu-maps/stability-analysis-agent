"""SQLite knowledge base for derived code knowledge with curated override.

Three tables keep the model small: ``nodes`` and ``edges`` hold the graphs, and
``facts`` holds everything else (threads, locks, architecture notes) as JSON.
Rows carry ``origin`` and ``evidence_level``; curated rows win on conflict and
the engine itself never writes curated knowledge.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.knowledge.provider import (
    FACT,
    INFERENCE,
    ORIGIN_CURATED,
    ORIGIN_DERIVED,
    UNVERIFIED,
    KnowledgeProvider,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    file TEXT DEFAULT '',
    line INTEGER DEFAULT 0,
    origin TEXT NOT NULL,
    revision TEXT DEFAULT '',
    branch TEXT DEFAULT '',
    compile_config TEXT DEFAULT '',
    analyzed_at TEXT DEFAULT '',
    confidence REAL DEFAULT 0.5,
    extractor_version TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS nodes_name ON nodes(name);
CREATE TABLE IF NOT EXISTS edges (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    relation TEXT NOT NULL,
    origin TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    revision TEXT DEFAULT '',
    branch TEXT DEFAULT '',
    compile_config TEXT DEFAULT '',
    analyzed_at TEXT DEFAULT '',
    extractor_version TEXT DEFAULT '',
    PRIMARY KEY (src, dst, relation)
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE TABLE IF NOT EXISTS facts (
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    payload TEXT NOT NULL,
    origin TEXT NOT NULL,
    evidence_level TEXT NOT NULL,
    revision TEXT DEFAULT '',
    branch TEXT DEFAULT '',
    compile_config TEXT DEFAULT '',
    analyzed_at TEXT DEFAULT '',
    confidence REAL DEFAULT 0.5,
    extractor_version TEXT DEFAULT '',
    file_fingerprint TEXT DEFAULT '',
    PRIMARY KEY (kind, subject)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
"""

#: Columns added after the first schema; keeps existing databases usable.
_MIGRATIONS = {
    "nodes": {
        "branch": "TEXT DEFAULT ''",
        "compile_config": "TEXT DEFAULT ''",
        "analyzed_at": "TEXT DEFAULT ''",
        "confidence": "REAL DEFAULT 0.5",
        "extractor_version": "TEXT DEFAULT ''",
    },
    "edges": {
        "revision": "TEXT DEFAULT ''",
        "branch": "TEXT DEFAULT ''",
        "compile_config": "TEXT DEFAULT ''",
        "analyzed_at": "TEXT DEFAULT ''",
        "extractor_version": "TEXT DEFAULT ''",
    },
    "facts": {
        "revision": "TEXT DEFAULT ''",
        "branch": "TEXT DEFAULT ''",
        "compile_config": "TEXT DEFAULT ''",
        "analyzed_at": "TEXT DEFAULT ''",
        "confidence": "REAL DEFAULT 0.5",
        "extractor_version": "TEXT DEFAULT ''",
        "file_fingerprint": "TEXT DEFAULT ''",
    },
}

EXTRACTOR_VERSION = "knowledge-v2"
SCHEMA_VERSION = 2
QUERY_CONTRACT_VERSION = "knowledge-query-v1"


def capabilities() -> Dict[str, Any]:
    """Describe the contract so upper agents can negotiate versions."""
    return {
        "schema_version": SCHEMA_VERSION,
        "query_contract": QUERY_CONTRACT_VERSION,
        "extractor_version": EXTRACTOR_VERSION,
        "origins": [ORIGIN_DERIVED, ORIGIN_CURATED],
        "evidence_levels": [FACT, INFERENCE, UNVERIFIED],
        "read_only_providers": True,
        "supports_incremental": True,
        "supports_stale_marking": True,
    }


def _provenance_columns() -> str:
    return "branch, compile_config, analyzed_at, confidence, extractor_version"


class ProjectKnowledgeEngine:
    """Ingest derived knowledge and answer queries with curated override."""

    def __init__(
        self,
        code_intelligence: Any,
        *,
        db_path: Optional[str] = None,
        providers: Optional[Iterable[KnowledgeProvider]] = None,
    ) -> None:
        self.code_intelligence = code_intelligence
        self.providers = list(providers or [])
        self.revision = ""
        self.branch = ""
        self.compile_config = ""
        self.analyzed_at = ""
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        if db_path:
            path = Path(db_path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
        else:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._enable_wal()
            self._conn.commit()

    def _enable_wal(self) -> None:
        """Allow one writer with many concurrent readers."""
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            return

    def _migrate(self) -> None:
        """Add provenance columns to databases created by the previous schema."""
        for table, columns in _MIGRATIONS.items():
            existing = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, decl in columns.items():
                if name not in existing:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def _provenance(self) -> Dict[str, Any]:
        return {
            "revision": self.revision,
            "branch": self.branch,
            "compile_config": self.compile_config,
            "analyzed_at": self.analyzed_at,
            "confidence": 0.5,
            "extractor_version": EXTRACTOR_VERSION,
        }

    def _current_revision(self) -> str:
        from core.intelligence.syntax.syntax_index import _git_commit

        return next((value for value in (_git_commit(root) for root in self.code_intelligence.code_roots) if value), "no-git")

    def _current_branch(self) -> str:
        import subprocess

        for root in self.code_intelligence.code_roots:
            try:
                proc = subprocess.run(
                    ["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True, text=True, timeout=3, check=False,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            value = proc.stdout.strip()
            if proc.returncode == 0 and value:
                return value
        return ""

    def _compile_config(self) -> str:
        from core.intelligence.repo.repository_scanner import find_compile_commands

        database = find_compile_commands(self.code_intelligence.code_roots)
        return database[0] if database else ""

    def register_provider(self, provider: KnowledgeProvider) -> None:
        """Add a read-only curated provider."""
        self.providers.append(provider)

    @staticmethod
    def capabilities() -> Dict[str, Any]:
        """Report schema and query contract versions for this engine."""
        return capabilities()

    def ingest(self) -> Dict[str, Any]:
        """Write derived knowledge, skipping work when the revision is unchanged."""
        self.revision = self._current_revision()
        self.branch = self._current_branch()
        self.compile_config = self._compile_config()
        self.analyzed_at = self._current_time()
        fingerprint = self._fingerprint()
        with self._lock:
            stored = self._meta("fingerprint")
            stored_revision = self._meta("revision")
        if stored == fingerprint and stored_revision == self.revision:
            return {"skipped": True, "revision": self.revision, "fingerprint": fingerprint}
        changed_files = self._changed_files(stored) or None
        nodes = 0
        edges = 0
        graph = self.code_intelligence.graph()
        graph.build(changed_files=changed_files)
        provenance = self._provenance()
        with self._write_lock:
            with self._lock:
                if changed_files is None:
                    self._conn.execute("DELETE FROM nodes")
                    self._conn.execute("DELETE FROM edges")
                else:
                    for path in changed_files:
                        self._conn.execute(
                            "DELETE FROM edges WHERE src IN (SELECT id FROM nodes WHERE file = ?)", (path,)
                        )
                        self._conn.execute("DELETE FROM nodes WHERE file = ?", (path,))
                for name, node in (getattr(graph, "_nodes", None) or {}).items():
                    self._conn.execute(
                        "INSERT OR REPLACE INTO nodes (id, kind, name, file, line, origin, revision, branch, compile_config, analyzed_at, confidence, extractor_version)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (name, str(node.get("kind") or ""), name, str(node.get("file") or ""), int(node.get("line") or 0),
                         ORIGIN_DERIVED, provenance["revision"], provenance["branch"], provenance["compile_config"],
                         provenance["analyzed_at"], provenance["confidence"], provenance["extractor_version"]),
                    )
                    nodes += 1
                for edge in getattr(graph, "_edges", None) or []:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO edges (src, dst, relation, origin, confidence, revision, branch, compile_config, analyzed_at, extractor_version)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (str(edge.get("source") or ""), str(edge.get("target") or ""), str(edge.get("relation") or ""),
                         ORIGIN_DERIVED, provenance["confidence"], provenance["revision"], provenance["branch"],
                         provenance["compile_config"], provenance["analyzed_at"], provenance["extractor_version"]),
                    )
                    edges += 1
                self._store_fact("thread", "model", self.code_intelligence.thread_model().build(), ORIGIN_DERIVED, UNVERIFIED, fingerprint=fingerprint)
                self._store_fact("architecture", "overview", self.code_intelligence.architecture().analyze(), ORIGIN_DERIVED, INFERENCE, fingerprint=fingerprint)
                self._set_meta("fingerprint", fingerprint)
                self._set_meta("revision", self.revision)
                self._set_meta("file_stamps", json.dumps(self._file_stamps(), ensure_ascii=False))
            self._conn.commit()
        return {
            "skipped": False,
            "nodes": nodes,
            "edges": edges,
            "revision": self.revision,
            "fingerprint": fingerprint,
            "changed_files": len(changed_files or []),
            "origin": ORIGIN_DERIVED,
        }

    def query(self, subject: str, **options: Any) -> Dict[str, Any]:
        """Return nodes, edges and facts for one symbol, curated rows first."""
        curated = self._curated(subject)
        derived = self._derived(subject)
        conflicts = self._conflicts(curated, derived)
        current = self._current_revision()
        return {
            "subject": subject,
            "schema_version": SCHEMA_VERSION,
            "query_contract": QUERY_CONTRACT_VERSION,
            "revision": self.revision,
            "current_revision": current,
            "stale": bool(self.revision and current != self.revision),
            "curated": curated,
            "derived": derived,
            "conflicts": conflicts,
            "precedence": f"{ORIGIN_CURATED}>{ORIGIN_DERIVED}",
        }

    def _meta(self, key: str) -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else ""

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)", (key, value))

    @staticmethod
    def _current_time() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()

    def _changed_files(self, stored_fingerprint: str) -> List[str]:
        """List files whose stamp differs from the stored fingerprint snapshot."""
        if not stored_fingerprint:
            return []
        current = self._file_stamps()
        previous = self._meta_json("file_stamps")
        if not previous:
            return sorted(current)
        changed = [path for path, stamp in current.items() if previous.get(path) != stamp]
        changed.extend(path for path in previous if path not in current)
        return sorted(changed)

    def _meta_json(self, key: str) -> Dict[str, str]:
        raw = self._meta(key)
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except ValueError:
            return {}
        return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}

    def _file_stamps(self) -> Dict[str, str]:
        stamps: Dict[str, str] = {}
        for root in self.code_intelligence.code_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [name for name in dirnames if name not in {".git", "build", "out", "node_modules"}]
                for name in filenames:
                    path = Path(dirpath, name)
                    if path.suffix.lower() in {".sqlite", ".db", ".pyc", ".sqlite-wal", ".sqlite-shm"}:
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    stamps[str(path)] = f"{stat.st_mtime_ns}:{stat.st_size}"
        return stamps

    def _fingerprint(self) -> str:
        """Fingerprint code roots by commit, compile config and file stamps."""
        import hashlib

        digest = hashlib.sha256()
        digest.update(self.revision.encode("utf-8"))
        digest.update(self.compile_config.encode("utf-8"))
        stamps = self._file_stamps()
        for path in sorted(stamps):
            digest.update(f"{path}:{stamps[path]}".encode("utf-8"))
        return digest.hexdigest()[:20]

    def _derived(self, subject: str) -> Dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM nodes WHERE name = ? OR id = ?", (subject, subject)).fetchall()
            node_ids = [row["id"] for row in rows]
            edges: List[Dict[str, Any]] = []
            for node_id in node_ids:
                edges.extend(
                    dict(row)
                    for row in self._conn.execute(
                        "SELECT * FROM edges WHERE src = ? OR dst = ?", (node_id, node_id)
                    ).fetchall()
                )
            facts = [dict(row) for row in self._conn.execute(
                "SELECT * FROM facts WHERE subject = ? OR payload LIKE ?", (subject, f"%{subject}%")
            ).fetchall()]
        return {"nodes": [dict(row) for row in rows], "edges": edges, "facts": facts}

    def _curated(self, subject: str) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for provider in self.providers:
            try:
                rows.extend(provider.query(subject))
            except Exception:
                continue
        return rows

    @staticmethod
    def _conflicts(curated: List[Dict[str, Any]], derived: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Report subjects answered by both sources so callers see the override."""
        derived_names = {str(row.get("name") or "") for row in derived.get("nodes") or []}
        rows = []
        for row in curated:
            subject = str(row.get("subject") or row.get("name") or "")
            if subject and (subject in derived_names or any(subject in str(item) for item in derived_names)):
                rows.append({"subject": subject, "winner": ORIGIN_CURATED})
        return rows

    def _store_fact(
        self,
        kind: str,
        subject: str,
        payload: Any,
        origin: str,
        level: str,
        *,
        fingerprint: str = "",
    ) -> None:
        provenance = self._provenance()
        self._conn.execute(
            "INSERT OR REPLACE INTO facts (kind, subject, payload, origin, evidence_level, revision, branch,"
            " compile_config, analyzed_at, confidence, extractor_version, file_fingerprint)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, subject, json.dumps(payload, ensure_ascii=False, default=str), origin, level,
             provenance["revision"], provenance["branch"], provenance["compile_config"], provenance["analyzed_at"],
             provenance["confidence"], provenance["extractor_version"], fingerprint),
        )

    def export_candidates(self, *, kinds: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """Export unverified clues for a curated pipeline to admit.

        The engine never writes curated knowledge; these rows are hints only and
        keep their evidence level so the closed-source flow can decide.
        """
        wanted = {str(item) for item in (kinds or ("thread", "architecture"))}
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM facts WHERE origin = ? AND evidence_level IN (?, ?)",
                (ORIGIN_DERIVED, UNVERIFIED, INFERENCE),
            ).fetchall()
        candidates = []
        for row in rows:
            if row["kind"] not in wanted:
                continue
            try:
                payload = json.loads(row["payload"])
            except ValueError:
                payload = {}
            candidates.append({
                "kind": row["kind"],
                "subject": row["subject"],
                "evidence_level": row["evidence_level"],
                "origin": row["origin"],
                "revision": self.revision,
                "payload": payload,
                "status": "candidate",
            })
        return candidates

    def close(self) -> None:
        with self._lock:
            self._conn.close()
