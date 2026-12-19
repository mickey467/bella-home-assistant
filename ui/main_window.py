"""Main PySide6 desktop window and non-blocking QThread workers for Bella."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from agent.bella_agent import AgentResponse, BellaAgent
from config import BellaConfig
from services.audio_service import AudioService
from services.bluetooth_service import BluetoothService
from services.state_manager import HomeStateSnapshot, StateManager
from services.stt_service import STTService
from services.tts_service import TTSService
from ui.widgets import StatusCard

logger = logging.getLogger(__name__)


class StateBridge(QObject):
    """Thread-safe bridge from StateManager callbacks to Qt signals."""

    snapshot_updated = Signal(object)

    def emit_snapshot(self, snapshot: HomeStateSnapshot) -> None:
        self.snapshot_updated.emit(snapshot)


class ConnectWorker(QThread):
    """Connects or disconnects BluetoothService without blocking the UI."""

    finished_connect = Signal(bool, str)

    def __init__(
        self,
        bluetooth: BluetoothService,
        port: str,
        baudrate: int,
        mock_mode: bool,
    ) -> None:
        super().__init__()
        self._bluetooth = bluetooth
        self._port = port
        self._baudrate = baudrate
        self._mock_mode = mock_mode

    def run(self) -> None:
        ok, msg = self._bluetooth.connect(
            port=self._port,
            baudrate=self._baudrate,
            mock_mode=self._mock_mode,
        )
        self.finished_connect.emit(ok, msg)


class ModelPreloadWorker(QThread):
    """Preloads Faster-Whisper and Piper models in the background."""

    status_message = Signal(str)

    def __init__(self, stt: STTService, tts: TTSService) -> None:
        super().__init__()
        self._stt = stt
        self._tts = tts

    def run(self) -> None:
        try:
            self._stt.load_model()
            self.status_message.emit("Local Faster-Whisper STT ready.")
        except Exception as exc:
            self.status_message.emit(f"STT load warning: {exc}")
        try:
            self._tts.load_voice()
            self.status_message.emit("Local Piper TTS ready.")
        except Exception as exc:
            self.status_message.emit(f"TTS load warning: {exc}")


class AgentTurnWorker(QThread):
    """Runs optional STT transcription followed by BellaAgent on a worker thread."""

    transcribed = Signal(str)
    responded = Signal(str, object)  # user_text, AgentResponse
    failed = Signal(str)

    def __init__(
        self,
        agent: BellaAgent,
        *,
        user_text: Optional[str] = None,
        audio_samples=None,
        stt: Optional[STTService] = None,
    ) -> None:
        super().__init__()
        self._agent = agent
        self._user_text = user_text
        self._audio_samples = audio_samples
        self._stt = stt

    def run(self) -> None:
        try:
            text = (self._user_text or "").strip()
            if self._audio_samples is not None and self._stt is not None:
                stt_res = self._stt.transcribe(self._audio_samples)
                text = stt_res.text.strip()
                self.transcribed.emit(text)
                if not text:
                    self.responded.emit(
                        "",
                        AgentResponse(
                            text="I didn't hear any speech. Please try speaking again or type your command."
                        ),
                    )
                    return

            response = self._agent.run_turn(text)
            self.responded.emit(text, response)
        except Exception as exc:
            self.failed.emit(str(exc))


class TTSWorker(QThread):
    """Speaks Bella's response locally via Piper TTS off the UI thread."""

    completed = Signal(bool, str)

    def __init__(self, tts: TTSService, text: str) -> None:
        super().__init__()
        self._tts = tts
        self._text = text

    def run(self) -> None:
        ok, err = self._tts.speak(self._text, interrupt_previous=True)
        self.completed.emit(ok, err or "")


class BellaMainWindow(QMainWindow):
    """Clean Windows desktop UI for Bella."""

    def __init__(
        self,
        config: BellaConfig,
        state_manager: StateManager,
        bluetooth: BluetoothService,
        agent: BellaAgent,
        audio: AudioService,
        stt: STTService,
        tts: TTSService,
    ) -> None:
        super().__init__()
        self._config = config
        self._state_manager = state_manager
        self._bluetooth = bluetooth
        self._agent = agent
        self._audio = audio
        self._stt = stt
        self._tts = tts

        self._busy = False
        self._active_workers: set[QThread] = set()

        self._state_bridge = StateBridge()
        self._state_bridge.snapshot_updated.connect(
            self._apply_state_snapshot, Qt.ConnectionType.QueuedConnection
        )
        self._state_manager.subscribe(self._state_bridge.emit_snapshot)

        self.setWindowTitle("Bella — Smart Home Assistant")
        self.resize(980, 760)
        self._build_ui()
        self._apply_styles()
        self._refresh_ports()
        self._apply_state_snapshot(self._state_manager.snapshot())

        # Preload local speech models in background without blocking UI startup.
        preload = ModelPreloadWorker(self._stt, self._tts)
        preload.status_message.connect(self._set_status_bar)
        self._track_worker(preload)
        preload.start()

        # Connect immediately in Mock Mode, or if a COM port is pre-configured.
        if self._config.mock_mode or self._config.bluetooth_port:
            self._start_connect(
                port=self._config.bluetooth_port,
                mock_mode=self._config.mock_mode,
            )

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        # Header
        header_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.brand_label = QLabel("Bella")
        self.brand_label.setObjectName("BrandTitle")
        self.subtitle_label = QLabel(
            "AI Voice Home Appliances Assistant • TM4C123 + HC-05"
        )
        self.subtitle_label.setObjectName("BrandSubtitle")
        title_box.addWidget(self.brand_label)
        title_box.addWidget(self.subtitle_label)
        header_row.addLayout(title_box, stretch=1)

        self.conn_badge = QLabel("DISCONNECTED")
        self.conn_badge.setObjectName("ConnBadge")
        self.conn_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_row.addWidget(self.conn_badge)
        root.addLayout(header_row)

        # Connection & Test Mode toolbar
        conn_bar = QFrame()
        conn_bar.setObjectName("ToolbarFrame")
        conn_layout = QHBoxLayout(conn_bar)
        conn_layout.setContentsMargins(12, 8, 12, 8)
        conn_layout.setSpacing(8)

        conn_layout.addWidget(QLabel("COM Port:"))
        self.port_combo = QComboBox()
        self.port_combo.setEditable(True)
        self.port_combo.setMinimumWidth(140)
        if self._config.bluetooth_port:
            self.port_combo.setCurrentText(self._config.bluetooth_port)
        conn_layout.addWidget(self.port_combo)

        self.refresh_ports_btn = QPushButton("Refresh")
        self.refresh_ports_btn.clicked.connect(self._refresh_ports)
        conn_layout.addWidget(self.refresh_ports_btn)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setObjectName("PrimaryButton")
        self.connect_btn.clicked.connect(self._toggle_connection)
        conn_layout.addWidget(self.connect_btn)

        conn_layout.addSpacing(12)
        self.mock_checkbox = QCheckBox("Test Mode (Mock Hardware)")
        self.mock_checkbox.setChecked(self._config.mock_mode)
        self.mock_checkbox.toggled.connect(self._on_mock_toggled)
        conn_layout.addWidget(self.mock_checkbox)

        conn_layout.addStretch(1)
        self.tts_checkbox = QCheckBox("Speak Replies (Piper)")
        self.tts_checkbox.setChecked(self._config.tts_enabled)
        conn_layout.addWidget(self.tts_checkbox)

        self.stop_speech_btn = QPushButton("Stop Speech")
        self.stop_speech_btn.clicked.connect(self._tts.stop)
        conn_layout.addWidget(self.stop_speech_btn)

        root.addWidget(conn_bar)

        # Mock simulator controls (visible when Mock Mode is active)
        self.mock_panel = QFrame()
        self.mock_panel.setObjectName("ToolbarFrame")
        mock_layout = QHBoxLayout(self.mock_panel)
        mock_layout.setContentsMargins(12, 6, 12, 6)
        mock_layout.setSpacing(10)
        mock_layout.addWidget(QLabel("Mock Sensor Controls:"))

        mock_layout.addWidget(QLabel("Room Temp (°C):"))
        self.mock_temp_spin = QDoubleSpinBox()
        self.mock_temp_spin.setRange(-20.0, 100.0)
        self.mock_temp_spin.setSingleStep(0.5)
        self.mock_temp_spin.setValue(26.5)
        mock_layout.addWidget(self.mock_temp_spin)

        self.mock_apply_temp_btn = QPushButton("Apply Temp")
        self.mock_apply_temp_btn.clicked.connect(self._apply_mock_temp)
        mock_layout.addWidget(self.mock_apply_temp_btn)

        self.mock_door_btn = QPushButton("Toggle Mock Door")
        self.mock_door_btn.clicked.connect(self._toggle_mock_door)
        mock_layout.addWidget(self.mock_door_btn)
        mock_layout.addStretch(1)
        self.mock_panel.setVisible(self._config.mock_mode)
        root.addWidget(self.mock_panel)

        # Live Hardware Status Cards
        cards_row = QHBoxLayout()
        cards_row.setSpacing(10)
        self.lamp_card = StatusCard("Lamp (PA2)")
        self.plug_card = StatusCard("Power Plug (PA3)")
        self.temp_card = StatusCard("Temperature (LM35)")
        self.door_card = StatusCard("Door Switch (PA4)")
        cards_row.addWidget(self.lamp_card)
        cards_row.addWidget(self.plug_card)
        cards_row.addWidget(self.temp_card)
        cards_row.addWidget(self.door_card)
        root.addLayout(cards_row)

        # Transcript & Response summaries
        io_row = QHBoxLayout()
        io_row.setSpacing(10)

        heard_box = QFrame()
        heard_box.setObjectName("PanelFrame")
        heard_layout = QVBoxLayout(heard_box)
        heard_layout.setContentsMargins(12, 10, 12, 10)
        heard_title = QLabel("What Bella Heard (Transcript)")
        heard_title.setObjectName("SectionTitle")
        self.transcript_label = QLabel("—")
        self.transcript_label.setWordWrap(True)
        self.transcript_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        heard_layout.addWidget(heard_title)
        heard_layout.addWidget(self.transcript_label, stretch=1)

        resp_box = QFrame()
        resp_box.setObjectName("PanelFrame")
        resp_layout = QVBoxLayout(resp_box)
        resp_layout.setContentsMargins(12, 10, 12, 10)
        resp_title = QLabel("What Bella Understood & Did")
        resp_title.setObjectName("SectionTitle")
        self.response_label = QLabel("Ready. Click the microphone or type a command below.")
        self.response_label.setWordWrap(True)
        self.response_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.tools_used_label = QLabel("")
        self.tools_used_label.setObjectName("ToolsMeta")
        self.tools_used_label.setWordWrap(True)
        resp_layout.addWidget(resp_title)
        resp_layout.addWidget(self.response_label, stretch=1)
        resp_layout.addWidget(self.tools_used_label)

        io_row.addWidget(heard_box, stretch=1)
        io_row.addWidget(resp_box, stretch=1)
        root.addLayout(io_row)

        # Conversation history
        hist_label = QLabel("Conversation History")
        hist_label.setObjectName("SectionTitle")
        root.addWidget(hist_label)

        self.history_view = QTextEdit()
        self.history_view.setReadOnly(True)
        self.history_view.setObjectName("HistoryView")
        root.addWidget(self.history_view, stretch=1)

        # Voice + Text input bar
        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self.mic_btn = QPushButton("Start Talking")
        self.mic_btn.setObjectName("MicButton")
        self.mic_btn.setMinimumWidth(150)
        self.mic_btn.setMinimumHeight(42)
        self.mic_btn.clicked.connect(self._toggle_mic_recording)
        input_row.addWidget(self.mic_btn)

        self.text_input = QLineEdit()
        self.text_input.setPlaceholderText(
            "Type a command for Bella (e.g. 'Turn on the lamp', 'What is the temperature?')..."
        )
        self.text_input.setMinimumHeight(42)
        self.text_input.returnPressed.connect(self._send_text_command)
        input_row.addWidget(self.text_input, stretch=1)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("PrimaryButton")
        self.send_btn.setMinimumHeight(42)
        self.send_btn.setMinimumWidth(90)
        self.send_btn.clicked.connect(self._send_text_command)
        input_row.addWidget(self.send_btn)

        root.addLayout(input_row)
        self.statusBar().showMessage("Initializing Bella...")

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #0F172A;
                color: #E2E8F0;
                font-family: "Segoe UI", sans-serif;
                font-size: 13px;
            }
            #BrandTitle {
                font-size: 24px;
                font-weight: 700;
                color: #F8FAFC;
            }
            #BrandSubtitle {
                font-size: 12px;
                color: #94A3B8;
            }
            #ConnBadge {
                padding: 6px 14px;
                border-radius: 12px;
                font-weight: 700;
                font-size: 12px;
                background-color: #334155;
                color: #F8FAFC;
            }
            #ToolbarFrame, #PanelFrame, #StatusCard {
                background-color: #1E293B;
                border: 1px solid #334155;
                border-radius: 10px;
            }
            #CardTitle, #SectionTitle {
                font-size: 11px;
                font-weight: 600;
                color: #94A3B8;
                text-transform: uppercase;
            }
            #CardSubtitle, #ToolsMeta {
                font-size: 11px;
                color: #94A3B8;
            }
            #HistoryView, QLineEdit, QComboBox, QDoubleSpinBox {
                background-color: #0B1220;
                border: 1px solid #334155;
                border-radius: 8px;
                padding: 6px 10px;
                color: #F1F5F9;
            }
            QPushButton {
                background-color: #334155;
                border: 1px solid #475569;
                border-radius: 8px;
                padding: 7px 14px;
                color: #F8FAFC;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #475569;
            }
            QPushButton:disabled {
                background-color: #1E293B;
                color: #64748B;
            }
            #PrimaryButton {
                background-color: #2563EB;
                border-color: #3B82F6;
            }
            #PrimaryButton:hover {
                background-color: #1D4ED8;
            }
            #MicButton {
                background-color: #0D9488;
                border-color: #14B8A6;
            }
            #MicButton:hover {
                background-color: #0F766E;
            }
            """
        )

    def _track_worker(self, worker: QThread) -> None:
        self._active_workers.add(worker)
        worker.finished.connect(lambda: self._active_workers.discard(worker))

    def _set_status_bar(self, message: str) -> None:
        self.statusBar().showMessage(message)

    def _refresh_ports(self) -> None:
        current = self.port_combo.currentText().strip()
        self.port_combo.clear()
        for info in BluetoothService.list_available_ports():
            self.port_combo.addItem(info["device"])
        if current:
            self.port_combo.setCurrentText(current)

    def _on_mock_toggled(self, checked: bool) -> None:
        self.mock_panel.setVisible(checked)
        self._start_connect(
            port=self.port_combo.currentText().strip(),
            mock_mode=checked,
        )

    def _toggle_connection(self) -> None:
        if self._bluetooth.is_connected:
            self._bluetooth.disconnect()
            self._set_status_bar("Disconnected from Bluetooth.")
        else:
            self._start_connect(
                port=self.port_combo.currentText().strip(),
                mock_mode=self.mock_checkbox.isChecked(),
            )

    def _start_connect(self, *, port: str, mock_mode: bool) -> None:
        self.connect_btn.setEnabled(False)
        self._set_status_bar(
            "Starting Mock Hardware mode..." if mock_mode else f"Connecting to {port or 'COM port'}..."
        )
        worker = ConnectWorker(
            self._bluetooth,
            port=port,
            baudrate=self._config.bluetooth_baudrate,
            mock_mode=mock_mode,
        )
        worker.finished_connect.connect(self._on_connect_finished)
        self._track_worker(worker)
        worker.start()

    def _on_connect_finished(self, ok: bool, msg: str) -> None:
        self.connect_btn.setEnabled(True)
        self._set_status_bar(msg)
        if not ok:
            self._append_history("System", msg)

    def _apply_mock_temp(self) -> None:
        mock = self._bluetooth.active_mock_port
        if mock is None:
            self._set_status_bar("Mock hardware is not active.")
            return
        mock.set_temperature(float(self.mock_temp_spin.value()))

    def _toggle_mock_door(self) -> None:
        mock = self._bluetooth.active_mock_port
        if mock is None:
            self._set_status_bar("Mock hardware is not active.")
            return
        mock.set_door_open(not mock.door_open)

    def _apply_state_snapshot(self, snap: HomeStateSnapshot) -> None:
        if snap.connected and snap.mock_mode:
            self.conn_badge.setText("TEST MODE (MOCK)")
            self.conn_badge.setStyleSheet(
                "padding: 6px 14px; border-radius: 12px; font-weight: 700; "
                "background-color: #1D4ED8; color: #F8FAFC;"
            )
            self.connect_btn.setText("Disconnect")
        elif snap.connected:
            self.conn_badge.setText(f"CONNECTED ({snap.port})")
            self.conn_badge.setStyleSheet(
                "padding: 6px 14px; border-radius: 12px; font-weight: 700; "
                "background-color: #059669; color: #F8FAFC;"
            )
            self.connect_btn.setText("Disconnect")
        else:
            self.conn_badge.setText("DISCONNECTED")
            self.conn_badge.setStyleSheet(
                "padding: 6px 14px; border-radius: 12px; font-weight: 700; "
                "background-color: #B91C1C; color: #F8FAFC;"
            )
            self.connect_btn.setText("Connect")

        if snap.lamp_on is None:
            self.lamp_card.set_status("UNKNOWN", "neutral", "Awaiting confirmation")
        elif snap.lamp_on:
            self.lamp_card.set_status("ON", "on", "Relay active")
        else:
            self.lamp_card.set_status("OFF", "off", "Relay inactive")

        if snap.plug_on is None:
            self.plug_card.set_status("UNKNOWN", "neutral", "Awaiting confirmation")
        elif snap.plug_on:
            self.plug_card.set_status("ON", "on", "Relay active")
        else:
            self.plug_card.set_status("OFF", "off", "Relay inactive")

        if snap.temperature_c is None:
            self.temp_card.set_status("--.- °C", "neutral", "No reading yet")
        else:
            sub_parts = []
            if snap.temperature_stale:
                sub_parts.append("Stale")
            if snap.alarm_active:
                sub_parts.append("ALARM")
            if snap.temperature_limit_c is not None:
                sub_parts.append(f"Limit {snap.temperature_limit_c}°C")
            tone = "warn" if (snap.alarm_active or snap.temperature_stale) else "info"
            self.temp_card.set_status(
                f"{snap.temperature_c:.1f} °C",
                tone,
                " • ".join(sub_parts) if sub_parts else "Live LM35",
            )

        if snap.door_open is None:
            self.door_card.set_status("UNKNOWN", "neutral", "No event yet")
        elif snap.door_open:
            self.door_card.set_status("OPEN", "open", "Magnetic switch open")
        else:
            self.door_card.set_status("CLOSED", "closed", "Magnetic switch closed")

    def _set_processing_state(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        self.send_btn.setEnabled(not busy)
        self.text_input.setEnabled(not busy)
        self.mic_btn.setEnabled(not busy or self._audio.is_recording)
        if status_text:
            self._set_status_bar(status_text)

    def _toggle_mic_recording(self) -> None:
        if self._audio.is_recording:
            self.mic_btn.setText("Start Talking")
            self.mic_btn.setStyleSheet("")
            self._set_processing_state(True, "Transcribing audio with Faster-Whisper...")
            audio_samples = self._audio.stop_recording()
            worker = AgentTurnWorker(
                self._agent,
                audio_samples=audio_samples,
                stt=self._stt,
            )
            worker.transcribed.connect(self._on_transcribed)
            worker.responded.connect(self._on_agent_responded)
            worker.failed.connect(self._on_agent_failed)
            self._track_worker(worker)
            worker.start()
            return

        if self._busy:
            return

        try:
            self._tts.stop()
            self._audio.start_recording()
        except Exception as exc:
            self._set_status_bar(f"Microphone error: {exc}")
            self._append_history("System", f"Microphone error: {exc}")
            return

        self.mic_btn.setText("Stop & Send")
        self.mic_btn.setStyleSheet(
            "background-color: #DC2626; border-color: #EF4444;"
        )
        self.send_btn.setEnabled(False)
        self.text_input.setEnabled(False)
        self._set_status_bar("Listening... Click 'Stop & Send' when finished speaking.")

    def _send_text_command(self) -> None:
        if self._busy or self._audio.is_recording:
            return
        text = self.text_input.text().strip()
        if not text:
            return
        self.text_input.clear()
        self.transcript_label.setText(text)
        self._set_processing_state(True, "Bella is thinking...")

        worker = AgentTurnWorker(self._agent, user_text=text)
        worker.responded.connect(self._on_agent_responded)
        worker.failed.connect(self._on_agent_failed)
        self._track_worker(worker)
        worker.start()

    def _on_transcribed(self, transcript: str) -> None:
        self.transcript_label.setText(transcript or "(No speech detected)")
        if transcript:
            self._set_status_bar("Asking Bella...")

    def _on_agent_responded(self, user_text: str, response: AgentResponse) -> None:
        if user_text:
            self._append_history("You", user_text)

        self.response_label.setText(response.text)
        if response.tool_executions:
            summary = ", ".join(
                f"{item.name} ({'ok' if item.result.get('ok') else 'failed'})"
                for item in response.tool_executions
            )
            self.tools_used_label.setText(f"Tools invoked: {summary}")
        else:
            self.tools_used_label.setText("Tools invoked: none")

        self._append_history("Bella", response.text)
        self._set_processing_state(False, "Ready.")

        if self.tts_checkbox.isChecked() and response.text.strip():
            self._set_status_bar("Speaking response with Piper...")
            tts_worker = TTSWorker(self._tts, response.text)
            tts_worker.completed.connect(self._on_tts_completed)
            self._track_worker(tts_worker)
            tts_worker.start()

    def _on_agent_failed(self, err: str) -> None:
        self._set_processing_state(False, f"Error: {err}")
        self.response_label.setText(f"Error: {err}")
        self._append_history("System", f"Agent error: {err}")

    def _on_tts_completed(self, ok: bool, err: str) -> None:
        if ok:
            if not self._busy:
                self._set_status_bar("Ready.")
        else:
            self._set_status_bar(f"TTS error: {err}")

    def _append_history(self, speaker: str, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.history_view.append(f"[{stamp}] <b>{speaker}:</b> {text}")

    def closeEvent(self, event) -> None:  # noqa: N802
        self._state_manager.unsubscribe(self._state_bridge.emit_snapshot)
        self._tts.stop()
        if self._audio.is_recording:
            try:
                self._audio.stop_recording()
            except Exception:
                pass
        self._bluetooth.disconnect()
        for worker in list(self._active_workers):
            if worker.isRunning():
                worker.wait(1500)
        super().closeEvent(event)
