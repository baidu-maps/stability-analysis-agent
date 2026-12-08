"""Resolve local/build-machine source paths without indexing or walking a tree."""
from pathlib import Path
from typing import Iterable, Optional


def local_source_path(value: str, roots: Iterable[str]) -> Optional[str]:
    if not value:
        return None
    bases = [Path(root).expanduser().resolve() for root in roots]
    path = Path(value.replace('\\', '/')).expanduser()
    candidates = [path] if path.is_absolute() else [base / path for base in bases]
    # A build path can include a different checkout prefix. Require a directory
    # suffix, never guess from a basename that could identify unrelated source.
    parts = path.parts
    for index in range(max(0, len(parts) - 20), len(parts) - 1):
        suffix = Path(*parts[index:])
        if not suffix.is_absolute():
            candidates.extend(base / suffix for base in bases)
    for candidate in candidates:
        resolved = candidate.resolve()
        if any(resolved == base or base in resolved.parents for base in bases) and resolved.is_file():
            return str(resolved)
    return None
