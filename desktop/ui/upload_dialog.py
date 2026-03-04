"""Video upload dialog: add a video to IPFS and publish to manifest."""
import os
import time
import logging
import subprocess
import json
from datetime import datetime, timezone
from PyQt5.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLineEdit, QTextEdit, QPushButton, QLabel,
    QProgressBar, QFileDialog, QMessageBox, QCheckBox,
    QDialogButtonBox, QFrame, QComboBox
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal

import config
from core.ipfs_client import IPFSClient, IPFSError
from core.chunk_integrity import ChunkIntegrity
from core.efficient_uploader import efficient_add, UploadError as EfficientUploadError

log = logging.getLogger(__name__)


def _probe_video(file_path: str) -> tuple:
    """Return (resolution, duration_sec) using ffprobe, or ('', 0) on failure."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_streams", "-show_format", "-select_streams", "v:0",
             file_path],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            streams = data.get("streams", [])
            fmt = data.get("format", {})
            resolution = ""
            dur = 0
            if streams:
                s = streams[0]
                w, h = s.get("width", 0), s.get("height", 0)
                if w and h:
                    resolution = f"{w}x{h}"
                dur_str = s.get("duration") or fmt.get("duration", "0")
                try:
                    dur = int(float(dur_str))
                except (ValueError, TypeError):
                    dur = 0
            return resolution, dur
    except FileNotFoundError:
        log.debug("ffprobe not found, trying VLC fallback")
    except Exception as e:
        log.debug(f"ffprobe error: {e}")

    # Fallback: VLC media parse (duration only)
    try:
        import vlc
        inst = vlc.Instance("--no-video", "--quiet")
        media = inst.media_new(file_path)
        media.parse()
        dur_ms = media.get_duration()
        return "", int(dur_ms / 1000) if dur_ms > 0 else 0
    except Exception as e:
        log.debug(f"VLC fallback error: {e}")

    return "", 0


class UploadThread(QThread):
    progress = pyqtSignal(int, int, str)  # done, total, stage
    finished = pyqtSignal(str, str)       # video_cid, thumb_cid
    error = pyqtSignal(str)

    def __init__(self, ipfs: IPFSClient, integrity: ChunkIntegrity,
                 file_path: str, thumb_path: str = "",
                 cfg: dict = None, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._integrity = integrity
        self._file_path = file_path
        self._thumb_path = thumb_path
        self._cfg = cfg or {}

    def run(self):
        try:
            # Duplicate check
            self.progress.emit(0, 100, "중복 확인 중…")
            existing = self._integrity.check_before_upload(self._file_path)
            if existing:
                self.finished.emit(existing, "")
                return

            # Upload video using disk-efficient strategy
            size = os.path.getsize(self._file_path)
            self.progress.emit(0, size, "IPFS 업로드 중…")

            def _prog(done, total):
                strategy_hint = ""
                if self._cfg.get("vps_enabled") and self._cfg.get("vps_host"):
                    strategy_hint = " (VPS 스트림)"
                self.progress.emit(done, total or size,
                                   f"IPFS 업로드 중…{strategy_hint}")

            rate_mb = self._cfg.get("io_rate_limit_mb", 0)
            video_cid, strategy = efficient_add(
                self._file_path, self._cfg,
                progress_cb=_prog, rate_mb=rate_mb,
            )
            log.info(f"Upload done cid={video_cid} strategy={strategy}")

            # Upload thumbnail (small file — standard add is fine)
            thumb_cid = ""
            if self._thumb_path and os.path.exists(self._thumb_path):
                self.progress.emit(0, 100, "썸네일 업로드 중…")
                thumb_cid = self._ipfs.add_file(self._thumb_path)

            # Register hash for future duplicate detection
            file_hash = self._integrity.compute_file_hash(self._file_path)
            if file_hash:
                self._integrity.register_hash(file_hash, video_cid)

            self.finished.emit(video_cid, thumb_cid)
        except (IPFSError, EfficientUploadError) as e:
            self.error.emit(f"IPFS 오류: {e}")
        except Exception as e:
            self.error.emit(f"업로드 실패: {e}")


class UploadDialog(QDialog):
    video_added = pyqtSignal(dict)  # emits the manifest video entry

    def __init__(self, ipfs: IPFSClient, integrity: ChunkIntegrity,
                 my_peer_id: str = "", cfg: dict = None, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._integrity = integrity
        self._my_peer_id = my_peer_id
        self._cfg = cfg or {}
        self._file_path = ""
        self._thumb_path = ""
        self._upload_thread = None

        self.setWindowTitle("동영상 업로드")
        self.setMinimumWidth(480)
        self.setModal(True)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        # File selection
        file_layout = QHBoxLayout()
        self._file_label = QLabel("파일 선택되지 않음")
        self._file_label.setStyleSheet(f"color: {config.COLOR_TEXT2};")
        self._file_label.setWordWrap(True)
        self._browse_btn = QPushButton("파일 선택…")
        self._browse_btn.clicked.connect(self._browse_file)
        file_layout.addWidget(self._file_label, 1)
        file_layout.addWidget(self._browse_btn)
        layout.addLayout(file_layout)

        # Thumbnail
        thumb_layout = QHBoxLayout()
        self._thumb_label = QLabel("썸네일 없음")
        self._thumb_label.setStyleSheet(f"color: {config.COLOR_TEXT2};")
        self._thumb_btn = QPushButton("썸네일 선택…")
        self._thumb_btn.clicked.connect(self._browse_thumb)
        thumb_layout.addWidget(self._thumb_label, 1)
        thumb_layout.addWidget(self._thumb_btn)
        layout.addLayout(thumb_layout)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"color: {config.COLOR_BORDER};")
        layout.addWidget(sep)

        # Metadata form
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)

        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("동영상 제목 (필수)")

        self._desc_edit = QTextEdit()
        self._desc_edit.setPlaceholderText("설명 (선택)")
        self._desc_edit.setMaximumHeight(80)

        self._tags_edit = QLineEdit()
        self._tags_edit.setPlaceholderText("태그 (쉼표로 구분, 선택)")

        self._type_combo = QComboBox()
        self._type_combo.addItems(["동영상", "이미지", "텍스트/문서", "기타"])
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)

        self._res_edit = QLineEdit()
        self._res_edit.setPlaceholderText("예: 1920x1080")

        self._dur_edit = QLineEdit()
        self._dur_edit.setPlaceholderText("초 단위 (예: 360)")

        form.addRow("제목:", self._title_edit)
        form.addRow("파일 종류:", self._type_combo)
        form.addRow("설명:", self._desc_edit)
        form.addRow("태그:", self._tags_edit)
        form.addRow("해상도:", self._res_edit)
        form.addRow("길이(초):", self._dur_edit)
        layout.addLayout(form)

        # Progress
        self._progress = QProgressBar()
        self._progress.setVisible(False)
        self._progress_label = QLabel("")
        self._progress_label.setStyleSheet(f"color: {config.COLOR_TEXT2}; font-size: 12px;")
        layout.addWidget(self._progress)
        layout.addWidget(self._progress_label)

        # Result CID display
        self._result_label = QLabel("")
        self._result_label.setStyleSheet(f"color: {config.COLOR_SUCCESS};")
        self._result_label.setWordWrap(True)
        layout.addWidget(self._result_label)

        # Buttons
        btn_layout = QHBoxLayout()
        self._upload_btn = QPushButton("업로드")
        self._upload_btn.setObjectName("accent")
        self._upload_btn.setEnabled(False)
        self._upload_btn.clicked.connect(self._start_upload)

        self._close_btn = QPushButton("닫기")
        self._close_btn.clicked.connect(self.accept)

        btn_layout.addStretch()
        btn_layout.addWidget(self._upload_btn)
        btn_layout.addWidget(self._close_btn)
        layout.addLayout(btn_layout)

    _FILE_FILTERS = {
        0: ("동영상 (*.mp4 *.mkv *.avi *.mov *.webm *.flv *.wmv *.m4v *.ts);;"
            "모든 파일 (*)"),
        1: ("이미지 (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.tiff *.svg *.heic *.avif);;"
            "모든 파일 (*)"),
        2: ("텍스트/문서 (*.pdf *.doc *.docx *.txt *.md *.epub *.odt *.csv *.rtf);;"
            "모든 파일 (*)"),
        3: "모든 파일 (*)",
    }
    _FILE_DIALOGS = {
        0: "동영상 파일 선택",
        1: "이미지 파일 선택",
        2: "문서/텍스트 파일 선택",
        3: "파일 선택",
    }

    def _on_type_changed(self, index: int):
        """Show/hide resolution+duration fields based on file type."""
        is_video = (index == 0)
        # Find rows for 해상도/길이 and toggle visibility
        form = None
        for i in range(self.layout().count()):
            item = self.layout().itemAt(i)
            if item and item.layout() and hasattr(item.layout(), 'labelForField'):
                form = item.layout()
                break
        self._res_edit.setVisible(is_video)
        self._dur_edit.setVisible(is_video)

    def _browse_file(self):
        idx = self._type_combo.currentIndex()
        filt = self._FILE_FILTERS.get(idx, "모든 파일 (*)")
        title = self._FILE_DIALOGS.get(idx, "파일 선택")
        path, _ = QFileDialog.getOpenFileName(self, title, "", filt)
        if path:
            self._file_path = path
            fname = os.path.basename(path)
            self._file_label.setText(fname)
            if not self._title_edit.text():
                self._title_edit.setText(os.path.splitext(fname)[0])
            # Auto-detect file type and set combo
            from core.search_engine import ext_to_file_type
            ext = os.path.splitext(fname)[1]
            ftype = ext_to_file_type(ext)
            type_idx = {"video": 0, "image": 1, "document": 2}.get(ftype, 3)
            self._type_combo.setCurrentIndex(type_idx)
            # Auto-extract resolution/duration for video
            if ftype == "video":
                self._file_label.setText(f"{fname}  (메타데이터 분석 중…)")
                QApplication.processEvents()
                res, dur = _probe_video(path)
                self._file_label.setText(fname)
                if res:
                    self._res_edit.setText(res)
                if dur:
                    self._dur_edit.setText(str(dur))
            self._upload_btn.setEnabled(True)

    def _browse_thumb(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "썸네일 선택", "",
            "이미지 (*.jpg *.jpeg *.png *.webp);;모든 파일 (*)"
        )
        if path:
            self._thumb_path = path
            self._thumb_label.setText(os.path.basename(path))

    def _start_upload(self):
        if not self._file_path:
            return
        title = self._title_edit.text().strip()
        if not title:
            QMessageBox.warning(self, "입력 오류", "제목을 입력하세요.")
            return

        self._upload_btn.setEnabled(False)
        self._browse_btn.setEnabled(False)
        self._progress.setVisible(True)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)

        self._upload_thread = UploadThread(
            self._ipfs, self._integrity,
            self._file_path, self._thumb_path,
            cfg=self._cfg,
        )
        self._upload_thread.progress.connect(self._on_progress)
        self._upload_thread.finished.connect(self._on_finished)
        self._upload_thread.error.connect(self._on_error)
        self._upload_thread.start()

    def _on_progress(self, done: int, total: int, stage: str):
        self._progress_label.setText(stage)
        if total > 0:
            pct = int(done * 100 / total)
            self._progress.setValue(pct)

    def _on_finished(self, video_cid: str, thumb_cid: str):
        self._progress.setValue(100)
        self._result_label.setText(f"업로드 완료!\nCID: {video_cid}")
        self._progress_label.setText("완료")
        self._upload_btn.setEnabled(True)
        self._browse_btn.setEnabled(True)

        size = os.path.getsize(self._file_path) if self._file_path else 0
        tags_raw = self._tags_edit.text().strip()
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

        try:
            dur = int(self._dur_edit.text().strip())
        except ValueError:
            dur = 0

        import mimetypes
        from core.search_engine import ext_to_file_type, mime_to_file_type
        _COMBO_TO_TYPE = {0: "video", 1: "image", 2: "document", 3: "other"}
        file_type = _COMBO_TO_TYPE.get(self._type_combo.currentIndex(), "other")
        mime = mimetypes.guess_type(self._file_path)[0] or ""

        entry = {
            "cid": video_cid,
            "title": self._title_edit.text().strip(),
            "description": self._desc_edit.toPlainText().strip(),
            "tags": tags,
            "file_type": file_type,
            "mime_type": mime,
            "duration_sec": dur,
            "resolution": self._res_edit.text().strip(),
            "file_size": size,
            "thumbnail_cid": thumb_cid,
            "added_at": datetime.now(timezone.utc).isoformat(),
            "local_path": self._file_path,
        }
        self.video_added.emit(entry)

    def _on_error(self, msg: str):
        self._progress.setVisible(False)
        self._progress_label.setText("")
        self._upload_btn.setEnabled(True)
        self._browse_btn.setEnabled(True)
        QMessageBox.critical(self, "업로드 오류", msg)
