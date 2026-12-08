#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focus tests for machine-consumable run observability artifacts."""

import json
import tempfile
import unittest
from pathlib import Path

from core.orchestration.runtime import RunTrace


class RunObservabilityTests(unittest.TestCase):
    def test_write_observability_artifacts_emits_manifest_and_events(self):
        trace = RunTrace("obs-run", engine="langgraph")
        trace.stage = "analyze"
        trace.emit("tool.success", kind="tool", name="crash_log_parser", status="success")
        trace.emit("llm.call", kind="llm", name="llm_analysis", status="success")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = trace.write_observability_artifacts(root)

            manifest_path = Path(paths["manifest"])
            events_path = Path(paths["events"])
            self.assertTrue(manifest_path.is_file())
            self.assertTrue(events_path.is_file())

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["run_id"], "obs-run")
            self.assertEqual(manifest["engine"], "langgraph")
            self.assertEqual(manifest["stage"], "analyze")
            self.assertEqual(manifest["event_count"], 2)
            self.assertEqual(manifest["summary"]["tool_calls"], 1)
            self.assertEqual(manifest["summary"]["llm_calls"], 1)
            self.assertEqual(manifest["summary"]["failed_events"], 0)

            lines = events_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            events = [json.loads(line) for line in lines]
            self.assertEqual(events[0]["run_id"], "obs-run")
            self.assertEqual(events[1]["kind"], "llm")

    def test_write_observability_artifact_paths_live_under_artifacts(self):
        trace = RunTrace("obs-run-2")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = trace.write_observability_artifacts(root)
            self.assertEqual(Path(paths["manifest"]).parent, (root / "artifacts").resolve())


if __name__ == "__main__":
    unittest.main()