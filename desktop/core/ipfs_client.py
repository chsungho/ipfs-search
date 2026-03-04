"""IPFS HTTP API wrapper using http.client for streaming support."""
import http.client
import json
import os
import time
import urllib.parse
import uuid
import base64
from typing import Callable, Optional


class IPFSError(Exception):
    pass


class IPFSClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 5001, timeout: int = 30):
        self.host = host
        self.port = port
        self.timeout = timeout

    def _conn(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _post(self, path: str, params: dict = None, body: bytes = None,
              content_type: str = "application/octet-stream") -> bytes:
        qs = ("?" + urllib.parse.urlencode(params)) if params else ""
        conn = self._conn()
        headers = {"Content-Type": content_type}
        conn.request("POST", f"/api/v0{path}{qs}", body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        if resp.status not in (200, 201):
            raise IPFSError(f"IPFS API error {resp.status}: {data[:200]}")
        return data

    def _post_multipart(self, path: str, params: dict,
                        field: str, filename: str, file_data: bytes) -> dict:
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + file_data + f"\r\n--{boundary}--\r\n".encode()

        qs = "?" + urllib.parse.urlencode(params)
        conn = self._conn()
        conn.request(
            "POST", f"/api/v0{path}{qs}", body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
        )
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        if resp.status not in (200, 201):
            raise IPFSError(f"IPFS API error {resp.status}: {data[:200]}")
        return json.loads(data)

    def _stream_post(self, path: str, params: dict, dest_path: str,
                     progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
        """Stream response body to file, returns total bytes written."""
        qs = "?" + urllib.parse.urlencode(params)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        conn.request("POST", f"/api/v0{path}{qs}")
        resp = conn.getresponse()
        if resp.status != 200:
            data = resp.read()
            conn.close()
            raise IPFSError(f"IPFS stream error {resp.status}: {data[:200]}")

        total = int(resp.getheader("Content-Length", 0))
        written = 0
        with open(dest_path, "wb") as f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                written += len(chunk)
                if progress_cb:
                    progress_cb(written, total)
        conn.close()
        return written

    # ── File operations ──────────────────────────────────────────────────────

    def add_file(self, file_path: str,
                 progress_cb: Optional[Callable[[int, int], None]] = None) -> str:
        """Add file to IPFS, return CID."""
        file_size = os.path.getsize(file_path)
        filename = os.path.basename(file_path)

        boundary = uuid.uuid4().hex
        conn = http.client.HTTPConnection(self.host, self.port, timeout=600)

        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        footer = f"\r\n--{boundary}--\r\n".encode()
        content_length = len(header) + file_size + len(footer)

        conn.putrequest("POST", "/api/v0/add?pin=true&progress=false")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(content_length))
        conn.endheaders()
        conn.send(header)

        sent = 0
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                conn.send(chunk)
                sent += len(chunk)
                if progress_cb:
                    progress_cb(sent, file_size)
        conn.send(footer)

        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        if resp.status not in (200, 201):
            raise IPFSError(f"add failed {resp.status}: {data[:200]}")

        # Response may be multiple JSON lines; last non-empty is the root
        lines = [l for l in data.decode().strip().splitlines() if l.strip()]
        result = json.loads(lines[-1])
        return result["Hash"]

    def add_bytes(self, data: bytes, filename: str = "data") -> str:
        """Add raw bytes to IPFS, return CID."""
        result = self._post_multipart("/add", {"pin": "true"}, "file", filename, data)
        return result["Hash"]

    def cat_to_file(self, cid: str, dest_path: str,
                    progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
        """Download CID content to file, return bytes written."""
        return self._stream_post("/cat", {"arg": cid}, dest_path, progress_cb)

    def cat_bytes(self, cid: str) -> bytes:
        """Download CID content as bytes (small files only)."""
        return self._post("/cat", {"arg": cid})

    # ── Pin operations ────────────────────────────────────────────────────────

    def pin_add(self, cid: str) -> bool:
        try:
            self._post("/pin/add", {"arg": cid})
            return True
        except IPFSError:
            return False

    def pin_rm(self, cid: str) -> bool:
        try:
            self._post("/pin/rm", {"arg": cid})
            return True
        except IPFSError:
            return False

    def pin_ls(self, type_: str = "recursive") -> dict:
        """Return {cid: info} dict of pinned items."""
        data = self._post("/pin/ls", {"type": type_})
        result = json.loads(data)
        return result.get("Keys", {})

    # ── Pubsub ────────────────────────────────────────────────────────────────

    def pubsub_pub(self, topic: str, message: str) -> bool:
        """Publish message to pubsub topic."""
        try:
            msg_bytes = message.encode("utf-8")
            self._post_multipart("/pubsub/pub", {"arg": topic}, "data", "msg", msg_bytes)
            return True
        except IPFSError:
            return False

    def pubsub_sub_iter(self, topic: str, timeout: int = 60):
        """Generator that yields pubsub messages as dicts. Blocks up to timeout."""
        encoded_topic = urllib.parse.quote(topic)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        conn.request("POST", f"/api/v0/pubsub/sub?arg={encoded_topic}&discover=true")
        resp = conn.getresponse()
        if resp.status != 200:
            conn.close()
            return
        try:
            buf = b""
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        try:
                            msg = json.loads(line)
                            # data field is base64-encoded
                            if "data" in msg:
                                msg["data"] = base64.b64decode(msg["data"]).decode("utf-8", errors="replace")
                            yield msg
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            conn.close()

    # ── DHT ──────────────────────────────────────────────────────────────────

    def dht_findprovs(self, cid: str, num_providers: int = 20) -> list:
        """Find providers for a CID, return list of peer IDs."""
        try:
            data = self._post("/dht/findprovs",
                              {"arg": cid, "num-providers": str(num_providers)},
                              body=b"")
            peers = []
            for line in data.decode().strip().splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if obj.get("Type") == 4:  # QueryEvent with responses
                        for resp in obj.get("Responses", []):
                            pid = resp.get("ID", "")
                            if pid:
                                peers.append(pid)
                except Exception:
                    pass
            return list(set(peers))
        except IPFSError:
            return []

    # ── Bitswap ───────────────────────────────────────────────────────────────

    def bitswap_stat(self) -> dict:
        """Return bitswap statistics."""
        try:
            data = self._post("/bitswap/stat")
            return json.loads(data)
        except IPFSError:
            return {}

    def bitswap_ledger(self, peer_id: str) -> dict:
        """Return bitswap ledger for a specific peer."""
        try:
            data = self._post("/bitswap/ledger", {"arg": peer_id})
            return json.loads(data)
        except IPFSError:
            return {}

    # ── Swarm ─────────────────────────────────────────────────────────────────

    def swarm_peers(self) -> list:
        """Return list of connected peer info dicts."""
        try:
            data = self._post("/swarm/peers")
            result = json.loads(data)
            return result.get("Peers", []) or []
        except IPFSError:
            return []

    def swarm_connect(self, multiaddr: str) -> bool:
        """Connect to a peer by multiaddr."""
        try:
            self._post("/swarm/connect", {"arg": multiaddr})
            return True
        except IPFSError:
            return False

    def swarm_addrs_local(self) -> list:
        """Return this node's multiaddrs."""
        try:
            data = self._post("/swarm/addrs/local", {"id": "true"})
            result = json.loads(data)
            return result.get("Strings", [])
        except IPFSError:
            return []

    # ── Repo ──────────────────────────────────────────────────────────────────

    def repo_stat(self) -> dict:
        try:
            data = self._post("/repo/stat")
            return json.loads(data)
        except IPFSError:
            return {}

    def repo_gc(self) -> list:
        """Run garbage collection, return list of freed CIDs."""
        try:
            data = self._post("/repo/gc")
            freed = []
            for line in data.decode().strip().splitlines():
                try:
                    obj = json.loads(line)
                    cid = obj.get("Key", {})
                    if isinstance(cid, dict):
                        freed.append(cid.get("/", ""))
                    elif isinstance(cid, str):
                        freed.append(cid)
                except Exception:
                    pass
            return [c for c in freed if c]
        except IPFSError:
            return []

    # ── DAG ───────────────────────────────────────────────────────────────────

    def dag_get(self, cid: str) -> dict:
        try:
            data = self._post("/dag/get", {"arg": cid})
            return json.loads(data)
        except IPFSError:
            return {}

    def block_stat(self, cid: str) -> dict:
        try:
            data = self._post("/block/stat", {"arg": cid})
            return json.loads(data)
        except IPFSError:
            return {}

    # ── ID / Health ───────────────────────────────────────────────────────────

    def id(self) -> dict:
        """Return node identity info."""
        try:
            data = self._post("/id")
            return json.loads(data)
        except IPFSError:
            return {}

    def is_running(self) -> bool:
        """Check if IPFS daemon is reachable."""
        try:
            info = self.id()
            return bool(info.get("ID"))
        except Exception:
            return False

    def version(self) -> str:
        try:
            data = self._post("/version")
            return json.loads(data).get("Version", "unknown")
        except Exception:
            return "unknown"
