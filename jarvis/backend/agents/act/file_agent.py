"""
FileAgent - Finds and organises files.
NEVER deletes. Only moves with explicit user approval.
Maintains operation log.
"""

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


class FileAgent:
    """
    File system assistant. Find files, organise (with approval).
    All operations logged. No deletions ever.
    """

    def __init__(self, settings: dict, message_bus=None, approval_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.approval = approval_manager
        self._running = False
        self._name = "file"

        log_dir = Path("jarvis/backend/logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        self._op_log = log_dir / "file_operations.jsonl"

        if self.bus:
            self.bus.subscribe("voice.transcribed", self._on_voice)
            self.bus.subscribe("agent.file.find", self._on_find)

    async def start(self) -> None:
        self._running = True
        logger.info("FileAgent started")

    async def stop(self) -> None:
        self._running = False

    async def suspend(self) -> None:
        self._running = False

    async def resume(self) -> None:
        self._running = True

    async def _on_voice(self, msg) -> None:
        if not self._running:
            return
        data = msg.data if isinstance(msg.data, dict) else {}
        text = data.get("text", "").lower()
        if "find file" in text or "where is" in text or "locate" in text:
            query = text.replace("find file", "").replace("where is", "").replace("locate", "").strip()
            if query:
                await self.find_files(query)

    async def _on_find(self, msg) -> None:
        data = msg.data if isinstance(msg.data, dict) else {}
        query = data.get("query", "")
        if query:
            await self.find_files(query)

    async def find_files(self, query: str, search_path: Path = None) -> List[Path]:
        """Search for files matching query."""
        if search_path is None:
            search_path = Path.home()

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(
            None, lambda: self._search_files_sync(query, search_path)
        )

        if results:
            result_text = "\n".join(f"- `{p}`" for p in results[:10])
            if self.bus:
                await self.bus.publish(
                    "overlay.response",
                    {
                        "text": f"Found {len(results)} files matching '{query}':\n{result_text}",
                        "agent": self._name
                    },
                    source=self._name
                )
        else:
            if self.bus:
                await self.bus.publish(
                    "overlay.response",
                    {"text": f"No files found matching '{query}'", "agent": self._name},
                    source=self._name
                )

        return results

    def _search_files_sync(self, query: str, search_path: Path) -> List[Path]:
        """Synchronous file search."""
        results = []
        query_lower = query.lower()

        try:
            for root, dirs, files in os.walk(str(search_path)):
                # Skip hidden and system directories
                dirs[:] = [d for d in dirs if not d.startswith('.') and
                          d not in {'AppData', 'node_modules', '__pycache__', '.git'}]

                for filename in files:
                    if query_lower in filename.lower():
                        results.append(Path(root) / filename)
                    if len(results) >= 20:
                        break
                if len(results) >= 20:
                    break
        except PermissionError:
            pass
        except Exception as e:
            logger.error(f"File search error: {e}")

        return results[:10]

    async def move_file(self, source: Path, destination: Path) -> bool:
        """Move a file with user approval. Never deletes."""
        if not source.exists():
            logger.warning(f"Source file not found: {source}")
            return False

        preview = f"Move: `{source}` → `{destination}`"

        if self.approval:
            from backend.security.approval_manager import RiskLevel
            status = await self.approval.request_approval(
                agent=self._name,
                action_type="move_file",
                description=f"Move {source.name} to {destination.parent.name}/",
                action_data={"source": str(source), "destination": str(destination)},
                risk_level=RiskLevel.LOW,
                reversible=True,
                preview=preview
            )
            from backend.security.approval_manager import ApprovalStatus
            if status != ApprovalStatus.APPROVED:
                return False

        try:
            import shutil
            destination.parent.mkdir(parents=True, exist_ok=True)
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                None, lambda: shutil.move(str(source), str(destination))
            )
            await self._log_operation("move", str(source), str(destination))
            logger.info(f"Moved: {source} -> {destination}")
            return True
        except Exception as e:
            logger.error(f"File move error: {e}")
            return False

    async def _log_operation(self, op_type: str, source: str, dest: str) -> None:
        """Log file operation to audit trail."""
        import json
        entry = json.dumps({
            "timestamp": time.time(),
            "operation": op_type,
            "source": source,
            "destination": dest
        }) + "\n"
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                None,
                lambda: open(self._op_log, "a").write(entry)
            )
        except Exception as e:
            logger.error(f"Op log error: {e}")
