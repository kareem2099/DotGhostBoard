"""
core/clipboard/backend.py
─────────────────────────
Protocol for low-level clipboard monitoring backends (Qt, Wayland
wlr-data-control, etc.).
"""

from typing import Protocol, Callable, Any
from .events import ClipboardEvent, CaptureResult


class ClipboardBackend(Protocol):
    """
    Minimal protocol for monitoring system clipboard.
    Backends produce ClipboardEvent instances and deliver them to a
    registered callback.
    """

    def start(self) -> None:
        """Start listening to clipboard events."""
        ...

    def stop(self) -> None:
        """Stop listening to clipboard events."""
        ...

    def set_on_event(
        self, callback: Callable[[ClipboardEvent], CaptureResult | None] | None
    ) -> None:
        """Register a consumer; RETRY must not advance deduplication or mirror
        PRIMARY.

        None detaches the consumer. A legacy callback returning None accepts
        events.
        """
        ...

    def mark_self_paste(self) -> None:
        """Notify backend to ignore subsequent self-paste actions."""
        ...

    def paste_item(self, item: dict[str, Any]) -> None:
        """Restore item back to the system clipboard."""
        ...

    def set_monitor_primary(self, enabled: bool) -> None:
        """Configure whether primary mouse selection is monitored."""
        ...

    def set_sync_primary_to_clipboard(self, enabled: bool) -> None:
        """Configure whether primary mouse selection is synced to system
        CLIPBOARD (Ctrl+V)."""
        ...
