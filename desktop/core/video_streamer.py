"""IPFS → temp file → VLC playback."""
import os
import tempfile
import threading
import logging
import time
from typing import Optional, Callable
from PyQt5.QtCore import QObject, pyqtSignal, QThread

import config
from core.ipfs_client import IPFSClient, IPFSError

log = logging.getLogger(__name__)


class DownloadThread(QThread):
    """Downloads an IPFS CID to a temp file, emitting progress."""
    progress = pyqtSignal(int, int)   # bytes_done, bytes_total
    finished = pyqtSignal(str)        # temp_file_path
    error = pyqtSignal(str)

    def __init__(self, ipfs: IPFSClient, cid: str,
                 dest: str, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._cid = cid
        self._dest = dest

    def run(self):
        try:
            # First try gateway (streaming, faster)
            gateway_url = (
                f"http://{self._ipfs.host}:{config.IPFS_GATEWAY_PORT}"
                f"/ipfs/{self._cid}"
            )
            ok = self._try_gateway(gateway_url)
            if not ok:
                # Fallback: ipfs cat API
                log.info(f"Gateway failed, using ipfs cat for {self._cid}")
                self._ipfs.cat_to_file(
                    self._cid, self._dest,
                    progress_cb=lambda d, t: self.progress.emit(d, t)
                )
            self.finished.emit(self._dest)
        except Exception as e:
            self.error.emit(str(e))

    def _try_gateway(self, url: str) -> bool:
        import http.client
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        try:
            conn = http.client.HTTPConnection(
                parsed.hostname, parsed.port or 8080, timeout=10)
            conn.request("GET", parsed.path)
            resp = conn.getresponse()
            if resp.status not in (200, 206):
                conn.close()
                return False
            total = int(resp.getheader("Content-Length", 0))
            written = 0
            with open(self._dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    written += len(chunk)
                    self.progress.emit(written, total)
            conn.close()
            return True
        except Exception as e:
            log.debug(f"Gateway error: {e}")
            return False


class VideoStreamer(QObject):
    """
    Coordinates IPFS download → VLC playback.
    Emits signals for UI integration.
    """
    download_progress = pyqtSignal(int, int)  # bytes_done, total
    ready_to_play = pyqtSignal(str)           # file_path
    error = pyqtSignal(str)
    status_message = pyqtSignal(str)

    def __init__(self, ipfs: IPFSClient, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._temp_files: list[str] = []
        self._current_thread: Optional[DownloadThread] = None

    def stream(self, cid: str, ext: str = ".mp4"):
        """Download CID to temp file and signal ready_to_play."""
        # Abort any existing download
        if self._current_thread and self._current_thread.isRunning():
            self._current_thread.terminate()
            self._current_thread.wait(2000)

        # Create temp file
        suffix = ext if ext.startswith(".") else f".{ext}"
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="ipfs_video_")
        os.close(fd)
        self._temp_files.append(path)

        self.status_message.emit(f"Downloading {cid[:16]}…")
        self._current_thread = DownloadThread(self._ipfs, cid, path)
        self._current_thread.progress.connect(self.download_progress)
        self._current_thread.finished.connect(self._on_downloaded)
        self._current_thread.error.connect(self._on_error)
        self._current_thread.start()

    def _on_downloaded(self, path: str):
        self.status_message.emit("Download complete, opening player…")
        self.ready_to_play.emit(path)

    def _on_error(self, msg: str):
        self.status_message.emit(f"Download error: {msg}")
        self.error.emit(msg)

    def cleanup(self):
        """Remove all temp files."""
        for path in self._temp_files:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError:
                pass
        self._temp_files.clear()

    def cancel(self):
        if self._current_thread and self._current_thread.isRunning():
            self._current_thread.terminate()
            self._current_thread.wait(2000)
