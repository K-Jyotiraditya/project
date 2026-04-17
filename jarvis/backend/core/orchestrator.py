"""
MasterOrchestrator - Central coordinator for all Jarvis agents.
Manages agent lifecycle, routes messages, handles mode transitions.
Security agent always starts first.
"""

import asyncio
import logging
import time
from typing import Dict, Optional

from .message_bus import MessageBus, Priority, get_bus
from .resource_manager import ResourceManager, SystemMode
from .mode_manager import ModeManager
from .model_manager import ModelManager

logger = logging.getLogger(__name__)


class MasterOrchestrator:
    """
    Wires all components together and manages the complete Jarvis lifecycle.

    Startup order:
    1. SecurityAgent (isolated, first, cannot be stopped)
    2. MessageBus
    3. ResourceManager
    4. ModelManager
    5. MemoryManager
    6. ModeManager
    7. All other agents (based on initial mode)
    """

    def __init__(self, settings: dict):
        self.settings = settings
        self._running = False

        # Core infrastructure
        self.bus: MessageBus = get_bus()
        self.resource_manager: Optional[ResourceManager] = None
        self.model_manager: Optional[ModelManager] = None
        self.mode_manager: Optional[ModeManager] = None
        self.memory_manager = None
        self.approval_manager = None
        self.security_agent = None

        # All agent instances
        self._agents: Dict[str, any] = {}

        # Overlay WebSocket server
        self._ws_server = None
        self._ws_connections = set()

        # Hotkey handler task
        self._hotkey_task: Optional[asyncio.Task] = None

        # Subscribe to system events
        self.bus.subscribe("security.system_pause", self._on_security_pause)
        self.bus.subscribe("overlay.user_response", self._on_user_response)
        self.bus.subscribe("hotkey.*", self._on_hotkey)

    async def start(self) -> None:
        """Start all systems in correct order."""
        logger.info("=" * 60)
        logger.info("Jarvis starting up...")
        logger.info("=" * 60)

        self._running = True

        # 1. Start message bus
        await self.bus.start()
        logger.info("[1/8] MessageBus started")

        # 2. Security first - always
        await self._init_security()
        logger.info("[2/8] SecurityAgent started")

        # 3. Resource manager
        self.resource_manager = ResourceManager(self.settings)
        self.resource_manager.on_mode_change(self._on_resource_mode_change)
        await self.resource_manager.start()
        logger.info("[3/8] ResourceManager started")

        # 4. Model manager
        self.model_manager = ModelManager(self.settings, self.resource_manager)
        await self.model_manager.start()
        logger.info("[4/8] ModelManager started")

        # 5. Memory manager
        await self._init_memory()
        logger.info("[5/8] MemoryManager started")

        # 6. Mode manager
        self.mode_manager = ModeManager()
        logger.info("[6/8] ModeManager created")

        # 7. All agents
        await self._init_agents()
        logger.info("[7/8] All agents initialised")

        # 8. WebSocket server for overlay
        await self._start_websocket_server()
        logger.info("[8/8] WebSocket server started")

        # Setup hotkeys
        asyncio.create_task(self._setup_hotkeys(), name="hotkeys")

        # Publish system ready event
        await self.bus.publish(
            "system.ready",
            {
                "mode": self.resource_manager.current_mode.value,
                "agents": list(self._agents.keys()),
                "timestamp": time.time()
            },
            source="orchestrator"
        )

        logger.info("Jarvis ready!")
        logger.info("Hotkeys: Alt+J toggle overlay | Alt+V vision | Alt+P pause | Alt+N save note")

    async def _init_security(self) -> None:
        """Initialise security components first."""
        from backend.security.injection_detector import InjectionDetector
        from backend.security.content_sanitiser import ContentSanitiser
        from backend.security.approval_manager import ApprovalManager
        from backend.security.security_agent import SecurityAgent

        self.approval_manager = ApprovalManager(self.settings, message_bus=self.bus)

        self.security_agent = SecurityAgent(
            self.settings,
            message_bus=self.bus,
            approval_manager=self.approval_manager
        )
        await self.security_agent.start()
        self._agents["security"] = self.security_agent

    async def _init_memory(self) -> None:
        """Initialise memory layer."""
        from backend.memory.memory_manager import MemoryManager
        self.memory_manager = MemoryManager(self.settings)

    async def _init_agents(self) -> None:
        """Initialise all agents."""
        # Perceive layer
        from backend.agents.perceive.context_detector import ContextDetectorAgent
        from backend.agents.perceive.reader_agent import ReaderAgent
        from backend.agents.perceive.voice_agent import VoiceAgent
        from backend.agents.perceive.audio_agent import AudioAgent
        from backend.agents.perceive.highlight_agent import HighlightAgent
        from backend.agents.perceive.vision_agent import VisionAgent

        # Understand layer
        from backend.agents.understand.query_agent import QueryAgent
        from backend.agents.understand.coding_agent import CodingAgent
        from backend.agents.understand.lecture_agent import LectureAgent
        from backend.agents.understand.reading_agent import ReadingAgent
        from backend.agents.understand.research_agent import ResearchAgent
        from backend.agents.understand.quiz_agent import QuizAgent
        from backend.agents.understand.competition_agent import CompetitionAgent
        from backend.agents.understand.meeting_agent import MeetingAgent
        from backend.agents.understand.social_agent import SocialAgent
        from backend.agents.understand.deck_agent import DeckAgent

        # Act layer
        from backend.agents.act.notes_agent import NotesAgent
        from backend.agents.act.code_execution_agent import CodeExecutionAgent
        from backend.agents.act.search_agent import SearchAgent
        from backend.agents.act.file_agent import FileAgent

        # Quality layer
        from backend.agents.quality.cross_check_agent import CrossCheckAgent
        from backend.agents.quality.audit_agent import AuditAgent

        # Core
        from backend.core.personalisation_agent import PersonalisationAgent

        common = dict(
            settings=self.settings,
            message_bus=self.bus,
        )

        # Instantiate all agents
        agents_to_build = [
            ("context_detector", ContextDetectorAgent(**common, model_manager=self.model_manager)),
            ("reader", ReaderAgent(**common, security_agent=self.security_agent)),
            ("voice", VoiceAgent(**common, model_manager=self.model_manager)),
            ("audio", AudioAgent(**common, model_manager=self.model_manager)),
            ("highlight", HighlightAgent(**common)),
            ("vision", VisionAgent(**common, model_manager=self.model_manager, security_agent=self.security_agent)),
            ("query", QueryAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager, security_agent=self.security_agent)),
            ("coding", CodingAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("lecture", LectureAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("reading", ReadingAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("research", ResearchAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("quiz", QuizAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("competition", CompetitionAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("meeting", MeetingAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager, approval_manager=self.approval_manager)),
            ("social", SocialAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("deck", DeckAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager, approval_manager=self.approval_manager)),
            ("notes", NotesAgent(**common, memory_manager=self.memory_manager)),
            ("code_execution", CodeExecutionAgent(**common, approval_manager=self.approval_manager)),
            ("search", SearchAgent(**common, model_manager=self.model_manager, memory_manager=self.memory_manager)),
            ("file", FileAgent(**common, approval_manager=self.approval_manager)),
            ("cross_check", CrossCheckAgent(**common, memory_manager=self.memory_manager)),
            ("audit", AuditAgent(**common, memory_manager=self.memory_manager)),
            ("personalisation", PersonalisationAgent(**common, preference_memory=self.memory_manager.preference if self.memory_manager else None)),
        ]

        for name, agent in agents_to_build:
            self._agents[name] = agent
            if self.mode_manager:
                self.mode_manager.register_agent(name, agent)

        # Start all agents (they self-manage activation via context events)
        for name, agent in agents_to_build:
            try:
                await agent.start()
                logger.debug(f"Started agent: {name}")
            except Exception as e:
                logger.error(f"Failed to start agent {name}: {e}", exc_info=True)
                # Continue - degraded mode

    async def _start_websocket_server(self) -> None:
        """Start WebSocket server for overlay communication."""
        try:
            import websockets

            ws_cfg = self.settings.get("overlay", {})
            host = ws_cfg.get("host", "localhost")
            port = ws_cfg.get("websocket_port", 8765)

            self._ws_server = await websockets.serve(
                self._ws_handler,
                host, port,
                ping_interval=20,
                ping_timeout=10
            )
            logger.info(f"WebSocket server: ws://{host}:{port}")

            # Subscribe to overlay events to forward to clients
            self.bus.subscribe("overlay.*", self._forward_to_overlay)
            self.bus.subscribe("security.alert", self._forward_to_overlay)
            self.bus.subscribe("system.*", self._forward_to_overlay)
            self.bus.subscribe("vision.state_changed", self._forward_to_overlay)

        except ImportError:
            logger.error("websockets library not available - overlay won't connect")
        except Exception as e:
            logger.error(f"WebSocket server error: {e}")

    async def _ws_handler(self, websocket, path: str = "/") -> None:
        """Handle a new WebSocket connection from overlay."""
        self._ws_connections.add(websocket)
        client_addr = websocket.remote_address
        logger.info(f"Overlay connected: {client_addr}")

        # Send initial state
        await self._send_to_client(websocket, {
            "type": "system.ready",
            "mode": self.resource_manager.current_mode.value if self.resource_manager else "normal",
            "agents": list(self._agents.keys()),
            "timestamp": time.time()
        })

        try:
            async for raw_msg in websocket:
                await self._handle_overlay_message(raw_msg, websocket)
        except Exception as e:
            logger.debug(f"Overlay connection closed: {e}")
        finally:
            self._ws_connections.discard(websocket)
            logger.info(f"Overlay disconnected: {client_addr}")

    async def _handle_overlay_message(self, raw_msg: str, websocket) -> None:
        """Handle messages coming from the overlay."""
        import json
        try:
            msg = json.loads(raw_msg)
            msg_type = msg.get("type", "")

            if msg_type == "user_input":
                await self.bus.publish(
                    "highlight.captured",
                    {"text": msg.get("text", ""), "source": "overlay_input"},
                    priority=Priority.CRITICAL,
                    source="overlay"
                )

            elif msg_type == "approval_response":
                await self.bus.publish(
                    "overlay.user_response",
                    {
                        "request_id": msg.get("request_id", ""),
                        "approved": msg.get("approved", False),
                        "action_type": msg.get("action_type", "")
                    },
                    source="overlay"
                )

            elif msg_type == "hotkey":
                action = msg.get("action", "")
                await self.bus.publish(
                    f"hotkey.{action}",
                    msg,
                    priority=Priority.CRITICAL,
                    source="overlay"
                )

            elif msg_type == "toggle_vision":
                await self.bus.publish("hotkey.vision_toggle", {}, source="overlay")

            elif msg_type == "toggle_audio":
                agent = self._agents.get("audio")
                if agent:
                    if getattr(agent, '_paused', False):
                        agent._paused = False
                    else:
                        agent._paused = True

            elif msg_type == "get_status":
                snapshot = self.resource_manager.get_snapshot() if self.resource_manager else None
                status = {
                    "type": "status",
                    "mode": self.resource_manager.current_mode.value if self.resource_manager else "normal",
                    "gpu_util": snapshot.gpu_util_percent if snapshot else 0,
                    "vram_used": snapshot.vram_used_mb if snapshot else 0,
                    "vram_total": snapshot.vram_total_mb if snapshot else 8192,
                    "cpu": snapshot.cpu_percent if snapshot else 0,
                    "ram_used": snapshot.ram_used_mb if snapshot else 0,
                    "agents": self.mode_manager.get_all_states() if self.mode_manager else {}
                }
                await self._send_to_client(websocket, status)

        except Exception as e:
            logger.error(f"Overlay message error: {e}")

    async def _forward_to_overlay(self, msg) -> None:
        """Forward a bus message to all connected overlay clients."""
        if not self._ws_connections:
            return

        import json
        data = msg.data if isinstance(msg.data, dict) else {"data": msg.data}
        payload = {
            "type": msg.topic,
            "source": msg.source,
            **data
        }

        dead = set()
        for ws in self._ws_connections.copy():
            try:
                await ws.send(json.dumps(payload))
            except Exception:
                dead.add(ws)

        self._ws_connections -= dead

    async def _send_to_client(self, ws, data: dict) -> None:
        import json
        try:
            await ws.send(json.dumps(data))
        except Exception:
            self._ws_connections.discard(ws)

    async def _on_resource_mode_change(self, old_mode: SystemMode, new_mode: SystemMode) -> None:
        """Handle resource manager mode changes."""
        if self.mode_manager:
            await self.mode_manager.transition_to_mode(new_mode)

        # Notify overlay
        await self.bus.publish(
            "system.mode_changed",
            {"mode": new_mode.value, "previous": old_mode.value},
            source="orchestrator"
        )

        if new_mode == SystemMode.GAMING:
            await self.bus.publish(
                "overlay.notification",
                {"text": "Game mode: Jarvis stepped back", "type": "info"},
                source="orchestrator"
            )

    async def _on_security_pause(self, msg) -> None:
        """Pause all non-security agents on security alert."""
        reason = (msg.data or {}).get("reason", "Security threat") if isinstance(msg.data, dict) else "Security threat"
        logger.warning(f"System pause requested: {reason}")

        for name, agent in self._agents.items():
            if name not in ("security", "audit"):
                try:
                    if hasattr(agent, "suspend"):
                        await agent.suspend()
                except Exception as e:
                    logger.error(f"Error suspending {name}: {e}")

        await self.bus.publish(
            "overlay.notification",
            {"text": f"System paused: {reason}", "type": "warning"},
            source="orchestrator"
        )

    async def _on_user_response(self, msg) -> None:
        """Route user approval responses to ApprovalManager."""
        if self.approval_manager:
            data = msg.data if isinstance(msg.data, dict) else {}
            request_id = data.get("request_id", "")
            approved = data.get("approved", False)
            if request_id:
                await self.approval_manager.user_respond(request_id, approved)

    async def _on_hotkey(self, msg) -> None:
        """Handle global hotkey events."""
        action = msg.topic.replace("hotkey.", "")

        if action == "pause_toggle":
            await self._toggle_pause()
        elif action == "game_mode":
            if self.resource_manager:
                current = self.resource_manager.current_mode
                if current == SystemMode.GAMING:
                    await self.resource_manager.set_mode(SystemMode.NORMAL)
                else:
                    await self.resource_manager.set_mode(SystemMode.GAMING)
        elif action == "save_notes":
            notes_agent = self._agents.get("notes")
            if notes_agent:
                await self.bus.publish("hotkey.save_notes", {}, source="hotkey")

    async def _toggle_pause(self) -> None:
        """Toggle system pause state."""
        for name, agent in self._agents.items():
            if name not in ("security", "context_detector", "audit"):
                try:
                    if hasattr(agent, '_paused'):
                        agent._paused = not agent._paused
                except Exception:
                    pass

    async def _setup_hotkeys(self) -> None:
        """Register global hotkeys."""
        try:
            import keyboard

            hotkey_map = {
                "alt+j": "overlay_toggle",
                "alt+h": "highlight_manual",
                "alt+v": "vision_toggle",
                "alt+p": "pause_toggle",
                "alt+g": "game_mode",
                "alt+n": "save_notes",
            }

            for combo, action in hotkey_map.items():
                try:
                    keyboard.add_hotkey(
                        combo,
                        lambda a=action: asyncio.run_coroutine_threadsafe(
                            self.bus.publish(f"hotkey.{a}", {}, source="keyboard"),
                            asyncio.get_event_loop()
                        )
                    )
                except Exception as e:
                    logger.warning(f"Could not register hotkey {combo}: {e}")

            logger.info("Global hotkeys registered")

        except ImportError:
            logger.warning("keyboard library not available - hotkeys disabled")
        except Exception as e:
            logger.error(f"Hotkey setup error: {e}")

    async def stop(self) -> None:
        """Graceful shutdown of all components."""
        logger.info("Jarvis shutting down...")
        self._running = False

        # Stop agents in reverse order
        for name, agent in reversed(list(self._agents.items())):
            try:
                if hasattr(agent, "stop"):
                    await agent.stop()
            except Exception as e:
                logger.error(f"Error stopping {name}: {e}")

        if self.model_manager:
            await self.model_manager.stop()

        if self.resource_manager:
            await self.resource_manager.stop()

        if self._ws_server:
            self._ws_server.close()
            await self._ws_server.wait_closed()

        await self.bus.stop()
        logger.info("Jarvis shutdown complete")

    def get_status(self) -> dict:
        """Return current system status."""
        snapshot = self.resource_manager.get_snapshot() if self.resource_manager else None
        return {
            "running": self._running,
            "mode": self.resource_manager.current_mode.value if self.resource_manager else "unknown",
            "agents": self.mode_manager.get_all_states() if self.mode_manager else {},
            "models": self.model_manager.get_model_states() if self.model_manager else {},
            "vram_used": snapshot.vram_used_mb if snapshot else 0,
            "ws_clients": len(self._ws_connections)
        }
