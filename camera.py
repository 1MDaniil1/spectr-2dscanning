from __future__ import annotations

import ctypes
import logging
import math
import signal
import time
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

import toupcam as toupcam_sdk

try:
    from .base_camera import BaseCamera  # type: ignore
except Exception:
    class BaseCamera:  # pragma: no cover
        pass


logger = logging.getLogger(__name__)


@dataclass
class CameraSelection:
    model: Optional[Any] = None
    camera_id: Optional[str] = None
    camera_index: int = 0


class _ToupcamSignals(QObject):
    frame_ready = pyqtSignal(QImage)
    connected = pyqtSignal()
    disconnected = pyqtSignal()
    error = pyqtSignal(str)
    state_changed = pyqtSignal(str)


class ToupcamCamera(BaseCamera):
    STATE_DISCONNECTED = "disconnected"
    STATE_CONNECTED = "connected"
    STATE_STREAMING = "streaming"
    STATE_ERROR = "error"

    def __init__(
        self,
        model: Optional[Any] = None,
        *,
        poll_interval_ms: int = 30,
        first_frame_timeout_ms: int = 3000,
    ) -> None:
        super().__init__()

        self.model = model
        self.hcam: Optional[toupcam_sdk.Toupcam] = None

        self.width = 0
        self.height = 0
        self.channels = 3

        self._connected = False
        self._state = self.STATE_DISCONNECTED
        self._first_frame_ready = False
        self._poll_interval_ms = int(poll_interval_ms)
        self._first_frame_timeout_ms = int(first_frame_timeout_ms)

        self._buffer: Optional[ctypes.Array] = None
        self._latest_frame: Optional[QImage] = None

        self.signals = _ToupcamSignals()
        self._timer = QTimer()
        self._timer.timeout.connect(self._grab_once)

    @staticmethod
    def enumerate_cameras() -> Sequence[Any]:
        return toupcam_sdk.Toupcam.EnumV2()

    def set_model(self, model: Any) -> None:
        self.model = model

    def _resolve_selection(self, selection: CameraSelection) -> toupcam_sdk.Toupcam:
        if selection.camera_id:
            hcam = toupcam_sdk.Toupcam.Open(selection.camera_id)
            if not hcam:
                raise RuntimeError(f"Failed to open camera by id: {selection.camera_id}")
            return hcam

        model = selection.model or self.model
        if model is not None:
            hcam = toupcam_sdk.Toupcam.Open(model.id)
            if not hcam:
                raise RuntimeError(f"Failed to open camera model: {model.displayname}")
            self.model = model
            return hcam

        cameras = list(self.enumerate_cameras())
        if not cameras:
            raise RuntimeError(
                "No Toupcam camera found. Check USB connection and try again."
            )

        if selection.camera_index < 0 or selection.camera_index >= len(cameras):
            raise RuntimeError(
                f"Camera index out of range: {selection.camera_index}, found {len(cameras)} camera(s)"
            )

        chosen = cameras[selection.camera_index]
        self.model = chosen
        hcam = toupcam_sdk.Toupcam.Open(chosen.id)
        if not hcam:
            raise RuntimeError(f"Failed to open camera: {chosen.displayname}")
        return hcam

    def connect(
        self,
        *,
        model: Optional[Any] = None,
        camera_id: Optional[str] = None,
        camera_index: int = 0,
        auto_exposure: bool = True,
        wait_first_frame: bool = True,
    ) -> None:
        if self._connected:
            return

        selection = CameraSelection(
            model=model,
            camera_id=camera_id,
            camera_index=int(camera_index),
        )

        try:
            self.hcam = self._resolve_selection(selection)
            self.width, self.height = self.hcam.get_Size()
            self._buffer = ctypes.create_string_buffer(
                self.width * self.height * self.channels
            )

            self.hcam.put_Option(toupcam_sdk.TOUPCAM_OPTION_TRIGGER, 0)
            self.hcam.put_Option(toupcam_sdk.TOUPCAM_OPTION_RGB, 0)
            self.hcam.put_AutoExpoEnable(1 if auto_exposure else 0)
            self.hcam.StartPullModeWithCallback(None, None)

            self._connected = True
            self._set_state(self.STATE_CONNECTED)

            if wait_first_frame:
                self._wait_first_frame(self._first_frame_timeout_ms)

            self._timer.start(self._poll_interval_ms)
            self._set_state(self.STATE_STREAMING)
            self.signals.connected.emit()
            logger.info("Toupcam stream started (%sx%s)", self.width, self.height)

        except Exception as exc:
            self._handle_error(exc)
            raise

    def disconnect(self) -> None:
        self._timer.stop()

        if self.hcam is not None:
            if self._connected:
                try:
                    self.hcam.Stop()
                except BaseException:
                    pass
            try:
                self.hcam.Close()
            except BaseException:
                pass

        was_connected = self._connected
        self.hcam = None
        self._buffer = None
        self._latest_frame = None
        self._first_frame_ready = False
        self._connected = False
        self.width = 0
        self.height = 0
        self._set_state(self.STATE_DISCONNECTED)

        if was_connected:
            self.signals.disconnected.emit()

    def close(self) -> None:
        self.disconnect()

    def __enter__(self) -> "ToupcamCamera":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()

    def is_connected(self) -> bool:
        return self._connected

    @property
    def state(self) -> str:
        return self._state

    def _wait_first_frame(self, timeout_ms: int) -> None:
        deadline = time.monotonic() + (max(timeout_ms, 1) / 1000.0)
        while time.monotonic() < deadline:
            frame = self.pull_frame()
            if frame is not None:
                self._first_frame_ready = True
                return
            QApplication.processEvents()
            time.sleep(0.01)
        raise RuntimeError("Camera opened but no frame arrived within timeout")

    def _pull_frame_impl(self, emit_signal: bool) -> Optional[QImage]:
        if not self.hcam or not self._buffer:
            return None

        try:
            self.hcam.PullImageV2(self._buffer, 24, None)
        except toupcam_sdk.HRESULTException as exc:
            if self._is_pending_error(exc):
                return None
            raise RuntimeError(self._format_sdk_error("PullImageV2 failed", exc)) from exc

        frame = QImage(
            self._buffer,
            self.width,
            self.height,
            self.width * self.channels,
            QImage.Format.Format_RGB888,
        ).copy()

        self._latest_frame = frame
        if emit_signal:
            self.signals.frame_ready.emit(frame)
        return frame

    def pull_frame(self) -> Optional[QImage]:
        return self._pull_frame_impl(emit_signal=False)

    def _grab_once(self) -> None:
        if not self._connected:
            return
        try:
            frame = self._pull_frame_impl(emit_signal=True)
            if frame is not None:
                self._first_frame_ready = True
        except Exception as exc:
            self._handle_error(exc)

    def capture(self) -> QImage:
        if not self._connected:
            raise RuntimeError("Camera is not connected")

        frame = self.pull_frame()
        if frame is not None:
            return frame

        if self._latest_frame is not None:
            return self._latest_frame.copy()

        raise RuntimeError("No frame available")

    def grab_single_frame(self) -> Optional[QImage]:
        return self.pull_frame()

    def set_auto_exposure(self, enabled: bool) -> None:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        self.hcam.put_AutoExpoEnable(1 if enabled else 0)

    def get_auto_exposure(self) -> bool:
        if not self.hcam:
            return True
        return self.hcam.get_AutoExpoEnable() != 0

    def set_exposure(self, value_us: int) -> None:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        min_us, max_us, _ = self.get_exposure_range()
        clamped = max(min_us, min(max_us, int(value_us)))
        self.hcam.put_ExpoTime(clamped)

    def get_exposure(self) -> int:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        return int(self.hcam.get_ExpoTime())

    def get_exposure_range(self) -> tuple[int, int, int]:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        min_us, max_us, default_us = self.hcam.get_ExpTimeRange()
        return int(min_us), int(max_us), int(default_us)

    def set_gain(self, value: int) -> None:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        self.hcam.put_ExpoAGain(int(value))

    def get_gain(self) -> int:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        return int(self.hcam.get_ExpoAGain())

    def get_gain_range(self) -> tuple[int, int, int]:
        if not self.hcam:
            raise RuntimeError("Camera is not connected")
        min_gain, max_gain, default_gain = self.hcam.get_ExpoAGainRange()
        return int(min_gain), int(max_gain), int(default_gain)

    def set_poll_interval(self, interval_ms: int) -> None:
        self._poll_interval_ms = max(1, int(interval_ms))
        if self._timer.isActive():
            self._timer.start(self._poll_interval_ms)

    def connect_first_camera(self) -> None:
        self.connect(camera_index=0)

    def set_exposure_us(self, value_us: int) -> None:
        self.set_exposure(value_us)

    def get_exposure_us(self) -> int:
        return self.get_exposure()

    def _set_state(self, state: str) -> None:
        if self._state == state:
            return
        self._state = state
        self.signals.state_changed.emit(state)

    def _handle_error(self, exc: Exception) -> None:
        message = str(exc).strip() or exc.__class__.__name__
        logger.debug("Toupcam error: %s", message)
        self.signals.error.emit(message)
        self._set_state(self.STATE_ERROR)
        self.disconnect()

    @staticmethod
    def _format_sdk_error(prefix: str, exc: Exception) -> str:
        hr = ToupcamCamera._normalize_hr(exc)
        if hr is None:
            return prefix
        return f"{prefix} (hr=0x{hr:08x})"

    @staticmethod
    def _normalize_hr(exc: Exception) -> Optional[int]:
        hr = getattr(exc, "hr", None)
        if hr is None:
            return None
        return int(hr) & 0xFFFFFFFF

    @staticmethod
    def _is_pending_error(exc: Exception) -> bool:
        hr = ToupcamCamera._normalize_hr(exc)
        return hr == (toupcam_sdk.E_PENDING & 0xFFFFFFFF)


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


CameraWindow = WidgetLiveImage
