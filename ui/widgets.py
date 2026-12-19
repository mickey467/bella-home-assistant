"""Reusable PySide6 status cards and UI widgets for Bella."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


class StatusCard(QFrame):
    """Compact status indicator card for an appliance or sensor."""

    def __init__(self, title: str, initial_value: str = "UNKNOWN", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)

        self.value_label = QLabel(initial_value)
        self.value_label.setObjectName("CardValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignLeft)

        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("CardSubtitle")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignLeft)

        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.subtitle_label)

    def set_status(self, value_text: str, tone: str = "neutral", subtitle: str = "") -> None:
        """Update displayed text and semantic color tone ('on', 'off', 'warn', 'neutral')."""
        self.value_label.setText(value_text)
        self.subtitle_label.setText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))

        colors = {
            "on": "#34D399",
            "off": "#94A3B8",
            "open": "#FBBF24",
            "closed": "#34D399",
            "warn": "#F87171",
            "info": "#60A5FA",
            "neutral": "#CBD5E1",
        }
        color = colors.get(tone, "#CBD5E1")
        self.value_label.setStyleSheet(
            f"color: {color}; font-size: 18px; font-weight: 700;"
        )
