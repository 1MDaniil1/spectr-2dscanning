from __future__ import annotations

import ctypes
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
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
    """
    Standalone and production-ready version of Toupcam camera adapter.

    Main capabilities:
    - Open/close camera by model, id, or index.
    - Continuous live stream through Qt timer polling.
    - Safe frame pull with E_PENDING handling.
    - Exposure, gain, and auto-exposure control methods.
    - Compatibility helpers for camera UI session API.
    """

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

    # ------------------------------------------------------------------
    # Discovery and selection
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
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
            try:
                self.hcam.Stop()
            except Exception:
                pass
            try:
                self.hcam.Close()
            except Exception:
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

    # ------------------------------------------------------------------
    # Streaming and frame acquisition
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Control APIs
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Compatibility aliases for CameraWindow session-style API
    # ------------------------------------------------------------------
    def connect_first_camera(self) -> None:
        self.connect(camera_index=0)

    def set_exposure_us(self, value_us: int) -> None:
        self.set_exposure(value_us)

    def get_exposure_us(self) -> int:
        return self.get_exposure()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _set_state(self, state: str) -> None:
        if self._state == state:
            return
        self._state = state
        self.signals.state_changed.emit(state)

    def _handle_error(self, exc: Exception) -> None:
        message = str(exc).strip() or exc.__class__.__name__
        logger.exception("Toupcam error: %s", message)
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
