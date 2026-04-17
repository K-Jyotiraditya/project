"""
Model lifecycle manager for Jarvis.
Handles loading/unloading Ollama models and Whisper within VRAM budgets.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    import ollama
    OLLAMA_AVAILABLE = True
except ImportError:
    OLLAMA_AVAILABLE = False
    logger.warning("Ollama SDK not available")

try:
    from faster_whisper import WhisperModel
    WHISPER_AVAILABLE = True
except ImportError:
    WHISPER_AVAILABLE = False
    logger.warning("faster-whisper not available")


class ModelState(Enum):
    UNLOADED = "unloaded"
    LOADING = "loading"
    LOADED = "loaded"
    ERROR = "error"


@dataclass
class ModelInfo:
    """Tracks state of a managed model."""
    name: str
    vram_mb: float
    state: ModelState = ModelState.UNLOADED
    last_used: float = field(default_factory=time.monotonic)
    load_count: int = 0
    error: Optional[str] = None


# Known VRAM requirements (approximate MB)
MODEL_VRAM = {
    "gemma4:e2b":  3500,   # ~3.5GB for the 2B variant
    "whisper-medium": 1500, # ~1.5GB
    "whisper-small":  500,  # ~500MB
    "whisper-tiny":   150,  # ~150MB
}


class ModelManager:
    """
    Manages loading and unloading of LLM and Whisper models.
    Enforces VRAM budgets from ResourceManager.
    """

    def __init__(self, settings: dict, resource_manager=None):
        self.settings = settings
        self.resource_manager = resource_manager
        self._ollama_host = settings.get("models", {}).get(
            "ollama_host", "http://localhost:11434"
        )
        self._ollama_timeout = settings.get("models", {}).get("ollama_timeout", 30)
        self._primary_model = settings.get("models", {}).get("primary", "gemma4:e2b")
        self._whisper_size = settings.get("models", {}).get("whisper", "medium")

        self._models: Dict[str, ModelInfo] = {}
        self._whisper_model: Optional[Any] = None
        self._ollama_client = None
        self._idle_unload_minutes = settings.get("resource", {}).get(
            "model_unload_idle_minutes", 10
        )
        self._unload_check_task: Optional[asyncio.Task] = None
        self._running = False

        # Register known models
        self._register_model(self._primary_model, MODEL_VRAM.get(self._primary_model, 4000))
        self._register_model(f"whisper-{self._whisper_size}",
                           MODEL_VRAM.get(f"whisper-{self._whisper_size}", 1500))

    def _register_model(self, name: str, vram_mb: float) -> None:
        if name not in self._models:
            self._models[name] = ModelInfo(name=name, vram_mb=vram_mb)

    def _get_ollama_client(self):
        """Get or create Ollama client."""
        if self._ollama_client is None and OLLAMA_AVAILABLE:
            self._ollama_client = ollama.Client(host=self._ollama_host)
        return self._ollama_client

    async def ensure_primary_loaded(self) -> bool:
        """Ensure the primary LLM is loaded and ready."""
        return await self._load_model(self._primary_model)

    async def ensure_whisper_loaded(self) -> Optional[Any]:
        """Load Whisper model and return it."""
        if self._whisper_model is not None:
            self._models[f"whisper-{self._whisper_size}"].last_used = time.monotonic()
            return self._whisper_model

        if not WHISPER_AVAILABLE:
            logger.error("faster-whisper not installed")
            return None

        model_key = f"whisper-{self._whisper_size}"
        info = self._models.get(model_key)
        if info is None:
            self._register_model(model_key, 1500)
            info = self._models[model_key]

        # Check VRAM budget
        if self.resource_manager and not self.resource_manager.can_load_model(info.vram_mb):
            logger.warning(f"Insufficient VRAM for Whisper {self._whisper_size}")
            # Fall back to tiny
            if self._whisper_size != "tiny":
                logger.info("Falling back to whisper-tiny")
                self._whisper_size = "tiny"
                return await self.ensure_whisper_loaded()
            return None

        info.state = ModelState.LOADING
        try:
            logger.info(f"Loading Whisper {self._whisper_size}...")
            loop = asyncio.get_event_loop()
            # Load in thread pool to avoid blocking event loop
            self._whisper_model = await loop.run_in_executor(
                None,
                lambda: WhisperModel(
                    self._whisper_size,
                    device="cuda",
                    compute_type="float16"
                )
            )
            info.state = ModelState.LOADED
            info.load_count += 1
            info.last_used = time.monotonic()
            logger.info(f"Whisper {self._whisper_size} loaded successfully")
            return self._whisper_model
        except Exception as e:
            info.state = ModelState.ERROR
            info.error = str(e)
            logger.error(f"Failed to load Whisper {self._whisper_size}: {e}")
            # Try CPU fallback
            try:
                logger.info("Trying Whisper on CPU...")
                loop = asyncio.get_event_loop()
                self._whisper_model = await loop.run_in_executor(
                    None,
                    lambda: WhisperModel(self._whisper_size, device="cpu", compute_type="int8")
                )
                info.state = ModelState.LOADED
                info.last_used = time.monotonic()
                return self._whisper_model
            except Exception as e2:
                logger.error(f"Whisper CPU fallback failed: {e2}")
                return None

    async def _load_model(self, model_name: str) -> bool:
        """
        Ensure an Ollama model is loaded.
        Ollama handles its own VRAM management, we just ping it.
        """
        if not OLLAMA_AVAILABLE:
            logger.error("Ollama SDK not available")
            return False

        info = self._models.get(model_name)
        if info is None:
            self._register_model(model_name, 4000)
            info = self._models[model_name]

        if info.state == ModelState.LOADED:
            info.last_used = time.monotonic()
            return True

        if info.state == ModelState.LOADING:
            # Wait for loading to complete
            for _ in range(60):  # 60 second max wait
                await asyncio.sleep(1)
                if info.state in (ModelState.LOADED, ModelState.ERROR):
                    break
            return info.state == ModelState.LOADED

        info.state = ModelState.LOADING
        try:
            client = self._get_ollama_client()
            if client is None:
                raise RuntimeError("Cannot connect to Ollama")

            # Check Ollama is running via a simple list call
            loop = asyncio.get_event_loop()
            await asyncio.wait_for(
                loop.run_in_executor(None, lambda: client.list()),
                timeout=10.0
            )

            info.state = ModelState.LOADED
            info.load_count += 1
            info.last_used = time.monotonic()
            logger.info(f"Model {model_name} confirmed available in Ollama")
            return True

        except asyncio.TimeoutError:
            info.state = ModelState.ERROR
            info.error = "Ollama connection timeout"
            logger.error(f"Timeout connecting to Ollama for model {model_name}")
            return False
        except Exception as e:
            info.state = ModelState.ERROR
            info.error = str(e)
            logger.error(f"Failed to load model {model_name}: {e}")
            return False

    async def generate(
        self,
        prompt: str,
        images: Optional[List[str]] = None,
        system: Optional[str] = None,
        stream: bool = False,
        timeout: float = 30.0
    ) -> Optional[str]:
        """
        Generate a response from the primary model.
        Returns None on failure.
        """
        if not OLLAMA_AVAILABLE:
            return "[Ollama not available]"

        client = self._get_ollama_client()
        if client is None:
            return None

        # Update last used
        info = self._models.get(self._primary_model)
        if info:
            info.last_used = time.monotonic()

        messages = []
        if system:
            messages.append({"role": "system", "content": system})

        user_msg: Dict[str, Any] = {"role": "user", "content": prompt}
        if images:
            user_msg["images"] = images
        messages.append(user_msg)

        try:
            loop = asyncio.get_event_loop()
            response = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: client.chat(
                        model=self._primary_model,
                        messages=messages,
                        options={"num_predict": 2048}
                    )
                ),
                timeout=timeout
            )
            return response["message"]["content"]

        except asyncio.TimeoutError:
            logger.warning(f"LLM generation timed out after {timeout}s")
            return None
        except Exception as e:
            logger.error(f"LLM generation error: {e}")
            return None

    async def generate_stream(
        self,
        prompt: str,
        images: Optional[List[str]] = None,
        system: Optional[str] = None,
        timeout: float = 30.0
    ):
        """
        Async generator for streamed responses.
        Yields text chunks as they arrive.
        """
        if not OLLAMA_AVAILABLE:
            yield "[Ollama not available]"
            return

        client = self._get_ollama_client()
        if client is None:
            yield "[Cannot connect to Ollama]"
            return

        messages = []
        if system:
            messages.append({"role": "system", "content": system})

        user_msg: Dict[str, Any] = {"role": "user", "content": prompt}
        if images:
            user_msg["images"] = images
        messages.append(user_msg)

        try:
            loop = asyncio.get_event_loop()
            stream_iter = await loop.run_in_executor(
                None,
                lambda: client.chat(
                    model=self._primary_model,
                    messages=messages,
                    stream=True,
                    options={"num_predict": 2048}
                )
            )

            start = time.monotonic()
            for chunk in stream_iter:
                if time.monotonic() - start > timeout:
                    logger.warning("Stream timeout")
                    break
                content = chunk.get("message", {}).get("content", "")
                if content:
                    yield content
                await asyncio.sleep(0)  # Yield control to event loop

        except Exception as e:
            logger.error(f"Stream generation error: {e}")
            yield f"\n[Error: {e}]"

    async def _idle_unload_loop(self) -> None:
        """Periodically unload models that haven't been used."""
        while self._running:
            await asyncio.sleep(60)  # Check every minute
            now = time.monotonic()
            idle_threshold = self._idle_unload_minutes * 60

            for name, info in self._models.items():
                if info.state != ModelState.LOADED:
                    continue
                idle_seconds = now - info.last_used
                if idle_seconds > idle_threshold:
                    logger.info(
                        f"Unloading idle model {name} "
                        f"(idle for {idle_seconds/60:.1f} min)"
                    )
                    await self._unload_model(name)

    async def _unload_model(self, model_name: str) -> None:
        """Unload a model to free VRAM."""
        info = self._models.get(model_name)
        if info is None or info.state != ModelState.LOADED:
            return

        if model_name.startswith("whisper"):
            self._whisper_model = None
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
        # Ollama manages its own unloading - we just mark as unloaded
        info.state = ModelState.UNLOADED
        logger.info(f"Model {model_name} unloaded")

    def get_model_states(self) -> Dict[str, str]:
        """Return current state of all managed models."""
        return {name: info.state.value for name, info in self._models.items()}

    async def start(self) -> None:
        """Start model manager."""
        self._running = True
        # Try to verify Ollama is reachable
        await self._load_model(self._primary_model)
        self._unload_check_task = asyncio.create_task(
            self._idle_unload_loop(), name="model_idle_unload"
        )
        logger.info("ModelManager started")

    async def stop(self) -> None:
        """Stop model manager."""
        self._running = False
        if self._unload_check_task:
            self._unload_check_task.cancel()
            try:
                await self._unload_check_task
            except asyncio.CancelledError:
                pass
        logger.info("ModelManager stopped")
