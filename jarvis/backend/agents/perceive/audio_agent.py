"""
AudioAgent - WASAPI system audio loopback capture.
Captures all system output (lectures, videos, meetings).
Completely separate from VoiceAgent.
"""

import asyncio
import logging
import queue
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import soundcard as sc
    SOUNDCARD_AVAILABLE = True
except ImportError:
    SOUNDCARD_AVAILABLE = False
    logger.warning("soundcard not available - audio loopback disabled")

SAMPLE_RATE = 16000
CAPTURE_DURATION = 5.0  # Transcribe in 5-second chunks
MIN_SPEECH_LENGTH = 0.5  # Ignore chunks shorter than this (seconds)


class AudioAgent:
    """
    Captures and transcribes system audio output.
    Feeds LectureAgent and MeetingAgent with real-time transcriptions.
    """

    def __init__(self, settings: dict, message_bus=None, model_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.model_manager = model_manager
        self._running = False
        self._paused = False
        self._task: Optional[asyncio.Task] = None
        self._name = "audio"
        self._audio_queue: queue.Queue = queue.Queue()
        self._capture_thread: Optional[threading.Thread] = None

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run(), name="audio_agent")
        logger.info("AudioAgent started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def suspend(self) -> None:
        self._paused = True

    async def resume(self) -> None:
        self._paused = False
        if not self._running:
            await self.start()

    async def _run(self) -> None:
        if not SOUNDCARD_AVAILABLE:
            logger.warning("AudioAgent: soundcard unavailable, running in stub mode")
            await self._stub_loop()
            return

        # Start loopback capture thread
        self._capture_thread = threading.Thread(
            target=self._loopback_capture_thread,
            daemon=True,
            name="audio_loopback"
        )
        self._capture_thread.start()

        # Process transcription in async loop
        await self._transcription_loop()

    async def _stub_loop(self) -> None:
        while self._running:
            await asyncio.sleep(5)

    def _loopback_capture_thread(self) -> None:
        """Capture system audio output via WASAPI loopback."""
        try:
            # Get default speaker (loopback)
            speaker = sc.default_speaker()
            mic = sc.get_microphone(speaker.id, include_loopback=True)

            chunk_samples = int(SAMPLE_RATE * CAPTURE_DURATION)

            with mic.recorder(samplerate=SAMPLE_RATE, channels=1) as recorder:
                logger.info(f"System audio loopback: {speaker.name}")
                while self._running:
                    if self._paused:
                        time.sleep(0.5)
                        continue
                    data = recorder.record(numframes=chunk_samples)
                    self._audio_queue.put(data)

        except Exception as e:
            logger.error(f"Loopback capture error: {e}")

    async def _transcription_loop(self) -> None:
        """Transcribe audio chunks from queue."""
        while self._running:
            # Get audio chunk
            try:
                loop = asyncio.get_event_loop()
                audio_data = await loop.run_in_executor(
                    None,
                    lambda: self._audio_queue.get(timeout=1.0)
                )
            except Exception:
                await asyncio.sleep(0.1)
                continue

            if self._paused:
                continue

            try:
                text = await self._transcribe(audio_data)
                if text and text.strip():
                    logger.debug(f"System audio: '{text[:100]}'")
                    if self.bus:
                        await self.bus.publish(
                            "audio.transcribed",
                            {
                                "text": text,
                                "source": "system_audio",
                                "timestamp": time.time()
                            },
                            priority=5,
                            source=self._name
                        )
            except Exception as e:
                logger.error(f"Audio transcription error: {e}")

    async def _transcribe(self, audio_data) -> Optional[str]:
        """Transcribe using faster-whisper."""
        if self.model_manager is None:
            return None

        whisper = await self.model_manager.ensure_whisper_loaded()
        if whisper is None:
            return None

        try:
            import numpy as np
            # Convert to mono float32
            if hasattr(audio_data, 'flatten'):
                audio_flat = audio_data.flatten().astype('float32')
            else:
                audio_flat = audio_data

            # Skip mostly-silent chunks
            rms = float(np.sqrt(np.mean(audio_flat ** 2)))
            if rms < 0.005:
                return None

            loop = asyncio.get_event_loop()
            segments, _ = await loop.run_in_executor(
                None,
                lambda: whisper.transcribe(
                    audio_flat,
                    language="en",
                    beam_size=3,       # Higher quality for system audio
                    vad_filter=True
                )
            )
            return " ".join(seg.text for seg in segments)
        except Exception as e:
            logger.error(f"Whisper error in AudioAgent: {e}")
            return None
