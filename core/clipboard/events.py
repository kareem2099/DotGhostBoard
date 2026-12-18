"""
core/clipboard/events.py
────────────────────────
Dataclasses and Action Enums for clipboard capture events and pipeline
decisions.
Zero GUI framework dependencies.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any
import time


class Action(str, Enum):
    SAVE_NORMAL = "SAVE_NORMAL"
    IGNORE = "IGNORE"
    SECRET_CANDIDATE = "SECRET_CANDIDATE"
    KNOWN_SECRET = "KNOWN_SECRET"
    VAULT_CHECK_REQUIRED = "VAULT_CHECK_REQUIRED"


class CaptureResult(str, Enum):
    ACCEPTED = "accepted"
    IGNORED = "ignored"
    RETRY = "retry"


@dataclass(frozen=True)
class ClipboardEvent:
    """
    Represents a raw or normalized clipboard capture event.
    """

    content_type: str  # "text", "image", "video"
    # text, file path, or transient QImage (checked before persistence)
    content: Any
    preview: str | None = None
    source_app: str | None = None
    timestamp: float = field(default_factory=time.time)
    # Preserve text MIME data when classifying copied media paths.
    source_text: str | None = None


@dataclass(frozen=True)
class CaptureDecision:
    """
    Result of evaluating a ClipboardEvent through the decision pipeline.
    """

    action: Action
    reason: str | None = None
    payload: Any | None = None
