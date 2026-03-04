"""VLC-based video player panel."""
import os
import logging
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QSlider, QLabel, QSizePolicy, QFrame
)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QPalette, QColor

import config

log = logging.getLogger(__name__)

try:
    import vlc
    VLC_AVAILABLE = True
except ImportError:
    VLC_AVAILABLE = False
    log.warning("python-vlc not available — player panel will show placeholder")


def _fmt_time(ms: int) -> str:
    sec = max(0, ms // 1000)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class PlayerPanel(QWidget):
    """VLC video player panel."""

    playback_started = pyqtSignal()
    playback_stopped = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._instance = None
        self._player = None
        self._timer = QTimer()
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._update_ui)
        self._build_ui()
        if VLC_AVAILABLE:
            self._init_vlc()

    def _init_vlc(self):
        try:
            self._instance = vlc.Instance("--no-xlib --quiet")
            self._player = self._instance.media_player_new()
            # Embed VLC into our widget
            if os.name == "nt":
                self._player.set_hwnd(int(self._video_frame.winId()))
            else:
                self._player.set_xwindow(int(self._video_frame.winId()))
        except Exception as e:
            log.error(f"VLC init error: {e}")
            self._player = None

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Video frame
        self._video_frame = QFrame()
        self._video_frame.setStyleSheet("background-color: #000000;")
        self._video_frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._video_frame.setMinimumHeight(200)

        if not VLC_AVAILABLE:
            lbl = QLabel("VLC 미설치\npip install python-vlc")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color: #666; font-size: 14px;")
            inner = QVBoxLayout(self._video_frame)
            inner.addWidget(lbl)

        layout.addWidget(self._video_frame)

        # Info label (title/CID)
        self._info_label = QLabel("재생 대기 중")
        self._info_label.setStyleSheet(
            f"color: {config.COLOR_TEXT2}; padding: 4px 8px; font-size: 12px;")
        self._info_label.setWordWrap(True)
        layout.addWidget(self._info_label)

        # Progress slider
        self._slider = QSlider(Qt.Horizontal)
        self._slider.setRange(0, 1000)
        self._slider.setValue(0)
        self._slider.sliderMoved.connect(self._seek)
        layout.addWidget(self._slider)

        # Controls row
        ctrl = QHBoxLayout()
        ctrl.setContentsMargins(8, 4, 8, 8)
        ctrl.setSpacing(6)

        self._play_btn = QPushButton("▶")
        self._play_btn.setFixedWidth(36)
        self._play_btn.clicked.connect(self._toggle_play)

        self._stop_btn = QPushButton("■")
        self._stop_btn.setFixedWidth(36)
        self._stop_btn.clicked.connect(self._stop)

        self._time_label = QLabel("0:00 / 0:00")
        self._time_label.setStyleSheet(f"color: {config.COLOR_TEXT2}; font-size: 12px;")

        # Volume
        vol_label = QLabel("🔊")
        self._vol_slider = QSlider(Qt.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(80)
        self._vol_slider.setFixedWidth(80)
        self._vol_slider.valueChanged.connect(self._set_volume)

        self._fullscreen_btn = QPushButton("⛶")
        self._fullscreen_btn.setFixedWidth(36)
        self._fullscreen_btn.clicked.connect(self._toggle_fullscreen)

        ctrl.addWidget(self._play_btn)
        ctrl.addWidget(self._stop_btn)
        ctrl.addWidget(self._time_label)
        ctrl.addStretch()
        ctrl.addWidget(vol_label)
        ctrl.addWidget(self._vol_slider)
        ctrl.addWidget(self._fullscreen_btn)
        layout.addLayout(ctrl)

    # ── Playback control ──────────────────────────────────────────────────────

    def play_file(self, path: str, title: str = "", cid: str = ""):
        """Load and play a local file."""
        if not VLC_AVAILABLE or not self._player:
            log.warning("VLC not available, cannot play")
            return
        try:
            media = self._instance.media_new(path)
            self._player.set_media(media)
            # Re-embed after media change (Windows fix)
            if os.name == "nt":
                self._player.set_hwnd(int(self._video_frame.winId()))
            self._player.audio_set_volume(self._vol_slider.value())
            self._player.play()
            self._timer.start()
            self._play_btn.setText("⏸")
            self.playback_started.emit()

            cid_short = cid[:16] + "…" if len(cid) > 18 else cid
            self._info_label.setText(
                f"{title or '(untitled)'}  |  CID: {cid_short}"
                if cid else title or "(untitled)"
            )
        except Exception as e:
            log.error(f"Playback error: {e}")

    def _toggle_play(self):
        if not self._player:
            return
        if self._player.is_playing():
            self._player.pause()
            self._play_btn.setText("▶")
        else:
            self._player.play()
            self._play_btn.setText("⏸")
            self._timer.start()

    def _stop(self):
        if not self._player:
            return
        self._player.stop()
        self._timer.stop()
        self._play_btn.setText("▶")
        self._slider.setValue(0)
        self._time_label.setText("0:00 / 0:00")
        self.playback_stopped.emit()

    def _seek(self, pos: int):
        if not self._player:
            return
        self._player.set_position(pos / 1000.0)

    def _set_volume(self, vol: int):
        if self._player:
            self._player.audio_set_volume(vol)

    def _toggle_fullscreen(self):
        if not self._player:
            return
        self._player.set_fullscreen(not self._player.get_fullscreen())

    def _update_ui(self):
        if not self._player or not self._player.is_playing():
            return
        pos = self._player.get_position()
        self._slider.blockSignals(True)
        self._slider.setValue(int(pos * 1000))
        self._slider.blockSignals(False)

        length = self._player.get_length()
        current = self._player.get_time()
        self._time_label.setText(
            f"{_fmt_time(current)} / {_fmt_time(length)}")

    def show_placeholder(self, message: str = ""):
        self._info_label.setText(message or "재생 대기 중")

    def is_playing(self) -> bool:
        return bool(self._player and self._player.is_playing())

    def cleanup(self):
        if self._player:
            self._player.stop()
        self._timer.stop()
