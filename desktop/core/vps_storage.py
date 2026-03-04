"""
VPS storage management:
- Monitor VPS IPFS repo size via SSH
- Fallback to local IPFS when VPS is full
- Track which files have been uploaded to VPS (safe to delete locally)
- Periodic availability check and chunk cleanup on VPS
"""
import json
import os
import subprocess
import sys
import logging
import threading
import time
from typing import Optional
from PyQt5.QtCore import QObject, pyqtSignal

import config

log = logging.getLogger(__name__)

VPS_UPLOAD_REGISTRY = os.path.join(config.DATA_DIR, "vps_uploads.json")


class VPSStorage(QObject):
    """
    Tracks videos uploaded to VPS IPFS and manages VPS storage limits.
    When VPS is full, the search engine falls back to local IPFS.
    """

    mode_changed = pyqtSignal(str)           # "vps" or "local"
    vps_full_warning = pyqtSignal(float, float)  # used_gb, max_gb
    local_delete_safe = pyqtSignal(str)      # cid confirmed on VPS → safe to delete locally

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        self._lock = threading.Lock()
        self._registry: dict = self._load_registry()
        self._current_mode = "local"
        self._vps_available = False
        self._vps_used_bytes = 0
        self._vps_max_bytes = cfg.get("vps_storage_max_gb", 10) * 1024 ** 3

    # ── Registry (VPS upload tracking) ───────────────────────────────────────

    def _load_registry(self) -> dict:
        """Registry maps cid → {uploaded_at, local_path, confirmed, size}."""
        if os.path.exists(VPS_UPLOAD_REGISTRY):
            try:
                with open(VPS_UPLOAD_REGISTRY, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_registry(self):
        with open(VPS_UPLOAD_REGISTRY, "w") as f:
            json.dump(self._registry, f, indent=2)

    def register_vps_upload(self, cid: str, local_path: str, size: int):
        """Mark a CID as uploaded to VPS. Safe to delete locally once confirmed."""
        with self._lock:
            self._registry[cid] = {
                "cid": cid,
                "local_path": local_path,
                "size": size,
                "uploaded_at": time.time(),
                "confirmed": False,
            }
            self._save_registry()

    def confirm_vps_upload(self, cid: str):
        """Confirm CID is accessible on VPS (pin verified)."""
        with self._lock:
            if cid in self._registry:
                self._registry[cid]["confirmed"] = True
                self._save_registry()
        self.local_delete_safe.emit(cid)
        log.info(f"VPS upload confirmed for {cid[:12]}, local copy can be deleted")

    def is_on_vps(self, cid: str) -> bool:
        with self._lock:
            return self._registry.get(cid, {}).get("confirmed", False)

    def can_delete_local(self, cid: str) -> bool:
        """Return True if local copy can safely be deleted (confirmed on VPS)."""
        return self.is_on_vps(cid)

    def get_local_path(self, cid: str) -> Optional[str]:
        with self._lock:
            return self._registry.get(cid, {}).get("local_path")

    def all_vps_cids(self) -> list:
        with self._lock:
            return [cid for cid, info in self._registry.items()
                    if info.get("confirmed", False)]

    def pending_confirmation(self) -> list:
        with self._lock:
            return [cid for cid, info in self._registry.items()
                    if not info.get("confirmed", False)]

    # ── VPS SSH operations ────────────────────────────────────────────────────

    def _ssh_cmd(self, remote_cmd: str, timeout: int = 30) -> Optional[str]:
        """Run a command on VPS via SSH. Returns stdout or None on error."""
        host = self._cfg.get("vps_host", "")
        port = self._cfg.get("vps_ssh_port", 22)
        user = self._cfg.get("vps_user", "root")
        key = self._cfg.get("vps_key_path", "")

        if not host:
            return None

        cmd = [
            "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ConnectTimeout=10",
            f"-p", str(port),
        ]
        if key:
            cmd += ["-i", key]
        cmd.append(f"{user}@{host}")
        cmd.append(remote_cmd)

        kwargs = {"capture_output": True, "text": True, "timeout": timeout}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            result = subprocess.run(cmd, **kwargs)
            if result.returncode == 0:
                return result.stdout.strip()
            log.debug(f"SSH command failed: {result.stderr}")
            return None
        except Exception as e:
            log.debug(f"SSH error: {e}")
            return None

    def check_vps_storage(self) -> tuple[float, float]:
        """Return (used_gb, max_gb) from VPS IPFS repo stat."""
        output = self._ssh_cmd("ipfs repo stat --size-only 2>/dev/null || ipfs repo stat")
        if output is None:
            self._vps_available = False
            return 0.0, self._vps_max_bytes / 1024 ** 3

        self._vps_available = True
        # Parse "RepoSize: NNNN" line
        used = 0
        for line in output.splitlines():
            if "RepoSize" in line or "repo size" in line.lower():
                try:
                    used = int(line.split()[-1])
                    break
                except ValueError:
                    pass

        self._vps_used_bytes = used
        used_gb = used / 1024 ** 3
        max_gb = self._vps_max_bytes / 1024 ** 3
        return used_gb, max_gb

    def is_vps_full(self, threshold: float = 0.9) -> bool:
        """Return True if VPS storage exceeds threshold fraction."""
        if not self._vps_available:
            return True
        return self._vps_used_bytes >= self._vps_max_bytes * threshold

    def verify_vps_pin(self, cid: str) -> bool:
        """Check if a CID is pinned on VPS."""
        output = self._ssh_cmd(f"ipfs pin ls --type=recursive {cid} 2>/dev/null")
        return bool(output and cid in output)

    def vps_pin_rm(self, cid: str) -> bool:
        """Remove a pin from VPS."""
        output = self._ssh_cmd(f"ipfs pin rm {cid} 2>/dev/null && echo ok")
        return bool(output and "ok" in output)

    def vps_gc(self):
        """Run GC on VPS to free unpinned blocks."""
        self._ssh_cmd("ipfs repo gc 2>/dev/null", timeout=120)

    # ── Mode management ───────────────────────────────────────────────────────

    def determine_mode(self) -> str:
        """
        Determine whether to use VPS or local IPFS.
        Returns "vps" or "local".
        """
        if not self._cfg.get("vps_enabled", False):
            return "local"

        used_gb, max_gb = self.check_vps_storage()

        if not self._vps_available:
            log.warning("VPS unavailable, falling back to local IPFS")
            new_mode = "local"
        elif self.is_vps_full():
            log.warning(
                f"VPS storage {used_gb:.1f}GB / {max_gb:.1f}GB is full "
                f"(≥90%), falling back to local IPFS")
            self.vps_full_warning.emit(used_gb, max_gb)
            new_mode = "local"
        else:
            new_mode = "vps"

        if new_mode != self._current_mode:
            self._current_mode = new_mode
            self.mode_changed.emit(new_mode)
            log.info(f"Storage mode switched to: {new_mode}")

        return new_mode

    @property
    def current_mode(self) -> str:
        return self._current_mode

    # ── Periodic VPS cleanup ──────────────────────────────────────────────────

    def periodic_cleanup(self, all_known_cids: list,
                         dht_provider_threshold: int = None):
        """
        Run on VPS periodically:
        1. Confirm pending uploads
        2. Check provider counts for VPS-pinned relay CIDs
        3. Remove over-replicated relay pins from VPS
        4. Run GC if needed
        """
        if not self._vps_available:
            return

        threshold = dht_provider_threshold or config.AUTO_DELETE_PROVIDER_THRESHOLD
        own_cids = set(self.all_vps_cids())

        # Confirm any pending uploads
        for cid in self.pending_confirmation():
            if self.verify_vps_pin(cid):
                self.confirm_vps_upload(cid)

        # Check storage after confirmations
        used_gb, max_gb = self.check_vps_storage()
        log.info(f"VPS storage: {used_gb:.2f}GB / {max_gb:.1f}GB")

        # Remove relay pins that are over-replicated (not own content)
        relay_cids = [c for c in all_known_cids if c not in own_cids]
        removed = 0
        for cid in relay_cids:
            # Check if pinned on VPS
            if not self.verify_vps_pin(cid):
                continue
            # Check provider count via VPS DHT
            output = self._ssh_cmd(
                f"ipfs dht findprovs --num-providers={threshold + 1} {cid} 2>/dev/null | wc -l",
                timeout=60)
            try:
                count = int(output or "0")
            except ValueError:
                count = 0

            if count >= threshold:
                if self.vps_pin_rm(cid):
                    removed += 1
                    log.info(f"VPS: removed relay pin {cid[:12]} ({count} providers)")

        if removed > 0:
            self.vps_gc()
            log.info(f"VPS GC run after removing {removed} relay pins")
