"""
Central async message bus for Jarvis.
Implements a priority queue-based pub/sub system using asyncio.
All inter-agent communication flows through here.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


class Priority(IntEnum):
    """Message priority levels - lower number = higher priority."""
    CRITICAL = 0   # Voice commands, highlight queries, security alerts
    HIGH = 2       # Errors, urgent suggestions
    NORMAL = 5     # Lecture notes, page summaries
    LOW = 9        # Background memory operations
    BACKGROUND = 10  # Audit logging


@dataclass(order=True)
class Message:
    """A message on the bus. Sortable by priority then timestamp."""
    priority: int
    timestamp: float = field(default_factory=time.monotonic, compare=False)
    topic: str = field(default="", compare=False)
    data: Any = field(default=None, compare=False)
    source: str = field(default="unknown", compare=False)
    message_id: str = field(default="", compare=False)

    def __post_init__(self):
        if not self.message_id:
            import uuid
            self.message_id = str(uuid.uuid4())[:8]


class MessageBus:
    """
    Async priority message bus.

    Usage:
        bus = MessageBus()
        bus.subscribe("screen.changed", handler_fn)
        await bus.publish("screen.changed", {"text": "..."}, priority=Priority.NORMAL)
    """

    def __init__(self, max_queue_size: int = 1000):
        self._subscribers: Dict[str, List[Callable]] = {}
        self._wildcard_subscribers: List[Callable] = []
        self._queue: asyncio.PriorityQueue = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._running = False
        self._dispatch_task: Optional[asyncio.Task] = None
        self._stats = {"published": 0, "dispatched": 0, "dropped": 0}

    def subscribe(self, topic: str, handler: Callable) -> None:
        """Subscribe a handler to a topic. Use '*' for all messages."""
        if topic == "*":
            if handler not in self._wildcard_subscribers:
                self._wildcard_subscribers.append(handler)
        else:
            if topic not in self._subscribers:
                self._subscribers[topic] = []
            if handler not in self._subscribers[topic]:
                self._subscribers[topic].append(handler)
        logger.debug(f"Subscribed {handler.__name__ if hasattr(handler, '__name__') else handler} to '{topic}'")

    def unsubscribe(self, topic: str, handler: Callable) -> None:
        """Remove a subscription."""
        if topic == "*":
            self._wildcard_subscribers = [h for h in self._wildcard_subscribers if h != handler]
        elif topic in self._subscribers:
            self._subscribers[topic] = [h for h in self._subscribers[topic] if h != handler]

    async def publish(
        self,
        topic: str,
        data: Any = None,
        priority: int = Priority.NORMAL,
        source: str = "unknown"
    ) -> None:
        """Publish a message. Non-blocking, enqueues immediately."""
        msg = Message(priority=priority, topic=topic, data=data, source=source)
        try:
            self._queue.put_nowait(msg)
            self._stats["published"] += 1
            logger.debug(f"Published [{priority}] {topic} from {source}")
        except asyncio.QueueFull:
            self._stats["dropped"] += 1
            logger.warning(f"Message bus full, dropped [{priority}] {topic}")

    async def _dispatch_loop(self) -> None:
        """Main dispatch loop. Processes messages in priority order."""
        logger.info("Message bus dispatch loop started")
        while self._running:
            try:
                # Wait up to 1 second so we can check _running flag
                try:
                    msg = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue

                await self._dispatch_message(msg)
                self._queue.task_done()
                self._stats["dispatched"] += 1

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Dispatch loop error: {e}", exc_info=True)

        logger.info("Message bus dispatch loop stopped")

    async def _dispatch_message(self, msg: Message) -> None:
        """Deliver a message to all relevant subscribers."""
        handlers: List[Callable] = []

        # Exact topic subscribers
        if msg.topic in self._subscribers:
            handlers.extend(self._subscribers[msg.topic])

        # Prefix wildcard: "screen.*" matches "screen.changed"
        for pattern, subs in self._subscribers.items():
            if pattern.endswith("*") and msg.topic.startswith(pattern[:-1]):
                handlers.extend(subs)

        # Global wildcard subscribers
        handlers.extend(self._wildcard_subscribers)

        # Deduplicate while preserving order
        seen: Set[int] = set()
        unique_handlers = []
        for h in handlers:
            hid = id(h)
            if hid not in seen:
                seen.add(hid)
                unique_handlers.append(h)

        if not unique_handlers:
            logger.debug(f"No handlers for topic '{msg.topic}'")
            return

        # Dispatch to all handlers concurrently
        tasks = []
        for handler in unique_handlers:
            if asyncio.iscoroutinefunction(handler):
                tasks.append(asyncio.create_task(
                    self._safe_call(handler, msg),
                    name=f"handler_{msg.topic}"
                ))
            else:
                # Run sync handlers in thread pool
                loop = asyncio.get_event_loop()
                tasks.append(loop.run_in_executor(None, handler, msg))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _safe_call(self, handler: Callable, msg: Message) -> None:
        """Call a handler with error isolation."""
        try:
            await handler(msg)
        except Exception as e:
            logger.error(
                f"Handler {getattr(handler, '__name__', handler)} "
                f"failed for topic '{msg.topic}': {e}",
                exc_info=True
            )

    async def start(self) -> None:
        """Start the message bus dispatch loop."""
        self._running = True
        self._dispatch_task = asyncio.create_task(
            self._dispatch_loop(), name="message_bus_dispatch"
        )
        logger.info("MessageBus started")

    async def stop(self) -> None:
        """Gracefully stop the message bus."""
        self._running = False
        if self._dispatch_task:
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass
        logger.info(f"MessageBus stopped. Stats: {self._stats}")

    def get_stats(self) -> Dict[str, int]:
        """Return dispatch statistics."""
        return dict(self._stats)


# Global singleton
_bus: Optional[MessageBus] = None


def get_bus() -> MessageBus:
    """Get the global message bus instance."""
    global _bus
    if _bus is None:
        _bus = MessageBus()
    return _bus
