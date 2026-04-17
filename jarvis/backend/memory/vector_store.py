"""
Generic vector store wrapper around a ChromaDB collection.
Used by all memory agents for semantic search.
"""

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from .chromadb_client import get_or_create_collection

logger = logging.getLogger(__name__)


class VectorStore:
    """
    Async wrapper around a ChromaDB collection.
    Supports add, search, and delete operations.
    Uses simple hashing for embeddings when sentence-transformers unavailable.
    """

    def __init__(self, collection_name: str, metadata: dict = None):
        self._name = collection_name
        self._meta = metadata or {}
        self._collection = None

    def _ensure_collection(self):
        if self._collection is None:
            self._collection = get_or_create_collection(self._name, self._meta)
        return self._collection

    async def add(
        self,
        text: str,
        metadata: Dict[str, Any] = None,
        doc_id: Optional[str] = None
    ) -> Optional[str]:
        """Add a document to the store. Returns the document ID."""
        if not text or not text.strip():
            return None

        doc_id = doc_id or str(uuid.uuid4())
        meta = {
            "timestamp": time.time(),
            "text_preview": text[:100],
            **(metadata or {})
        }
        # Stringify all metadata values (ChromaDB requirement)
        meta = {k: str(v) for k, v in meta.items()}

        loop = asyncio.get_event_loop()
        try:
            collection = self._ensure_collection()
            if collection is None:
                return None

            await loop.run_in_executor(
                None,
                lambda: collection.add(
                    documents=[text],
                    metadatas=[meta],
                    ids=[doc_id]
                )
            )
            return doc_id
        except Exception as e:
            logger.error(f"VectorStore.add error ({self._name}): {e}")
            return None

    async def search(
        self,
        query: str,
        n_results: int = 5,
        where: Dict[str, Any] = None
    ) -> List[Dict[str, Any]]:
        """
        Semantic search for similar documents.
        Returns list of {text, metadata, distance} dicts.
        """
        if not query:
            return []

        loop = asyncio.get_event_loop()
        try:
            collection = self._ensure_collection()
            if collection is None:
                return []

            kwargs = {
                "query_texts": [query],
                "n_results": min(n_results, max(1, self._count_sync()))
            }
            if where:
                kwargs["where"] = where

            results = await loop.run_in_executor(
                None,
                lambda: collection.query(**kwargs)
            )

            output = []
            docs = results.get("documents", [[]])[0]
            metas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]

            for doc, meta, dist in zip(docs, metas, distances):
                output.append({
                    "text": doc,
                    "metadata": meta,
                    "distance": dist,
                    "relevance": max(0.0, 1.0 - dist)
                })
            return output

        except Exception as e:
            logger.error(f"VectorStore.search error ({self._name}): {e}")
            return []

    async def delete(self, doc_id: str) -> bool:
        """Delete a document by ID."""
        loop = asyncio.get_event_loop()
        try:
            collection = self._ensure_collection()
            if collection is None:
                return False
            await loop.run_in_executor(
                None,
                lambda: collection.delete(ids=[doc_id])
            )
            return True
        except Exception as e:
            logger.error(f"VectorStore.delete error ({self._name}): {e}")
            return False

    def _count_sync(self) -> int:
        """Synchronous count - used internally."""
        try:
            collection = self._ensure_collection()
            if collection is None:
                return 0
            return collection.count()
        except Exception:
            return 0

    async def count(self) -> int:
        """Return number of documents in the store."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._count_sync)
