"""Entry point for IPFS Video Search Engine."""
import sys
import os
import tempfile
import logging
import traceback

# Always log to file so errors are visible even under pythonw
_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "app.log")
os.makedirs(os.path.dirname(_LOG_FILE), exist_ok=True)
logging.basicConfig(
    filename=_LOG_FILE, level=logging.DEBUG,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

# Single-instance lock
_LOCK_FILE = os.path.join(tempfile.gettempdir(), "ipfs_video_search.lock")


def _acquire_lock():
    """Return lock file handle or None if already running."""
    if sys.platform == "win32":
        import msvcrt
        try:
            fh = open(_LOCK_FILE, "w")
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return fh
        except (IOError, OSError):
            return None
    else:
        import fcntl
        try:
            fh = open(_LOCK_FILE, "w")
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except (IOError, OSError):
            return None


def main():
    lock = _acquire_lock()
    if lock is None:
        from PyQt5.QtWidgets import QApplication, QMessageBox
        app = QApplication(sys.argv)
        QMessageBox.warning(None, "Already Running",
                            "IPFS Video Search is already running.")
        sys.exit(1)

    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtCore import Qt
    import config
    from ui.main_window import MainWindow

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName(config.WINDOW_TITLE)
    app.setStyleSheet(config.DARK_STYLESHEET)

    window = MainWindow()
    window.show()

    exit_code = app.exec_()

    # Release lock
    try:
        lock.close()
        os.unlink(_LOCK_FILE)
    except Exception:
        pass

    sys.exit(exit_code)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.critical("Unhandled exception:\n" + traceback.format_exc())
        raise
