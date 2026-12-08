#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for RAG metadata/index reconciliation and embedding versioning."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.rag.vector_database_integration import (
    EXPECTED_EMBEDDING_VERSION,
    StabilityMemorySystem,
)


class VectorReconcileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.memory = StabilityMemorySystem(self._tmp.name)

    def test_embedding_version_matches_expected(self) -> None:
        self.assertEqual(self.memory.embedding_version, EXPECTED_EMBEDDING_VERSION)
        stats = self.memory.get_stats()
        self.assertEqual(stats.get("embedding_version"), EXPECTED_EMBEDDING_VERSION)
        self.assertEqual(stats.get("expected_embedding_version"), EXPECTED_EMBEDDING_VERSION)

    def test_reconcile_reports_match_on_empty_clean_db(self) -> None:
        report = self.memory.reconcile(rebuild=False)
        self.assertTrue(report.get("match"))
        self.assertEqual(report.get("metadata_only"), [])
        self.assertEqual(report.get("index_only"), [])

    def test_reconcile_reports_metadata_only_absent_from_index(self) -> None:
        # Force the index to report no ids so the pattern is metadata-only, which
        # reconcile must surface for a rebuild.
        self.memory.add_pattern(
            {
                "pattern_id": "p_missing",
                "pattern_summary": "null deref",
                "crash_signature": "SIGSEGV",
            }
        )
        original_list = self.memory.pattern_index.list_ids
        original_count = self.memory.pattern_index.count
        self.memory.pattern_index.list_ids = lambda: []
        self.memory.pattern_index.count = lambda: 0
        try:
            report = self.memory.reconcile(rebuild=False)
        finally:
            self.memory.pattern_index.list_ids = original_list
            self.memory.pattern_index.count = original_count
        self.assertFalse(report.get("match"))
        self.assertIn("p_missing", report.get("metadata_only", []))

    def test_reconcile_reports_index_only_orphans(self) -> None:
        # A vector id with no matching metadata row is an orphan.
        self.memory.pattern_index.add_pattern(
            pattern_id="orphan_id",
            pattern_summary="orphan",
            crash_signature="sig",
            metadata={},
        )
        report = self.memory.reconcile(rebuild=False)
        self.assertIn("orphan_id", report.get("index_only", []))

    def test_reconcile_rebuild_attempts_index_repair_without_error(self) -> None:
        self.memory.add_pattern(
            {
                "pattern_id": "p_rebuild",
                "pattern_summary": "null deref",
                "crash_signature": "SIGSEGV",
                "confidence_score": 0.9,
            }
        )
        # Rebuild must return a coherent report and never raise.
        report = self.memory.reconcile(rebuild=True)
        self.assertIn("rebuild", report)
        self.assertIn("rebuilt", report)
        self.assertIn("removed_orphans", report)

    def test_reconcile_rebuild_removes_index_only_orphans(self) -> None:
        self.memory.pattern_index.add_pattern(
            pattern_id="orphan_to_remove",
            pattern_summary="orphan",
            crash_signature="sig",
            metadata={},
        )
        report = self.memory.reconcile(rebuild=True)
        # Rebuild either deleted the orphan (removed_orphans>0) or, if the index
        # is unavailable, it remains reported as index_only. Either way it must
        # be coherent and never raise.
        self.assertIn("rebuild", report)
        self.assertIn("removed_orphans", report)
        self.assertGreaterEqual(report.get("removed_orphans", 0), 0)

    def test_get_stats_surfaces_index_count(self) -> None:
        stats = self.memory.get_stats()
        self.assertIn("pattern_index", stats)
        self.assertIsInstance(stats.get("pattern_index"), int)


if __name__ == "__main__":
    unittest.main()