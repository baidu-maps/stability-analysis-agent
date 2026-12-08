"""Tests for anchor-local upward symbol search."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence.scope.anchor_local_search import anchor_local_search


class AnchorLocalSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # module dir /root/mod with the anchor file and a sibling holding the symbol.
        (self.root / "mod").mkdir()
        anchor = self.root / "mod" / "anchor.cpp"
        anchor.write_text("int use() { return target_fn(); }\n", encoding="utf-8")
        (self.root / "mod" / "impl.cpp").write_text(
            "int target_fn() { return 7; }\n", encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_rg(self, pattern, dirs, max_matches=30, **kwargs):
        import re
        rx = re.compile(pattern)
        rows = []
        for d in dirs:
            for f in ([Path(d)] if Path(d).is_file() else Path(d).glob("*.cpp")):
                for i, line in enumerate(f.read_text().splitlines(), 1):
                    if rx.search(line):
                        rows.append((str(f), i, line))
        return rows[:max_matches]

    def test_finds_symbol_in_anchor_dir(self) -> None:
        hits = anchor_local_search(
            "target_fn",
            anchors=[str(self.root / "mod" / "anchor.cpp")],
            code_roots=[str(self.root)],
            rg_lines_fn=self._fake_rg,
            max_depth=2,
        )
        self.assertTrue(hits)
        self.assertTrue(any("impl.cpp" in h["file"] for h in hits))

    def test_empty_symbol_returns_empty(self) -> None:
        self.assertEqual(
            anchor_local_search("", anchors=[], code_roots=[str(self.root)],
                                rg_lines_fn=self._fake_rg),
            [],
        )


if __name__ == "__main__":
    unittest.main()