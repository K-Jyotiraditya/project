"""
Mode manager for Jarvis.
Controls which agents are active in each operating mode.
Bridges ResourceManager mode changes with agent lifecycle.
"""

import asyncio
import logging
from enum import Enum
from typing import Dict, List, Optional, Set

from .resource_manager import SystemMode

logger = logging.getLogger(__name__)


class AgentState(Enum):
    STOPPED = "stopped"
    RUNNING = "running"
    SUSPENDED = "suspended"
    ERROR = "error"


# Define which agents are active per mode
MODE_ACTIVE_AGENTS = {
    SystemMode.GAMING: {
        "security", "context_detector"
    },
    SystemMode.FOCUS: {
        "security", "context_detector", "reader", "voice", "audio",
        "highlight", "vision", "coding", "research", "competition",
        "working_memory", "episodic_memory", "semantic_memory",
        "project_memory", "preference_memory",
        "notes", "search", "file",
        "cross_check", "audit", "personalisation",
        "query"
    },
    SystemMode.PASSIVE: {
        "security", "context_detector", "reader", "voice", "audio",
        "highlight", "lecture", "reading",
        "working_memory", "episodic_memory", "semantic_memory",
        "notes", "audit", "query"
    },
    SystemMode.EXAM: {
        "security", "context_detector", "reader", "voice",
        "highlight", "quiz", "cross_check", "audit",
        "working_memory", "query"
    },
    SystemMode.NORMAL: {
        "security", "context_detector", "reader", "voice", "audio",
        "highlight", "coding", "lecture", "reading", "research",
        "quiz", "meeting", "social", "deck", "query",
        "working_memory", "episodic_memory", "semantic_memory",
        "project_memory", "preference_memory",
        "notes", "search", "file",
        "cross_check", "audit", "personalisation"
    },
    SystemMode.IDLE: {
        "security", "context_detector"
    },
}


class ModeManager:
    """
    Manages agent activation based on current system mode.
    Notifies agents when they should start or suspend.
    """

    def __init__(self):
        self._current_mode = SystemMode.NORMAL
        self._agent_states: Dict[str, AgentState] = {}
        self._agent_registry: Dict[str, any] = {}  # name -> agent instance
        self._on_mode_change_callbacks = []

    def register_agent(self, name: str, agent) -> None:
        """Register an agent with the mode manager."""
        self._agent_registry[name] = agent
        self._agent_states[name] = AgentState.STOPPED
        logger.debug(f"Registered agent: {name}")

    def on_mode_change(self, callback) -> None:
        """Register callback for mode changes."""
        self._on_mode_change_callbacks.append(callback)

    async def transition_to_mode(self, new_mode: SystemMode) -> None:
        """
        Transition to a new mode.
        Suspends agents that shouldn't run, activates ones that should.
        """
        old_mode = self._current_mode
        if old_mode == new_mode:
            return

        logger.info(f"ModeManager: {old_mode.value} -> {new_mode.value}")
        self._current_mode = new_mode

        active_agents = MODE_ACTIVE_AGENTS.get(new_mode, set())
        all_agents = set(self._agent_registry.keys())

        # Suspend agents that shouldn't be active
        agents_to_suspend = all_agents - active_agents
        for agent_name in agents_to_suspend:
            await self._suspend_agent(agent_name)

        # Resume/start agents that should be active
        for agent_name in active_agents:
            if agent_name in self._agent_registry:
                await self._resume_agent(agent_name)

        # Notify callbacks
        for cb in self._on_mode_change_callbacks:
            try:
                if asyncio.iscoroutinefunction(cb):
                    await cb(old_mode, new_mode)
                else:
                    cb(old_mode, new_mode)
            except Exception as e:
                logger.error(f"Mode change callback error: {e}")

        logger.info(
            f"Mode transition complete. Active: {active_agents & all_agents}"
        )

    async def _suspend_agent(self, name: str) -> None:
        """Suspend an agent if it's running."""
        state = self._agent_states.get(name, AgentState.STOPPED)
        if state not in (AgentState.RUNNING,):
            return

        agent = self._agent_registry.get(name)
        if agent is None:
            return

        try:
            if hasattr(agent, "suspend"):
                await agent.suspend()
            elif hasattr(agent, "stop"):
                await agent.stop()
            self._agent_states[name] = AgentState.SUSPENDED
            logger.debug(f"Suspended agent: {name}")
        except Exception as e:
            logger.error(f"Error suspending agent {name}: {e}")
            self._agent_states[name] = AgentState.ERROR

    async def _resume_agent(self, name: str) -> None:
        """Resume or start an agent."""
        state = self._agent_states.get(name, AgentState.STOPPED)
        if state == AgentState.RUNNING:
            return  # Already running

        agent = self._agent_registry.get(name)
        if agent is None:
            return

        try:
            if state == AgentState.SUSPENDED and hasattr(agent, "resume"):
                await agent.resume()
            elif hasattr(agent, "start"):
                await agent.start()
            self._agent_states[name] = AgentState.RUNNING
            logger.debug(f"Resumed/started agent: {name}")
        except Exception as e:
            logger.error(f"Error starting agent {name}: {e}")
            self._agent_states[name] = AgentState.ERROR

    def get_active_agents(self) -> Set[str]:
        """Return names of currently active agents."""
        return {
            name for name, state in self._agent_states.items()
            if state == AgentState.RUNNING
        }

    def get_all_states(self) -> Dict[str, str]:
        """Return all agent states."""
        return {name: state.value for name, state in self._agent_states.items()}

    @property
    def current_mode(self) -> SystemMode:
        return self._current_mode
