"""
PersonalisationAgent - Reads audit data and tunes system behaviour.
Adjusts verbosity, proactivity, suggestion frequency based on user patterns.
"""

import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class PersonalisationAgent:
    """
    Reads AuditAgent data weekly and adjusts system behaviour.
    Updates PreferenceMemory with learned patterns.
    """

    def __init__(self, settings: dict, message_bus=None, preference_memory=None):
        self.settings = settings
        self.bus = message_bus
        self.preference_memory = preference_memory
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._name = "personalisation"

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run(), name="personalisation_agent")
        logger.info("PersonalisationAgent started")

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
        """Weekly personalisation update loop."""
        # Run immediately on start, then weekly
        await self._update_preferences()

        while self._running:
            # Sleep for 1 week (check daily and run if due)
            await asyncio.sleep(86400)  # 24 hours
            await self._update_preferences()

    async def _update_preferences(self) -> None:
        """Analyse audit logs and update preferences."""
        try:
            if self.preference_memory is None:
                return

            # Get acceptance rates from preference memory
            prefs = await self.preference_memory.get_all()
            if not prefs:
                return

            # Adjust verbosity based on acceptance rate
            accept_rate = prefs.get("suggestion_accept_rate", 0.5)

            if accept_rate < 0.2:
                # User rejects most suggestions - be less proactive
                await self.preference_memory.set("proactivity_level", "low")
                await self.preference_memory.set("suggestion_frequency", "minimal")
                logger.info("Personalisation: reduced proactivity (low acceptance rate)")
            elif accept_rate > 0.7:
                # User accepts most suggestions - be more proactive
                await self.preference_memory.set("proactivity_level", "high")
                await self.preference_memory.set("suggestion_frequency", "frequent")
                logger.info("Personalisation: increased proactivity (high acceptance rate)")

            if self.bus:
                await self.bus.publish(
                    "personalisation.updated",
                    {"preferences": prefs},
                    source=self._name
                )

        except Exception as e:
            logger.error(f"PersonalisationAgent update error: {e}")
