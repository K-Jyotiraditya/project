"""
HighlightAgent - Fastest interaction path in Jarvis.
Polls clipboard every 200ms, detects selected text, routes to QueryAgent.
"""

import asyncio
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import pyautogui
    PYAUTOGUI_AVAILABLE = True
except ImportError:
    PYAUTOGUI_AVAILABLE = False

try:
    import win32clipboard
    WIN32CLIP_AVAILABLE = True
except ImportError:
    WIN32CLIP_AVAILABLE = False


def _get_clipboard_text() -> Optional[str]:
    """Get current clipboard text content."""
    if WIN32CLIP_AVAILABLE:
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass

    # Fallback: pyautogui
    if PYAUTOGUI_AVAILABLE:
        try:
            import pyperclip
            return pyperclip.paste()
        except Exception:
            pass

    return None


class HighlightAgent:
    """
    Monitors clipboard for new text selections.
    Routes highlighted text to QueryAgent immediately.
    Target response time: under 2 seconds end-to-end.
    """

    def __init__(self, settings: dict, message_bus=None):
        self.settings = settings
        self.bus = message_bus
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._name = "highlight"
        self._last_clipboard = ""
        self._last_trigger_time = 0.0
        self._debounce_seconds = 1.0  # Don't re-trigger on same text

        cfg = settings.get("agents", {})
        poll_ms = cfg.get("highlight_poll_ms", 200)
        self._poll_interval = poll_ms / 1000.0

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run(), name="highlight_agent")
        logger.info("HighlightAgent started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def suspend(self) -> None:
        self._running = False

    async def resume(self) -> None:
        self._running = True
        if not self._task or self._task.done():
            await self.start()

    async def _run(self) -> None:
        while self._running:
            try:
                await self._check_clipboard()
            except Exception as e:
                logger.error(f"HighlightAgent error: {e}")
            await asyncio.sleep(self._poll_interval)

    async def _check_clipboard(self) -> None:
        """Check if clipboard has new text content."""
        loop = asyncio.get_event_loop()
        text = await loop.run_in_executor(None, _get_clipboard_text)

        if not text or not text.strip():
            return

        text = text.strip()

        # Debounce: skip if same text or triggered too recently
        now = time.monotonic()
        if text == self._last_clipboard:
            return
        if now - self._last_trigger_time < self._debounce_seconds:
            return

        # Skip very long clipboard content (likely a file copy, not a selection)
        if len(text) > 10000:
            return

        # Skip if looks like a file path
        if "\\" in text and len(text) < 300 and "\n" not in text:
            return

        self._last_clipboard = text
        self._last_trigger_time = now

        logger.info(f"Highlight detected: '{text[:80]}...'")
        if self.bus:
            await self.bus.publish(
                "highlight.captured",
                {"text": text, "timestamp": time.time()},
                priority=0,  # Highest priority - fastest path
                source=self._name
            )

    def trigger_manual(self, text: str) -> None:
        """Manually trigger a highlight query (for hotkey Alt+H)."""
        if self.bus and text:
            asyncio.create_task(
                self.bus.publish(
                    "highlight.captured",
                    {"text": text, "timestamp": time.time(), "manual": True},
                    priority=0,
                    source=self._name
                )
            )
