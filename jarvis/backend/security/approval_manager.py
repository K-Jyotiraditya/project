"""
Approval manager - handles dual approval flow (Security + User).
Every action requires security clearance AND user confirmation.
Auto-denies after 30 second timeout.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)


class ApprovalStatus(Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    TIMEOUT = "timeout"
    SECURITY_BLOCKED = "security_blocked"


class RiskLevel(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass
class ApprovalRequest:
    """A pending action awaiting approval."""
    request_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    agent: str = ""
    action_type: str = ""
    description: str = ""
    action_data: Dict[str, Any] = field(default_factory=dict)
    risk_level: RiskLevel = RiskLevel.LOW
    reversible: bool = True
    preview: str = ""
    created_at: float = field(default_factory=time.monotonic)
    status: ApprovalStatus = ApprovalStatus.PENDING
    timeout_seconds: float = 30.0
    security_approved: bool = False
    user_approved: Optional[bool] = None


class ApprovalManager:
    """
    Manages the dual-approval workflow for all Jarvis actions.

    Flow:
    1. Agent requests approval via request_approval()
    2. SecurityAgent evaluates and sets security_approved
    3. Request sent to overlay for user confirmation
    4. User has 30 seconds to approve/deny (auto-deny on timeout)
    5. Result returned to requesting agent
    """

    def __init__(self, settings: dict, message_bus=None):
        self.settings = settings
        self.bus = message_bus
        self._timeout = settings.get("security", {}).get("auto_deny_timeout_seconds", 30)
        self._pending: Dict[str, ApprovalRequest] = {}
        self._futures: Dict[str, asyncio.Future] = {}

    async def request_approval(
        self,
        agent: str,
        action_type: str,
        description: str,
        action_data: Dict[str, Any],
        risk_level: RiskLevel = RiskLevel.LOW,
        reversible: bool = True,
        preview: str = ""
    ) -> ApprovalStatus:
        """
        Request approval for an action.
        Returns ApprovalStatus when resolved (approved/denied/timeout).
        """
        request = ApprovalRequest(
            agent=agent,
            action_type=action_type,
            description=description,
            action_data=action_data,
            risk_level=risk_level,
            reversible=reversible,
            preview=preview,
            timeout_seconds=self._timeout
        )

        self._pending[request.request_id] = request
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._futures[request.request_id] = future

        logger.info(
            f"Approval requested [{request.request_id}]: {action_type} "
            f"from {agent} (risk={risk_level.value})"
        )

        # Send to overlay for user confirmation
        if self.bus:
            await self.bus.publish(
                "overlay.confirmation_request",
                {
                    "request_id": request.request_id,
                    "agent": agent,
                    "action_type": action_type,
                    "description": description,
                    "risk_level": risk_level.value,
                    "reversible": reversible,
                    "preview": preview,
                    "timeout_seconds": self._timeout
                },
                source="approval_manager"
            )

        # Wait for response with timeout
        try:
            result = await asyncio.wait_for(future, timeout=self._timeout + 2)
            return result
        except asyncio.TimeoutError:
            request.status = ApprovalStatus.TIMEOUT
            logger.warning(
                f"Approval timeout [{request.request_id}]: auto-denied "
                f"'{action_type}' from {agent}"
            )
            self._cleanup(request.request_id)
            # Notify overlay that request timed out
            if self.bus:
                await self.bus.publish(
                    "overlay.confirmation_timeout",
                    {"request_id": request.request_id},
                    source="approval_manager"
                )
            return ApprovalStatus.TIMEOUT

    async def security_evaluate(self, request_id: str, approved: bool, reason: str = "") -> None:
        """SecurityAgent calls this to set security clearance."""
        request = self._pending.get(request_id)
        if request is None:
            return

        request.security_approved = approved
        if not approved:
            request.status = ApprovalStatus.SECURITY_BLOCKED
            logger.warning(
                f"Security BLOCKED action [{request_id}]: {reason}"
            )
            future = self._futures.get(request_id)
            if future and not future.done():
                future.set_result(ApprovalStatus.SECURITY_BLOCKED)
            self._cleanup(request_id)

    async def user_respond(self, request_id: str, approved: bool) -> None:
        """Called when user clicks Allow/Deny in overlay."""
        request = self._pending.get(request_id)
        if request is None:
            logger.warning(f"No pending request for ID {request_id}")
            return

        if not request.security_approved and approved:
            logger.warning(
                f"User approved [{request_id}] but security not cleared - denying"
            )
            approved = False

        request.user_approved = approved
        request.status = ApprovalStatus.APPROVED if approved else ApprovalStatus.DENIED

        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.DENIED
        logger.info(f"User responded [{request_id}]: {status.value}")

        future = self._futures.get(request_id)
        if future and not future.done():
            future.set_result(status)

        self._cleanup(request_id)

    def _cleanup(self, request_id: str) -> None:
        """Remove resolved request from pending."""
        self._pending.pop(request_id, None)
        self._futures.pop(request_id, None)

    def get_pending_requests(self) -> Dict[str, ApprovalRequest]:
        """Return all pending requests (for overlay display)."""
        now = time.monotonic()
        # Filter out expired ones
        return {
            rid: req for rid, req in self._pending.items()
            if now - req.created_at < req.timeout_seconds + 5
        }
