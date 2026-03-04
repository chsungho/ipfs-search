"""Main application window."""
import os
import logging
import threading
from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QSplitter, QDockWidget,
    QStatusBar, QToolBar, QAction, QMessageBox,
    QProgressBar, QFrame
)
from PyQt5.QtCore import Qt, QTimer, pyqtSlot

import config
from core.ipfs_client import IPFSClient
from core.search_engine import SearchEngine
from core.chunk_cache import ChunkCache
from core.chunk_integrity import ChunkIntegrity
from core.peer_network import PeerNetwork
from core.index_manager import IndexManager
from core.video_streamer import VideoStreamer
from core.dht_monitor import DHTMonitor
from core.vps_storage import VPSStorage

from ui.search_panel import SearchPanel
from ui.player_panel import PlayerPanel
from ui.peers_panel import PeersPanel
from ui.upload_dialog import UploadDialog
from ui.settings_dialog import SettingsDialog

log = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._cfg = config.load_config()
        self._ipfs_ok = False

        self._setup_components()
        self._build_ui()
        self._connect_signals()
        self._start_services()

    # ── Component setup ───────────────────────────────────────────────────────

    def _setup_components(self):
        host = self._cfg.get("ipfs_api_host", config.IPFS_API_HOST)
        port = self._cfg.get("ipfs_api_port", config.IPFS_API_PORT)
        self._ipfs = IPFSClient(host, port)

        self._search = SearchEngine()
        self._cache = ChunkCache(self._ipfs)
        self._integrity = ChunkIntegrity(self._ipfs)
        self._peer_net = PeerNetwork(self._ipfs)
        self._index_mgr = IndexManager(self._ipfs, self._search)
        self._streamer = VideoStreamer(self._ipfs)
        self._vps_storage = VPSStorage(self._cfg)
        self._dht_monitor = DHTMonitor(
            self._ipfs, self._search, self._cache, self._integrity,
            interval_sec=self._cfg.get("dht_poll_interval", config.DHT_POLL_INTERVAL_SEC)
        )

    # ── UI build ──────────────────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle(config.WINDOW_TITLE)
        self.setMinimumSize(config.WINDOW_MIN_WIDTH, config.WINDOW_MIN_HEIGHT)

        # Toolbar
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setStyleSheet(
            f"QToolBar {{ background: {config.COLOR_BG3}; border-bottom: 1px solid {config.COLOR_BORDER}; }}"
            f"QToolButton {{ color: {config.COLOR_TEXT}; padding: 4px 8px; }}"
            f"QToolButton:hover {{ background: {config.COLOR_BG}; }}"
        )
        self.addToolBar(tb)

        self._upload_action = QAction("⬆ 업로드", self)
        self._upload_action.triggered.connect(self._open_upload)
        tb.addAction(self._upload_action)

        tb.addSeparator()

        self._settings_action = QAction("⚙ 설정", self)
        self._settings_action.triggered.connect(self._open_settings)
        tb.addAction(self._settings_action)

        tb.addSeparator()

        self._ipfs_status_lbl = QLabel("  IPFS: ❌ 미연결  ")
        self._ipfs_status_lbl.setStyleSheet(f"color: {config.COLOR_ERROR};")
        tb.addWidget(self._ipfs_status_lbl)

        self._mode_lbl = QLabel()
        self._mode_lbl.setStyleSheet(f"color: {config.COLOR_TEXT2}; padding: 0 8px;")
        tb.addWidget(self._mode_lbl)

        # Central splitter
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        sizes = config.SPLITTER_RATIO
        splitter.setSizes(sizes)

        self._search_panel = SearchPanel()
        self._player_panel = PlayerPanel()

        splitter.addWidget(self._search_panel)
        splitter.addWidget(self._player_panel)
        splitter.setStretchFactor(0, sizes[0])
        splitter.setStretchFactor(1, sizes[1])
        main_layout.addWidget(splitter)

        # Peers dock
        self._peers_panel = PeersPanel(self._peer_net, self._cache)
        dock = QDockWidget("네트워크", self)
        dock.setWidget(self._peers_panel)
        dock.setFeatures(
            QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetMovable)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)

        # Status bar
        self._status = QStatusBar()
        self.setStatusBar(self._status)

        self._sb_peers = QLabel("피어: 0")
        self._sb_index = QLabel("인덱스: 0")
        self._sb_cache = QLabel("캐시: 0MB")
        self._sb_tft = QLabel("교환비율: -")

        for lbl in (self._sb_peers, self._sb_index, self._sb_cache, self._sb_tft):
            lbl.setStyleSheet(f"color: {config.COLOR_TEXT2}; padding: 0 8px;")
            self._status.addPermanentWidget(lbl)
            sep = QFrame()
            sep.setFrameShape(QFrame.VLine)
            sep.setStyleSheet(f"color: {config.COLOR_BORDER};")
            self._status.addPermanentWidget(sep)

        # Status bar update timer
        self._sb_timer = QTimer()
        self._sb_timer.setInterval(5000)
        self._sb_timer.timeout.connect(self._update_status_bar)
        self._sb_timer.start()

    def _connect_signals(self):
        self._search_panel.search_requested.connect(self._do_search)
        self._search_panel.play_requested.connect(self._on_play_requested)
        self._search_panel.video_selected.connect(self._on_video_selected)

        self._streamer.ready_to_play.connect(self._on_ready_to_play)
        self._streamer.download_progress.connect(self._on_download_progress)
        self._streamer.error.connect(self._on_stream_error)
        self._streamer.status_message.connect(
            lambda m: self._status.showMessage(m, 3000))

        self._dht_monitor.chunk_deleted.connect(
            lambda cid: self._status.showMessage(f"자동 삭제: {cid[:12]}…", 3000))
        self._dht_monitor.healed.connect(
            lambda cid, n: self._status.showMessage(f"무결성 복구: {cid[:12]}… ({n}블록)", 3000))

        self._vps_storage.mode_changed.connect(self._on_storage_mode_changed)
        self._vps_storage.vps_full_warning.connect(self._on_vps_full)
        self._vps_storage.local_delete_safe.connect(self._on_local_delete_safe)

        self._peer_net.peer_connected.connect(self._on_peer_connected)
        self._peer_net.peer_updated.connect(self._update_status_bar)

        self._index_mgr.index_updated.connect(self._on_index_updated)
        self._index_mgr.manifest_published.connect(
            lambda cid: self._status.showMessage(f"매니페스트 발행: {cid[:16]}…", 3000))

    # ── Services start ────────────────────────────────────────────────────────

    def _start_services(self):
        vps_enabled = self._cfg.get("vps_enabled", False)
        if vps_enabled:
            self._mode_lbl.setText("모드: VPS")
            self._maybe_setup_ssh_tunnel()
        else:
            self._mode_lbl.setText("모드: 로컬")

        # Check IPFS daemon
        if self._ipfs.is_running():
            self._on_ipfs_connected()
        else:
            self._on_ipfs_disconnected()
            if not vps_enabled:
                self._show_local_warning()

        # Load initial search results (recent)
        self._do_search("")

        # Start DHT monitor (only when IPFS is available)
        if self._ipfs_ok:
            self._dht_monitor.start()

        # VPS periodic cleanup timer (every 30 minutes)
        self._vps_cleanup_timer = QTimer()
        self._vps_cleanup_timer.setInterval(30 * 60 * 1000)
        self._vps_cleanup_timer.timeout.connect(self._run_vps_cleanup)
        if self._cfg.get("vps_enabled", False):
            self._vps_cleanup_timer.start()

    def _maybe_setup_ssh_tunnel(self):
        """If VPS mode is enabled, set up SSH port forwarding."""
        vps_host = self._cfg.get("vps_host", "")
        if not vps_host:
            self._show_vps_config_warning()
            return
        # SSH tunnel in background thread
        threading.Thread(target=self._open_ssh_tunnel, daemon=True).start()

    def _open_ssh_tunnel(self):
        """Open SSH tunnel to forward IPFS API/gateway ports from VPS.
        Skipped when a local IPFS daemon is already listening on the API port."""
        import subprocess
        import sys

        # If local IPFS is already running, no tunnel needed
        if self._ipfs.is_running():
            log.info("Local IPFS already running — skipping SSH tunnel")
            return

        host = self._cfg.get("vps_host", "")
        ssh_port = self._cfg.get("vps_ssh_port", 22)
        user = self._cfg.get("vps_user", "root")
        key = self._cfg.get("vps_key_path", "")
        api_port = self._cfg.get("ipfs_api_port", 5001)
        gw_port = self._cfg.get("ipfs_gateway_port", 8080)

        cmd = [
            "ssh",
            "-N", "-o", "StrictHostKeyChecking=no",
            "-o", "ServerAliveInterval=30",
            f"-L", f"{api_port}:127.0.0.1:{api_port}",
            f"-L", f"{gw_port}:127.0.0.1:{gw_port}",
            f"-p", str(ssh_port),
        ]
        if key:
            cmd += ["-i", key]
        cmd.append(f"{user}@{host}")

        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            proc = subprocess.Popen(cmd, **kwargs)
            import time
            time.sleep(2)
            if self._ipfs.is_running():
                from PyQt5.QtCore import QMetaObject, Q_ARG
                QMetaObject.invokeMethod(
                    self, "_on_ipfs_connected", Qt.QueuedConnection)
            self._ssh_proc = proc
        except Exception as e:
            log.error(f"SSH tunnel error: {e}")

    @pyqtSlot()
    @pyqtSlot(str)
    def _on_storage_mode_changed(self, mode: str):
        if mode == "local":
            self._mode_lbl.setText("모드: 로컬 (VPS 폴백)")
            self._mode_lbl.setStyleSheet(f"color: {config.COLOR_WARNING}; padding: 0 8px;")
        else:
            self._mode_lbl.setText("모드: VPS")
            self._mode_lbl.setStyleSheet(f"color: {config.COLOR_SUCCESS}; padding: 0 8px;")
        # Reconnect IPFS client to appropriate host
        host = self._cfg.get("ipfs_api_host", config.IPFS_API_HOST)
        port = self._cfg.get("ipfs_api_port", config.IPFS_API_PORT)
        self._ipfs.host = host
        self._ipfs.port = port

    @pyqtSlot(float, float)
    def _on_vps_full(self, used_gb: float, max_gb: float):
        QMessageBox.warning(
            self, "VPS 저장공간 부족",
            f"VPS IPFS 저장공간이 부족합니다.\n"
            f"사용: {used_gb:.1f}GB / {max_gb:.1f}GB (90% 초과)\n\n"
            f"로컬 IPFS 모드로 자동 전환됩니다.\n"
            f"VPS에서 불필요한 릴레이 청크를 정리해야 합니다."
        )

    @pyqtSlot(str)
    def _on_local_delete_safe(self, cid: str):
        """CID is confirmed on VPS — optionally delete local copy."""
        local_path = self._vps_storage.get_local_path(cid)
        if local_path and os.path.exists(local_path):
            reply = QMessageBox.question(
                self, "로컬 파일 삭제",
                f"다음 파일이 VPS에 업로드 확인되었습니다:\n{local_path}\n\n"
                f"로컬 파일을 삭제하시겠습니까?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                try:
                    os.unlink(local_path)
                    self._status.showMessage(
                        f"로컬 파일 삭제됨: {os.path.basename(local_path)}", 3000)
                except OSError as e:
                    QMessageBox.warning(self, "삭제 실패", str(e))

    @pyqtSlot()
    def _on_ipfs_connected(self):
        self._ipfs_ok = True
        self._ipfs_status_lbl.setText("  IPFS: ✓ 연결됨  ")
        self._ipfs_status_lbl.setStyleSheet(f"color: {config.COLOR_SUCCESS};")

        identity = self._ipfs.id()
        my_id = identity.get("ID", "")
        self._index_mgr._my_peer_id = my_id
        self._peer_net.start()
        self._index_mgr.start(my_id)

        # Determine storage mode (VPS or local)
        threading.Thread(target=self._check_storage_mode, daemon=True).start()

        self._status.showMessage(f"IPFS 연결됨. ID: {my_id[:16]}…", 5000)

    def _check_storage_mode(self):
        mode = self._vps_storage.determine_mode()
        from PyQt5.QtCore import QMetaObject, Qt as Qt_
        if mode == "local":
            QMetaObject.invokeMethod(
                self, "_on_storage_mode_changed",
                Qt_.QueuedConnection,
            )

    def _on_ipfs_disconnected(self):
        self._ipfs_ok = False
        self._ipfs_status_lbl.setText("  IPFS: ❌ 미연결  ")
        self._ipfs_status_lbl.setStyleSheet(f"color: {config.COLOR_ERROR};")
        self._status.showMessage(
            "IPFS 데몬에 연결할 수 없습니다. 로컬 캐시로만 검색합니다.", 5000)

    def _show_local_warning(self):
        QMessageBox.warning(
            self, "로컬 모드 경고",
            "IPFS 데몬에 연결할 수 없습니다.\n\n"
            "로컬 모드에서는:\n"
            "• NAT 뒤에 있으면 다른 피어가 연결하기 어렵습니다.\n"
            "• 기여도(시딩)가 낮아질 수 있습니다.\n"
            "• 업로드한 동영상의 가용성이 제한될 수 있습니다.\n\n"
            "VPS 모드를 사용하면 기여도가 향상됩니다.\n"
            "(설정 → IPFS → VPS IPFS 모드)"
        )

    def _show_vps_config_warning(self):
        QMessageBox.warning(
            self, "VPS 설정 필요",
            "VPS 모드가 활성화되어 있지만 VPS 호스트가 설정되지 않았습니다.\n"
            "설정에서 VPS 호스트를 입력하세요."
        )

    # ── Search ────────────────────────────────────────────────────────────────

    @pyqtSlot(str)
    def _do_search(self, query: str):
        # CID exact match: if query looks like a CID, search directly
        q = query.strip()
        if q and (q.startswith("Qm") or q.startswith("bafy")) and len(q) >= 10:
            entry = self._search.get(q)
            if entry:
                self._search_panel.display_results([entry])
                return

        results = self._search.search(q)
        self._search_panel.display_results(results)

    # ── Playback ──────────────────────────────────────────────────────────────

    @pyqtSlot(dict)
    def _on_play_requested(self, entry: dict):
        cid = entry.get("cid", "")
        if not cid:
            return
        if not self._ipfs_ok:
            QMessageBox.warning(self, "재생 불가",
                                "IPFS 데몬에 연결되지 않아 재생할 수 없습니다.")
            return
        title = entry.get("title", "")
        self._player_panel.show_placeholder(f"다운로드 중: {title}")
        self._current_play_entry = entry
        self._streamer.stream(cid)

    @pyqtSlot(dict)
    def _on_video_selected(self, entry: dict):
        # Show info in player panel while not playing
        if not self._player_panel.is_playing():
            title = entry.get("title", "")
            cid = entry.get("cid", "")
            self._player_panel.show_placeholder(f"{title}\nCID: {cid}")

    @pyqtSlot(str)
    def _on_ready_to_play(self, path: str):
        entry = getattr(self, "_current_play_entry", {})
        title = entry.get("title", "")
        cid = entry.get("cid", "")
        self._player_panel.play_file(path, title=title, cid=cid)

        # Register as relay in cache
        if cid and not self._cache.is_own(cid):
            size = os.path.getsize(path) if os.path.exists(path) else 0
            self._cache.register_relay(cid, size, entry.get("peer_id", ""))

    @pyqtSlot(int, int)
    def _on_download_progress(self, done: int, total: int):
        if total > 0:
            pct = int(done * 100 / total)
            self._status.showMessage(f"다운로드: {pct}% ({done // 1024}KB / {total // 1024}KB)")

    @pyqtSlot(str)
    def _on_stream_error(self, msg: str):
        QMessageBox.warning(self, "재생 오류", msg)

    # ── Peer events ───────────────────────────────────────────────────────────

    @pyqtSlot(str, str)
    def _on_peer_connected(self, peer_id: str, manifest_cid: str):
        self._status.showMessage(
            f"피어 연결됨: {peer_id[:12]}… → 매니페스트 로딩 중", 3000)
        self._index_mgr.fetch_manifest_by_cid(manifest_cid, peer_id)

    @pyqtSlot(int)
    def _on_index_updated(self, total: int):
        self._sb_index.setText(f"인덱스: {total:,}")
        # Refresh results if user has a query
        q = self._search_panel.current_query()
        self._do_search(q)

    # ── Upload ────────────────────────────────────────────────────────────────

    def _open_upload(self):
        if not self._ipfs_ok:
            QMessageBox.warning(self, "업로드 불가",
                                "IPFS 데몬에 연결되지 않아 업로드할 수 없습니다.")
            return
        dlg = UploadDialog(
            self._ipfs, self._integrity,
            my_peer_id=self._peer_net.my_peer_id(),
            cfg=self._cfg,
            parent=self
        )
        dlg.video_added.connect(self._on_video_added)
        dlg.exec_()

    @pyqtSlot(dict)
    def _on_video_added(self, entry: dict):
        cid = entry.get("cid", "")
        size = entry.get("file_size", 0)
        local_path = entry.get("local_path", "")

        # Register as own in cache (never auto-deleted)
        self._cache.register_own(cid, size)

        # If VPS mode: register for VPS upload tracking
        if self._vps_storage.current_mode == "vps" and local_path:
            self._vps_storage.register_vps_upload(cid, local_path, size)
            # Verify pin on VPS asynchronously
            threading.Thread(
                target=self._verify_vps_pin,
                args=(cid,),
                daemon=True
            ).start()

        # Add to manifest and republish
        self._index_mgr.add_video(entry)

        self._status.showMessage(
            f"업로드 완료: {entry.get('title', '')} (CID: {cid[:16]}…)", 5000)
        self._do_search(self._search_panel.current_query())

    def _run_vps_cleanup(self):
        """Periodic VPS storage check and relay cleanup."""
        threading.Thread(
            target=lambda: self._vps_storage.periodic_cleanup(
                self._search.all_cids(),
                dht_provider_threshold=self._cfg.get(
                    "auto_delete_threshold", config.AUTO_DELETE_PROVIDER_THRESHOLD)
            ),
            daemon=True
        ).start()
        # Re-check mode after cleanup
        threading.Thread(target=self._check_storage_mode, daemon=True).start()

    def _verify_vps_pin(self, cid: str):
        """Check if pin is confirmed on VPS, then signal local delete is safe."""
        import time
        time.sleep(3)  # brief wait for pin to propagate
        if self._vps_storage.verify_vps_pin(cid):
            self._vps_storage.confirm_vps_upload(cid)
        else:
            log.warning(f"VPS pin not confirmed for {cid[:12]}")

    # ── Settings ──────────────────────────────────────────────────────────────

    def _open_settings(self):
        dlg = SettingsDialog(self._cfg, parent=self)
        if dlg.exec_():
            self._cfg = dlg.get_config()
            QMessageBox.information(
                self, "설정 저장됨",
                "일부 설정은 재시작 후 적용됩니다."
            )

    # ── Status bar ────────────────────────────────────────────────────────────

    @pyqtSlot()
    @pyqtSlot(str)
    def _update_status_bar(self, *args):
        peers = self._peer_net.all_peers()
        online = sum(1 for p in peers if p.online)
        self._sb_peers.setText(f"피어: {online}/{len(peers)}")

        total = self._search.count()
        self._sb_index.setText(f"인덱스: {total:,}")

        stats = self._cache.stats()
        relay_mb = stats["relay_bytes"] / 1024 / 1024
        limit_gb = config.CACHE_MAX_BYTES / 1024 ** 3
        self._sb_cache.setText(f"캐시: {relay_mb:.1f}MB / {limit_gb:.1f}GB")

        sent, recv = self._cache.get_global_ratio()
        if recv > 0:
            ratio = sent / recv
            color = (config.COLOR_SUCCESS
                     if ratio >= config.TIT_FOR_TAT_RATIO else config.COLOR_WARNING)
            self._sb_tft.setText(
                f"교환비율: ↑{_human(sent)} ↓{_human(recv)} ({ratio:.2f}:1)")
            self._sb_tft.setStyleSheet(f"color: {color}; padding: 0 8px;")
        else:
            self._sb_tft.setText("교환비율: -")

    # ── Cleanup ───────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._dht_monitor.stop()
        self._peer_net.stop()
        self._index_mgr.stop()
        self._streamer.cleanup()
        self._player_panel.cleanup()
        self._search.close()
        # Close SSH tunnel if open
        ssh_proc = getattr(self, "_ssh_proc", None)
        if ssh_proc:
            try:
                ssh_proc.terminate()
            except Exception:
                pass
        event.accept()


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"
