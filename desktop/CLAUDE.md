# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Run the application
python main.py

# Install dependencies
pip install -r requirements.txt
```

No test suite or linter is currently configured.

## Architecture

This is a **distributed P2P video search engine** built on IPFS with a PyQt5 GUI. The system has no central server — peers discover each other and share a decentralized index via IPFS pubsub.

### Core Layer (`core/`)

| Module | Role |
|---|---|
| `ipfs_client.py` | HTTP API wrapper around local IPFS daemon (port 5001). Uses `http.client` directly for streaming. |
| `search_engine.py` | SQLite FTS5 index with BM25 ranking + provider count boost. |
| `index_manager.py` | Each peer publishes a JSON manifest of their videos to IPFS; `ManifestListener` subscribes to pubsub topic `ipfs-video-search/manifests` and merges remote manifests into the local index. |
| `peer_network.py` | Peer discovery via pubsub topic `ipfs-video-search/peers`. Tracks contribution scores (`sent_bytes / recv_bytes`). |
| `chunk_cache.py` | Manages relay cache (chunks cached from peers). Enforces tit-for-tat: extend TTL of popular chunks when receiving more than sending. Auto-deletes when provider_count ≥ threshold. |
| `chunk_integrity.py` | SHA-256 duplicate detection pre-upload; DAG traversal for block verification; self-healing by re-requesting missing blocks. |
| `dht_monitor.py` | Background QThread polling DHT every 5 min. Drives provider count updates, tit-for-tat enforcement, LRU eviction, and integrity checks. |
| `vps_storage.py` | Optional SSH-based remote IPFS storage fallback. Switches to "local" mode if VPS >90% full. |
| `video_streamer.py` | `DownloadThread` tries IPFS gateway first, falls back to `ipfs cat` API. Signals `ready_to_play` with temp file path. |

### UI Layer (`ui/`)

PyQt5 panels wired together in `ui/main_window.py`. Dark theme stylesheet is in `config.py`.

### Key Data Flows

**Upload:** `UploadDialog` → hash dedup check → `IPFSClient.add_file()` → `IndexManager.add_video()` → manifest published to pubsub → local search index updated.

**Discovery:** Remote peer announces manifest CID via pubsub → `ManifestListener._fetch_and_merge()` pulls manifest from IPFS → bulk upsert into local SQLite index.

**Playback:** User selects video → `VideoStreamer.stream(cid)` → gateway HTTP download → VLC opens temp file.

**DHT cycle (every 5 min):** Query providers for all known CIDs → update provider counts → tit-for-tat check → auto-delete over-replicated relay chunks → LRU eviction if >80% of 2 GB limit → integrity sample + heal.

### Configuration

Runtime config lives in `data/config.json` (created on first run). Key constants are in `config.py`:
- `IPFS_API_HOST/PORT` — defaults to `127.0.0.1:5001`
- `CACHE_MAX_GB` — 2.0 GB relay cache limit
- `AUTO_DELETE_PROVIDER_THRESHOLD` — 10 providers triggers auto-delete
- `TIT_FOR_TAT_RATIO` — 0.8 (must send ≥ 80% of received to keep relay chunks)
- `DHT_POLL_INTERVAL_SEC` — 300 seconds

### Runtime Requirements

- Local IPFS daemon must be running with pubsub enabled (`ipfs daemon --enable-pubsub-experiment`)
- VLC must be installed for video playback (`python-vlc` binds to system VLC)
- SQLite database and chunk ledger are stored under `data/`
