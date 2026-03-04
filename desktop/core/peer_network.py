"""Auto-peering and mutual contribution tracking via IPFS pubsub."""
import json
import time
import threading
import logging
from typing import Callable, Optional
from PyQt5.QtCore import QObject, pyqtSignal, QThread

import config
from core.ipfs_client import IPFSClient

log = logging.getLogger(__name__)


class PeerInfo:
    def __init__(self, peer_id: str, multiaddrs: list, manifest_cid: str = ""):
        self.peer_id = peer_id
        self.multiaddrs = multiaddrs
        self.manifest_cid = manifest_cid
        self.first_seen = time.time()
        self.last_seen = time.time()
        self.online = True
        self.video_count = 0
        self.sent_bytes = 0
        self.recv_bytes = 0

    @property
    def contribution_score(self) -> float:
        """Ratio of bytes sent / bytes received. Higher = better contributor."""
        if self.recv_bytes == 0:
            return 1.0
        return self.sent_bytes / self.recv_bytes

    def to_dict(self) -> dict:
        return {
            "peer_id": self.peer_id,
            "multiaddrs": self.multiaddrs,
            "manifest_cid": self.manifest_cid,
            "last_seen": self.last_seen,
            "online": self.online,
            "video_count": self.video_count,
            "sent_bytes": self.sent_bytes,
            "recv_bytes": self.recv_bytes,
            "contribution_score": self.contribution_score,
        }


class AnnounceListener(QThread):
    """Background thread that subscribes to the peers pubsub topic."""
    peer_announced = pyqtSignal(dict)   # emits raw announce payload

    def __init__(self, ipfs: IPFSClient, topic: str, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._topic = topic
        self._running = False

    def run(self):
        self._running = True
        log.info(f"Listening for peer announcements on {self._topic}")
        while self._running:
            try:
                for msg in self._ipfs.pubsub_sub_iter(self._topic, timeout=30):
                    if not self._running:
                        break
                    try:
                        payload = json.loads(msg.get("data", "{}"))
                        self.peer_announced.emit(payload)
                    except Exception:
                        pass
            except Exception as e:
                log.debug(f"pubsub listener error: {e}")
                time.sleep(5)

    def stop(self):
        self._running = False
        self.quit()
        self.wait(3000)


class PeerNetwork(QObject):
    """Manages peer discovery, connection, and contribution tracking."""

    peer_updated = pyqtSignal(str)         # peer_id
    peer_connected = pyqtSignal(str, str)  # peer_id, manifest_cid
    peer_lost = pyqtSignal(str)            # peer_id

    def __init__(self, ipfs: IPFSClient, parent=None):
        super().__init__(parent)
        self._ipfs = ipfs
        self._peers: dict[str, PeerInfo] = {}
        self._my_peer_id = ""
        self._my_multiaddrs = []
        self._my_manifest_cid = ""
        self._lock = threading.Lock()

        self._listener: Optional[AnnounceListener] = None
        self._announce_timer: Optional[threading.Timer] = None
        self._stale_timer: Optional[threading.Timer] = None

    def start(self):
        """Start peer discovery. Requires IPFS daemon."""
        identity = self._ipfs.id()
        self._my_peer_id = identity.get("ID", "")
        self._my_multiaddrs = self._ipfs.swarm_addrs_local()

        self._listener = AnnounceListener(self._ipfs, config.PUBSUB_PEERS_TOPIC)
        self._listener.peer_announced.connect(self._on_peer_announced)
        self._listener.start()

        self._schedule_announce()
        self._schedule_stale_check()
        log.info(f"PeerNetwork started, my ID: {self._my_peer_id}")

    def stop(self):
        if self._announce_timer:
            self._announce_timer.cancel()
        if self._stale_timer:
            self._stale_timer.cancel()
        if self._listener:
            self._listener.stop()

    def set_manifest_cid(self, cid: str):
        self._my_manifest_cid = cid

    def _announce_payload(self) -> str:
        return json.dumps({
            "peer_id": self._my_peer_id,
            "multiaddrs": self._my_multiaddrs[:5],  # limit to 5 addrs
            "manifest_cid": self._my_manifest_cid,
            "timestamp": time.time(),
        })

    def announce_self(self):
        """Publish own multiaddr to peers topic."""
        if not self._my_peer_id:
            return
        payload = self._announce_payload()
        self._ipfs.pubsub_pub(config.PUBSUB_PEERS_TOPIC, payload)
        log.debug("Announced self to peers topic")

    def _schedule_announce(self):
        self.announce_self()
        self._announce_timer = threading.Timer(
            config.PEER_ANNOUNCE_INTERVAL_SEC, self._schedule_announce)
        self._announce_timer.daemon = True
        self._announce_timer.start()

    def _schedule_stale_check(self):
        self._check_stale_peers()
        self._stale_timer = threading.Timer(120, self._schedule_stale_check)
        self._stale_timer.daemon = True
        self._stale_timer.start()

    def _on_peer_announced(self, payload: dict):
        peer_id = payload.get("peer_id", "")
        if not peer_id or peer_id == self._my_peer_id:
            return

        manifest_cid = payload.get("manifest_cid", "")
        multiaddrs = payload.get("multiaddrs", [])

        with self._lock:
            if peer_id in self._peers:
                peer = self._peers[peer_id]
                old_manifest = peer.manifest_cid
                peer.last_seen = time.time()
                peer.online = True
                peer.multiaddrs = multiaddrs or peer.multiaddrs
                peer.manifest_cid = manifest_cid or peer.manifest_cid
                self.peer_updated.emit(peer_id)

                # Notify if manifest changed
                if manifest_cid and manifest_cid != old_manifest:
                    self.peer_connected.emit(peer_id, manifest_cid)
            else:
                peer = PeerInfo(peer_id, multiaddrs, manifest_cid)
                self._peers[peer_id] = peer
                log.info(f"New peer discovered: {peer_id}")

        # Attempt swarm connection
        threading.Thread(
            target=self._connect_peer,
            args=(peer_id, multiaddrs, manifest_cid),
            daemon=True
        ).start()

    def _connect_peer(self, peer_id: str, multiaddrs: list, manifest_cid: str):
        connected = False
        for addr in multiaddrs:
            if self._ipfs.swarm_connect(addr):
                connected = True
                log.info(f"Connected to peer {peer_id} via {addr}")
                break

        if not connected:
            log.debug(f"Could not directly connect to {peer_id}")

        if manifest_cid:
            self.peer_connected.emit(peer_id, manifest_cid)

    def _check_stale_peers(self):
        """Mark peers as offline if not seen recently."""
        cutoff = time.time() - 600  # 10 minutes
        with self._lock:
            for peer_id, peer in self._peers.items():
                if peer.online and peer.last_seen < cutoff:
                    peer.online = False
                    self.peer_lost.emit(peer_id)
                    log.info(f"Peer {peer_id} went offline")

    def update_contribution(self):
        """Update sent/recv bytes from bitswap ledgers."""
        swarm_peers = self._ipfs.swarm_peers()
        connected_ids = {p.get("Peer", "") for p in swarm_peers}

        with self._lock:
            for peer_id, peer in self._peers.items():
                if peer_id not in connected_ids:
                    continue
                ledger = self._ipfs.bitswap_ledger(peer_id)
                if ledger:
                    peer.sent_bytes = ledger.get("Sent", 0)
                    peer.recv_bytes = ledger.get("Recv", 0)

    def get_peer(self, peer_id: str) -> Optional[PeerInfo]:
        with self._lock:
            return self._peers.get(peer_id)

    def all_peers(self) -> list:
        with self._lock:
            return list(self._peers.values())

    def online_peers(self) -> list:
        with self._lock:
            return [p for p in self._peers.values() if p.online]

    def peer_count(self) -> int:
        with self._lock:
            return len(self._peers)

    def my_peer_id(self) -> str:
        return self._my_peer_id
