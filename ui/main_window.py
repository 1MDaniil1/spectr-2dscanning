from __future__ import annotations

import math
import signal
from typing import Any, Optional

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt

from camera.camera import ToupcamCamera

class WidgetLiveImage(QtWidgets.QMainWindow):
    camera_connected = QtCore.pyqtSignal()
    camera_disconnected = QtCore.pyqtSignal()
    frame_updated = QtCore.pyqtSignal(QtGui.QImage)
    error_occurred = QtCore.pyqtSignal(str)
    status_changed = QtCore.pyqtSignal(str)

    STATE_DISCONNECTED = "disconnected"
    STATE_STREAMING = "streaming"
    STATE_ERROR = "error"

    STATUS_DISCONNECTED = "Connect Toupcam via USB and press ON"
    STATUS_STREAMING = "Camera connected. Streaming"
    STATUS_NO_CAMERA = "No Toupcam camera found. Connect Toupcam via USB and press ON"

    def __init__(
        self,
        session: Optional[Any] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.session = session if session is not None else ToupcamCamera()
        self._previous_sigint_handler: Any = None

        self.state = self.STATE_DISCONNECTED
        self.is_connected = False
        self._live_paused = False
        self.latest_frame: Optional[QtGui.QImage] = None

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(33)

        self._suppress_sigint()
        self._build_ui()
        self._connect_signals()
        self._set_state(self.STATE_DISCONNECTED)

    def _suppress_sigint(self) -> None:
        try:
            self._previous_sigint_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except Exception:
            self._previous_sigint_handler = None

    def _restore_sigint(self) -> None:
        if self._previous_sigint_handler is None:
            return
        try:
            signal.signal(signal.SIGINT, self._previous_sigint_handler)
        except Exception:
            pass
        self._previous_sigint_handler = None

    def _build_ui(self) -> None:
        self.setWindowTitle("Camera")
        self.resize(1000, 720)

        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)

        root_layout = QtWidgets.QVBoxLayout(central)

        self.preview_label = QtWidgets.QLabel("Camera preview")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(640, 480)
        self.preview_label.setStyleSheet(
            "background-color: #111; color: #ddd; border: 1px solid #333;"
        )
        root_layout.addWidget(self.preview_label, 1)

        controls_layout = QtWidgets.QHBoxLayout()

        self.toggle_btn = QtWidgets.QPushButton("ON")
        self.toggle_btn.setCheckable(True)

        self.single_frame_btn = QtWidgets.QPushButton("Single Frame")

        self.auto_exposure_check = QtWidgets.QCheckBox("Auto Exposure")
        self.auto_exposure_check.setChecked(True)

        self.exposure_spin = QtWidgets.QSpinBox()
        self.exposure_spin.setRange(1, 1_000_000)
        self.exposure_spin.setSingleStep(1)
        self.exposure_spin.setSuffix(" ms")

        controls_layout.addWidget(self.toggle_btn)
        controls_layout.addWidget(self.single_frame_btn)
        controls_layout.addSpacing(16)
        controls_layout.addWidget(self.auto_exposure_check)
        controls_layout.addWidget(QtWidgets.QLabel("Exposure:"))
        controls_layout.addWidget(self.exposure_spin)
        controls_layout.addStretch(1)

        root_layout.addLayout(controls_layout)

        self.status_label = QtWidgets.QLabel(self.STATUS_DISCONNECTED)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet(
            "color: #111;"
            "background-color: #f2f2f2;"
            "border: 1px solid #888;"
            "border-radius: 4px;"
            "padding: 6px 10px;"
            "font-weight: 600;"
        )
        root_layout.addWidget(self.status_label)

    def _connect_signals(self) -> None:
        self.timer.timeout.connect(self._on_timer_tick)
        self.toggle_btn.clicked.connect(self._on_toggle_camera)
        self.single_frame_btn.clicked.connect(self._on_single_frame_clicked)
        self.auto_exposure_check.toggled.connect(self._on_auto_exposure_toggled)
        self.exposure_spin.valueChanged.connect(self._on_exposure_changed)
        self.frame_updated.connect(self._render_frame)

    def _set_state(self, state: str, message: str = "") -> None:
        self.state = state

        if state == self.STATE_STREAMING:
            self.is_connected = True
            self._live_paused = False
            self._set_toggle_checked(True)
            self.toggle_btn.setText("OFF")
            self.single_frame_btn.setEnabled(True)
            self.single_frame_btn.setText("Single Frame")
            self.auto_exposure_check.setEnabled(True)
            self.exposure_spin.setEnabled(not self.auto_exposure_check.isChecked())
            if not message:
                message = self.STATUS_STREAMING
        elif state == self.STATE_ERROR:
            self.is_connected = False
            self._live_paused = False
            self._set_toggle_checked(False)
            self.toggle_btn.setText("ON")
            self.single_frame_btn.setEnabled(False)
            self.single_frame_btn.setText("Single Frame")
            self.auto_exposure_check.setEnabled(False)
            self.exposure_spin.setEnabled(False)
            if not message:
                message = "Error"
        else:
            self.is_connected = False
            self._live_paused = False
            self._set_toggle_checked(False)
            self.toggle_btn.setText("ON")
            self.single_frame_btn.setEnabled(False)
            self.single_frame_btn.setText("Single Frame")
            self.auto_exposure_check.setEnabled(False)
            self.exposure_spin.setEnabled(False)
            if not message:
                message = self.STATUS_DISCONNECTED

        self.status_label.setText(message)
        self.status_changed.emit(message)

    def _set_toggle_checked(self, checked: bool) -> None:
        previous = self.toggle_btn.blockSignals(True)
        self.toggle_btn.setChecked(checked)
        self.toggle_btn.blockSignals(previous)

    @staticmethod
    def _as_exception(exc: BaseException) -> Exception:
        if isinstance(exc, Exception):
            return exc
        message = str(exc).strip() or exc.__class__.__name__
        return RuntimeError(message)

    def _start_camera(self) -> None:
        enumerate_fn = getattr(self.session, "enumerate_cameras", None)
        if callable(enumerate_fn):
            try:
                if not list(enumerate_fn()):
                    self._set_toggle_checked(False)
                    self._set_state(self.STATE_DISCONNECTED, self.STATUS_NO_CAMERA)
                    return
            except BaseException as exc:
                self._set_toggle_checked(False)
                self._handle_error(self._as_exception(exc))
                return

        try:
            self.session.connect_first_camera()
            self._sync_exposure_controls_from_session()
            self.timer.start()
            self._set_state(self.STATE_STREAMING)
            self.camera_connected.emit()
        except BaseException as exc:
            self._set_toggle_checked(False)
            self._handle_error(self._as_exception(exc))

    def _stop_camera(self, status_message: str = STATUS_DISCONNECTED) -> None:
        was_connected = self.is_connected
        self.timer.stop()

        try:
            self.session.disconnect()
        except BaseException:
            pass

        self._set_state(self.STATE_DISCONNECTED, status_message)
        if was_connected:
            self.camera_disconnected.emit()

    def _sync_exposure_controls_from_session(self) -> None:
        range_fn = getattr(self.session, "get_exposure_range", None)
        if callable(range_fn):
            range_values = tuple(int(v) for v in range_fn())
            if len(range_values) == 3:
                min_us, max_us, default_us = range_values
            elif len(range_values) == 2:
                min_us, max_us = range_values
                default_us = min_us
            else:
                min_us, max_us, default_us = 1_000, 1_000_000, 10_000

            min_ms = max(1, math.ceil(min_us / 1000))
            default_ms = max(1, round(default_us / 1000))
            max_ms = 1_000_000
            self.exposure_spin.setRange(min_ms, max_ms)
            self.exposure_spin.setValue(min(max_ms, max(min_ms, default_ms)))
        else:
            self.exposure_spin.setRange(1, 1_000_000)

        current_fn = getattr(self.session, "get_exposure_us", None)
        if callable(current_fn):
            try:
                current_ms = max(1, round(int(current_fn()) / 1000))
                self.exposure_spin.setValue(min(1_000_000, current_ms))
            except Exception:
                pass

        auto_fn = getattr(self.session, "get_auto_exposure", None)
        if callable(auto_fn):
            try:
                is_auto = bool(auto_fn())
                previous = self.auto_exposure_check.blockSignals(True)
                self.auto_exposure_check.setChecked(is_auto)
                self.auto_exposure_check.blockSignals(previous)
            except Exception:
                pass
        else:
            previous = self.auto_exposure_check.blockSignals(True)
            self.auto_exposure_check.setChecked(True)
            self.auto_exposure_check.blockSignals(previous)

        self.exposure_spin.setEnabled(not self.auto_exposure_check.isChecked())

    def _on_toggle_camera(self, checked: bool) -> None:
        try:
            if checked:
                self._start_camera()
            else:
                self._stop_camera()
        except BaseException as exc:
            self._set_toggle_checked(False)
            self._handle_error(self._as_exception(exc))

    def _on_timer_tick(self) -> None:
        if not self.is_connected:
            return

        try:
            frame = self.session.pull_frame()
        except Exception as exc:
            self._handle_error(exc)
            return

        if frame is None:
            return

        if not isinstance(frame, QtGui.QImage):
            self._handle_error(TypeError("session.pull_frame() must return QImage or None"))
            return

        self.latest_frame = frame.copy()
        self.frame_updated.emit(self.latest_frame)

    def _render_frame(self, image: QtGui.QImage) -> None:
        pixmap = QtGui.QPixmap.fromImage(image)
        if pixmap.isNull():
            return

        scaled = pixmap.scaled(
            self.preview_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)

    def _on_auto_exposure_toggled(self, checked: bool) -> None:
        self.exposure_spin.setEnabled(self.is_connected and not checked)

        if not self.is_connected:
            return

        try:
            self.session.set_auto_exposure(bool(checked))
        except Exception as exc:
            self._handle_error(exc)

    def _on_exposure_changed(self, value: int) -> None:
        if not self.is_connected or self.auto_exposure_check.isChecked():
            return

        try:
            value_us = int(value) * 1000
            self.session.set_exposure_us(value_us)
        except Exception as exc:
            self._handle_error(exc)

    def _on_single_frame_clicked(self) -> None:
        if not self.is_connected:
            self.status_label.setText(self.STATUS_DISCONNECTED)
            return

        if self._live_paused:
            self.timer.start()
            self._live_paused = False
            self.single_frame_btn.setText("Single Frame")
            self.status_label.setText(self.STATUS_STREAMING)
            return

        frame: Optional[QtGui.QImage] = None
        grab_fn = getattr(self.session, "grab_single_frame", None)
        if callable(grab_fn):
            try:
                frame = grab_fn()
            except Exception as exc:
                self._handle_error(exc)
                return

        if frame is None:
            if self.latest_frame is None:
                self.status_label.setText("No frame available")
                return
            frame = self.latest_frame.copy()

        if not isinstance(frame, QtGui.QImage):
            self._handle_error(TypeError("single frame must be QImage"))
            return

        self.timer.stop()
        self._live_paused = True
        self.single_frame_btn.setText("Resume Live")
        self.latest_frame = frame.copy()
        self.frame_updated.emit(self.latest_frame)
        self.status_label.setText("Single frame captured (paused)")

    def _handle_error(self, exc: Exception) -> None:
        message = str(exc).strip() or exc.__class__.__name__
        self.error_occurred.emit(message)

        was_connected = self.is_connected
        self.timer.stop()

        try:
            self.session.disconnect()
        except BaseException:
            pass

        if "No Toupcam camera found" in message:
            self._set_state(self.STATE_DISCONNECTED, self.STATUS_NO_CAMERA)
        else:
            self._set_state(self.STATE_ERROR, f"Error: {message}")
        if was_connected:
            self.camera_disconnected.emit()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.latest_frame is not None:
            self._render_frame(self.latest_frame)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._stop_camera()
        self._restore_sigint()
        super().closeEvent(event)