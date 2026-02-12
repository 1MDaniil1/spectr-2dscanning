from __future__ import annotations

import sys
from PyQt6.QtWidgets import QApplication, QMessageBox

from camera_window import CameraWindow
def _build_session():
    try:
        from toupcam_camera import ToupcamCamera
    except Exception as exc:
        raise RuntimeError("Failed to load Toupcam adapter") from exc
    return ToupcamCamera()


def main() -> int:
    app = QApplication(sys.argv)
    try:
        session = _build_session()
    except Exception as exc:
        QMessageBox.critical(None, "Startup Error", str(exc))
        return 1

    window = CameraWindow(session=session)
    window.status_label.setText("Connect Toupcam via USB and press ON")

    def _show_camera_message(message: str) -> None:
        if "No Toupcam camera found" in message:
            QMessageBox.warning(window, "Camera Not Found", message)

    window.error_occurred.connect(_show_camera_message)
    window.show()

    exit_code = app.exec()
    session.disconnect()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
