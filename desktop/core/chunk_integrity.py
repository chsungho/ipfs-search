"""Chunk integrity: checksum management, duplicate detection, self-healing."""
import hashlib
import logging
import threading
import time
from typing import Optional

from core.ipfs_client import IPFSClient

log = logging.getLogger(__name__)


class ChunkIntegrity:
    """
    Verifies DAG-level block integrity and detects duplicate content.
    IPFS CIDs are already content-addressed, but this adds:
    - Duplicate detection by SHA-256 file hash
    - DAG traversal to find all sub-blocks of a file
    - Self-healing: re-request missing local blocks
    """

    def __init__(self, ipfs: IPFSClient):
        self._ipfs = ipfs
        self._sha256_to_cid: dict[str, str] = {}  # sha256 -> root cid
        self._lock = threading.Lock()

    # ── Duplicate detection ───────────────────────────────────────────────────

    def compute_file_hash(self, file_path: str,
                          progress_cb=None) -> str:
        """Compute SHA-256 of a file."""
        h = hashlib.sha256()
        size = 0
        try:
            with open(file_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
                    size += len(chunk)
                    if progress_cb:
                        progress_cb(size)
        except OSError as e:
            log.error(f"Cannot hash file {file_path}: {e}")
            return ""
        return h.hexdigest()

    def register_hash(self, file_hash: str, cid: str):
        """Record a known file hash → CID mapping."""
        with self._lock:
            self._sha256_to_cid[file_hash] = cid

    def detect_duplicate(self, file_hash: str) -> Optional[str]:
        """Return existing CID if content already exists, else None."""
        with self._lock:
            return self._sha256_to_cid.get(file_hash)

    def check_before_upload(self, file_path: str,
                            progress_cb=None) -> Optional[str]:
        """
        Compute hash of file and check for existing CID.
        Returns existing CID if duplicate, else None.
        """
        h = self.compute_file_hash(file_path, progress_cb)
        if not h:
            return None
        return self.detect_duplicate(h)

    # ── DAG traversal ─────────────────────────────────────────────────────────

    def build_chunk_map(self, root_cid: str,
                        max_depth: int = 10) -> dict[str, int]:
        """
        Traverse the DAG rooted at root_cid.
        Returns {block_cid: size_bytes} for all blocks.
        """
        visited = {}
        self._traverse(root_cid, visited, max_depth)
        return visited

    def _traverse(self, cid: str, visited: dict, depth: int):
        if depth <= 0 or cid in visited:
            return
        stat = self._ipfs.block_stat(cid)
        size = stat.get("Size", 0)
        visited[cid] = size

        dag = self._ipfs.dag_get(cid)
        links = dag.get("Links", [])
        if not links:
            # Try UnixFS links
            links = dag.get("links", [])

        for link in links:
            child_cid = ""
            if isinstance(link, dict):
                cid_field = link.get("Cid", link.get("Hash", {}))
                if isinstance(cid_field, dict):
                    child_cid = cid_field.get("/", "")
                elif isinstance(cid_field, str):
                    child_cid = cid_field
            if child_cid:
                self._traverse(child_cid, visited, depth - 1)

    # ── Local verification ────────────────────────────────────────────────────

    def verify_local_blocks(self, chunk_map: dict[str, int]) -> list[str]:
        """
        Check which blocks from chunk_map exist locally.
        Returns list of missing CIDs that need re-fetching.
        """
        missing = []
        for cid in chunk_map:
            stat = self._ipfs.block_stat(cid)
            if not stat or stat.get("Size", 0) == 0:
                missing.append(cid)
        return missing

    def heal_missing_blocks(self, missing_cids: list[str],
                            progress_cb=None) -> int:
        """
        Re-request missing blocks from the network via IPFS cat.
        Returns number of successfully healed blocks.
        """
        healed = 0
        for i, cid in enumerate(missing_cids):
            try:
                # Requesting cat forces IPFS to fetch the block
                data = self._ipfs.cat_bytes(cid)
                if data:
                    healed += 1
                    log.debug(f"Healed block {cid[:12]}")
            except Exception as e:
                log.warning(f"Failed to heal block {cid[:12]}: {e}")
            if progress_cb:
                progress_cb(i + 1, len(missing_cids))
        return healed

    def full_integrity_check(self, root_cid: str) -> dict:
        """
        Full integrity check for a CID:
        1. Build chunk map
        2. Verify local blocks
        3. Return report
        """
        log.info(f"Integrity check for {root_cid}")
        chunk_map = self.build_chunk_map(root_cid)
        missing = self.verify_local_blocks(chunk_map)
        return {
            "root_cid": root_cid,
            "total_blocks": len(chunk_map),
            "total_size": sum(chunk_map.values()),
            "missing_blocks": missing,
            "missing_count": len(missing),
            "intact": len(missing) == 0,
        }

    def run_heal(self, root_cid: str, progress_cb=None) -> dict:
        """Full integrity check + heal missing blocks."""
        report = self.full_integrity_check(root_cid)
        if report["missing_count"] > 0:
            healed = self.heal_missing_blocks(
                report["missing_blocks"], progress_cb)
            report["healed"] = healed
        else:
            report["healed"] = 0
        return report
