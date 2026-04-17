"""
AuditAgent - Silently logs all agent actions and decisions.
Tracks suggestions, acceptance/rejection, outcomes.
Generates weekly productivity reports.
"""

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class AuditAgent:
    """
    Silent audit logger for all agent actions.
    Data feeds PreferenceMemory for personalisation.
    """

    def __init__(self, settings: dict, message_bus=None, memory_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.memory = memory_manager
        self._running = False
        self._name = "audit"

        self._audit_dir = Path("jarvis/backend/logs/audit")
        self._audit_dir.mkdir(parents=True, exist_ok=True)
        self._buffer = []
        self._flush_interval = 30.0
        self._last_flush = 0.0
        self._task: Optional[asyncio.Task] = None

        if self.bus:
            self.bus.subscribe("overlay.response", self._on_response)
            self.bus.subscribe("overlay.user_response", self._on_user_response)
            self.bus.subscribe("context.changed", self._on_context)

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._flush_loop(), name="audit_flush")
        logger.info("AuditAgent started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._flush()

    async def suspend(self) -> None:
        self._running = False

    async def resume(self) -> None:
        self._running = True
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._flush_loop())

    async def _on_response(self, msg) -> None:
        data = msg.data if isinstance(msg.data, dict) else {}
        self._buffer.append({
            "timestamp": time.time(),
            "event": "response_shown",
            "agent": data.get("agent", "unknown"),
            "source": data.get("source", ""),
            "text_length": len(data.get("text", "")),
            "confidence": data.get("confidence", None),
            "requires_confirmation": data.get("requires_confirmation", False)
        })

    async def _on_user_response(self, msg) -> None:
        data = msg.data if isinstance(msg.data, dict) else {}
        approved = data.get("approved", False)

        self._buffer.append({
            "timestamp": time.time(),
            "event": "user_decision",
            "request_id": data.get("request_id", ""),
            "approved": approved
        })

        # Update preference memory
        if self.memory:
            agent = data.get("agent", "unknown")
            await self.memory.preference.log_suggestion(
                agent=agent,
                suggestion_type=data.get("action_type", "response"),
                accepted=approved
            )

    async def _on_context(self, msg) -> None:
        data = msg.data if isinstance(msg.data, dict) else {}
        self._buffer.append({
            "timestamp": time.time(),
            "event": "context_change",
            "context": data.get("context", ""),
            "previous": data.get("previous", "")
        })

    async def _flush_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._flush_interval)
            await self._flush()

    async def _flush(self) -> None:
        if not self._buffer:
            return

        batch = self._buffer.copy()
        self._buffer.clear()

        today = time.strftime("%Y-%m-%d")
        log_file = self._audit_dir / f"audit_{today}.jsonl"

        loop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: self._write_batch(log_file, batch)
            )
        except Exception as e:
            logger.error(f"Audit flush error: {e}")

    def _write_batch(self, filepath: Path, batch: list) -> None:
        with open(filepath, "a", encoding="utf-8") as f:
            for entry in batch:
                f.write(json.dumps(entry) + "\n")

    async def generate_weekly_report(self) -> str:
        """Generate a productivity report from the last 7 days of audit logs."""
        report_lines = ["# Jarvis Weekly Productivity Report\n"]

        # Count events per context
        context_counts = {}
        response_count = 0
        approval_count = 0
        denial_count = 0

        week_ago = time.time() - 86400 * 7

        for i in range(7):
            day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * i))
            log_file = self._audit_dir / f"audit_{day}.jsonl"
            if not log_file.exists():
                continue
            try:
                with open(log_file, "r") as f:
                    for line in f:
                        try:
                            entry = json.loads(line)
                            if entry.get("timestamp", 0) < week_ago:
                                continue
                            event = entry.get("event", "")
                            if event == "response_shown":
                                response_count += 1
                            elif event == "user_decision":
                                if entry.get("approved"):
                                    approval_count += 1
                                else:
                                    denial_count += 1
                            elif event == "context_change":
                                ctx = entry.get("context", "unknown")
                                context_counts[ctx] = context_counts.get(ctx, 0) + 1
                        except Exception:
                            pass
            except Exception:
                pass

        total_decisions = approval_count + denial_count
        accept_rate = approval_count / total_decisions if total_decisions > 0 else 0

        report_lines.append(f"**Period**: Last 7 days")
        report_lines.append(f"**Responses shown**: {response_count}")
        report_lines.append(f"**Actions approved**: {approval_count}")
        report_lines.append(f"**Actions denied**: {denial_count}")
        report_lines.append(f"**Acceptance rate**: {accept_rate:.0%}")

        if context_counts:
            top_contexts = sorted(context_counts.items(), key=lambda x: -x[1])[:5]
            report_lines.append("\n**Most active contexts:**")
            for ctx, count in top_contexts:
                report_lines.append(f"- {ctx}: {count} sessions")

        return "\n".join(report_lines)
