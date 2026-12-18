"""
ui/components/sidebar.py
────────────────────────
Collections & Devices sidebar component for DotGhostBoard Dashboard.

v2.0.0 Cerberus — Phase 6 Dashboard Decomposition.
Owns only the UI structure (widgets and layout). Controllers and services
are injected externally from Dashboard.
"""

from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
)

from core.constants import DEVICES_LIST_HEIGHT, SIDEBAR_WIDTH


class SidebarWidget(QFrame):
    """
    Sidebar panel containing:
      • Collections header with '+' button and collections list.
      • Devices header and LAN sync devices list.
    """

    create_collection_requested = pyqtSignal()
    vault_toggle_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(SIDEBAR_WIDTH)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 8)
        layout.setSpacing(10)

        # ── Collections Header & List ──
        coll_header = QHBoxLayout()
        coll_label = QLabel("📁 COLLECTIONS")
        coll_label.setStyleSheet(
            "color: #666; font-weight: bold; font-size: 11px; "
            "letter-spacing: 1px;"
        )

        self.add_coll_btn = QPushButton("+")
        self.add_coll_btn.setObjectName("AddCollBtn")
        self.add_coll_btn.setFixedSize(24, 24)
        self.add_coll_btn.setToolTip("New Collection")
        self.add_coll_btn.clicked.connect(
            self.create_collection_requested.emit
        )

        coll_header.addWidget(coll_label)
        coll_header.addStretch()
        coll_header.addWidget(self.add_coll_btn)
        layout.addLayout(coll_header)

        self.collections_list = QListWidget()
        self.collections_list.setObjectName("CollectionsList")
        layout.addWidget(self.collections_list)

        # ── Devices Header & List ──
        layout.addSpacing(16)
        dev_header = QHBoxLayout()
        dev_label = QLabel("🌐 DEVICES")
        dev_label.setStyleSheet(
            "color: #666; font-weight: bold; font-size: 11px; "
            "letter-spacing: 1px;"
        )
        dev_header.addWidget(dev_label)
        dev_header.addStretch()
        layout.addLayout(dev_header)

        self.devices_list = QListWidget()
        self.devices_list.setObjectName("DevicesList")
        self.devices_list.setFixedHeight(DEVICES_LIST_HEIGHT)
        self.devices_list.setToolTip(
            "Nearby LAN devices · Double-click a device to pair"
        )
        self._build_devices_empty_state()
        layout.addWidget(self.devices_list)

        # ── Vault Section ──
        layout.addSpacing(12)
        self.vault_btn = QPushButton("🛡️  The Vault")
        self.vault_btn.setObjectName("SidebarVaultBtn")
        self.vault_btn.setFixedHeight(34)
        self.vault_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vault_btn.setToolTip("Open The Vault (Ctrl+Shift+V)")
        self.vault_btn.clicked.connect(self.vault_toggle_requested.emit)
        layout.addWidget(self.vault_btn)

        self.media_btn = QPushButton("🖼️  Media Vault")
        self.media_btn.setObjectName("SidebarVaultBtn")
        self.media_btn.setFixedHeight(34)
        self.media_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.media_btn.setToolTip(
            "Open encrypted photos and videos (Ctrl+Shift+M)"
        )
        layout.addWidget(self.media_btn)

    def _build_devices_empty_state(self) -> None:
        """Overlay a subtle hint inside the Devices list when empty."""
        empty_layout = QVBoxLayout(self.devices_list.viewport())
        empty_layout.setContentsMargins(8, 8, 8, 8)
        self.devices_empty_label = QLabel(
            "No devices nearby\nEnable LAN Sync in Settings"
        )
        self.devices_empty_label.setObjectName("DevicesEmptyLabel")
        self.devices_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.devices_empty_label.setWordWrap(True)
        self.devices_empty_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        empty_layout.addWidget(self.devices_empty_label)

        model = self.devices_list.model()
        model.rowsInserted.connect(self._update_devices_empty_state)
        model.rowsRemoved.connect(self._update_devices_empty_state)
        model.modelReset.connect(self._update_devices_empty_state)
        self._update_devices_empty_state()

    def _update_devices_empty_state(self, *_args) -> None:
        """Show the empty-state hint only when no peers are listed."""
        self.devices_empty_label.setVisible(self.devices_list.count() == 0)

    def set_media_count(self, count: Optional[int]) -> None:
        """Update Media Vault button with an optional unlocked item count."""
        if count and count > 0:
            self.media_btn.setText(f"🖼️  Media Vault ({count})")
        else:
            self.media_btn.setText("🖼️  Media Vault")

    def set_collapsed(self, collapsed: bool):
        """Collapse or restore the sidebar for responsive view."""
        self.setVisible(not collapsed)
