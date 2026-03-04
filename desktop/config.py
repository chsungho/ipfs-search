"""Configuration for IPFS Video Search Engine."""
import os
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

# IPFS
IPFS_API_HOST = "127.0.0.1"
IPFS_API_PORT = 5001
IPFS_GATEWAY_HOST = "127.0.0.1"
IPFS_GATEWAY_PORT = 8080
IPFS_API_TIMEOUT = 30

# Pubsub topics
PUBSUB_PEERS_TOPIC = "ipfs-video-search/peers"
PUBSUB_MANIFESTS_TOPIC = "ipfs-video-search/manifests"

# Cache
CACHE_MAX_GB = 2.0
CACHE_MAX_BYTES = int(CACHE_MAX_GB * 1024 ** 3)

# Auto-delete: remove relay chunks when provider_count >= this
AUTO_DELETE_PROVIDER_THRESHOLD = 10

# Tit-for-tat: target sent/received ratio
TIT_FOR_TAT_RATIO = 0.8  # must send at least 80% of what you receive

# DHT monitor
DHT_POLL_INTERVAL_SEC = 300   # 5 minutes
DHT_FINDPROVS_LIMIT = 20

# Index manager
MANIFEST_REPUBLISH_INTERVAL_SEC = 300  # 5 minutes

# Peer network
PEER_ANNOUNCE_INTERVAL_SEC = 120  # 2 minutes

# UI
WINDOW_TITLE = "IPFS Video Search"
WINDOW_MIN_WIDTH = 1100
WINDOW_MIN_HEIGHT = 650
SPLITTER_RATIO = [45, 55]

# Dark theme colors
COLOR_BG = "#1a1a1a"
COLOR_BG2 = "#242424"
COLOR_BG3 = "#2d2d2d"
COLOR_ACCENT = "#4a9eff"
COLOR_ACCENT2 = "#2d7dd2"
COLOR_TEXT = "#e0e0e0"
COLOR_TEXT2 = "#a0a0a0"
COLOR_SUCCESS = "#4caf50"
COLOR_WARNING = "#ff9800"
COLOR_ERROR = "#f44336"
COLOR_BORDER = "#3d3d3d"

DARK_STYLESHEET = f"""
QWidget {{
    background-color: {COLOR_BG};
    color: {COLOR_TEXT};
    font-family: 'Segoe UI', Arial, sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog {{
    background-color: {COLOR_BG};
}}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {COLOR_BG3};
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    padding: 4px 8px;
    color: {COLOR_TEXT};
}}
QLineEdit:focus, QTextEdit:focus {{
    border-color: {COLOR_ACCENT};
}}
QPushButton {{
    background-color: {COLOR_BG3};
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    padding: 5px 12px;
    color: {COLOR_TEXT};
}}
QPushButton:hover {{
    background-color: {COLOR_ACCENT2};
    border-color: {COLOR_ACCENT};
}}
QPushButton:pressed {{
    background-color: {COLOR_ACCENT};
}}
QPushButton#accent {{
    background-color: {COLOR_ACCENT};
    border-color: {COLOR_ACCENT};
    color: white;
    font-weight: bold;
}}
QPushButton#accent:hover {{
    background-color: {COLOR_ACCENT2};
}}
QTableWidget, QTableView {{
    background-color: {COLOR_BG2};
    border: 1px solid {COLOR_BORDER};
    gridline-color: {COLOR_BORDER};
    selection-background-color: {COLOR_ACCENT2};
}}
QHeaderView::section {{
    background-color: {COLOR_BG3};
    border: none;
    border-right: 1px solid {COLOR_BORDER};
    border-bottom: 1px solid {COLOR_BORDER};
    padding: 4px 8px;
    color: {COLOR_TEXT2};
    font-weight: bold;
}}
QTableWidget::item:selected {{
    background-color: {COLOR_ACCENT2};
}}
QScrollBar:vertical, QScrollBar:horizontal {{
    background-color: {COLOR_BG2};
    width: 10px;
    height: 10px;
}}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: {COLOR_BG3};
    border-radius: 5px;
    min-height: 20px;
}}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
    background-color: {COLOR_ACCENT2};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0; height: 0;
}}
QSplitter::handle {{
    background-color: {COLOR_BORDER};
}}
QStatusBar {{
    background-color: {COLOR_BG3};
    border-top: 1px solid {COLOR_BORDER};
    color: {COLOR_TEXT2};
}}
QTabWidget::pane {{
    border: 1px solid {COLOR_BORDER};
    background-color: {COLOR_BG2};
}}
QTabBar::tab {{
    background-color: {COLOR_BG3};
    border: 1px solid {COLOR_BORDER};
    padding: 5px 12px;
    margin-right: 2px;
}}
QTabBar::tab:selected {{
    background-color: {COLOR_BG2};
    border-bottom: 2px solid {COLOR_ACCENT};
    color: {COLOR_ACCENT};
}}
QLabel#section_title {{
    color: {COLOR_TEXT2};
    font-size: 11px;
    font-weight: bold;
    letter-spacing: 1px;
}}
QProgressBar {{
    background-color: {COLOR_BG3};
    border: 1px solid {COLOR_BORDER};
    border-radius: 3px;
    text-align: center;
}}
QProgressBar::chunk {{
    background-color: {COLOR_ACCENT};
    border-radius: 3px;
}}
QGroupBox {{
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    margin-top: 8px;
    padding-top: 8px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 8px;
    color: {COLOR_TEXT2};
}}
QSlider::groove:horizontal {{
    background-color: {COLOR_BG3};
    height: 4px;
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background-color: {COLOR_ACCENT};
    width: 12px;
    height: 12px;
    border-radius: 6px;
    margin: -4px 0;
}}
QSlider::sub-page:horizontal {{
    background-color: {COLOR_ACCENT};
    border-radius: 2px;
}}
QToolTip {{
    background-color: {COLOR_BG3};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    padding: 3px;
}}
"""

# Runtime config file
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")

_DEFAULTS = {
    "ipfs_api_host": IPFS_API_HOST,
    "ipfs_api_port": IPFS_API_PORT,
    "ipfs_gateway_port": IPFS_GATEWAY_PORT,
    "cache_max_gb": CACHE_MAX_GB,
    "auto_delete_threshold": AUTO_DELETE_PROVIDER_THRESHOLD,
    "tit_for_tat_ratio": TIT_FOR_TAT_RATIO,
    "dht_poll_interval": DHT_POLL_INTERVAL_SEC,
}


def load_config() -> dict:
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                data = json.load(f)
            merged = dict(_DEFAULTS)
            merged.update(data)
            return merged
        except Exception:
            pass
    return dict(_DEFAULTS)


def save_config(cfg: dict):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
