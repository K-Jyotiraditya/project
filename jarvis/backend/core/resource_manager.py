"""
VRAM and resource budget manager for Jarvis.
Monitors GPU/CPU/RAM usage and enforces memory budgets.
Triggers game mode detection and adaptive polling.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)

# Try importing GPU monitoring - graceful fallback if unavailable
try:
    import GPUtil
    GPU_AVAILABLE = True
except ImportError:
    GPU_AVAILABLE = False
    logger.warning("GPUtil not available - GPU monitoring disabled")

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False
    logger.warning("psutil not available - system monitoring disabled")


class SystemMode(Enum):
    """Operating modes with different resource budgets."""
    FOCUS = "focus"        # coding/research/competition - 7.5GB budget
    NORMAL = "normal"      # general use - 6GB budget
    PASSIVE = "passive"    # lecture/reading - 5GB budget
    EXAM = "exam"          # quiz/exam - 6GB budget
    GAMING = "gaming"      # game detected - 2GB budget
    IDLE = "idle"          # away/locked - 512MB budget


@dataclass
class ResourceSnapshot:
    """Point-in-time resource usage."""
    timestamp: float
    gpu_util_percent: float
    vram_used_mb: float
    vram_total_mb: float
    cpu_percent: float
    ram_used_mb: float
    ram_total_mb: float
    vram_budget_mb: float
    mode: str

    @property
    def vram_free_mb(self) -> float:
        return self.vram_total_mb - self.vram_used_mb

    @property
    def vram_budget_remaining_mb(self) -> float:
        return self.vram_budget_mb - self.vram_used_mb


# VRAM budgets per mode (MB)
MODE_VRAM_BUDGETS = {
    SystemMode.FOCUS:   7680,   # 7.5GB
    SystemMode.NORMAL:  6144,   # 6GB
    SystemMode.PASSIVE: 5120,   # 5GB
    SystemMode.EXAM:    6144,   # 6GB
    SystemMode.GAMING:  2048,   # 2GB
    SystemMode.IDLE:    512,    # 512MB
}

VRAM_BUFFER_MB = 512  # Always keep 512MB free


class ResourceManager:
    """
    Monitors system resources and enforces VRAM budgets.
    Notifies orchestrator of resource state changes.
    """

    def __init__(self, settings: dict):
        self.settings = settings
        self._current_mode = SystemMode.NORMAL
        self._last_snapshot: Optional[ResourceSnapshot] = None
        self._running = False
        self._poll_task: Optional[asyncio.Task] = None
        self._poll_interval = 5.0  # seconds
        self._game_mode_threshold = settings.get("resource", {}).get(
            "game_mode_threshold_gpu_percent", 60
        )
        self._on_mode_change_callbacks = []
        self._on_resource_update_callbacks = []

        # Track GPU utilisation history for stable game detection
        self._gpu_util_history = []
        self._gpu_history_max = 6  # 30 seconds at 5s poll

    def on_mode_change(self, callback) -> None:
        """Register callback for mode changes: callback(old_mode, new_mode)"""
        self._on_mode_change_callbacks.append(callback)

    def on_resource_update(self, callback) -> None:
        """Register callback for resource snapshots: callback(snapshot)"""
        self._on_resource_update_callbacks.append(callback)

    @property
    def current_mode(self) -> SystemMode:
        return self._current_mode

    @property
    def vram_budget_mb(self) -> float:
        return MODE_VRAM_BUDGETS[self._current_mode]

    def get_snapshot(self) -> Optional[ResourceSnapshot]:
        return self._last_snapshot

    def _read_gpu_stats(self) -> tuple[float, float, float]:
        """Returns (gpu_util_percent, vram_used_mb, vram_total_mb)."""
        if not GPU_AVAILABLE:
            return 0.0, 0.0, 8192.0

        try:
            gpus = GPUtil.getGPUs()
            if gpus:
                gpu = gpus[0]
                return (
                    float(gpu.load * 100),
                    float(gpu.memoryUsed),
                    float(gpu.memoryTotal)
                )
        except Exception as e:
            logger.debug(f"GPU stat read error: {e}")

        return 0.0, 0.0, 8192.0

    def _read_system_stats(self) -> tuple[float, float, float]:
        """Returns (cpu_percent, ram_used_mb, ram_total_mb)."""
        if not PSUTIL_AVAILABLE:
            return 0.0, 0.0, 16384.0

        try:
            cpu = psutil.cpu_percent(interval=None)
            ram = psutil.virtual_memory()
            return (
                float(cpu),
                float(ram.used / 1024 / 1024),
                float(ram.total / 1024 / 1024)
            )
        except Exception as e:
            logger.debug(f"System stat read error: {e}")
            return 0.0, 0.0, 16384.0

    def _detect_game_mode(self, gpu_util: float, vram_used: float) -> bool:
        """
        Detect if a game is running.
        Uses rolling average of GPU util > threshold.
        """
        self._gpu_util_history.append(gpu_util)
        if len(self._gpu_util_history) > self._gpu_history_max:
            self._gpu_util_history.pop(0)

        if len(self._gpu_util_history) < 3:
            return False

        avg_util = sum(self._gpu_util_history) / len(self._gpu_util_history)

        # Also check for known game processes
        game_process_detected = self._check_game_processes()

        return avg_util > self._game_mode_threshold or game_process_detected

    def _check_game_processes(self) -> bool:
        """Check if known game launchers/engines are running."""
        if not PSUTIL_AVAILABLE:
            return False

        game_indicators = {
            "steam.exe", "epicgameslauncher.exe", "origin.exe",
            "gameoverlayui.exe", "discord.exe",  # discord during gaming
        }
        # We don't want to flag Discord always, just if GPU is also high
        # Simple check: look for fullscreen exclusive processes
        try:
            for proc in psutil.process_iter(["name"]):
                name = proc.info.get("name", "").lower()
                if name in {"steam.exe", "epicgameslauncher.exe", "origin.exe"}:
                    return True
        except Exception:
            pass
        return False

    async def _poll_loop(self) -> None:
        """Main resource monitoring loop."""
        logger.info("Resource manager polling started")

        while self._running:
            try:
                await self._update_resources()
            except Exception as e:
                logger.error(f"Resource poll error: {e}", exc_info=True)

            await asyncio.sleep(self._poll_interval)

        logger.info("Resource manager polling stopped")

    async def _update_resources(self) -> None:
        """Take a resource snapshot and trigger mode changes if needed."""
        gpu_util, vram_used, vram_total = self._read_gpu_stats()
        cpu, ram_used, ram_total = self._read_system_stats()

        snapshot = ResourceSnapshot(
            timestamp=time.monotonic(),
            gpu_util_percent=gpu_util,
            vram_used_mb=vram_used,
            vram_total_mb=vram_total,
            cpu_percent=cpu,
            ram_used_mb=ram_used,
            ram_total_mb=ram_total,
            vram_budget_mb=self.vram_budget_mb,
            mode=self._current_mode.value
        )
        self._last_snapshot = snapshot

        # Check for game mode transition
        if self._current_mode != SystemMode.GAMING:
            if self._detect_game_mode(gpu_util, vram_used):
                await self._change_mode(SystemMode.GAMING)
        elif self._current_mode == SystemMode.GAMING:
            # Check if gaming stopped
            avg_util = sum(self._gpu_util_history) / max(1, len(self._gpu_util_history))
            if avg_util < self._game_mode_threshold * 0.7:  # 30% hysteresis
                await self._change_mode(SystemMode.NORMAL)

        # Notify resource update callbacks
        for cb in self._on_resource_update_callbacks:
            try:
                if asyncio.iscoroutinefunction(cb):
                    asyncio.create_task(cb(snapshot))
                else:
                    cb(snapshot)
            except Exception as e:
                logger.error(f"Resource update callback error: {e}")

    async def _change_mode(self, new_mode: SystemMode) -> None:
        """Transition to a new operating mode."""
        old_mode = self._current_mode
        if old_mode == new_mode:
            return

        self._current_mode = new_mode
        logger.info(f"Mode change: {old_mode.value} -> {new_mode.value} "
                   f"(VRAM budget: {self.vram_budget_mb}MB)")

        for cb in self._on_mode_change_callbacks:
            try:
                if asyncio.iscoroutinefunction(cb):
                    await cb(old_mode, new_mode)
                else:
                    cb(old_mode, new_mode)
            except Exception as e:
                logger.error(f"Mode change callback error: {e}")

    def can_load_model(self, model_vram_mb: float) -> bool:
        """Check if we have budget to load a model."""
        if self._last_snapshot is None:
            return True  # Assume OK if no data yet

        vram_used = self._last_snapshot.vram_used_mb
        budget = self.vram_budget_mb
        available = budget - vram_used - VRAM_BUFFER_MB

        can_load = available >= model_vram_mb
        if not can_load:
            logger.warning(
                f"Cannot load model ({model_vram_mb}MB): "
                f"budget={budget}MB used={vram_used}MB available={available}MB"
            )
        return can_load

    async def set_mode(self, mode: SystemMode) -> None:
        """Manually set the operating mode."""
        await self._change_mode(mode)

    async def start(self) -> None:
        """Start resource monitoring."""
        self._running = True
        # Initial read
        await self._update_resources()
        self._poll_task = asyncio.create_task(
            self._poll_loop(), name="resource_manager_poll"
        )
        logger.info(f"ResourceManager started in {self._current_mode.value} mode")

    async def stop(self) -> None:
        """Stop resource monitoring."""
        self._running = False
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        logger.info("ResourceManager stopped")
