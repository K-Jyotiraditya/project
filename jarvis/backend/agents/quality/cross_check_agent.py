"""
CrossCheckAgent - Validates all responses before showing user.
Flags low-confidence answers, detects hallucination patterns.
Annotates responses with confidence scores.
"""

import asyncio
import logging
import re
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Patterns suggesting hallucination or low confidence
HALLUCINATION_PATTERNS = [
    r"as of my (knowledge|training) cutoff",
    r"I cannot (verify|confirm|guarantee)",
    r"I('m| am) not (sure|certain|aware)",
    r"I (may|might) be (wrong|incorrect|mistaken)",
    r"please (verify|check|confirm) this",
    r"\b(always|never|every|all|none)\b.{0,30}(is|are|will)",  # Overconfident absolutes
]

# Overconfidence patterns (bad when used without hedging)
OVERCONFIDENCE_PATTERNS = [
    r"definitely is",
    r"100%",
    r"absolutely certain",
    r"guaranteed",
    r"without any doubt",
]

COMPILED_HALLUCINATION = [re.compile(p, re.IGNORECASE) for p in HALLUCINATION_PATTERNS]
COMPILED_OVERCONFIDENCE = [re.compile(p, re.IGNORECASE) for p in OVERCONFIDENCE_PATTERNS]


class CrossCheckAgent:
    """
    Validates LLM responses before display.
    Runs in the overlay.response stream.
    """

    def __init__(self, settings: dict, message_bus=None, memory_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.memory = memory_manager
        self._running = False
        self._name = "cross_check"

        if self.bus:
            self.bus.subscribe("overlay.response", self._on_response)

    async def start(self) -> None:
        self._running = True
        logger.info("CrossCheckAgent started")

    async def stop(self) -> None:
        self._running = False

    async def suspend(self) -> None:
        self._running = False

    async def resume(self) -> None:
        self._running = True

    async def _on_response(self, msg) -> None:
        if not self._running:
            return
        data = msg.data if isinstance(msg.data, dict) else {}
        text = data.get("text", "")
        if not text:
            return

        confidence, flags = self._analyse_response(text)

        # Annotate the response data in-place
        data["confidence"] = confidence
        data["confidence_flags"] = flags

        if confidence < 0.5 and flags:
            flag_text = "\n\n⚠️ **Confidence note**: " + "; ".join(flags[:2])
            data["text"] = text + flag_text

        # Republish as validated
        # (We modify in place - bus subscribers get the modified data)

    def _analyse_response(self, text: str) -> Tuple[float, list]:
        """
        Analyse response for confidence.
        Returns (confidence_score 0-1, list of flags).
        """
        score = 0.85  # Start at high confidence
        flags = []

        # Check for self-uncertainty patterns (lower confidence)
        for pattern in COMPILED_HALLUCINATION:
            if pattern.search(text):
                score -= 0.15
                flags.append("Model expressed uncertainty")
                break

        # Check for overconfidence without backing
        for pattern in COMPILED_OVERCONFIDENCE:
            if pattern.search(text):
                score -= 0.1
                flags.append("Potentially overconfident language")
                break

        # Very short responses to complex questions may be incomplete
        if len(text) < 50 and any(w in text.lower() for w in ["explain", "describe", "what is"]):
            score -= 0.1
            flags.append("Response may be incomplete")

        # Check against semantic memory for contradictions
        # (Simplified - full implementation would do semantic search)

        score = max(0.1, min(1.0, score))
        return score, flags

    def validate_sync(self, text: str) -> dict:
        """Synchronous validation for use in pipelines."""
        confidence, flags = self._analyse_response(text)
        return {
            "text": text,
            "confidence": confidence,
            "flags": flags,
            "is_reliable": confidence >= 0.6
        }
