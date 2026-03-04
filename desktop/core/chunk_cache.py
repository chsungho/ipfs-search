"""Chunk cache with tit-for-tat exchange and availability-based auto-deletion."""
import json
import os
import time
import threading
import logging
from typing import Optional

import config
from core.ipfs_client import IPFSClient

log = logging.getLogger(__name__)

LEDGER_FILE = os.path.join(config.DATA_DIR, "chunk_ledger.json")


class ChunkCache:
    """
    Tracks cached relay chunks, enforces tit-for-tat, and auto-deletes
    chunks that are sufficiently replicated across the network.
    """

    def __init__(self, ipfs: IPFSClient):
        self._ipfs = ipfs
        self._lock = threading.Lock()
        self._tracking: dict = {}   # cid -> tracking info
        self._load_ledger()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load_ledger(self):
        if os.path.exists(LEDGER_FILE):
            try:
                with open(LEDGER_FILE, "r") as f:
                    self._tracking = json.load(f)
            except Exception:
                self._tracking = {}

    def _save_ledger(self):
        with open(LEDGER_FILE, "w") as f:
            json.dump(self._tracking, f, indent=2)

    # ── Registration ──────────────────────────────────────────────────────────

    def register_own(self, cid: str, size: int, peer_id: str = "self"):
        """Register a CID we uploaded ourselves (never auto-deleted)."""
        with self._lock:
            self._tracking[cid] = {
                "type": "own",
                "size": size,
                "peer_id": peer_id,
                "added_at": time.time(),
                "last_access": time.time(),
                "bytes_served": 0,
                "bytes_received": 0,
                "provider_count": 0,
            }
            self._save_ledger()

    def register_relay(self, cid: str, size: int, peer_id: str):
        """Register a CID we're relaying for another peer."""
        with self._lock:
            if cid in self._tracking:
                self._tracking[cid]["last_access"] = time.time()
                self._save_ledger()
                return
            self._tracking[cid] = {
                "type": "relay",
                "size": size,
                "peer_id": peer_id,
                "added_at": time.time(),
                "last_access": time.time(),
                "bytes_served": 0,
                "bytes_received": 0,
                "provider_count": 0,
            }
            self._save_ledger()

    def record_access(self, cid: str):
        with self._lock:
            if cid in self._tracking:
                self._tracking[cid]["last_access"] = time.time()

    def update_provider_count(self, cid: str, count: int):
        with self._lock:
            if cid in self._tracking:
                self._tracking[cid]["provider_count"] = count

    # ── Tit-for-tat ───────────────────────────────────────────────────────────

    def get_global_ratio(self) -> tuple[int, int]:
        """Return (bytes_sent, bytes_received) from bitswap stats."""
        stat = self._ipfs.bitswap_stat()
        sent = stat.get("DataSent", 0)
        recv = stat.get("DataReceived", 0)
        return sent, recv

    def enforce_tit_for_tat(self):
        """
        Check global bitswap balance. If we're receiving more than we send,
        extend TTL of popular relay chunks to increase seeding opportunities.
        """
        sent, recv = self.get_global_ratio()
        if recv == 0:
            return

        ratio = sent / recv
        log.debug(f"Tit-for-tat ratio: {sent}/{recv} = {ratio:.2f}")

        if ratio < config.TIT_FOR_TAT_RATIO:
            # We're a net receiver — keep popular relay chunks longer
            log.info(
                f"Tit-for-tat imbalance (ratio {ratio:.2f} < {config.TIT_FOR_TAT_RATIO}): "
                "extending popular relay cache"
            )
            self._extend_popular_cache()

    def _extend_popular_cache(self):
        """Boost last_access for relay chunks with highest provider requests."""
        with self._lock:
            relay_entries = [
                (cid, info) for cid, info in self._tracking.items()
                if info["type"] == "relay"
            ]
            # Sort by bytes_served desc, extend top 20%
            relay_entries.sort(key=lambda x: x[1]["bytes_served"], reverse=True)
            top_n = max(1, len(relay_entries) // 5)
            now = time.time()
            for cid, info in relay_entries[:top_n]:
                info["last_access"] = now + 3600  # extend by 1h
            self._save_ledger()

    # ── Auto-deletion ─────────────────────────────────────────────────────────

    def check_and_auto_delete(self) -> list:
        """
        Find relay chunks with enough providers and balanced tit-for-tat,
        unpin and remove them. Returns list of deleted CIDs.
        """
        threshold = config.AUTO_DELETE_PROVIDER_THRESHOLD
        deleted = []

        with self._lock:
            relay_entries = [
                (cid, info) for cid, info in self._tracking.items()
                if info["type"] == "relay"
                and info.get("provider_count", 0) >= threshold
            ]

        for cid, info in relay_entries:
            served = info.get("bytes_served", 0)
            received = info.get("bytes_received", 0)
            # Only delete if we've served at least as much as we received
            if received > 0 and served < received * 0.8:
                log.debug(f"Skipping auto-delete {cid[:12]}: tit-for-tat not satisfied")
                continue

            success = self._ipfs.pin_rm(cid)
            if success:
                with self._lock:
                    self._tracking.pop(cid, None)
                deleted.append(cid)
                log.info(
                    f"Auto-deleted relay chunk {cid[:12]} "
                    f"(providers={info['provider_count']}, "
                    f"served={_human(served)}, recv={_human(received)})"
                )

        if deleted:
            with self._lock:
                self._save_ledger()
            # Run GC to free disk space
            self._ipfs.repo_gc()

        return deleted

    def enforce_cache_limit(self) -> list:
        """
        If total relay cache exceeds limit, evict LRU relay chunks.
        Own chunks are never evicted.
        Returns list of evicted CIDs.
        """
        with self._lock:
            relay_entries = sorted(
                [(cid, info) for cid, info in self._tracking.items()
                 if info["type"] == "relay"],
                key=lambda x: x[1]["last_access"]
            )
            total_relay = sum(info["size"] for _, info in relay_entries)

        evicted = []
        limit = int(config.CACHE_MAX_BYTES * 0.8)  # 80% threshold
        if total_relay <= limit:
            return evicted

        for cid, info in relay_entries:
            if total_relay <= limit:
                break
            if self._ipfs.pin_rm(cid):
                total_relay -= info["size"]
                with self._lock:
                    self._tracking.pop(cid, None)
                evicted.append(cid)
                log.info(f"LRU evicted relay chunk {cid[:12]} (size={_human(info['size'])})")

        if evicted:
            with self._lock:
                self._save_ledger()
            self._ipfs.repo_gc()

        return evicted

    # ── Stats ─────────────────────────────────────────────────────────────────

    def stats(self) -> dict:
        with self._lock:
            own = [(cid, i) for cid, i in self._tracking.items() if i["type"] == "own"]
            relay = [(cid, i) for cid, i in self._tracking.items() if i["type"] == "relay"]
            return {
                "own_count": len(own),
                "own_bytes": sum(i["size"] for _, i in own),
                "relay_count": len(relay),
                "relay_bytes": sum(i["size"] for _, i in relay),
                "total_count": len(self._tracking),
            }

    def all_cids(self) -> list:
        with self._lock:
            return list(self._tracking.keys())

    def get_info(self, cid: str) -> Optional[dict]:
        with self._lock:
            return self._tracking.get(cid)

    def is_own(self, cid: str) -> bool:
        with self._lock:
            info = self._tracking.get(cid, {})
            return info.get("type") == "own"


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"
