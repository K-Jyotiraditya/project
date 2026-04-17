"""
VoiceAgent - Always-on microphone listener.
Wake word detection + faster-whisper transcription.
Runs in a separate thread to never block other agents.
"""

import asyncio
import logging
import queue
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import sounddevice as sd
    import numpy as np
    SOUNDDEVICE_AVAILABLE = True
except ImportError:
    SOUNDDEVICE_AVAILABLE = False
    logger.warning("sounddevice not available - voice agent disabled")

WAKE_WORD = "hey jarvis"
SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_DURATION = 0.5       # seconds per audio chunk
TRANSCRIBE_DURATION = 4.0  # seconds of audio to transcribe at once


class VoiceAgent:
    """
    Listens for wake word, transcribes voice commands.
    Uses faster-whisper for local transcription.
    """

    def __init__(self, settings: dict, message_bus=None, model_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.model_manager = model_manager
        self._running = False
        self._paused = False
        self._task: Optional[asyncio.Task] = None
        self._name = "voice"
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # Audio buffer
        self._audio_queue: queue.Queue = queue.Queue()
        self._record_buffer = []
        self._listening_for_command = False
        self._wake_word_buffer = []  # For wake word detection

        self._wake_word = settings.get("jarvis", {}).get("wake_word", WAKE_WORD).lower()

    async def start(self) -> None:
        self._running = True
        self._loop = asyncio.get_event_loop()
        self._task = asyncio.create_task(self._run(), name="voice_agent")
        logger.info(f"VoiceAgent started (wake word: '{self._wake_word}')")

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
        if not SOUNDDEVICE_AVAILABLE:
            logger.warning("VoiceAgent: sounddevice unavailable, running in stub mode")
            await self._stub_loop()
            return

        # Start audio capture in background thread
        capture_thread = threading.Thread(
            target=self._audio_capture_thread,
            daemon=True,
            name="voice_capture"
        )
        capture_thread.start()

        # Process audio queue in async loop
        await self._process_audio_loop()

    async def _stub_loop(self) -> None:
        """Stub mode when audio hardware unavailable."""
        while self._running:
            await asyncio.sleep(5)

    def _audio_capture_thread(self) -> None:
        """Capture microphone audio in background thread."""
        chunk_samples = int(SAMPLE_RATE * CHUNK_DURATION)

        def callback(indata, frames, time_info, status):
            if status:
                logger.debug(f"Audio status: {status}")
            if not self._paused and self._running:
                self._audio_queue.put(indata.copy())

        try:
            with sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype='float32',
                blocksize=chunk_samples,
                callback=callback
            ):
                logger.info("Microphone stream opened")
                while self._running:
                    time.sleep(0.1)
        except Exception as e:
            logger.error(f"Microphone capture error: {e}")

    async def _process_audio_loop(self) -> None:
        """Process captured audio chunks."""
        audio_buffer = []
        buffer_duration = 0.0

        while self._running:
            # Drain queue
            while not self._audio_queue.empty():
                try:
                    chunk = self._audio_queue.get_nowait()
                    audio_buffer.append(chunk)
                    buffer_duration += CHUNK_DURATION
                except queue.Empty:
                    break

            # Once we have enough audio, attempt transcription
            if buffer_duration >= TRANSCRIBE_DURATION:
                try:
                    import numpy as np
                    audio_data = np.concatenate(audio_buffer, axis=0).flatten()
                    text = await self._transcribe(audio_data)

                    if text:
                        text = text.strip().lower()
                        logger.debug(f"Voice raw: '{text}'")

                        if self._wake_word in text:
                            # Extract command after wake word
                            command = text.split(self._wake_word, 1)[-1].strip()
                            if command:
                                await self._dispatch_command(command)
                            else:
                                # Just the wake word - listen for follow-up
                                self._listening_for_command = True
                        elif self._listening_for_command and text:
                            await self._dispatch_command(text)
                            self._listening_for_command = False

                except Exception as e:
                    logger.error(f"Voice processing error: {e}")

                # Keep last 1 second of audio for continuity
                overlap_chunks = int(1.0 / CHUNK_DURATION)
                audio_buffer = audio_buffer[-overlap_chunks:]
                buffer_duration = overlap_chunks * CHUNK_DURATION

            await asyncio.sleep(0.1)

    async def _transcribe(self, audio_data) -> Optional[str]:
        """Transcribe audio using faster-whisper."""
        if self.model_manager is None:
            return None

        whisper = await self.model_manager.ensure_whisper_loaded()
        if whisper is None:
            return None

        try:
            loop = asyncio.get_event_loop()
            segments, _ = await loop.run_in_executor(
                None,
                lambda: whisper.transcribe(
                    audio_data,
                    language="en",
                    beam_size=1,        # Fast mode for voice
                    vad_filter=True,    # Skip silence
                    word_timestamps=False
                )
            )
            return " ".join(seg.text for seg in segments)
        except Exception as e:
            logger.error(f"Whisper transcription error: {e}")
            return None

    async def _dispatch_command(self, command: str) -> None:
        """Send a recognised voice command to the bus."""
        command = command.strip()
        if not command:
            return

        logger.info(f"Voice command: '{command}'")
        if self.bus:
            await self.bus.publish(
                "voice.transcribed",
                {"text": command, "source": "voice", "timestamp": time.time()},
                priority=0,  # Highest priority
                source=self._name
            )
