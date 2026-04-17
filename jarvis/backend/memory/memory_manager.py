"""
Memory manager - unified access point for all memory types.
Coordinates working, episodic, semantic, project, and preference memories.
"""

import asyncio
import logging
import time
from collections import deque
from typing import Any, Dict, List, Optional

from .vector_store import VectorStore

logger = logging.getLogger(__name__)


class WorkingMemory:
    """
    Fast in-RAM ring buffer for last 30 minutes of activity.
    Max 500 items. Zero disk I/O.
    """

    def __init__(self, max_items: int = 500, window_minutes: int = 30):
        self._buffer: deque = deque(maxlen=max_items)
        self._window_seconds = window_minutes * 60

    def add(self, item: Dict[str, Any]) -> None:
        """Add an item to working memory."""
        item["timestamp"] = time.monotonic()
        self._buffer.append(item)

    def get_recent(self, n: int = 20) -> List[Dict[str, Any]]:
        """Get the n most recent items."""
        items = list(self._buffer)
        now = time.monotonic()
        # Filter by time window
        items = [i for i in items if now - i.get("timestamp", 0) < self._window_seconds]
        return items[-n:]

    def search(self, keyword: str, n: int = 10) -> List[Dict[str, Any]]:
        """Simple keyword search over working memory."""
        keyword = keyword.lower()
        matches = []
        for item in reversed(self._buffer):
            text = str(item.get("text", "") + str(item.get("content", ""))).lower()
            if keyword in text:
                matches.append(item)
            if len(matches) >= n:
                break
        return matches

    def clear(self) -> None:
        self._buffer.clear()

    def __len__(self) -> int:
        return len(self._buffer)


class EpisodicMemory:
    """
    ChromaDB-backed episodic memory.
    Stores session summaries with semantic search.
    """

    def __init__(self):
        self._store = VectorStore("episodic_memory")

    async def store_episode(
        self,
        summary: str,
        context: str,
        key_events: List[str],
        entities: List[str]
    ) -> Optional[str]:
        """Store a session episode."""
        return await self._store.add(
            text=summary,
            metadata={
                "context": context,
                "key_events": "|".join(key_events[:10]),
                "entities": "|".join(entities[:10]),
                "type": "episode"
            }
        )

    async def recall(self, query: str, n: int = 5) -> List[Dict[str, Any]]:
        """Recall episodes similar to query."""
        return await self._store.search(query, n_results=n)

    async def recent_context(self) -> str:
        """Return a brief description of recent activity for LLM context."""
        results = await self._store.search("recent activity today", n_results=3)
        if not results:
            return "No episodic context available."
        summaries = [r["text"][:200] for r in results]
        return "\n".join(summaries)


class SemanticMemory:
    """
    ChromaDB-backed knowledge store.
    Facts, concepts, and cross-domain connections.
    """

    def __init__(self):
        self._store = VectorStore("semantic_memory")

    async def store_fact(self, fact: str, domain: str = "general", source: str = "") -> Optional[str]:
        """Store a fact or concept."""
        return await self._store.add(
            text=fact,
            metadata={"domain": domain, "source": source, "type": "fact"}
        )

    async def recall(self, query: str, n: int = 5) -> List[Dict[str, Any]]:
        """Find related facts/concepts."""
        return await self._store.search(query, n_results=n)

    async def find_connections(self, concept: str) -> List[str]:
        """Find concepts connected to the given concept."""
        results = await self.recall(concept, n=5)
        return [r["text"][:100] for r in results if r["relevance"] > 0.5]


class ProjectMemory:
    """
    Per-project ChromaDB collections.
    Stores code patterns, function signatures, design decisions.
    """

    def __init__(self):
        self._stores: Dict[str, VectorStore] = {}

    def _get_store(self, project: str) -> VectorStore:
        if project not in self._stores:
            safe_name = "project_" + "".join(c if c.isalnum() else "_" for c in project)[:50]
            self._stores[project] = VectorStore(safe_name)
        return self._stores[project]

    async def store(self, project: str, content: str, item_type: str = "code") -> Optional[str]:
        """Store project-related content."""
        return await self._get_store(project).add(
            text=content,
            metadata={"project": project, "type": item_type}
        )

    async def recall(self, project: str, query: str, n: int = 5) -> List[Dict[str, Any]]:
        """Recall relevant project content."""
        return await self._get_store(project).search(query, n_results=n)


class PreferenceMemory:
    """
    SQLite-backed preference store.
    Key-value pairs + pattern tracking.
    """

    def __init__(self):
        import sqlite3
        from pathlib import Path
        db_path = Path("jarvis/backend/logs/preferences.db")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._lock = asyncio.Lock()
        self._init_db()

    def _init_db(self) -> None:
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS preferences (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at REAL
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS suggestion_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT,
                suggestion_type TEXT,
                accepted INTEGER,
                timestamp REAL
            )
        """)
        self._conn.commit()

    async def set(self, key: str, value: Any) -> None:
        async with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO preferences (key, value, updated_at) VALUES (?, ?, ?)",
                (key, str(value), time.time())
            )
            self._conn.commit()

    async def get(self, key: str, default: Any = None) -> Any:
        async with self._lock:
            row = self._conn.execute(
                "SELECT value FROM preferences WHERE key = ?", (key,)
            ).fetchone()
            return row[0] if row else default

    async def get_all(self) -> Dict[str, str]:
        async with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM preferences"
            ).fetchall()
            return dict(rows)

    async def log_suggestion(self, agent: str, suggestion_type: str, accepted: bool) -> None:
        async with self._lock:
            self._conn.execute(
                "INSERT INTO suggestion_log (agent, suggestion_type, accepted, timestamp) "
                "VALUES (?, ?, ?, ?)",
                (agent, suggestion_type, int(accepted), time.time())
            )
            self._conn.commit()

        # Update running acceptance rate
        rate = await self._calc_accept_rate()
        await self.set("suggestion_accept_rate", rate)

    async def _calc_accept_rate(self) -> float:
        async with self._lock:
            row = self._conn.execute(
                "SELECT AVG(accepted) FROM suggestion_log WHERE timestamp > ?",
                (time.time() - 86400 * 7,)  # Last 7 days
            ).fetchone()
            return float(row[0]) if row and row[0] is not None else 0.5


class MemoryManager:
    """Unified facade for all memory types."""

    def __init__(self, settings: dict):
        cfg = settings.get("agents", {})
        self.working = WorkingMemory(
            max_items=cfg.get("working_memory_max_items", 500),
            window_minutes=cfg.get("working_memory_window_minutes", 30)
        )
        self.episodic = EpisodicMemory()
        self.semantic = SemanticMemory()
        self.project = ProjectMemory()
        self.preference = PreferenceMemory()

    async def add_to_working(self, item: Dict[str, Any]) -> None:
        self.working.add(item)

    async def store_episode(self, summary: str, context: str,
                            key_events: List[str] = None,
                            entities: List[str] = None) -> None:
        await self.episodic.store_episode(
            summary, context,
            key_events or [], entities or []
        )

    async def recall(self, query: str, memory_types: List[str] = None) -> Dict[str, List]:
        """
        Unified recall across memory types.
        memory_types: list of 'working', 'episodic', 'semantic'
        """
        if memory_types is None:
            memory_types = ["working", "episodic", "semantic"]

        results = {}
        tasks = []

        if "working" in memory_types:
            results["working"] = self.working.search(query)

        if "episodic" in memory_types:
            tasks.append(("episodic", self.episodic.recall(query)))

        if "semantic" in memory_types:
            tasks.append(("semantic", self.semantic.recall(query)))

        for name, coro in tasks:
            try:
                results[name] = await coro
            except Exception as e:
                logger.error(f"Memory recall error ({name}): {e}")
                results[name] = []

        return results
