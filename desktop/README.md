# IPFS Search Desktop Client
A P2P desktop client for searching and sharing files on IPFS.
Part of the [ipfs-search](https://github.com/ipfs-search/ipfs-search) fork.
## What this adds
- **PyQt5 GUI** for searching and uploading files to IPFS
- **P2P manifest system** ??peers share file indexes via IPFS pubsub
- **Tit-for-tat relay cache** ??fair bandwidth exchange between peers  
- **DHT self-healing** ??periodic integrity checks and block repair
- **VPS storage management** ??SSH-based remote IPFS node support
- **Efficient large-file uploader** ??parallel-tee, filestore, rate-limiting
- **ipfs-search.com integration** ??supplements local index with global results
- **All file types** ??video, audio, image, document, archive
## Requirements
- Python 3.10+
- Local IPFS daemon (ipfs daemon --enable-pubsub-experiment)
- VLC (for video/audio playback)
`bash
pip install PyQt5 python-vlc requests
python desktop/main.py
`
## Architecture
See [desktop/CLAUDE.md](CLAUDE.md) for full architecture documentation.
