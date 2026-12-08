#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for RunTrace event-sourcing primitives.

The event log is the authoritative, gapless source for state recovery.  These
tests lock that a normal stream is consistent, that gaps/duplicates/cross-run
events are detected, and that replay-from-seq is correct.
"""

import tempfile
import unittest
from pathlib import Path

from core.orchestration.agent_runtime import AgentRuntime
from core.orchestration.runtime import RunTrace


class RunTraceEventSourcingTests(unittest.TestCase):
    def test_clean_stream_is_consistent(self) -> None:
        trace = RunTrace("es-run")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        trace.emit("llm.call", kind="llm", name="llm", status="success")
        result = trace.event_consistency()
        self.assertTrue(result["consistent"])
        self.assertEqual(result["issues"], [])

    def test_seq_gap_is_detected(self) -> None:
        trace = RunTrace("gap-run")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        # Manually break the seq continuity.
        trace.events.append({"seq": 5, "event_id": "evt_000005", "kind": "tool", "status": "success"})
        result = trace.event_consistency()
        self.assertFalse(result["consistent"])
        self.assertTrue(any("gap" in issue for issue in result["issues"]))

    def test_duplicate_event_id_is_detected(self) -> None:
        trace = RunTrace("dup-run")
        trace.events.append({"seq": 1, "event_id": "evt_000001", "kind": "tool", "status": "success"})
        trace.events.append({"seq": 2, "event_id": "evt_000001", "kind": "tool", "status": "success"})
        result = trace.event_consistency()
        self.assertFalse(result["consistent"])
        self.assertTrue(any("duplicate" in issue for issue in result["issues"]))

    def test_cross_run_event_is_detected(self) -> None:
        trace = RunTrace("this-run")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        trace.events[-1]["run_id"] = "other-run"
        result = trace.event_consistency()
        self.assertFalse(result["consistent"])
        self.assertTrue(any("cross-run" in issue for issue in result["issues"]))

    def test_replay_from_seq_returns_remaining_events_in_order(self) -> None:
        trace = RunTrace("replay-run")
        for i in range(5):
            trace.emit("tool.success", kind="tool", name=f"t{i}", status="success")
        replayed = trace.replay_events(from_seq=3)
        self.assertEqual([e["seq"] for e in replayed], [3, 4, 5])

    def test_replay_from_one_returns_all(self) -> None:
        trace = RunTrace("replay-all")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        trace.emit("tool.success", kind="tool", name="b", status="success")
        self.assertEqual(len(trace.replay_events(from_seq=1)), 2)

    def test_manifest_records_consistency(self) -> None:
        trace = RunTrace("manifest-consistency")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        with tempfile.TemporaryDirectory() as tmp:
            paths = trace.write_observability_artifacts(Path(tmp))
            import json

            manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
            self.assertTrue("consistent" in manifest)
            self.assertTrue(manifest["consistent"])

    def test_restore_from_report_loads_event_recovery_from_events_stream(self) -> None:
        trace = RunTrace("recover-run")
        trace.emit("tool.success", kind="tool", name="a", status="success")
        trace.emit("llm.call", kind="llm", name="llm", status="success")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace.write_observability_artifacts(root)
            (root / "00_run_summary.json").write_text(
                '{"runtime_state": {"stage": "analyze", "status": "completed", "checkpoints": []}}',
                encoding="utf-8",
            )
            restored = AgentRuntime.restore_from_report(root)
            recovery = restored.get("event_recovery")
            self.assertIsNotNone(recovery)
            self.assertTrue(recovery["consistent"])
            self.assertEqual(len(recovery["events"]), 2)
            self.assertEqual(recovery["last_event_seq"], 2)

    def test_restore_from_report_detects_gapped_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Deliberately break seq continuity in the events stream.
            import json

            (root / "artifacts").mkdir(parents=True, exist_ok=True)
            events = [
                {"seq": 1, "event_id": "evt_000001", "kind": "tool", "status": "success"},
                {"seq": 5, "event_id": "evt_000005", "kind": "tool", "status": "success"},
            ]
            (root / "artifacts" / "run_events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events), encoding="utf-8"
            )
            (root / "00_run_summary.json").write_text(
                '{"runtime_state": {"stage": "analyze", "status": "completed", "checkpoints": []}}',
                encoding="utf-8",
            )
            restored = AgentRuntime.restore_from_report(root)
            recovery = restored.get("event_recovery")
            self.assertIsNotNone(recovery)
            self.assertFalse(recovery["consistent"])
            self.assertTrue(any("gap" in issue for issue in recovery["consistency_issues"]))


if __name__ == "__main__":
    unittest.main()