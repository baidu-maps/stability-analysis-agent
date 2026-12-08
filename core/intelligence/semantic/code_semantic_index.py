"""Semantic code search over syntax chunks, with a lexical fallback.

The vector collection is intentionally separate from the crash knowledge RAG so
source retrieval never mixes with fault-mode memory.  When ChromaDB or an
embedding model is unavailable the index degrades to the lexical evidence index
and says so explicitly.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.semantic.code_chunker import build_chunks

COLLECTION_NAME = "code_semantics_v1"


def _load_chromadb() -> Optional[Any]:
    try:
        import chromadb
    except Exception:
        return None
    return chromadb


def _load_embedding_model() -> Optional[Any]:
    try:
        from sentence_transformers import SentenceTransformer
    except Exception:
        return None
    try:
        return SentenceTransformer("all-MiniLM-L6-v2")
    except Exception:
        return None


class CodeSemanticIndex:
    """Index syntax chunks for natural-language code retrieval."""

    def __init__(self, code_intelligence: Any, *, cache_dir: Optional[str] = None) -> None:
        self.code_intelligence = code_intelligence
        self.code_roots = list(code_intelligence.code_roots)
        base = cache_dir or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        self.persist_dir = str(Path(base) / "stability-analysis-agent" / "code-semantics")
        self._client = None
        self._collection = None
        self._model = None
        self._chunks: List[Dict[str, Any]] = []

    def capabilities(self) -> Dict[str, Any]:
        """Report whether real embeddings are available."""
        chroma = _load_chromadb()
        if chroma is None:
            return {"available": False, "provider": "lexical-fallback", "reason": "chromadb is not installed"}
        if self._model is None:
            self._model = _load_embedding_model()
        if self._model is None:
            return {"available": False, "provider": "lexical-fallback", "reason": "embedding model is unavailable"}
        return {"available": True, "provider": "chromadb", "collection": COLLECTION_NAME}

    def update(self) -> Dict[str, Any]:
        """Chunk changed files and upsert them into the code collection."""
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots

        syntax = get_syntax_index_for_roots(self.code_roots)
        syntax.update()
        self._chunks = build_chunks(syntax)
        status = self.capabilities()
        if not status["available"]:
            return {"chunks": len(self._chunks), "indexed": 0, **status}
        chroma = _load_chromadb()
        if self._client is None:
            self._client = chroma.PersistentClient(path=self.persist_dir)
            self._collection = self._client.get_or_create_collection(COLLECTION_NAME)
        for chunk in self._chunks:
            digest = hashlib.sha256(chunk["content"].encode("utf-8")).hexdigest()[:20]
            self._collection.upsert(
                embeddings=[self._model.encode(chunk["content"]).tolist()],
                documents=[chunk["content"]],
                metadatas=[{key: chunk[key] for key in ("file", "symbol", "kind", "line_start", "line_end")}],
                ids=[digest],
            )
        return {"chunks": len(self._chunks), "indexed": len(self._chunks), **status}

    def search(self, query: str, *, limit: int = 10) -> Dict[str, Any]:
        """Retrieve similar code, degrading to lexical evidence when needed."""
        status = self.capabilities()
        if not status["available"]:
            return self._lexical(query, limit=limit, reason=status.get("reason", ""))
        if self._collection is None:
            self.update()
        if self._collection is None:
            return self._lexical(query, limit=limit, reason="code collection is unavailable")
        rows = self._collection.query(query_embeddings=[self._model.encode(query).tolist()], n_results=max(1, int(limit)))
        metadatas = (rows.get("metadatas") or [[]])[0]
        documents = (rows.get("documents") or [[]])[0]
        items = []
        for meta, document in zip(metadatas, documents):
            items.append({"file": meta.get("file", ""), "symbol": meta.get("symbol", ""), "kind": meta.get("kind", ""), "line_start": meta.get("line_start", 0), "line_end": meta.get("line_end", 0), "content": document})
        return {"available": bool(items), "provider": "chromadb", "items": items, "degraded": False}

    def _lexical(self, query: str, *, limit: int, reason: str) -> Dict[str, Any]:
        from core.context.code_evidence_index import CodeEvidenceIndex

        index = CodeEvidenceIndex()
        index.update(self.code_roots)
        items = [item.to_dict() for item in index.search(query, limit=limit)]
        return {"available": bool(items), "provider": "lexical-fallback", "items": items, "degraded": True, "degradation_reason": reason}