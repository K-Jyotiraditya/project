"""
ChromaDB client wrapper for Jarvis.
Provides a single persistent client shared across all memory agents.
"""

import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import chromadb
    from chromadb.config import Settings as ChromaSettings
    CHROMA_AVAILABLE = True
except ImportError:
    CHROMA_AVAILABLE = False
    logger.warning("ChromaDB not available - memory features disabled")

_client: Optional[any] = None
_data_path = Path("jarvis/backend/chroma_data")


def get_client():
    """Get or create the shared ChromaDB persistent client."""
    global _client
    if _client is not None:
        return _client

    if not CHROMA_AVAILABLE:
        return None

    try:
        _data_path.mkdir(parents=True, exist_ok=True)
        _client = chromadb.PersistentClient(
            path=str(_data_path),
            settings=ChromaSettings(anonymized_telemetry=False)
        )
        logger.info(f"ChromaDB client initialised at {_data_path}")
        return _client
    except Exception as e:
        logger.error(f"Failed to initialise ChromaDB: {e}")
        return None


def get_or_create_collection(name: str, metadata: dict = None):
    """Get or create a named collection."""
    client = get_client()
    if client is None:
        return None
    try:
        return client.get_or_create_collection(
            name=name,
            metadata=metadata or {"hnsw:space": "cosine"}
        )
    except Exception as e:
        logger.error(f"Failed to get/create collection '{name}': {e}")
        return None
