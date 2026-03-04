"""Background DHT provider monitoring → triggers auto-delete and self-healing."""
import logging
import time
from PyQt5.QtCore import QThread, pyqtSignal

import config
from core.ipfs_client import IPFSClient
from core.search_engine import SearchEngine
from core.chunk_cache import ChunkCache
from core.chunk_integrity import ChunkIntegrity

log = logging.getLogger(__name__)


class DHTMonitor(QThread):
    """
    Background thread that:
    1. Polls DHT for provider counts of all known CIDs
    2. Updates search index and chunk cache with provider counts
    3. Triggers auto-deletion of over-replicated relay chunks
    4. Enforces tit-for-tat balance
    5. Detects integrity issues and triggers self-healing
    6. Enforces cache size limit (LRU eviction)
    """

    provider_updated = pyqtSignal(str, int)   # cid, provider_count
    chunk_deleted = pyqtSignal(str)           # cid auto-deleted
    chunk_evicted = pyqtSignal(str)           # cid LRU evicted
    healed = pyqtSignal(str, int)             # cid, healed_blocks

    def __init__(self, ipfs: IPFSClient, search: SearchEngine,
                 cache: ChunkCache, integrity: ChunkIntegrity,
                 interval_sec: int = config.DHT_POLL_INTERVAL_SEC,
                 parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._search = search
        self._cache = cache
        self._integrity = integrity
        self._interval = interval_sec
        self._running = False

    def run(self):
        self._running = True
        log.info(f"DHTMonitor started (interval={self._interval}s)")

        while self._running:
            try:
                self._poll_cycle()
            except Exception as e:
                log.warning(f"DHTMonitor cycle error: {e}")
            # Sleep in small increments to allow clean stop
            for _ in range(self._interval * 2):
                if not self._running:
                    break
                time.sleep(0.5)

    def _poll_cycle(self):
        log.debug("DHTMonitor: starting poll cycle")

        # Get all known CIDs (search index + cache)
        search_cids = set(self._search.all_cids())
        cache_cids = set(self._cache.all_cids())
        all_cids = search_cids | cache_cids

        if not all_cids:
            log.debug("DHTMonitor: no CIDs to check")
            return

        log.info(f"DHTMonitor: checking {len(all_cids)} CIDs")

        for cid in all_cids:
            if not self._running:
                break
            try:
                providers = self._ipfs.dht_findprovs(
                    cid, config.DHT_FINDPROVS_LIMIT)
                count = len(providers)

                # Update search engine
                if cid in search_cids:
                    self._search.update_provider_count(cid, count)

                # Update chunk cache
                if cid in cache_cids:
                    self._cache.update_provider_count(cid, count)

                self.provider_updated.emit(cid, count)
                log.debug(f"  {cid[:12]}: {count} providers")

            except Exception as e:
                log.debug(f"  DHT error for {cid[:12]}: {e}")

        # Tit-for-tat enforcement
        try:
            self._cache.enforce_tit_for_tat()
        except Exception as e:
            log.debug(f"tit-for-tat error: {e}")

        # Auto-delete over-replicated relay chunks
        try:
            deleted = self._cache.check_and_auto_delete()
            for cid in deleted:
                self.chunk_deleted.emit(cid)
                log.info(f"Auto-deleted: {cid[:12]}")
        except Exception as e:
            log.debug(f"auto-delete error: {e}")

        # LRU eviction if over limit
        try:
            evicted = self._cache.enforce_cache_limit()
            for cid in evicted:
                self.chunk_evicted.emit(cid)
        except Exception as e:
            log.debug(f"cache limit error: {e}")

        # Integrity check on own content (sample: up to 3 CIDs per cycle)
        own_cids = [
            cid for cid in cache_cids
            if self._cache.is_own(cid)
        ][:3]

        for cid in own_cids:
            if not self._running:
                break
            try:
                chunk_map = self._integrity.build_chunk_map(cid)
                missing = self._integrity.verify_local_blocks(chunk_map)
                if missing:
                    log.warning(f"Integrity: {len(missing)} missing blocks for {cid[:12]}, healing…")
                    healed = self._integrity.heal_missing_blocks(missing)
                    self.healed.emit(cid, healed)
            except Exception as e:
                log.debug(f"integrity check error for {cid[:12]}: {e}")

        log.debug("DHTMonitor: poll cycle complete")

    def stop(self):
        self._running = False
        self.quit()
        self.wait(5000)

    def set_interval(self, seconds: int):
        self._interval = max(30, seconds)
