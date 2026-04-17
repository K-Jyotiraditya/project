"""
Jarvis main entry point.
Loads settings, starts the orchestrator, launches the Electron overlay.
"""

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

# Add project root to path
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yaml

# Configure logging before imports
LOG_DIR = ROOT / "backend" / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_DIR / f"jarvis_{time.strftime('%Y-%m-%d')}.log", encoding="utf-8"),
    ]
)

logger = logging.getLogger("jarvis.main")


def load_settings() -> dict:
    """Load settings from YAML config."""
    settings_path = ROOT / "backend" / "config" / "settings.yaml"
    if not settings_path.exists():
        logger.warning(f"Settings file not found: {settings_path} - using defaults")
        return {}

    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            settings = yaml.safe_load(f) or {}
        logger.info(f"Settings loaded from {settings_path}")
        return settings
    except Exception as e:
        logger.error(f"Failed to load settings: {e}")
        return {}


def launch_overlay() -> subprocess.Popen:
    """Launch the Electron overlay in a subprocess."""
    overlay_dir = ROOT.parent / "overlay"

    if not overlay_dir.exists():
        logger.warning(f"Overlay directory not found: {overlay_dir}")
        return None

    # Check if node_modules exists
    if not (overlay_dir / "node_modules").exists():
        logger.warning("Overlay node_modules not found - run setup.bat first")
        return None

    try:
        # Try npm start first, fall back to electron directly
        npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"
        proc = subprocess.Popen(
            [npm_cmd, "start"],
            cwd=str(overlay_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        )
        logger.info(f"Overlay launched (PID: {proc.pid})")
        return proc
    except FileNotFoundError:
        logger.error("npm not found - overlay cannot be launched")
        return None
    except Exception as e:
        logger.error(f"Failed to launch overlay: {e}")
        return None


async def run_backend(settings: dict) -> None:
    """Main async backend loop."""
    from backend.core.orchestrator import MasterOrchestrator

    orchestrator = MasterOrchestrator(settings)

    # Handle graceful shutdown
    loop = asyncio.get_event_loop()

    def shutdown_handler():
        logger.info("Shutdown signal received")
        loop.create_task(orchestrator.stop())

    try:
        import signal
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, shutdown_handler)
            except NotImplementedError:
                pass  # Windows doesn't support all signals
    except Exception:
        pass

    try:
        await orchestrator.start()

        # Keep running until stopped
        while orchestrator._running:
            await asyncio.sleep(1.0)

            # Periodic status log every 5 minutes
            if int(time.monotonic()) % 300 < 1:
                status = orchestrator.get_status()
                logger.info(
                    f"Status: mode={status['mode']} "
                    f"vram={status['vram_used']:.0f}MB "
                    f"clients={status['ws_clients']}"
                )

    except KeyboardInterrupt:
        logger.info("Keyboard interrupt")
    except Exception as e:
        logger.error(f"Backend error: {e}", exc_info=True)
    finally:
        try:
            await orchestrator.stop()
        except Exception as e:
            logger.error(f"Shutdown error: {e}")


def main():
    """Entry point."""
    logger.info("=" * 60)
    logger.info("  JARVIS - Local AI Assistant")
    logger.info("  Version: 0.1.0-mvp")
    logger.info(f"  Python: {sys.version}")
    logger.info("=" * 60)

    # Load configuration
    settings = load_settings()

    # Launch overlay UI
    overlay_proc = None
    overlay_proc = launch_overlay()
    if overlay_proc:
        logger.info("Overlay launched - waiting 2s for it to start...")
        time.sleep(2)
    else:
        logger.info("Running without overlay UI (backend only mode)")

    # Run backend
    try:
        asyncio.run(run_backend(settings))
    except KeyboardInterrupt:
        pass
    finally:
        if overlay_proc:
            try:
                overlay_proc.terminate()
                logger.info("Overlay terminated")
            except Exception:
                pass

    logger.info("Jarvis stopped.")


if __name__ == "__main__":
    main()
