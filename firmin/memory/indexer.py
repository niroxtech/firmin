"""Indexation sémantique facultative des souvenirs via un modèle d'embedding Ollama local."""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)


class MemoryIndexer:
    def __init__(self, store, ollama, models):
        self.store = store
        self.ollama = ollama
        self.models = models
        self._disabled_reason = ""

    def _model(self) -> str | None:
        name = self.models.resolve("embed")
        return name if self.models.is_installed(name) else None

    def embed(self, text: str) -> list[float] | None:
        model = self._model()
        if not model:
            return None
        try:
            vecs = self.ollama.embed(model, [text])
            return vecs[0] if vecs else None
        except Exception as e:
            if not self._disabled_reason:
                log.warning("Embeddings indisponibles : %s", e)
            self._disabled_reason = str(e)
            return None

    def index(self, memory_id: int) -> bool:
        m = self.store.get_memory(memory_id)
        if not m:
            return False
        vec = self.embed(m["content"])
        if vec:
            self.store.set_embedding(memory_id, vec)
            return True
        return False

    def index_async(self, memory_id: int) -> None:
        threading.Thread(target=self.index, args=(memory_id,), daemon=True).start()

    def reindex_missing(self) -> int:
        rows = self.store.db.query("SELECT id FROM memories WHERE embedding IS NULL AND status!='obsolete'")
        return sum(1 for r in rows if self.index(r["id"]))

    def search(self, query: str, project_id: int | None, limit: int = 8) -> list[dict]:
        return self.store.search_memories(query, project_id=project_id, limit=limit,
                                          query_embedding=self.embed(query))
