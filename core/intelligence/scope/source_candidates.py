"""Bounded filename discovery and include-neighbour candidates for fast requests."""
from pathlib import Path
import re
import subprocess
from typing import Dict, List


class SourceCandidates:
    """Cache filenames only; never build a whole-repository symbol index."""

    def __init__(self, roots):
        self.roots = [Path(r).resolve() for r in roots]
        self.by_name: Dict[str, List[str]] = {}
        self.loaded = False
        self.status = 'not_loaded'

    def _load(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            result = subprocess.run(
                ['rg', '--files', '--glob', '*.{c,cc,cpp,cxx,h,hpp,hxx,m,mm}',
                 '--glob', '!{.git,node_modules,build,out,third_party,vendor}/**',
                 '--', *map(str, self.roots)],
                capture_output=True, text=True, timeout=3, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            self.status = 'unavailable_or_timeout'
            return
        if result.returncode not in (0, 1):
            self.status = 'unavailable_or_timeout'
            return
        paths = result.stdout.splitlines()
        self.status = 'file_limit' if len(paths) > 20000 else 'complete'
        for item in paths[:20000]:
            path = Path(item).resolve()
            if any(root in path.parents for root in self.roots):
                self.by_name.setdefault(path.name, []).append(str(path))

    def related(self, symbol, anchors):
        self._load()
        found = []
        seen = set()

        def add(path):
            if path not in seen and len(found) < 100:
                seen.add(path)
                found.append(path)

        # Exact owner/header names are stronger than directory proximity.
        owner = symbol.split('::')[0]
        for ext in ('.h', '.hpp', '.cpp', '.cc'):
            for path in self.by_name.get(owner + ext, []):
                add(path)
        for path in anchors[:30]:
            add(path)
        # Two include hops, plus matching implementation files. No directory walk.
        frontier = list(found)
        for _ in range(2):
            next_frontier = []
            for item in frontier:
                path = Path(item)
                try:
                    if path.stat().st_size > 1024 * 1024:
                        continue
                    source = path.read_text(encoding='utf-8', errors='ignore')
                except OSError:
                    continue
                names = [Path(n).name for n in re.findall(r'^\s*#\s*include\s*["<]([^">]+)[">]', source, re.M)]
                names += [path.stem + ext for ext in ('.h', '.hpp', '.cpp', '.cc')]
                for name in names:
                    for candidate in self.by_name.get(name, []):
                        if candidate not in seen and len(found) < 100:
                            add(candidate)
                            next_frontier.append(candidate)
            frontier = next_frontier
        return found
