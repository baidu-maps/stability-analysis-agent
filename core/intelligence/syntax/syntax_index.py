"""Incremental Tree-sitter syntax extraction with a safe fallback."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.services.repo_scan_limits import MAX_INDEX_FILES, collapse_nested_roots

try:
    from tree_sitter_languages import get_parser as _get_parser
except Exception:
    _get_parser = None

_SCHEMA_VERSION = 1


def _git_commit(root: str) -> str:
    """Return HEAD for one root, or empty when the root is not a git checkout."""
    try:
        proc = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    value = proc.stdout.strip()
    return value if proc.returncode == 0 else ""


class SyntaxIndex:
    """Extract functions, classes, structs and variable declarations."""

    _EXT_LANG = {".c": "c", ".h": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".m": "objc", ".mm": "objc", ".java": "java", ".kt": "kotlin", ".swift": "swift", ".py": "python"}
    _EXCLUDE_DIRS = frozenset({".git", ".svn", ".hg", ".idea", ".vscode", "build", "builds", "out", "output", "bin", "obj", "node_modules", "third_party", "third-party", "vendor", "external", "generated"})
    _KINDS = frozenset({
        "function_definition",
        "method_definition",
        "class_declaration",
        "class_specifier",
        "struct_declaration",
        "struct_specifier",
        "enum_declaration",
        "variable_declarator",
        "field_declaration",
    })
    _NAME_NODES = frozenset({"identifier", "type_identifier", "field_identifier", "constant", "property_identifier", "name"})
    _KIND_ALIASES = {
        "function": ("function_definition", "method_definition"),
        "method": ("method_definition", "function_definition"),
        "class": ("class_declaration", "class_specifier"),
        "struct": ("struct_declaration", "struct_specifier"),
        "enum": ("enum_declaration",),
        "variable": ("variable_declarator", "field_declaration"),
        "field": ("field_declaration", "variable_declarator"),
    }

    def __init__(
        self,
        code_roots: Iterable[str],
        *,
        max_files: int = MAX_INDEX_FILES,
        cache_dir: Optional[str] = None,
        persist: bool = True,
    ) -> None:
        self.code_roots = collapse_nested_roots([str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()])
        self.max_files = max(1, int(max_files))
        self.persist = bool(persist)
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._revision = ""
        self._cache_path: Optional[Path] = None
        if self.persist and self.code_roots:
            base = cache_dir or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
            digest = self._cache_digest()
            self._cache_path = Path(base) / "stability-analysis-agent" / "syntax-index" / f"{digest}-v{_SCHEMA_VERSION}.json"
            self._load()

    def _cache_digest(self) -> str:
        """Partition by submodule-aware repo fingerprint when possible, else roots."""
        try:
            from core.services.repo_fingerprint import repo_fingerprint

            fp = repo_fingerprint(self.code_roots)
            if fp:
                return fp[:16]
        except Exception:  # noqa: BLE001
            pass
        return hashlib.sha256("|".join(self.code_roots).encode("utf-8")).hexdigest()[:16]

    def _revision_key(self) -> str:
        # Submodule-aware fingerprint so a submodule bump (e.g. engine-vi) with an
        # unchanged parent HEAD still invalidates the cache. Falls back to the
        # first root's commit, then "no-git".
        try:
            from core.services.repo_fingerprint import repo_fingerprint

            fingerprint = repo_fingerprint(self.code_roots)
            if fingerprint:
                return fingerprint
        except Exception:  # noqa: BLE001 - fall back to commit-only key
            pass
        for root in self.code_roots:
            commit = _git_commit(root)
            if commit:
                return commit
        return "no-git"

    def _load(self) -> None:
        """Load a persisted cache; any problem falls back to a cold cache."""
        if self._cache_path is None or not self._cache_path.is_file():
            return
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict) or int(payload.get("schema_version") or 0) != _SCHEMA_VERSION:
            return
        revision = str(payload.get("revision") or "")
        if revision != self._revision_key():
            return
        files = payload.get("files")
        if not isinstance(files, dict):
            return
        loaded = {str(key): value for key, value in files.items() if isinstance(value, dict)}
        self._cache = loaded
        self._revision = revision

    def _save(self) -> None:
        if self._cache_path is None:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema_version": _SCHEMA_VERSION, "revision": self._revision, "files": self._cache}
            self._cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            return

    def update(self) -> Dict[str, Any]:
        """Re-parse changed files, drop deleted ones and persist the result."""
        updated = 0
        loaded = len(self._cache)
        self._revision = self._revision_key()
        seen = set()
        for path in self._iter_files():
            seen.add(path)
            stamp = self._stamp(path)
            old = self._cache.get(path)
            if old and old.get("stamp") == stamp:
                continue
            parsed = self._parse(path, stamp)
            if parsed:
                self._cache[path] = parsed
                updated += 1
        removed = [path for path in self._cache if path not in seen]
        for path in removed:
            self._cache.pop(path, None)
        self._save()
        return {
            "updated_files": updated,
            "removed_files": len(removed),
            "cached_files": len(self._cache),
            "loaded_from_disk": loaded,
            "persisted": self._cache_path is not None,
            "revision": self._revision,
            "tree_sitter": _get_parser is not None,
            "languages": sorted(self.available_languages()),
        }

    def extract(self, symbol: str, *, kind: str = "", file_path: str = "") -> Dict[str, Any]:
        """Query cached structures, parsing on demand when the cache is cold."""
        rows = self._query(symbol, kind=kind, file_path=file_path)
        if not rows and not self._cache:
            self.update()
            rows = self._query(symbol, kind=kind, file_path=file_path)
        return {"available": bool(rows), "provider": "tree-sitter" if _get_parser else "fallback", "items": rows[: self.max_files]}

    def _query(self, symbol: str, *, kind: str = "", file_path: str = "") -> List[Dict[str, Any]]:
        needle = str(symbol or "").strip()
        wanted = self._KIND_ALIASES.get(str(kind or "").strip().lower(), (str(kind or "").strip().lower(),))
        wanted = tuple(item for item in wanted if item)
        target = str(Path(file_path).expanduser().resolve()) if file_path else ""
        rows: List[Dict[str, Any]] = []
        for path, parsed in self._cache.items():
            if target and path != target:
                continue
            for item in parsed.get("items", []):
                if needle and needle not in str(item.get("name", "")):
                    continue
                if wanted and str(item.get("kind", "")).lower() not in wanted:
                    continue
                rows.append({"file": path, **item})
        return rows

    def _iter_files(self) -> List[str]:
        paths: List[str] = []
        for root in self.code_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [name for name in dirnames if name not in self._EXCLUDE_DIRS and not name.startswith(".")]
                for name in filenames:
                    if Path(name).suffix.lower() not in self._EXT_LANG:
                        continue
                    paths.append(str(Path(dirpath, name).resolve()))
                    if len(paths) >= self.max_files:
                        return paths
        return paths

    @staticmethod
    def available_languages() -> List[str]:
        """Report which Tree-sitter grammars can actually be loaded."""
        if _get_parser is None:
            return []
        available = []
        for language in sorted(set(SyntaxIndex._EXT_LANG.values())):
            try:
                _get_parser(language)
            except Exception:
                continue
            available.append(language)
        return available

    def _parse(self, path: str, stamp: str) -> Optional[Dict[str, Any]]:
        try:
            raw = Path(path).read_bytes()
        except OSError:
            return None
        text = raw.decode("utf-8", errors="ignore")
        if _get_parser is None:
            return {"stamp": stamp, "items": self._fallback_items(text), "backend": "fallback"}
        try:
            parser = _get_parser(self._EXT_LANG[Path(path).suffix.lower()])
            tree = parser.parse(raw)
        except Exception:
            return {"stamp": stamp, "items": self._fallback_items(text), "backend": "fallback"}
        items = []
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            kind = str(node.type)
            if kind not in self._KINDS:
                stack.extend(reversed(node.children))
                continue
            name = self._node_name(node, text)
            if name and "function" in kind and "::" not in name:
                name = self._qualified_name(node, text) or name
            if name:
                row = {"name": name, "kind": kind, "line": node.start_point[0] + 1}
                bases = self._base_names(node, text)
                if bases:
                    row["bases"] = bases
                members = self._member_names(node, text)
                if members:
                    row["members"] = members
                owner = self._owner_name(name)
                if owner:
                    row["owner"] = owner
                items.append(row)
            stack.extend(reversed(node.children))
        return {"stamp": stamp, "items": items, "backend": "tree-sitter"}

    @classmethod
    def _qualified_name(cls, node: Any, text: str) -> str:
        """Return a ``Class::method`` name when the declarator is qualified."""
        stack = list(node.children)
        while stack:
            current = stack.pop(0)
            if current.type == "qualified_identifier":
                value = cls._text(current, text)
                if "::" in value:
                    return value
            stack = list(current.children) + stack
        return ""

    @classmethod
    def _member_names(cls, node: Any, text: str) -> List[str]:
        """Read field names declared directly in a class/struct body."""
        if str(node.type) not in {"class_specifier", "struct_specifier", "class_declaration", "struct_declaration"}:
            return []
        names: List[str] = []
        stack = list(node.children)
        while stack:
            current = stack.pop(0)
            if current.type == "field_declaration_list":
                stack = list(current.children) + stack
                continue
            if current.type == "field_declaration":
                inner = list(current.children)
                while inner:
                    child = inner.pop(0)
                    if child.type in cls._NAME_NODES:
                        value = cls._text(child, text)
                        if value and value not in names:
                            names.append(value)
            stack.extend(current.children)
        return names

    @staticmethod
    def _owner_name(name: str) -> str:
        """Return the class scope of a qualified member name, when present."""
        if "::" not in name:
            return ""
        owner = name.rsplit("::", 1)[0].strip()
        return "" if owner.startswith("~") else owner

    @classmethod
    def _base_names(cls, node: Any, text: str) -> List[str]:
        """Read base classes from a class/struct specifier, when present."""
        if str(node.type) not in {"class_specifier", "struct_specifier", "class_declaration", "struct_declaration"}:
            return []
        stack = list(node.children)
        names: List[str] = []
        while stack:
            current = stack.pop(0)
            if current.type in {"base_class_clause", "superclass"}:
                inner = list(current.children)
                while inner:
                    child = inner.pop(0)
                    if child.type in cls._NAME_NODES:
                        value = cls._text(child, text)
                        if value and value not in names:
                            names.append(value)
                    if child.type in {"qualified_identifier", "template_type", "type_identifier"}:
                        inner = list(child.children) + inner
            stack.extend(current.children)
        return names

    @classmethod
    def _node_name(cls, node: Any, text: str) -> str:
        """Read a definition name; older bindings do not expose field names."""
        child = node.child_by_field_name("name")
        if child:
            return cls._text(child, text)
        stack = list(node.children)
        while stack:
            current = stack.pop(0)
            if current.type in cls._NAME_NODES:
                return cls._text(current, text)
            if current.type in {"function_declarator", "pointer_declarator", "reference_declarator", "qualified_identifier"}:
                stack = list(current.children) + stack
        return ""

    @staticmethod
    def _text(node: Any, text: str) -> str:
        return text[node.start_byte:node.end_byte]

    @staticmethod
    def _fallback_items(text: str) -> List[Dict[str, Any]]:
        import re
        items = []
        pats = [(r"\b(?:class|struct)\s+([A-Za-z_]\w*)", "class/struct"), (r"\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*\{", "function"), (r"\b(?:int|float|double|bool|auto|[A-Za-z_]\w*)\s+([A-Za-z_]\w*)\s*(?:=|;)", "variable")]
        for pat, kind in pats:
            for match in re.finditer(pat, text):
                items.append({"name": match.group(1), "kind": kind, "line": text.count("\n", 0, match.start()) + 1})
        return items

    @staticmethod
    def _stamp(path: str) -> str:
        stat = os.stat(path)
        return f"{stat.st_mtime_ns}:{stat.st_size}"


_INDEX_BY_ROOTS: Dict[Tuple[str, ...], SyntaxIndex] = {}
_INDEX_LOCK = threading.Lock()


def get_syntax_index_for_roots(code_roots: Iterable[str]) -> SyntaxIndex:
    """Share one syntax index per root set so the parse cache survives calls."""
    key = tuple(collapse_nested_roots([str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]))
    if not key:
        return SyntaxIndex([])
    with _INDEX_LOCK:
        cached = _INDEX_BY_ROOTS.get(key)
        if cached is not None:
            return cached
        index = SyntaxIndex(list(key))
        _INDEX_BY_ROOTS[key] = index
        return index