#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI 把本次运行路径写入执行器沙箱边界。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class RunPolicyRootsTest(unittest.TestCase):
    def test_fills_empty_policy_from_this_run(self) -> None:
        from cli.main import _ensure_run_policy_roots
        from core.orchestration.config import SystemConfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code = root / "src"
            library = root / "lib"
            report = root / "reports" / "run"
            log = root / "logs" / "a.crash"
            config = SystemConfig()
            _ensure_run_policy_roots(
                config,
                code_roots=[str(code)],
                library_dir=str(library),
                crash_log_path=str(log),
                report_dir=report,
            )
        roots = config.metadata["policy"]["allowed_roots"]
        self.assertIn(str(code.resolve()), roots)
        self.assertIn(str(library.resolve()), roots)
        self.assertIn(str(log.resolve().parent), roots)
        self.assertIn(str(report.resolve()), roots)
        self.assertIn(str(Path.home() / ".cache" / "stability-analysis-agent"), roots)

    def test_keeps_explicit_config_roots(self) -> None:
        from cli.main import _ensure_run_policy_roots
        from core.orchestration.config import SystemConfig

        config = SystemConfig(metadata={"policy": {"allowed_roots": ["/keep"]}})
        _ensure_run_policy_roots(config, code_roots=["/tmp/src"], report_dir=Path("/tmp/report"))
        self.assertEqual(config.metadata["policy"]["allowed_roots"], ["/keep"])


if __name__ == "__main__":
    unittest.main()
