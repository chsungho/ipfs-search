"""
core/ipfs_search_api.py

Client for the ipfs-search.com public REST API.
Used to supplement our local P2P manifest index with results from the
broader IPFS network that has been indexed by ipfs-search.com.

API reference: https://api.ipfs-search.com/v1/search
"""
import logging
import threading
import time
from typing import Callable, Optional

import requests

log = logging.getLogger(__name__)

API_BASE    = "https://api.ipfs-search.com/v1"
TIMEOUT     = 10   # seconds per request
RATE_LIMIT  = 1.0  # minimum seconds between requests

# Map ipfs-search.com type strings to our file_type buckets
_TYPE_MAP = {
    "file":      "other",
    "directory": "other",
    "video":     "video",
    "audio":     "audio",
    "image":     "image",
    "document":  "document",
    "archive":   "archive",
    "text":      "document",
    "unknown":   "other",
}


class IPFSSearchClient:
    """
    Wraps the ipfs-search.com REST API and translates results into the
    same dict format used by SearchEngine.search() so they can be merged
    into our local result list.
    """

    def __init__(self):
        self._last_call = 0.0
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "ipfs-search-desktop/1.0"

    def _wait(self):
        with self._lock:
            elapsed = time.monotonic() - self._last_call
            if elapsed < RATE_LIMIT:
                time.sleep(RATE_LIMIT - elapsed)
            self._last_call = time.monotonic()

    def search(self, query: str, page: int = 1, page_size: int = 20,
               file_type: str = "") -> list:
        """
        Search ipfs-search.com and return results in our local schema format.

        Parameters
        ----------
        query      : search terms
        page       : 1-based page number
        page_size  : results per page (max 100)
        file_type  : optional filter: 'video','audio','image','document',
                     'archive','other','directory', or '' for all

        Returns
        -------
        List of dicts with keys: cid, title, description, tags, file_type,
        mime_type, file_size, thumbnail_cid, added_at, provider_count,
        source ('ipfs-search.com')
        """
        self._wait()

        params = {
            "q":          query,
            "page":       page,
            "page_size":  page_size,
        }
        if file_type:
            params["type"] = file_type

        try:
            resp = self._session.get(
                f"{API_BASE}/search", params=params, timeout=TIMEOUT
            )
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as e:
            log.warning(f"ipfs-search.com API error: {e}")
            return []
        except ValueError as e:
            log.warning(f"ipfs-search.com invalid JSON: {e}")
            return []

        results = []
        for hit in data.get("hits", {}).get("hits", []):
            src  = hit.get("_source", {})
            meta = src.get("metadata", {})
            cid  = hit.get("_id", "")
            if not cid:
                continue

            # Extract title from metadata or filename
            title = (
                meta.get("title", "")
                or src.get("references", [{}])[0].get("name", "")
                or cid[:16]
            )

            # File type mapping
            raw_type  = src.get("type", "file")
            file_type_ = _TYPE_MAP.get(raw_type, "other")

            # MIME type
            mime = (meta.get("Content-Type", "") or "").split(";")[0].strip()

            # File size
            try:
                size = int(src.get("size", 0))
            except (TypeError, ValueError):
                size = 0

            # Tags from keywords
            tags_raw = meta.get("keywords", "") or ""
            tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

            # First seen timestamp
            added_at = src.get("first-seen", "")

            results.append({
                "cid":           cid,
                "peer_id":       "ipfs-search.com",
                "title":         title,
                "description":   meta.get("description", ""),
                "tags":          tags,
                "file_type":     file_type_,
                "mime_type":     mime,
                "duration_sec":  0,
                "resolution":    "",
                "file_size":     size,
                "thumbnail_cid": "",
                "added_at":      added_at,
                "provider_count": 0,
                "source":        "ipfs-search.com",
            })

        log.debug(f"ipfs-search.com: {len(results)} results for '{query}'")
        return results

    def search_async(self, query: str, callback: Callable[[list], None],
                     file_type: str = ""):
        """Fire-and-forget async search; calls callback(results) on completion."""
        def _worker():
            results = self.search(query, file_type=file_type)
            callback(results)

        threading.Thread(target=_worker, daemon=True).start()
