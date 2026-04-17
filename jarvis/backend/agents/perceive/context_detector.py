"""
ContextDetectorAgent - Detects what the user is doing.
Rule-based detection first (fast), LLM fallback for ambiguous cases.
Runs every 1s, backs off to 10s when idle.
"""

import asyncio
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

try:
    import win32gui
    import win32process
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False

# Context type constants
CTX_CODING      = "coding"
CTX_LECTURE     = "lecture"
CTX_READING     = "reading"
CTX_RESEARCH    = "research"
CTX_QUIZ        = "quiz"
CTX_COMPETITION = "competition"
CTX_MEETING     = "meeting"
CTX_SOCIAL      = "social"
CTX_YOUTUBE     = "youtube"
CTX_GAMING      = "gaming"
CTX_NOTES       = "notes"
CTX_IDLE        = "idle"
CTX_GENERAL     = "general"

# Rule-based mappings: (process_name_fragment or title_fragment) -> context
PROCESS_RULES = {
    "code.exe":       CTX_CODING,
    "pycharm":        CTX_CODING,
    "intellij":       CTX_CODING,
    "rider":          CTX_CODING,
    "clion":          CTX_CODING,
    "sublime_text":   CTX_CODING,
    "atom":           CTX_CODING,
    "notepad++":      CTX_CODING,
    "vim":            CTX_CODING,
    "nvim":           CTX_CODING,
    "cursor":         CTX_CODING,
    "windsurf":       CTX_CODING,
    "zoom":           CTX_MEETING,
    "teams":          CTX_MEETING,
    "meet":           CTX_MEETING,
    "slack":          CTX_SOCIAL,
    "discord":        CTX_SOCIAL,
    "obs":            CTX_GAMING,
    "obs64":          CTX_GAMING,
    "notion":         CTX_NOTES,
    "obsidian":       CTX_NOTES,
}

TITLE_RULES = {
    "youtube":         CTX_YOUTUBE,
    "- youtube":       CTX_YOUTUBE,
    "coursera":        CTX_LECTURE,
    "udemy":           CTX_LECTURE,
    "khan academy":    CTX_LECTURE,
    "edx":             CTX_LECTURE,
    "mit opencourseware": CTX_LECTURE,
    "arxiv":           CTX_RESEARCH,
    "google scholar":  CTX_RESEARCH,
    "semantic scholar": CTX_RESEARCH,
    "researchgate":    CTX_RESEARCH,
    "quiz":            CTX_QUIZ,
    "exam":            CTX_QUIZ,
    "hackerrank":      CTX_COMPETITION,
    "leetcode":        CTX_COMPETITION,
    "codeforces":      CTX_COMPETITION,
    "prosperity":      CTX_COMPETITION,
    "twitter":         CTX_SOCIAL,
    "linkedin":        CTX_SOCIAL,
    "reddit":          CTX_SOCIAL,
    "facebook":        CTX_SOCIAL,
    "instagram":       CTX_SOCIAL,
    "whatsapp":        CTX_SOCIAL,
    "terminal":        CTX_CODING,
    "cmd":             CTX_CODING,
    "powershell":      CTX_CODING,
    "bash":            CTX_CODING,
    "vs code":         CTX_CODING,
    "visual studio":   CTX_CODING,
    "pdf":             CTX_READING,
    "kindle":          CTX_READING,
    "epub":            CTX_READING,
    "zoom meeting":    CTX_MEETING,
    "microsoft teams": CTX_MEETING,
    "google meet":     CTX_MEETING,
}

TERMINAL_PROCESSES = {"cmd.exe", "powershell.exe", "wt.exe", "windowsterminal.exe", "bash.exe", "wsl.exe"}


class ContextDetectorAgent:
    """
    Detects the current user context by watching active window.
    Publishes context.changed events when context shifts.
    """

    def __init__(self, settings: dict, message_bus=None, model_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.model = model_manager
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._name = "context_detector"

        self._current_context = CTX_IDLE
        self._last_change_time = time.monotonic()
        self._idle_since: Optional[float] = None
        self._consecutive_idle = 0

        # Polling intervals
        cfg = settings.get("polling", {})
        self._active_interval = cfg.get("active_interval", 0.2)
        self._base_interval = cfg.get("base_interval", 1.0)
        self._idle_interval = cfg.get("idle_interval", 10.0)
        self._idle_trigger = cfg.get("idle_trigger_seconds", 30)

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run(), name="context_detector")
        logger.info("ContextDetectorAgent started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def suspend(self) -> None:
        await self.stop()

    async def resume(self) -> None:
        await self.start()

    async def _run(self) -> None:
        interval = self._base_interval
        while self._running:
            try:
                new_ctx = await self._detect_context()
                if new_ctx != self._current_context:
                    old_ctx = self._current_context
                    self._current_context = new_ctx
                    self._last_change_time = time.monotonic()
                    logger.info(f"Context: {old_ctx} -> {new_ctx}")
                    if self.bus:
                        await self.bus.publish(
                            "context.changed",
                            {"context": new_ctx, "previous": old_ctx},
                            source=self._name
                        )
                    interval = self._base_interval
                else:
                    # Adaptive backoff when no change
                    idle_duration = time.monotonic() - self._last_change_time
                    if idle_duration > self._idle_trigger:
                        interval = self._idle_interval
                    else:
                        interval = self._base_interval

            except Exception as e:
                logger.error(f"ContextDetector error: {e}", exc_info=True)
                interval = self._base_interval

            await asyncio.sleep(interval)

    async def _detect_context(self) -> str:
        """Detect context from active window title and process."""
        title, process = await self._get_active_window()
        if not title and not process:
            return CTX_IDLE

        title_lower = title.lower()
        process_lower = process.lower()

        # 1. Check process rules (fast, exact)
        for key, ctx in PROCESS_RULES.items():
            if key in process_lower:
                return ctx

        # Terminal processes are coding
        if process_lower in TERMINAL_PROCESSES:
            return CTX_CODING

        # 2. Check title rules (fast, substring)
        for key, ctx in TITLE_RULES.items():
            if key in title_lower:
                return ctx

        # 3. Browser with no matching URL → general
        browser_processes = {"chrome.exe", "firefox.exe", "msedge.exe", "brave.exe", "opera.exe"}
        if process_lower in browser_processes:
            # Try to get URL from title hints
            if "google" in title_lower and "search" in title_lower:
                return CTX_RESEARCH
            if "mail" in title_lower or "gmail" in title_lower:
                return CTX_SOCIAL
            return CTX_GENERAL

        # 4. Nothing matched
        return CTX_GENERAL

    async def _get_active_window(self) -> tuple[str, str]:
        """Get the active window title and process name."""
        if WIN32_AVAILABLE:
            try:
                hwnd = win32gui.GetForegroundWindow()
                title = win32gui.GetWindowText(hwnd)
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if PSUTIL_AVAILABLE:
                    proc = psutil.Process(pid)
                    process = proc.name()
                else:
                    process = ""
                return title, process
            except Exception as e:
                logger.debug(f"win32 window detection error: {e}")

        # Fallback: psutil active process heuristic
        if PSUTIL_AVAILABLE:
            try:
                for proc in psutil.process_iter(["name", "status"]):
                    if proc.info.get("status") == psutil.STATUS_RUNNING:
                        return "", proc.info.get("name", "")
            except Exception:
                pass

        return "", ""

    @property
    def current_context(self) -> str:
        return self._current_context
