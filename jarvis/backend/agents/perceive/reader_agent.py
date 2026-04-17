"""
ReaderAgent - Extracts structured text via Windows Accessibility API.
Uses pywinauto to read UI elements, labels, and content hierarchy.
Auto-pauses on password fields and sensitive contexts.
"""

import asyncio
import hashlib
import logging
import time
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    from pywinauto import Desktop
    from pywinauto.controls.uia_controls import EditWrapper
    PYWINAUTO_AVAILABLE = True
except ImportError:
    PYWINAUTO_AVAILABLE = False
    logger.warning("pywinauto not available - reader agent in stub mode")

try:
    import win32gui
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False


class ReaderAgent:
    """
    Reads UI content via Windows Accessibility API.
    Publishes screen.text events with structured content.
    """

    def __init__(self, settings: dict, message_bus=None, security_agent=None):
        self.settings = settings
        self.bus = message_bus
        self.security = security_agent
        self._running = False
        self._paused = False
        self._task: Optional[asyncio.Task] = None
        self._name = "reader"
        self._last_text_hash = ""
        self._last_read_time = 0.0

        cfg = settings.get("polling", {})
        self._interval = cfg.get("base_interval", 1.0)

        # Subscribe to security pause events
        if self.bus:
            self.bus.subscribe("security.pause_vision", self._on_security_pause)
            self.bus.subscribe("security.system_pause", self._on_security_pause)

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run(), name="reader_agent")
        logger.info("ReaderAgent started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def suspend(self) -> None:
        self._paused = True

    async def resume(self) -> None:
        self._paused = False
        if not self._running:
            await self.start()

    async def _on_security_pause(self, msg) -> None:
        self._paused = True
        logger.info(f"ReaderAgent paused: {msg.data}")

    async def _run(self) -> None:
        while self._running:
            try:
                if not self._paused:
                    await self._read_active_window()
            except Exception as e:
                logger.error(f"ReaderAgent error: {e}", exc_info=True)
            await asyncio.sleep(self._interval)

    async def _read_active_window(self) -> None:
        """Read text content from the active window."""
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, self._read_sync)

        if result is None:
            return

        text, has_password, window_info = result

        # Check for password fields
        if has_password:
            if not self._paused:
                self._paused = True
                logger.info("ReaderAgent: password field detected, pausing")
                if self.bus:
                    await self.bus.publish(
                        "security.pause_vision",
                        {"reason": "Password field detected"},
                        source=self._name
                    )
            return

        # Check for sensitive context via security agent
        if self.security and window_info:
            is_sensitive, reason = await self.security.check_sensitive_context(
                window_title=window_info.get("title", ""),
                url=window_info.get("url", ""),
                process_name=window_info.get("process", "")
            )
            if is_sensitive:
                return

        if not text or not text.strip():
            return

        # Diff check - only publish if content changed
        text_hash = hashlib.md5(text.encode()).hexdigest()
        if text_hash == self._last_text_hash:
            return

        self._last_text_hash = text_hash
        self._last_read_time = time.monotonic()

        if self.bus:
            await self.bus.publish(
                "screen.text",
                {
                    "text": text[:5000],  # Cap at 5000 chars
                    "window": window_info,
                    "timestamp": time.time()
                },
                source=self._name
            )

    def _read_sync(self) -> Optional[tuple]:
        """Synchronous UI reading - runs in thread pool."""
        if not PYWINAUTO_AVAILABLE:
            return self._fallback_read()

        try:
            desktop = Desktop(backend="uia")
            active = desktop.get_active()
            if active is None:
                return None

            window_info = {
                "title": active.window_text() if hasattr(active, 'window_text') else "",
                "class": active.class_name() if hasattr(active, 'class_name') else "",
                "process": "",
                "url": ""
            }

            # Check for password edit controls
            has_password = False
            texts = []

            try:
                descendants = active.descendants()
                for ctrl in descendants[:200]:  # Limit scan depth
                    try:
                        ctrl_type = ctrl.element_info.control_type
                        if ctrl_type and "passwordedit" in str(ctrl_type).lower():
                            has_password = True
                            break

                        # Extract text from common control types
                        if ctrl_type in ("Edit", "Text", "Document", "DataItem"):
                            txt = ctrl.window_text()
                            if txt and len(txt) > 2:
                                texts.append(txt)
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Descendant scan error: {e}")

            full_text = "\n".join(texts[:50])  # Max 50 text elements
            return full_text, has_password, window_info

        except Exception as e:
            logger.debug(f"pywinauto read error: {e}")
            return self._fallback_read()

    def _fallback_read(self) -> Optional[tuple]:
        """Fallback: get window title only when pywinauto unavailable."""
        if WIN32_AVAILABLE:
            try:
                import win32gui
                hwnd = win32gui.GetForegroundWindow()
                title = win32gui.GetWindowText(hwnd)
                return title, False, {"title": title, "process": "", "url": ""}
            except Exception:
                pass
        return "", False, {"title": "", "process": "", "url": ""}
