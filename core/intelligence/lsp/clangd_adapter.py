"""clangd LSP transport: a real Language Server Protocol client.

Unlike ``LspNotConfiguredAdapter`` (a reserved stub), this adapter drives an
actual ``clangd`` subprocess over stdio using JSON-RPC:

- lifecycle: spawn -> ``initialize`` -> ``initialized`` -> ... -> ``shutdown``;
- document sync: ``textDocument/didOpen`` so the server sees file contents;
- queries: ``definition`` / ``references`` / ``hover`` (type info) / ``symbols``.

Every call is bounded by a timeout and degrades to a structured ``available:
False`` result instead of raising, so a missing or slow clangd never breaks the
analysis pipeline. The adapter is gated on clangd being installed and on a
compilation database being reachable (clangd needs it for precise results).
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.lsp.lsp_adapter import LspAdapter, LspServerSpec
from core.intelligence.repo.repository_scanner import find_compile_commands

_CLANGD_CANDIDATES = ("clangd", "clangd-18", "clangd-17", "clangd-16", "clangd-15")


def _find_clangd() -> Optional[str]:
    for name in _CLANGD_CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    return None


def _uri_to_path(uri: str) -> str:
    """Convert a ``file://`` URI to a local path (best effort, no netloc)."""
    from urllib.parse import unquote, urlparse

    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return uri
    return unquote(parsed.path)


def _path_to_uri(path: str) -> str:
    from urllib.parse import quote

    return "file://" + quote(str(Path(path).expanduser().resolve()))


class ClangdLspAdapter(LspAdapter):
    """Drive a real clangd process to answer LSP queries."""

    def __init__(
        self,
        code_roots: Iterable[str],
        *,
        clangd_path: Optional[str] = None,
        timeout_sec: float = 20.0,
        startup_timeout_sec: float = 30.0,
        warmup_sec: float = 5.0,
        query_retries: int = 2,
    ) -> None:
        self.code_roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
        # ``None`` means auto-detect; an explicit string (including "") is honoured
        # so callers/tests can force clangd off.
        self._clangd_path = _find_clangd() if clangd_path is None else (clangd_path or None)
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.startup_timeout_sec = max(1.0, float(startup_timeout_sec))
        self.warmup_sec = max(0.0, float(warmup_sec))
        self.query_retries = max(0, int(query_retries))
        self._warmed = False
        self._anchor_file = ""
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()
        self._next_id = 0
        self._opened: set[str] = set()
        self._initialized = False
        self._inbox: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self._reader: Optional[threading.Thread] = None

    # -- capability probing -------------------------------------------------
    def set_anchor(self, file_path: str) -> None:
        """Set the crash anchor file so warm-up targets it (accuracy/speed balance)."""
        if file_path and not self._warmed:
            self._anchor_file = str(file_path)

    def capabilities(self) -> Dict[str, Any]:
        if not self._clangd_path:
            reason = "clangd is not installed"
        elif not find_compile_commands(self.code_roots):
            reason = "compile_commands.json is not available"
        else:
            reason = ""
        return {
            "available": not reason,
            "provider": "clangd",
            "clangd": self._clangd_path or "",
            "compile_commands": find_compile_commands(self.code_roots),
            "reason": reason,
        }

    # -- public query surface ----------------------------------------------
    def definition(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return self._query("definition", symbol, **options)

    def references(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return self._query("references", symbol, **options)

    def type_info(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return self._query("hover", symbol, **options)

    def symbols(self, **options: Any) -> Dict[str, Any]:
        status = self.capabilities()
        if not status.get("available"):
            return {"available": False, **status}
        file_path = str(options.get("file_path") or "")
        if not file_path:
            return {"available": False, **status, "reason": "file_path is required for symbols"}
        locations = self._request_document_symbols(file_path)
        return {"available": True, "provider": "clangd", "symbols": locations, **status}

    # -- lifecycle ----------------------------------------------------------
    def _ensure_started(self) -> Optional[Dict[str, Any]]:
        status = self.capabilities()
        if not status.get("available"):
            return status
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                if not self._spawn():
                    return {**status, "reason": "failed to start clangd"}
            if not self._initialized:
                if not self._handshake():
                    return {**status, "reason": "clangd initialize handshake failed"}
                self._warmup()
        return None

    def _spawn(self) -> bool:
        try:
            self._proc = subprocess.Popen(
                [str(self._clangd_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._proc = None
            return False
        self._inbox = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        return True

    def _read_loop(self) -> None:
        """Continuously parse framed messages off stdout into the inbox."""
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while True:
            length = 0
            while True:
                line = proc.stdout.readline()
                if not line:
                    self._inbox.put(None)
                    return
                text = line.decode("ascii", errors="ignore").strip()
                if not text:
                    break
                if text.lower().startswith("content-length:"):
                    try:
                        length = int(text.split(":", 1)[1].strip())
                    except ValueError:
                        length = 0
            if length <= 0:
                continue
            body = proc.stdout.read(length)
            try:
                self._inbox.put(json.loads(body.decode("utf-8")))
            except ValueError:
                continue

    def _handshake(self) -> bool:
        root = self.code_roots[0] if self.code_roots else os.getcwd()
        init = self._send({
            "processId": os.getpid(),
            "rootUri": _path_to_uri(root),
            "capabilities": {"textDocument": {"references": {}, "definition": {}, "hover": {}}},
        })
        if init is None:
            return False
        self._notify("initialized", {})
        self._initialized = True
        return True

    def _warmup(self) -> None:
        """Prime clangd's index so the first real query is not empty.

        clangd builds its background index asynchronously; issuing a
        ``workspace/symbol`` request nudges it and we wait up to ``warmup_sec``
        for a non-empty answer. Best-effort: failures leave ``_warmed`` False and
        the query path falls back to bounded retries.
        """
        if self._warmed or self.warmup_sec <= 0:
            return
        import time

        # Anchor-file warm-up: open the crash file and poll its symbols so the
        # first real query on that file is not empty. Falls back to a global
        # workspace/symbol poll when no anchor file is known.
        anchor = str(getattr(self, "_anchor_file", "") or "")
        deadline = time.monotonic() + self.warmup_sec
        if anchor and self._did_open(anchor):
            while time.monotonic() < deadline:
                response = self._send({"textDocument": {"uri": _path_to_uri(anchor)}},
                                      method="textDocument/documentSymbol")
                if response is not None and response.get("result"):
                    self._warmed = True
                    return
        while time.monotonic() < deadline:
            response = self._send({"query": ""}, method="workspace/symbol")
            if response is not None and response.get("result"):
                self._warmed = True
                return
        self._warmed = True  # give up waiting; retries will handle residual lag

    # -- JSON-RPC framing ---------------------------------------------------
    def _write(self, payload: Dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        body = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        self._proc.stdin.write(header + body)
        self._proc.stdin.flush()

    def _read(self) -> Optional[Dict[str, Any]]:
        """Pull one message off the reader inbox (blocking, no timeout)."""
        return self._inbox.get()

    def _send(self, params: Dict[str, Any], method: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            self._write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        return self._await(req_id)

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        with self._lock:
            self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _await(self, req_id: int) -> Optional[Dict[str, Any]]:
        """Wait for the response with our id, bounded by ``timeout_sec``."""
        import time

        deadline = time.monotonic() + self.timeout_sec
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                message = self._inbox.get(timeout=remaining)
            except queue.Empty:
                return None
            if message is None:  # reader hit EOF
                return None
            if message.get("id") == req_id:
                return message
            # ignore notifications / server requests without our id
        return None

    def close(self) -> None:
        with self._lock:
            if self._proc is None:
                return
            try:
                if self._initialized:
                    self._write({"jsonrpc": "2.0", "id": self._next_id + 1, "method": "shutdown", "params": None})
                self._proc.stdin and self._proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._proc = None
            self._initialized = False
            self._opened.clear()

    # -- document sync + queries -------------------------------------------
    def _did_open(self, file_path: str) -> bool:
        resolved = str(Path(file_path).expanduser().resolve())
        if resolved in self._opened:
            return True
        if not Path(resolved).is_file():
            return False
        try:
            text = Path(resolved).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False
        language = "cpp" if Path(resolved).suffix.lower() in {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hxx"} else "c"
        self._notify("textDocument/didOpen", {
            "textDocument": {
                "uri": _path_to_uri(resolved), "languageId": language,
                "version": 1, "text": text,
            },
        })
        self._opened.add(resolved)
        return True

    def _query(self, method: str, symbol: str, **options: Any) -> Dict[str, Any]:
        status = self._ensure_started()
        if status is not None:
            return {"available": False, "symbol": symbol, **status}
        file_path = str(options.get("file_path") or self._file_for_symbol(symbol))
        if not file_path or not self._did_open(file_path):
            return {"available": False, "symbol": symbol, **self.capabilities(),
                    "reason": "no file could be opened for symbol"}
        line = max(0, int(options.get("line") or 0))
        pos = {"line": line, "character": max(0, int(options.get("character") or 0))}
        uri = _path_to_uri(file_path)
        if method == "references":
            params = {"textDocument": {"uri": uri}, "position": pos,
                      "context": {"includeDeclaration": True}}
        else:
            params = {"textDocument": {"uri": uri}, "position": pos}
        # Retry a bounded number of times: clangd may still be indexing the file
        # right after didOpen, so the first response can legitimately be empty.
        attempts = self.query_retries + 1
        last: Optional[Dict[str, Any]] = None
        for _ in range(attempts):
            response = self._send(params, method=f"textDocument/{method}")
            if response is None or "result" not in response:
                last = {"available": False, "symbol": symbol, **self.capabilities(),
                        "reason": "empty response from clangd"}
                continue
            result = self._normalize(method, response.get("result"))
            if result:
                return {
                    "available": True, "provider": "clangd", "symbol": symbol,
                    "method": method, "result": result, **self.capabilities(),
                }
            last = {"available": True, "provider": "clangd", "symbol": symbol,
                    "method": method, "result": result, **self.capabilities()}
        # Exhausted retries: return the last (possibly empty) structured result.
        return last or {"available": False, "symbol": symbol, **self.capabilities(),
                        "reason": "no response from clangd"}

    def _request_document_symbols(self, file_path: str) -> List[Dict[str, Any]]:
        if self._ensure_started() is not None:
            return []
        if not self._did_open(file_path):
            return []
        response = self._send({"textDocument": {"uri": _path_to_uri(file_path)}},
                              method="textDocument/documentSymbol")
        if response is None:
            return []
        return self._normalize("symbols", response.get("result"))

    @staticmethod
    def _normalize(method: str, result: Any) -> Any:
        """Flatten LSP Location/Location[] into simple path/line rows."""
        if method == "hover":
            return result
        locations = result if isinstance(result, list) else [result] if result else []
        rows: List[Dict[str, Any]] = []
        for item in locations:
            if not isinstance(item, dict):
                continue
            uri = (item.get("uri") or item.get("targetUri") or "")
            span = item.get("range") or item.get("targetSelectionRange") or {}
            start = span.get("start") if isinstance(span, dict) else {}
            rows.append({
                "path": _uri_to_path(uri) if uri else "",
                "line": int(start.get("line", 0)) + 1 if isinstance(start, dict) else 0,
            })
        return rows

    def _file_for_symbol(self, symbol: str) -> str:
        """Best-effort: locate a file whose name contains the symbol."""
        text = str(symbol or "").strip()
        if not text:
            return ""
        for root in self.code_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in {".git", "build", "out", "node_modules"}]
                for name in filenames:
                    if text in name:
                        return str(Path(dirpath, name).resolve())
        return ""


def default_clangd_spec() -> LspServerSpec:
    """Describe the clangd server for capability reporting/registration."""
    return LspServerSpec(language="c", command=[_find_clangd() or "clangd"], root_markers=["compile_commands.json"])