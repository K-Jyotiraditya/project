"""
Content sanitiser - cleans and validates all content flowing through Jarvis.
Strips dangerous patterns, validates outputs, detects sensitive contexts.
"""

import logging
import re
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Sensitive URL keywords that trigger full pause
SENSITIVE_URL_PATTERNS = [
    "bank", "signin", "sign-in", "sign_in", "login", "log-in",
    "payment", "pay", "otp", "wallet", "wallet",
    "password", "passwd", "pwd", "secure", "auth",
    "account", "billing", "checkout", "credit", "debit",
]

# Sensitive application names
SENSITIVE_APPS = [
    "1password", "bitwarden", "keepass", "lastpass", "dashlane",
    "roboform", "nordpass", "keeper",
]

# HTML/script injection patterns to strip from outputs
OUTPUT_STRIP_PATTERNS = [
    re.compile(r"<script[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL),
    re.compile(r"javascript:", re.IGNORECASE),
    re.compile(r"on\w+\s*=\s*[\"'][^\"']*[\"']", re.IGNORECASE),
    re.compile(r"<iframe[^>]*>.*?</iframe>", re.IGNORECASE | re.DOTALL),
]


@dataclass
class SanitiseResult:
    """Result of content sanitisation."""
    content: str
    was_modified: bool
    is_sensitive_context: bool
    sensitive_reason: Optional[str]


class ContentSanitiser:
    """
    Sanitises content at system boundaries.
    - Validates outputs from LLM before showing to user/acting
    - Detects sensitive contexts (passwords, banking)
    - Strips dangerous patterns from outputs
    """

    def __init__(self, settings: dict):
        self._sensitive_urls = settings.get("security", {}).get(
            "sensitive_urls", SENSITIVE_URL_PATTERNS
        )
        self._sensitive_apps = settings.get("security", {}).get(
            "sensitive_apps", SENSITIVE_APPS
        )

    def sanitise_output(self, text: str) -> SanitiseResult:
        """
        Clean LLM output before displaying or acting on it.
        Strips any script injection or dangerous patterns.
        """
        original = text
        modified = text

        for pattern in OUTPUT_STRIP_PATTERNS:
            modified = pattern.sub("[REMOVED]", modified)

        # Remove null bytes and control characters (except newlines/tabs)
        modified = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", modified)

        was_modified = modified != original
        if was_modified:
            logger.warning("Output contained dangerous patterns - sanitised")

        return SanitiseResult(
            content=modified,
            was_modified=was_modified,
            is_sensitive_context=False,
            sensitive_reason=None
        )

    def check_sensitive_context(
        self,
        window_title: str = "",
        url: str = "",
        process_name: str = "",
        control_type: str = ""
    ) -> tuple[bool, Optional[str]]:
        """
        Check if current context is sensitive (passwords, banking, etc.)
        Returns (is_sensitive, reason).
        """
        # Password field via Windows UI Automation
        if control_type and "passwordedit" in control_type.lower():
            return True, "Password field detected"

        # Check process name against sensitive apps
        proc_lower = process_name.lower()
        for app in self._sensitive_apps:
            if app in proc_lower:
                return True, f"Sensitive app: {process_name}"

        # Check window title
        title_lower = window_title.lower()
        for keyword in self._sensitive_urls:
            if keyword in title_lower:
                return True, f"Sensitive keyword in title: '{keyword}'"

        # Check URL
        if url:
            try:
                parsed = urlparse(url)
                url_str = f"{parsed.netloc}{parsed.path}".lower()
                for keyword in self._sensitive_urls:
                    if keyword in url_str:
                        return True, f"Sensitive URL: {keyword} in {parsed.netloc}"
            except Exception:
                pass

        return False, None

    def check_url_sensitivity(self, url: str) -> tuple[bool, Optional[str]]:
        """Check if a URL is sensitive."""
        return self.check_sensitive_context(url=url)

    def redact_credentials(self, text: str) -> str:
        """Redact obvious credential patterns from text."""
        # Redact passwords in common formats
        text = re.sub(
            r"(password|passwd|pwd|secret|token|api.?key)\s*[:=]\s*\S+",
            r"\1: [REDACTED]",
            text,
            flags=re.IGNORECASE
        )
        # Redact credit card-like numbers
        text = re.sub(
            r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
            "[CARD-REDACTED]",
            text
        )
        # Redact SSN-like patterns
        text = re.sub(
            r"\b\d{3}-\d{2}-\d{4}\b",
            "[SSN-REDACTED]",
            text
        )
        return text

    def validate_action_output(self, action_type: str, action_data: dict) -> tuple[bool, str]:
        """
        Validate that a proposed action is within the allowed action types.
        Returns (is_valid, reason).
        """
        ALLOWED_ACTIONS = {
            "show_overlay",
            "save_notes",
            "open_file",
            "move_file",
            "run_code",
            "web_search",
            "type_text",
            "click_element",
            "create_deck",
            "send_email",  # Requires user approval
        }

        if action_type not in ALLOWED_ACTIONS:
            return False, f"Action type '{action_type}' not in allowlist"

        # Additional validation per action type
        if action_type == "run_code":
            code = action_data.get("code", "")
            if any(dangerous in code for dangerous in [
                "rm -rf", "del /f", "format c:", "shutdown", "os.remove",
                "shutil.rmtree", "subprocess.call", "eval(", "__import__"
            ]):
                return False, "Code contains potentially dangerous operations"

        return True, "Valid"
