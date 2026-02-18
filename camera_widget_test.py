import sys

from PyQt6.QtWidgets import QApplication

from ui.main_window import WidgetLiveImage


def main() -> int:
    app = QApplication(sys.argv)

    widget = WidgetLiveImage()
    widget.show()

    exit_code = app.exec()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
