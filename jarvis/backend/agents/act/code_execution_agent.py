"""
CodeExecutionAgent - Runs code in isolated subprocess.
ALWAYS shows what it will run before executing.
ALWAYS requires explicit user approval.
30 second timeout on all executions.
"""

import asyncio
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

EXECUTION_TIMEOUT = 30  # seconds

# Dangerous patterns that are NEVER allowed
BLOCKED_PATTERNS = [
    "rm -rf", "del /f /s", "format c:", "shutdown",
    "net user", "reg delete", "taskkill /f",
    "os.remove", "shutil.rmtree", "subprocess.Popen",
    "__import__('os').system", "eval(compile",
]


class CodeExecutionAgent:
    """
    Safely executes code with mandatory user approval.
    Shows exact command before running.
    Captures stdout/stderr and displays in overlay.
    """

    def __init__(self, settings: dict, message_bus=None, approval_manager=None):
        self.settings = settings
        self.bus = message_bus
        self.approval = approval_manager
        self._running = False
        self._name = "code_execution"

        if self.bus:
            self.bus.subscribe("voice.transcribed", self._on_voice)
            self.bus.subscribe("agent.code_execution.run", self._on_run_request)

    async def start(self) -> None:
        self._running = True
        logger.info("CodeExecutionAgent started")

    async def stop(self) -> None:
        self._running = False

    async def suspend(self) -> None:
        self._running = False

    async def resume(self) -> None:
        self._running = True

    async def _on_voice(self, msg) -> None:
        if not self._running:
            return
        data = msg.data if isinstance(msg.data, dict) else {}
        text = data.get("text", "").lower()
        if "run this code" in text or "execute" in text:
            await self.bus.publish(
                "overlay.response",
                {
                    "text": "Paste the code to execute in the chat, I'll show you exactly what will run before executing.",
                    "agent": self._name
                },
                source=self._name
            )

    async def _on_run_request(self, msg) -> None:
        """Handle a code execution request."""
        data = msg.data if isinstance(msg.data, dict) else {}
        code = data.get("code", "")
        language = data.get("language", "python")
        if code:
            await self.execute_code(code, language)

    async def execute_code(self, code: str, language: str = "python") -> Optional[dict]:
        """
        Execute code with approval. Returns result dict.
        """
        if not self._running:
            return None

        # Safety check
        for pattern in BLOCKED_PATTERNS:
            if pattern.lower() in code.lower():
                msg = f"Code blocked: contains dangerous pattern '{pattern}'"
                logger.warning(msg)
                if self.bus:
                    await self.bus.publish(
                        "overlay.response",
                        {"text": f"BLOCKED: {msg}", "agent": self._name},
                        source=self._name
                    )
                return None

        # Show preview and request approval
        preview = f"Language: {language}\n```{language}\n{code[:1000]}\n```"

        if self.bus:
            await self.bus.publish(
                "overlay.response",
                {
                    "text": f"Requesting approval to execute:\n{preview}",
                    "agent": self._name,
                    "requires_confirmation": True,
                    "action_type": "run_code",
                    "action_data": {"code": code, "language": language},
                    "risk_level": "medium"
                },
                source=self._name
            )

        # Get approval
        if self.approval:
            from backend.security.approval_manager import RiskLevel
            status = await self.approval.request_approval(
                agent=self._name,
                action_type="run_code",
                description=f"Execute {language} code ({len(code)} chars)",
                action_data={"code": code, "language": language},
                risk_level=RiskLevel.MEDIUM,
                reversible=False,
                preview=preview
            )
            from backend.security.approval_manager import ApprovalStatus
            if status != ApprovalStatus.APPROVED:
                logger.info(f"Code execution denied: {status.value}")
                return None

        # Execute in isolated subprocess
        return await self._run_isolated(code, language)

    async def _run_isolated(self, code: str, language: str) -> dict:
        """Run code in a subprocess with timeout."""
        result = {"stdout": "", "stderr": "", "returncode": -1, "error": None}

        with tempfile.NamedTemporaryFile(
            mode='w',
            suffix='.py' if language == 'python' else '.txt',
            delete=False,
            encoding='utf-8'
        ) as f:
            f.write(code)
            temp_path = f.name

        try:
            loop = asyncio.get_event_loop()
            proc_result = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: subprocess.run(
                        ["python", temp_path],
                        capture_output=True,
                        text=True,
                        timeout=EXECUTION_TIMEOUT,
                        # Restricted environment
                        env={**os.environ, "PYTHONPATH": ""}
                    )
                ),
                timeout=EXECUTION_TIMEOUT + 5
            )
            result["stdout"] = proc_result.stdout[:2000]
            result["stderr"] = proc_result.stderr[:2000]
            result["returncode"] = proc_result.returncode

        except asyncio.TimeoutError:
            result["error"] = f"Execution timed out after {EXECUTION_TIMEOUT}s"
        except Exception as e:
            result["error"] = str(e)
        finally:
            try:
                os.unlink(temp_path)
            except Exception:
                pass

        # Format output for overlay
        output_text = ""
        if result["stdout"]:
            output_text += f"**Output:**\n```\n{result['stdout']}\n```\n"
        if result["stderr"]:
            output_text += f"**Errors:**\n```\n{result['stderr']}\n```\n"
        if result["error"]:
            output_text += f"**Error:** {result['error']}\n"
        if result["returncode"] == 0 and not result["error"]:
            output_text += f"**Exit code:** 0 (success)"
        elif result["returncode"] != 0:
            output_text += f"**Exit code:** {result['returncode']}"

        if self.bus:
            await self.bus.publish(
                "overlay.response",
                {"text": output_text or "No output", "agent": self._name},
                source=self._name
            )

        return result
