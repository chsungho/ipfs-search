"""Distributed index: manifest publish/subscribe via IPFS pubsub."""
import json
import os
import time
import threading
import logging
from typing import Optional
from PyQt5.QtCore import QObject, pyqtSignal, QThread

import config
from core.ipfs_client import IPFSClient
from core.search_engine import SearchEngine

log = logging.getLogger(__name__)

MANIFEST_FILE = os.path.join(config.DATA_DIR, "own_manifest.json")


class ManifestListener(QThread):
    """Background thread subscribing to manifests pubsub topic."""
    manifest_received = pyqtSignal(str, str)  # peer_id, manifest_cid

    def __init__(self, ipfs: IPFSClient, topic: str, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._topic = topic
        self._running = False

    def run(self):
        self._running = True
        log.info(f"Listening for manifests on {self._topic}")
        while self._running:
            try:
                for msg in self._ipfs.pubsub_sub_iter(self._topic, timeout=30):
                    if not self._running:
                        break
                    try:
                        payload = json.loads(msg.get("data", "{}"))
                        peer_id = payload.get("peer_id", "")
                        cid = payload.get("manifest_cid", "")
                        if peer_id and cid:
                            self.manifest_received.emit(peer_id, cid)
                    except Exception:
                        pass
            except Exception as e:
                log.debug(f"manifest listener error: {e}")
                time.sleep(5)

    def stop(self):
        self._running = False
        self.quit()
        self.wait(3000)


class IndexManager(QObject):
    """Manages own manifest and merges remote manifests into search index."""

    index_updated = pyqtSignal(int)   # new total count
    manifest_published = pyqtSignal(str)  # new manifest CID

    def __init__(self, ipfs: IPFSClient, search: SearchEngine,
                 my_peer_id: str = "", parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._search = search
        self._my_peer_id = my_peer_id
        self._own_manifest: dict = self._load_manifest()
        self._published_cid = ""
        self._seen_cids: set = set()
        self._lock = threading.Lock()

        self._listener: Optional[ManifestListener] = None
        self._republish_timer: Optional[threading.Timer] = None

    def start(self, my_peer_id: str = ""):
        if my_peer_id:
            self._my_peer_id = my_peer_id

        self._listener = ManifestListener(self._ipfs, config.PUBSUB_MANIFESTS_TOPIC)
        self._listener.manifest_received.connect(self._on_manifest_received)
        self._listener.start()

        self._schedule_republish()

    def stop(self):
        if self._republish_timer:
            self._republish_timer.cancel()
        if self._listener:
            self._listener.stop()

    # ── Own manifest ──────────────────────────────────────────────────────────

    def _load_manifest(self) -> dict:
        if os.path.exists(MANIFEST_FILE):
            try:
                with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {
            "version": 1,
            "peer_id": "",
            "updated_at": "",
            "videos": [],
        }

    def _save_manifest(self):
        with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
            json.dump(self._own_manifest, f, ensure_ascii=False, indent=2)

    def add_video(self, entry: dict):
        """Add or update a video entry in own manifest."""
        cid = entry.get("cid", "")
        if not cid:
            return
        with self._lock:
            existing = [v for v in self._own_manifest["videos"] if v["cid"] != cid]
            existing.append(entry)
            self._own_manifest["videos"] = existing
            self._own_manifest["updated_at"] = _iso_now()
            self._save_manifest()

        # Update local search index
        self._search.upsert(
            cid=cid,
            peer_id=self._my_peer_id,
            title=entry.get("title", ""),
            description=entry.get("description", ""),
            tags=entry.get("tags", []),
            duration_sec=entry.get("duration_sec", 0),
            resolution=entry.get("resolution", ""),
            file_size=entry.get("file_size", 0),
            thumbnail_cid=entry.get("thumbnail_cid", ""),
            added_at=entry.get("added_at", ""),
        )
        threading.Thread(target=self.publish_manifest, daemon=True).start()

    def remove_video(self, cid: str):
        with self._lock:
            self._own_manifest["videos"] = [
                v for v in self._own_manifest["videos"] if v["cid"] != cid
            ]
            self._own_manifest["updated_at"] = _iso_now()
            self._save_manifest()
        threading.Thread(target=self.publish_manifest, daemon=True).start()

    def own_videos(self) -> list:
        with self._lock:
            return list(self._own_manifest.get("videos", []))

    def publish_manifest(self) -> str:
        """Upload manifest to IPFS and announce CID via pubsub."""
        with self._lock:
            self._own_manifest["peer_id"] = self._my_peer_id
            self._own_manifest["updated_at"] = _iso_now()
            manifest_bytes = json.dumps(
                self._own_manifest, ensure_ascii=False).encode("utf-8")

        try:
            cid = self._ipfs.add_bytes(manifest_bytes, "manifest.json")
            self._published_cid = cid
            payload = json.dumps({
                "peer_id": self._my_peer_id,
                "manifest_cid": cid,
                "timestamp": time.time(),
            })
            self._ipfs.pubsub_pub(config.PUBSUB_MANIFESTS_TOPIC, payload)
            log.info(f"Manifest published: {cid}")
            self.manifest_published.emit(cid)
            return cid
        except Exception as e:
            log.warning(f"Failed to publish manifest: {e}")
            return ""

    def _schedule_republish(self):
        self.publish_manifest()
        self._republish_timer = threading.Timer(
            config.MANIFEST_REPUBLISH_INTERVAL_SEC, self._schedule_republish)
        self._republish_timer.daemon = True
        self._republish_timer.start()

    # ── Remote manifests ──────────────────────────────────────────────────────

    def _on_manifest_received(self, peer_id: str, manifest_cid: str):
        if peer_id == self._my_peer_id:
            return
        with self._lock:
            if manifest_cid in self._seen_cids:
                return
            self._seen_cids.add(manifest_cid)

        threading.Thread(
            target=self._fetch_and_merge,
            args=(peer_id, manifest_cid),
            daemon=True
        ).start()

    def _fetch_and_merge(self, peer_id: str, manifest_cid: str):
        try:
            raw = self._ipfs.cat_bytes(manifest_cid)
            manifest = json.loads(raw.decode("utf-8"))
        except Exception as e:
            log.warning(f"Failed to fetch manifest {manifest_cid}: {e}")
            return

        videos = manifest.get("videos", [])
        if not videos:
            return

        self._search.upsert_bulk(peer_id, videos)
        total = self._search.count()
        self.index_updated.emit(total)
        log.info(f"Merged {len(videos)} videos from peer {peer_id}")

    def fetch_manifest_by_cid(self, manifest_cid: str, peer_id: str = ""):
        """Manually fetch and merge a manifest CID."""
        threading.Thread(
            target=self._fetch_and_merge,
            args=(peer_id or "unknown", manifest_cid),
            daemon=True
        ).start()

    @property
    def published_cid(self) -> str:
        return self._published_cid


def _iso_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
