"""Network status and peers panel (collapsible dock)."""
import time
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QPushButton, QFrame
)
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor

import config
from core.peer_network import PeerNetwork, PeerInfo
from core.chunk_cache import ChunkCache

_COLS = ["피어 ID", "상태", "동영상", "기여도 (↑/↓)", "점수"]
_COL_ID = 0
_COL_STATUS = 1
_COL_VIDEOS = 2
_COL_CONTRIB = 3
_COL_SCORE = 4


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


class PeersPanel(QWidget):
    def __init__(self, peer_net: PeerNetwork, cache: ChunkCache, parent=None):
        super().__init__(parent)
        self._peer_net = peer_net
        self._cache = cache
        self._build_ui()

        # Refresh every 10 seconds
        self._refresh_timer = QTimer()
        self._refresh_timer.setInterval(10_000)
        self._refresh_timer.timeout.connect(self.refresh)
        self._refresh_timer.start()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Summary row
        summary_layout = QHBoxLayout()

        self._peer_count_lbl = QLabel("피어: 0")
        self._peer_count_lbl.setStyleSheet(f"color: {config.COLOR_TEXT2};")

        self._cache_lbl = QLabel("캐시: 0B / 0B")
        self._cache_lbl.setStyleSheet(f"color: {config.COLOR_TEXT2};")

        self._tft_lbl = QLabel("교환비율: ↑0B ↓0B")
        self._tft_lbl.setStyleSheet(f"color: {config.COLOR_TEXT2};")

        self._refresh_btn = QPushButton("새로고침")
        self._refresh_btn.setFixedWidth(80)
        self._refresh_btn.clicked.connect(self.refresh)

        summary_layout.addWidget(self._peer_count_lbl)
        summary_layout.addWidget(self._sep())
        summary_layout.addWidget(self._cache_lbl)
        summary_layout.addWidget(self._sep())
        summary_layout.addWidget(self._tft_lbl)
        summary_layout.addStretch()
        summary_layout.addWidget(self._refresh_btn)
        layout.addLayout(summary_layout)

        # Peers table
        self._table = QTableWidget()
        self._table.setColumnCount(len(_COLS))
        self._table.setHorizontalHeaderLabels(_COLS)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setMaximumHeight(180)

        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(_COL_ID, QHeaderView.Stretch)
        hh.setSectionResizeMode(_COL_STATUS, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_VIDEOS, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_CONTRIB, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_SCORE, QHeaderView.ResizeToContents)

        layout.addWidget(self._table)

    def _sep(self) -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        sep.setStyleSheet(f"color: {config.COLOR_BORDER};")
        sep.setMaximumHeight(16)
        return sep

    def refresh(self):
        peers = self._peer_net.all_peers()
        self._peer_count_lbl.setText(
            f"피어: {len(peers)} ({sum(1 for p in peers if p.online)} 온라인)")

        # Cache stats
        stats = self._cache.stats()
        cache_mb = stats["relay_bytes"] / 1024 / 1024
        limit_mb = config.CACHE_MAX_BYTES / 1024 / 1024
        self._cache_lbl.setText(
            f"캐시: {cache_mb:.1f}MB / {limit_mb:.0f}MB")

        # Bitswap stats
        sent, recv = self._cache.get_global_ratio()
        ratio = sent / recv if recv else 0.0
        color = config.COLOR_SUCCESS if ratio >= config.TIT_FOR_TAT_RATIO else config.COLOR_WARNING
        balance = "✓ 균형" if ratio >= config.TIT_FOR_TAT_RATIO else "⚠ 불균형"
        self._tft_lbl.setText(
            f"교환비율: ↑{_human(sent)} ↓{_human(recv)} ({ratio:.2f}:1) {balance}")
        self._tft_lbl.setStyleSheet(f"color: {color};")

        # Peers table
        self._table.setRowCount(0)
        for row_idx, peer in enumerate(sorted(
                peers, key=lambda p: (not p.online, p.peer_id))):
            self._table.insertRow(row_idx)

            pid_short = peer.peer_id[:12] + "…" if len(peer.peer_id) > 14 else peer.peer_id
            status = "● 온라인" if peer.online else "○ 오프라인"
            contrib = f"↑{_human(peer.sent_bytes)} ↓{_human(peer.recv_bytes)}"
            score = f"{peer.contribution_score:.2f}"

            items = [
                QTableWidgetItem(pid_short),
                QTableWidgetItem(status),
                QTableWidgetItem(str(peer.video_count)),
                QTableWidgetItem(contrib),
                QTableWidgetItem(score),
            ]
            items[_COL_ID].setToolTip(peer.peer_id)

            status_color = QColor(config.COLOR_SUCCESS) if peer.online else QColor(config.COLOR_TEXT2)
            items[_COL_STATUS].setForeground(status_color)

            try:
                score_val = float(score)
            except ValueError:
                score_val = 0.0
            if score_val >= 1.0:
                items[_COL_SCORE].setForeground(QColor(config.COLOR_SUCCESS))
            elif score_val >= 0.5:
                items[_COL_SCORE].setForeground(QColor(config.COLOR_WARNING))
            else:
                items[_COL_SCORE].setForeground(QColor(config.COLOR_ERROR))

            for col, item in enumerate(items):
                item.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft)
                self._table.setItem(row_idx, col, item)
