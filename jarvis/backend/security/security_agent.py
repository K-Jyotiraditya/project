"""
SecurityAgent - CRITICAL isolated security monitor.
Runs as a separate process (can also be used as a module).
Monitors all inputs/outputs for threats.
Cannot be paused or overridden by other agents.
"""

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

# Add parent to path when running as standalone process
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from backend.security.injection_detector import InjectionDetector, ThreatLevel
from backend.security.content_sanitiser import ContentSanitiser

logger = logging.getLogger(__name__)


class AlertLevel(Enum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class SecurityEvent:
    """A security event log entry."""
    timestamp: float
    alert_level: str
    event_type: str
    source: str
    description: str
    details: Dict[str, Any]
    action_taken: str


class SecurityAgent:
    """
    Security monitor for Jarvis.

    Responsibilities:
    - Scan all content for prompt injection
    - Monitor for sensitive contexts (passwords, banking)
    - Evaluate all action approval requests
    - Maintain security audit trail
    - Auto-pause system on HIGH/CRITICAL threats

    This agent starts FIRST and cannot be stopped by any other component.
    """

    def __init__(self, settings: dict, message_bus=None, approval_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.approval_manager = approval_manager
        self._running = False
        self._paused = False  # Main system pause (not security itself)
        self._task: Optional[asyncio.Task] = None
        self._name = "security"

        # Security components
        custom_patterns = settings.get("security", {}).get("injection_patterns", [])
        self._detector = InjectionDetector(custom_patterns=custom_patterns)
        self._sanitiser = ContentSanitiser(settings)

        # Audit log
        self._log_dir = Path("jarvis/backend/logs/security")
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._event_log: List[SecurityEvent] = []
        self._max_in_memory = 1000

        # Threat counters
        self._threat_counts = {level.value: 0 for level in AlertLevel}

    async def start(self) -> None:
        """Start security agent - always first, never stopped."""
        self._running = True

        # Subscribe to all messages for monitoring
        if self.bus:
            self.bus.subscribe("screen.*", self._on_screen_content)
            self.bus.subscribe("voice.transcribed", self._on_voice_input)
            self.bus.subscribe("highlight.captured", self._on_highlight)
            self.bus.subscribe("action.request", self._on_action_request)
            self.bus.subscribe("overlay.user_response", self._on_user_response)

        self._task = asyncio.create_task(
            self._monitor_loop(), name="security_agent_monitor"
        )
        await self._log_event(
            AlertLevel.INFO,
            "security.start",
            "system",
            "Security agent started - monitoring active",
            {}
        )
        logger.info("SecurityAgent started - all channels monitored")

    async def stop(self) -> None:
        """
        Security agent does NOT fully stop.
        Only call this on full system shutdown.
        """
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._flush_logs()
        logger.info("SecurityAgent stopped (system shutdown)")

    # Security agent CANNOT be suspended by ModeManager
    async def suspend(self) -> None:
        logger.warning("Attempted to suspend SecurityAgent - IGNORED")

    async def resume(self) -> None:
        pass  # Always running

    async def _monitor_loop(self) -> None:
        """Background monitoring loop."""
        while self._running:
            try:
                await self._periodic_checks()
            except Exception as e:
                logger.error(f"Security monitor loop error: {e}", exc_info=True)
            await asyncio.sleep(5.0)

    async def _periodic_checks(self) -> None:
        """Periodic security health checks."""
        # Flush logs every 5 minutes
        if int(time.monotonic()) % 300 < 5:
            await self._flush_logs()

    async def scan_content(
        self,
        content: str,
        source: str = "unknown",
        context: str = ""
    ) -> tuple[bool, str]:
        """
        Scan content for threats.
        Returns (is_safe, sanitised_content).
        """
        result = self._detector.scan(content, source=source)

        if not result.is_safe:
            level = self._threat_to_alert_level(result.threat_level)
            await self._log_event(
                level,
                "injection.detected",
                source,
                result.explanation,
                {
                    "patterns": result.matched_patterns,
                    "score": result.risk_score,
                    "context": context
                }
            )

            # Auto-pause on HIGH/CRITICAL
            if level in (AlertLevel.HIGH, AlertLevel.CRITICAL):
                await self._trigger_pause(
                    f"Injection threat detected from {source}: {result.threat_level.value}"
                )

        return result.is_safe, result.sanitised_content

    async def check_sensitive_context(
        self,
        window_title: str = "",
        url: str = "",
        process_name: str = "",
        control_type: str = ""
    ) -> tuple[bool, Optional[str]]:
        """Check if current context is sensitive and should pause vision/reader."""
        is_sensitive, reason = self._sanitiser.check_sensitive_context(
            window_title=window_title,
            url=url,
            process_name=process_name,
            control_type=control_type
        )

        if is_sensitive:
            await self._log_event(
                AlertLevel.INFO,
                "sensitive.context",
                "context_detector",
                f"Sensitive context: {reason}",
                {"title": window_title, "url": url, "process": process_name}
            )
            # Notify agents to pause vision/reader
            if self.bus:
                await self.bus.publish(
                    "security.pause_vision",
                    {"reason": reason},
                    source=self._name
                )

        return is_sensitive, reason

    async def evaluate_action(
        self,
        request_id: str,
        action_type: str,
        action_data: Dict[str, Any]
    ) -> tuple[bool, str]:
        """
        Evaluate whether an action is safe to execute.
        Called by ApprovalManager before user confirmation.
        """
        # Check action is in allowlist
        is_valid, reason = self._sanitiser.validate_action_output(action_type, action_data)

        if not is_valid:
            await self._log_event(
                AlertLevel.HIGH,
                "action.blocked",
                "approval_manager",
                f"Invalid action blocked: {reason}",
                {"action_type": action_type, "data": str(action_data)[:200]}
            )
            if self.approval_manager:
                await self.approval_manager.security_evaluate(
                    request_id, False, reason
                )
            return False, reason

        await self._log_event(
            AlertLevel.INFO,
            "action.approved",
            "approval_manager",
            f"Action security-cleared: {action_type}",
            {"request_id": request_id}
        )

        if self.approval_manager:
            await self.approval_manager.security_evaluate(request_id, True, "")

        return True, "Security approved"

    async def _on_screen_content(self, msg) -> None:
        """Monitor screen content for threats."""
        content = str(msg.data.get("text", "") if isinstance(msg.data, dict) else msg.data)
        if len(content) > 100:  # Skip trivial content
            await self.scan_content(content, source="screen", context="reader_agent")

    async def _on_voice_input(self, msg) -> None:
        """Monitor voice transcriptions."""
        text = str(msg.data.get("text", "") if isinstance(msg.data, dict) else msg.data)
        # Voice from user is trusted but we still check for weirdness
        result = self._detector.scan(text, source="voice")
        if result.threat_level in (ThreatLevel.HIGH, ThreatLevel.CRITICAL):
            logger.warning(f"Suspicious voice input: {result.matched_patterns}")

    async def _on_highlight(self, msg) -> None:
        """Monitor highlighted/clipboard text."""
        content = str(msg.data.get("text", "") if isinstance(msg.data, dict) else msg.data)
        await self.scan_content(content, source="clipboard/highlight")

    async def _on_action_request(self, msg) -> None:
        """Evaluate action requests."""
        data = msg.data if isinstance(msg.data, dict) else {}
        request_id = data.get("request_id", "")
        action_type = data.get("action_type", "")
        action_data = data.get("action_data", {})

        if request_id:
            await self.evaluate_action(request_id, action_type, action_data)

    async def _on_user_response(self, msg) -> None:
        """Handle user approval responses."""
        data = msg.data if isinstance(msg.data, dict) else {}
        request_id = data.get("request_id", "")
        approved = data.get("approved", False)

        if self.approval_manager and request_id:
            await self.approval_manager.user_respond(request_id, approved)

    async def _trigger_pause(self, reason: str) -> None:
        """Pause the main system due to security threat."""
        logger.warning(f"SECURITY PAUSE: {reason}")
        if self.bus:
            await self.bus.publish(
                "security.system_pause",
                {"reason": reason},
                source=self._name
            )
        await self._log_event(
            AlertLevel.CRITICAL,
            "system.paused",
            self._name,
            f"System paused: {reason}",
            {}
        )

    def _threat_to_alert_level(self, threat: ThreatLevel) -> AlertLevel:
        """Map injection threat level to alert level."""
        mapping = {
            ThreatLevel.SAFE: AlertLevel.INFO,
            ThreatLevel.INFO: AlertLevel.INFO,
            ThreatLevel.LOW: AlertLevel.LOW,
            ThreatLevel.MEDIUM: AlertLevel.MEDIUM,
            ThreatLevel.HIGH: AlertLevel.HIGH,
            ThreatLevel.CRITICAL: AlertLevel.CRITICAL,
        }
        return mapping.get(threat, AlertLevel.MEDIUM)

    async def _log_event(
        self,
        level: AlertLevel,
        event_type: str,
        source: str,
        description: str,
        details: Dict[str, Any]
    ) -> None:
        """Log a security event to memory and disk."""
        self._threat_counts[level.value] = self._threat_counts.get(level.value, 0) + 1

        event = SecurityEvent(
            timestamp=time.time(),
            alert_level=level.value,
            event_type=event_type,
            source=source,
            description=description,
            details=details,
            action_taken="logged"
        )

        self._event_log.append(event)
        if len(self._event_log) > self._max_in_memory:
            self._event_log.pop(0)

        if level in (AlertLevel.HIGH, AlertLevel.CRITICAL):
            logger.warning(f"SECURITY [{level.value}] {event_type}: {description}")
            # Write immediately for high severity
            await self._write_event(event)

        # Notify overlay for non-INFO events
        if self.bus and level != AlertLevel.INFO:
            await self.bus.publish(
                "security.alert",
                {
                    "level": level.value,
                    "event_type": event_type,
                    "description": description
                },
                source=self._name
            )

    async def _write_event(self, event: SecurityEvent) -> None:
        """Write a single event to the log file."""
        try:
            today = time.strftime("%Y-%m-%d")
            log_file = self._log_dir / f"security_{today}.jsonl"
            line = json.dumps({
                "timestamp": event.timestamp,
                "level": event.alert_level,
                "type": event.event_type,
                "source": event.source,
                "description": event.description,
                "details": event.details,
            }) + "\n"

            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                None,
                lambda: log_file.open("a", encoding="utf-8").write(line)
            )
        except Exception as e:
            logger.error(f"Failed to write security log: {e}")

    async def _flush_logs(self) -> None:
        """Flush buffered events to disk."""
        if not self._event_log:
            return
        for event in self._event_log[-50:]:  # Write last 50 events
            await self._write_event(event)

    def get_threat_summary(self) -> Dict[str, int]:
        """Return threat count summary."""
        return dict(self._threat_counts)


# ---- Standalone process entry point ----
async def run_security_process(ipc_port: int = 8766):
    """
    Run security agent as a completely separate process.
    Communicates with main process via local WebSocket.
    """
    import websockets
    import yaml

    logging.basicConfig(level=logging.INFO)

    # Load settings
    settings_path = Path("jarvis/backend/config/settings.yaml")
    try:
        with open(settings_path) as f:
            settings = yaml.safe_load(f)
    except Exception:
        settings = {}

    agent = SecurityAgent(settings)
    await agent.start()

    logger.info(f"Security process listening on port {ipc_port}")

    async def handle_ipc(websocket, path):
        """Handle IPC messages from main process."""
        async for raw_msg in websocket:
            try:
                msg = json.loads(raw_msg)
                msg_type = msg.get("type", "")

                if msg_type == "scan_content":
                    is_safe, sanitised = await agent.scan_content(
                        msg.get("content", ""),
                        source=msg.get("source", "unknown")
                    )
                    await websocket.send(json.dumps({
                        "type": "scan_result",
                        "is_safe": is_safe,
                        "sanitised": sanitised
                    }))

                elif msg_type == "check_context":
                    is_sensitive, reason = await agent.check_sensitive_context(
                        window_title=msg.get("window_title", ""),
                        url=msg.get("url", ""),
                        process_name=msg.get("process_name", ""),
                        control_type=msg.get("control_type", "")
                    )
                    await websocket.send(json.dumps({
                        "type": "context_result",
                        "is_sensitive": is_sensitive,
                        "reason": reason
                    }))

            except Exception as e:
                logger.error(f"IPC handler error: {e}")

    async with websockets.serve(handle_ipc, "localhost", ipc_port):
        await asyncio.Future()  # Run forever


if __name__ == "__main__":
    asyncio.run(run_security_process())
