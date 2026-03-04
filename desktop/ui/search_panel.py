"""Search bar and results table panel."""
import time
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QLabel, QAbstractItemView,
    QMenu, QAction
)
from PyQt5.QtCore import Qt, pyqtSignal, QTimer
from PyQt5.QtGui import QFont, QColor, QCursor

import config

_COLS = ["제목", "CID", "피어", "시간", "복제본", "크기"]
_COL_TITLE = 0
_COL_CID = 1
_COL_PEER = 2
_COL_DUR = 3
_COL_PROV = 4
_COL_SIZE = 5


def _fmt_duration(sec: int) -> str:
    if not sec:
        return "-"
    h, r = divmod(int(sec), 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_size(b: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


def _prov_dots(count: int) -> str:
    filled = min(count, 5)
    return "●" * filled + "○" * (5 - filled)


class SearchPanel(QWidget):
    search_requested = pyqtSignal(str)  # query string
    video_selected = pyqtSignal(dict)   # video entry dict
    play_requested = pyqtSignal(dict)   # double-click / play button

    def __init__(self, parent=None):
        super().__init__(parent)
        self._results: list[dict] = []
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Search bar
        bar = QHBoxLayout()
        bar.setSpacing(6)

        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText("제목 또는 CID로 검색…")
        self._search_input.setMinimumHeight(32)
        self._search_input.returnPressed.connect(self._do_search)

        self._search_btn = QPushButton("검색")
        self._search_btn.setObjectName("accent")
        self._search_btn.setMinimumHeight(32)
        self._search_btn.setFixedWidth(60)
        self._search_btn.clicked.connect(self._do_search)

        bar.addWidget(self._search_input)
        bar.addWidget(self._search_btn)
        layout.addLayout(bar)

        # Result count label
        self._count_label = QLabel("검색 결과 없음")
        self._count_label.setObjectName("section_title")
        layout.addWidget(self._count_label)

        # Results table
        self._table = QTableWidget()
        self._table.setColumnCount(len(_COLS))
        self._table.setHorizontalHeaderLabels(_COLS)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.horizontalHeader().setStretchLastSection(False)
        self._table.verticalHeader().setVisible(False)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._context_menu)

        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(_COL_TITLE, QHeaderView.Stretch)
        hh.setSectionResizeMode(_COL_CID, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_PEER, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_DUR, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_PROV, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(_COL_SIZE, QHeaderView.ResizeToContents)

        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.doubleClicked.connect(self._on_double_click)

        layout.addWidget(self._table)

        # Debounce timer for live search
        self._debounce = QTimer()
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._do_search)
        self._search_input.textChanged.connect(
            lambda _: self._debounce.start(400))

    def _do_search(self):
        query = self._search_input.text().strip()
        self.search_requested.emit(query)

    def display_results(self, results: list):
        self._results = results
        self._table.setRowCount(0)

        for row_idx, entry in enumerate(results):
            self._table.insertRow(row_idx)

            title = entry.get("title", "")
            cid = entry.get("cid", "")
            peer = entry.get("peer_id", "")
            dur = _fmt_duration(entry.get("duration_sec", 0))
            prov = entry.get("provider_count", 0)
            size = _fmt_size(entry.get("file_size", 0))

            # Short peer display
            peer_short = peer[:8] + "…" if len(peer) > 10 else peer
            # Short CID display
            cid_short = cid[:12] + "…" if len(cid) > 14 else cid

            items = [
                QTableWidgetItem(title),
                QTableWidgetItem(cid_short),
                QTableWidgetItem(peer_short),
                QTableWidgetItem(dur),
                QTableWidgetItem(_prov_dots(prov)),
                QTableWidgetItem(size),
            ]

            # Color provider dots by count
            prov_item = items[_COL_PROV]
            if prov >= 10:
                prov_item.setForeground(QColor(config.COLOR_SUCCESS))
            elif prov >= 5:
                prov_item.setForeground(QColor(config.COLOR_ACCENT))
            elif prov > 0:
                prov_item.setForeground(QColor(config.COLOR_WARNING))
            else:
                prov_item.setForeground(QColor(config.COLOR_ERROR))

            # Store full CID as tooltip and user data
            items[_COL_CID].setToolTip(cid)
            items[_COL_PEER].setToolTip(peer)
            items[_COL_TITLE].setToolTip(entry.get("description", title))

            for col, item in enumerate(items):
                item.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft)
                self._table.setItem(row_idx, col, item)

        n = len(results)
        self._count_label.setText(
            f"{n} 개 결과" if n else "결과 없음"
        )

    def _on_selection_changed(self):
        selected = self._table.selectedItems()
        if not selected:
            return
        row = self._table.currentRow()
        if 0 <= row < len(self._results):
            self.video_selected.emit(self._results[row])

    def _on_double_click(self, idx):
        row = idx.row()
        if 0 <= row < len(self._results):
            self.play_requested.emit(self._results[row])

    def _context_menu(self, pos):
        row = self._table.rowAt(pos.y())
        if row < 0 or row >= len(self._results):
            return
        entry = self._results[row]
        cid = entry.get("cid", "")

        menu = QMenu(self)
        play_action = QAction("▶ 재생", self)
        copy_cid_action = QAction("CID 복사", self)
        copy_title_action = QAction("제목 복사", self)

        play_action.triggered.connect(lambda: self.play_requested.emit(entry))
        copy_cid_action.triggered.connect(
            lambda: self._copy_to_clipboard(cid))
        copy_title_action.triggered.connect(
            lambda: self._copy_to_clipboard(entry.get("title", "")))

        menu.addAction(play_action)
        menu.addSeparator()
        menu.addAction(copy_cid_action)
        menu.addAction(copy_title_action)
        menu.exec_(QCursor.pos())

    def _copy_to_clipboard(self, text: str):
        from PyQt5.QtWidgets import QApplication
        QApplication.clipboard().setText(text)

    def set_search_text(self, text: str):
        self._search_input.setText(text)
        self._do_search()

    def current_query(self) -> str:
        return self._search_input.text().strip()
