"""
NotesAgent - Writes structured notes to markdown files.
Optional Notion integration. Never overwrites - always appends.
"""

import asyncio
import logging
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class NotesAgent:
    """
    Saves notes to local markdown files.
    Triggered by hotkey Alt+N or voice command.
    """

    def __init__(self, settings: dict, message_bus=None, memory_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.memory = memory_manager
        self._running = False
        self._name = "notes"

        notes_path = settings.get("jarvis", {}).get("notes_path", "~/Documents/Jarvis Notes")
        self._notes_dir = Path(notes_path).expanduser()
        self._notes_dir.mkdir(parents=True, exist_ok=True)

        self._notion_key = settings.get("jarvis", {}).get("notion_api_key", "")

        if self.bus:
            self.bus.subscribe("hotkey.save_notes", self._on_save_hotkey)
            self.bus.subscribe("voice.transcribed", self._on_voice)

    async def start(self) -> None:
        self._running = True
        logger.info(f"NotesAgent started (notes dir: {self._notes_dir})")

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
        if "save" in text and "note" in text:
            await self._on_save_hotkey(msg)

    async def _on_save_hotkey(self, msg) -> None:
        """Save current screen context to notes."""
        content = ""
        context = "general"

        if self.memory:
            recent = self.memory.working.get_recent(10)
            content_parts = []
            for item in recent[-5:]:
                if item.get("type") in ("query_response", "screen"):
                    content_parts.append(str(item.get("text", item.get("response", ""))))
                    context = item.get("context", context)
            content = "\n\n".join(content_parts)

        if not content:
            # Get from message data
            data = msg.data if isinstance(msg.data, dict) else {}
            content = data.get("content", "No content captured")

        await self.save_note(content, context=context)

    async def save_note(
        self,
        content: str,
        title: str = "",
        context: str = "general",
        tags: list = None
    ) -> Optional[str]:
        """Save a note to markdown. Returns filename."""
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        date_str = time.strftime("%Y-%m-%d")

        # Build markdown content
        note_title = title or f"Note - {time.strftime('%H:%M')}"
        tags_str = " ".join(f"#{t}" for t in (tags or [context]))

        note_content = (
            f"\n---\n"
            f"## {note_title}\n"
            f"**Date**: {timestamp}  \n"
            f"**Context**: {context}  \n"
            f"**Tags**: {tags_str}\n\n"
            f"{content}\n"
        )

        # Append to daily notes file
        filename = self._notes_dir / f"notes_{date_str}.md"

        loop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: self._append_to_file(filename, note_content)
            )
            logger.info(f"Note saved to {filename}")

            # Store in semantic memory for future linking
            if self.memory:
                await self.memory.semantic.store_fact(
                    content[:300], domain=context, source="notes"
                )

            if self.bus:
                await self.bus.publish(
                    "overlay.notification",
                    {"text": f"Note saved: {filename.name}", "type": "success"},
                    source=self._name
                )

            # Optional Notion sync
            if self._notion_key:
                asyncio.create_task(
                    self._sync_to_notion(note_title, content, context)
                )

            return str(filename)

        except Exception as e:
            logger.error(f"Failed to save note: {e}")
            return None

    def _append_to_file(self, filepath: Path, content: str) -> None:
        """Append content to file, creating header if new."""
        if not filepath.exists():
            date_str = time.strftime("%Y-%m-%d")
            header = f"# Jarvis Notes - {date_str}\n"
            filepath.write_text(header, encoding="utf-8")
        with open(filepath, "a", encoding="utf-8") as f:
            f.write(content)

    async def _sync_to_notion(self, title: str, content: str, context: str) -> None:
        """Sync note to Notion if API key configured."""
        try:
            import aiohttp
            headers = {
                "Authorization": f"Bearer {self._notion_key}",
                "Content-Type": "application/json",
                "Notion-Version": "2022-06-28"
            }
            # Basic Notion page creation - user must set database_id in settings
            database_id = self.settings.get("jarvis", {}).get("notion_database_id", "")
            if not database_id:
                return

            payload = {
                "parent": {"database_id": database_id},
                "properties": {
                    "Name": {"title": [{"text": {"content": title}}]},
                    "Context": {"select": {"name": context}}
                },
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [{"type": "text", "text": {"content": content[:2000]}}]
                        }
                    }
                ]
            }

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://api.notion.com/v1/pages",
                    headers=headers,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status == 200:
                        logger.info("Note synced to Notion")
                    else:
                        logger.warning(f"Notion sync failed: {resp.status}")
        except Exception as e:
            logger.error(f"Notion sync error: {e}")
