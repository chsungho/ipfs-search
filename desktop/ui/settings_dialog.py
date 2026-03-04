"""Settings dialog for IPFS Video Search."""
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QTabWidget,
    QWidget, QLineEdit, QSpinBox, QDoubleSpinBox,
    QPushButton, QLabel, QDialogButtonBox, QGroupBox,
    QCheckBox, QMessageBox
)
from PyQt5.QtCore import Qt

import config


class SettingsDialog(QDialog):
    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self._cfg = dict(cfg)
        self.setWindowTitle("설정")
        self.setMinimumWidth(440)
        self.setModal(True)
        self._build_ui()
        self._load_values()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        tabs = QTabWidget()

        # ── IPFS tab ──────────────────────────────────────────────────────────
        ipfs_widget = QWidget()
        ipfs_form = QFormLayout(ipfs_widget)

        self._ipfs_host = QLineEdit()
        self._ipfs_port = QSpinBox()
        self._ipfs_port.setRange(1, 65535)
        self._ipfs_gateway_port = QSpinBox()
        self._ipfs_gateway_port.setRange(1, 65535)

        ipfs_form.addRow("API 호스트:", self._ipfs_host)
        ipfs_form.addRow("API 포트:", self._ipfs_port)
        ipfs_form.addRow("게이트웨이 포트:", self._ipfs_gateway_port)

        # VPS section
        vps_group = QGroupBox("VPS IPFS 모드")
        vps_layout = QFormLayout(vps_group)

        self._vps_enabled = QCheckBox("VPS에서 IPFS 실행 (SSH 터널)")
        vps_layout.addRow(self._vps_enabled)

        self._vps_host = QLineEdit()
        self._vps_host.setPlaceholderText("예: 1.2.3.4")
        self._vps_port = QSpinBox()
        self._vps_port.setRange(1, 65535)
        self._vps_port.setValue(22)
        self._vps_user = QLineEdit()
        self._vps_user.setPlaceholderText("예: root")
        self._vps_key = QLineEdit()
        self._vps_key.setPlaceholderText("SSH 키 경로 (비워두면 기본 키)")

        vps_layout.addRow("VPS 호스트:", self._vps_host)
        vps_layout.addRow("SSH 포트:", self._vps_port)
        vps_layout.addRow("SSH 사용자:", self._vps_user)
        vps_layout.addRow("SSH 키:", self._vps_key)

        self._vps_storage_max = QDoubleSpinBox()
        self._vps_storage_max.setRange(1.0, 10000.0)
        self._vps_storage_max.setSuffix(" GB")
        self._vps_storage_max.setDecimals(1)
        self._vps_storage_max.setToolTip(
            "VPS 저장공간 한도. 90% 초과 시 로컬 IPFS로 자동 전환됩니다.")
        vps_layout.addRow("VPS 저장 한도:", self._vps_storage_max)

        note = QLabel(
            "⚠ 로컬 IPFS 사용 시 NAT 뒤에 있으면 기여도가 낮아집니다.\n"
            "VPS 모드를 사용하면 공개 IP로 기여도가 향상됩니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {config.COLOR_WARNING}; font-size: 12px;")
        vps_layout.addRow(note)

        ipfs_form.addRow(vps_group)
        tabs.addTab(ipfs_widget, "IPFS")

        # ── Cache tab ─────────────────────────────────────────────────────────
        cache_widget = QWidget()
        cache_form = QFormLayout(cache_widget)

        self._cache_max_gb = QDoubleSpinBox()
        self._cache_max_gb.setRange(0.1, 1000.0)
        self._cache_max_gb.setSuffix(" GB")
        self._cache_max_gb.setDecimals(1)

        self._auto_delete_threshold = QSpinBox()
        self._auto_delete_threshold.setRange(1, 100)
        self._auto_delete_threshold.setSuffix(" providers")

        self._tit_for_tat_ratio = QDoubleSpinBox()
        self._tit_for_tat_ratio.setRange(0.0, 1.0)
        self._tit_for_tat_ratio.setSingleStep(0.05)
        self._tit_for_tat_ratio.setDecimals(2)

        self._dht_poll_interval = QSpinBox()
        self._dht_poll_interval.setRange(30, 3600)
        self._dht_poll_interval.setSuffix(" 초")

        cache_form.addRow("최대 릴레이 캐시:", self._cache_max_gb)
        cache_form.addRow("자동 삭제 임계값:", self._auto_delete_threshold)
        cache_form.addRow("Tit-for-tat 비율:", self._tit_for_tat_ratio)
        cache_form.addRow("DHT 폴링 간격:", self._dht_poll_interval)

        cache_note = QLabel(
            "자동 삭제: provider 수가 임계값 이상이고 tit-for-tat이 충족된\n"
            "릴레이 청크를 자동으로 제거합니다."
        )
        cache_note.setWordWrap(True)
        cache_note.setStyleSheet(f"color: {config.COLOR_TEXT2}; font-size: 12px;")
        cache_form.addRow(cache_note)

        tabs.addTab(cache_widget, "캐시")

        layout.addWidget(tabs)

        # Buttons
        btn_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self._save)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _load_values(self):
        self._ipfs_host.setText(
            self._cfg.get("ipfs_api_host", config.IPFS_API_HOST))
        self._ipfs_port.setValue(
            self._cfg.get("ipfs_api_port", config.IPFS_API_PORT))
        self._ipfs_gateway_port.setValue(
            self._cfg.get("ipfs_gateway_port", config.IPFS_GATEWAY_PORT))

        self._vps_enabled.setChecked(self._cfg.get("vps_enabled", False))
        self._vps_host.setText(self._cfg.get("vps_host", ""))
        self._vps_port.setValue(self._cfg.get("vps_ssh_port", 22))
        self._vps_user.setText(self._cfg.get("vps_user", "root"))
        self._vps_key.setText(self._cfg.get("vps_key_path", ""))
        self._vps_storage_max.setValue(self._cfg.get("vps_storage_max_gb", 10.0))

        self._cache_max_gb.setValue(
            self._cfg.get("cache_max_gb", config.CACHE_MAX_GB))
        self._auto_delete_threshold.setValue(
            self._cfg.get("auto_delete_threshold", config.AUTO_DELETE_PROVIDER_THRESHOLD))
        self._tit_for_tat_ratio.setValue(
            self._cfg.get("tit_for_tat_ratio", config.TIT_FOR_TAT_RATIO))
        self._dht_poll_interval.setValue(
            self._cfg.get("dht_poll_interval", config.DHT_POLL_INTERVAL_SEC))

    def _save(self):
        self._cfg.update({
            "ipfs_api_host": self._ipfs_host.text().strip(),
            "ipfs_api_port": self._ipfs_port.value(),
            "ipfs_gateway_port": self._ipfs_gateway_port.value(),
            "vps_enabled": self._vps_enabled.isChecked(),
            "vps_host": self._vps_host.text().strip(),
            "vps_ssh_port": self._vps_port.value(),
            "vps_user": self._vps_user.text().strip(),
            "vps_key_path": self._vps_key.text().strip(),
            "vps_storage_max_gb": self._vps_storage_max.value(),
            "cache_max_gb": self._cache_max_gb.value(),
            "auto_delete_threshold": self._auto_delete_threshold.value(),
            "tit_for_tat_ratio": self._tit_for_tat_ratio.value(),
            "dht_poll_interval": self._dht_poll_interval.value(),
        })
        config.save_config(self._cfg)
        self.accept()

    def get_config(self) -> dict:
        return dict(self._cfg)
