"""
core/efficient_uploader.py

Disk-efficient IPFS uploader for large files.

Strategy selection (in priority order):
  ┌──────────────────────────────┬──────────────────────────────────────────┐
  │ Strategy                     │ Local disk I/O                           │
  ├──────────────────────────────┼──────────────────────────────────────────┤
  │ parallel-tee                 │ 1× read, block writes (local + VPS net)  │
  │ filestore + vps-fetch        │ 1× read (nocopy), 0 writes; VPS P2P pull │
  │ vps-stream                   │ 1× read (SSH pipe), 0 local block writes │
  │ filestore-only               │ 1× read (nocopy), 0 writes               │
  │ rate-limited streaming       │ 1× read + block writes, throttled        │
  └──────────────────────────────┴──────────────────────────────────────────┘

parallel-tee: reads the file exactly once and writes simultaneously to
  the local IPFS API and the VPS SSH pipe using two producer threads fed
  by a shared chunk queue.  Total wall-clock time ≈ max(local, network).

vps-stream: pipes the file through SSH stdin to `ipfs add` on the VPS.
  The local IPFS blockstore is never written to for the VPS copy.

filestore: `ipfs add --nocopy` stores only a reference to the original
  file; requires `ipfs config Filestore.Enable true` on the local node.

rate-limited streaming: standard HTTP multipart upload to local IPFS but
  with a token-bucket throttle to cap disk read/write bandwidth.

CLI usage:
    python -m core.efficient_uploader <file> [options]
    options:
      --rate-limit MB    cap I/O at MB megabytes/sec (default: unlimited)
      --strategy NAME    force a specific strategy (see table above)
      --vps-only         upload to VPS only, skip local add
      --config FILE      path to config.json (default: data/config.json)
"""

import json
import logging
import os
import queue
import sys
import subprocess
import threading
import time
import uuid
import http.client
from typing import Callable, Optional

log = logging.getLogger(__name__)

# Read buffer and IPFS chunk size.  1 MB chunks → ~75 % fewer DAG nodes vs
# the default 256 KB, significantly reducing blockstore metadata overhead.
READ_CHUNK    = 2 * 1024 * 1024   # 2 MB read buffer
IPFS_CHUNKER  = "size-1048576"    # 1 MB IPFS DAG leaf blocks
QUEUE_DEPTH   = 6                 # parallel-tee lookahead (chunks buffered)


class UploadError(Exception):
    pass


# ── helpers ──────────────────────────────────────────────────────────────────

def _silent_run(*cmd, timeout: int = 30):
    """Run a command, suppress console on Windows.  Returns CompletedProcess."""
    kwargs = {"capture_output": True, "text": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def _ssh_cmd(cfg: dict) -> list:
    """Build the base SSH command list from config."""
    host = cfg.get("vps_host", "")
    port = cfg.get("vps_ssh_port", 22)
    user = cfg.get("vps_user", "root")
    key  = cfg.get("vps_key_path", "")
    cmd  = [
        "ssh", "-o", "StrictHostKeyChecking=no",
        "-o", "ConnectTimeout=10",
        "-p", str(port),
    ]
    if key:
        cmd += ["-i", key]
    cmd.append(f"{user}@{host}")
    return cmd


def _popen_kwargs() -> dict:
    """Extra kwargs for Popen to hide console on Windows."""
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kw


# ── filestore detection ───────────────────────────────────────────────────────

def filestore_enabled() -> bool:
    """Return True when the local IPFS node has Filestore.Enable = true."""
    try:
        r = _silent_run("ipfs", "config", "Filestore.Enable")
        return r.returncode == 0 and r.stdout.strip().lower() == "true"
    except Exception:
        return False


def enable_filestore() -> bool:
    """
    Enable filestore on the local IPFS node and restart the daemon.
    Returns True on success.  Requires `ipfs` on PATH.
    """
    try:
        r = _silent_run("ipfs", "config", "--bool", "Filestore.Enable", "true")
        if r.returncode != 0:
            log.error(f"Could not enable filestore: {r.stderr}")
            return False
        log.info("Filestore enabled.  Restart the IPFS daemon for it to take effect.")
        return True
    except Exception as e:
        log.error(f"enable_filestore: {e}")
        return False


# ── rate limiter ─────────────────────────────────────────────────────────────

class _TokenBucket:
    """Simple token-bucket rate limiter (bytes/sec)."""

    def __init__(self, rate_mb: float):
        self._rate  = rate_mb * 1024 * 1024   # bytes/sec
        self._t0    = time.monotonic()
        self._sent  = 0

    def throttle(self, n_bytes: int):
        """Sleep as needed after consuming n_bytes."""
        if self._rate <= 0:
            return
        self._sent += n_bytes
        expected = self._sent / self._rate
        elapsed  = time.monotonic() - self._t0
        if expected > elapsed:
            time.sleep(expected - elapsed)


# ── local HTTP streaming add ──────────────────────────────────────────────────

def _local_http_add(file_path: str, host: str, port: int,
                    progress_cb: Optional[Callable[[int, int], None]] = None,
                    rate_mb: float = 0,
                    nocopy: bool = False) -> str:
    """
    Stream file to local IPFS via HTTP API.
    nocopy=True requires Filestore.Enable = true; adds with --nocopy flag.
    Returns CID string.
    """
    file_size = os.path.getsize(file_path)
    filename  = os.path.basename(file_path)
    boundary  = uuid.uuid4().hex

    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    footer = f"\r\n--{boundary}--\r\n".encode()

    params = f"pin=true&chunker={IPFS_CHUNKER}&quiet=true"
    if nocopy:
        params += "&nocopy=true"

    conn = http.client.HTTPConnection(host, port, timeout=7200)
    conn.connect()
    conn.putrequest("POST", f"/api/v0/add?{params}")
    conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
    conn.putheader("Content-Length",
                   str(len(header) + file_size + len(footer)))
    conn.endheaders()
    conn.send(header)

    bucket = _TokenBucket(rate_mb)
    sent   = 0
    with open(file_path, "rb") as f:
        while True:
            buf = f.read(READ_CHUNK)
            if not buf:
                break
            conn.send(buf)
            sent += len(buf)
            bucket.throttle(len(buf))
            if progress_cb:
                progress_cb(sent, file_size)

    conn.send(footer)
    resp = conn.getresponse()
    body = resp.read().decode()
    conn.close()

    if resp.status != 200:
        raise UploadError(f"IPFS API {resp.status}: {body[:300]}")

    # quiet=true: last line is JSON with the root CID
    for line in reversed(body.strip().splitlines()):
        try:
            return json.loads(line)["Hash"]
        except Exception:
            continue
    raise UploadError(f"Cannot parse CID from: {body[:300]}")


# ── VPS stream ───────────────────────────────────────────────────────────────

def _vps_stream(file_path: str, cfg: dict,
                progress_cb: Optional[Callable[[int, int], None]] = None,
                rate_mb: float = 0) -> str:
    """
    Pipe file directly to VPS `ipfs add` through SSH stdin.
    The local blockstore is never written to.
    Returns the CID returned by the VPS node.
    """
    file_size = os.path.getsize(file_path)
    cmd = _ssh_cmd(cfg) + [f"ipfs add -Q --pin --chunker={IPFS_CHUNKER}"]

    log.info(f"VPS stream: {os.path.basename(file_path)} → {cfg.get('vps_host')}")
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **_popen_kwargs()
    )

    bucket = _TokenBucket(rate_mb)
    sent   = 0
    error  = None
    try:
        with open(file_path, "rb") as f:
            while True:
                buf = f.read(READ_CHUNK)
                if not buf:
                    break
                proc.stdin.write(buf)
                proc.stdin.flush()
                sent += len(buf)
                bucket.throttle(len(buf))
                if progress_cb:
                    progress_cb(sent, file_size)
        proc.stdin.close()
    except BrokenPipeError:
        error = "SSH pipe closed unexpectedly"
    except Exception as e:
        error = str(e)
    finally:
        if error:
            proc.kill()

    try:
        stdout, stderr = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise UploadError("VPS: timed out waiting for CID after upload")

    if error or proc.returncode != 0:
        detail = stderr.decode(errors="replace") if not error else error
        raise UploadError(f"VPS ipfs add failed: {detail}")

    cid = stdout.decode(errors="replace").strip().splitlines()[-1].strip()
    if not cid:
        raise UploadError("VPS ipfs add returned empty CID")
    return cid


def _vps_pin(cid: str, cfg: dict) -> bool:
    """Ask the VPS node to pin (fetch) a CID from the network."""
    cmd = _ssh_cmd(cfg) + [f"ipfs pin add --progress {cid}"]
    try:
        r = subprocess.run(
            cmd, capture_output=True, timeout=300,
            **_popen_kwargs()
        )
        return r.returncode == 0
    except Exception as e:
        log.warning(f"VPS pin add {cid[:12]}: {e}")
        return False


# ── parallel tee ─────────────────────────────────────────────────────────────

def _parallel_tee(file_path: str, cfg: dict,
                  progress_cb: Optional[Callable[[int, int], None]] = None,
                  rate_mb: float = 0) -> str:
    """
    Read the file exactly once and upload simultaneously to local IPFS and
    the VPS SSH pipe.  Uses two writer threads fed from a shared chunk queue.

    Returns the local CID (should equal VPS CID; a mismatch is logged).
    """
    file_size  = os.path.getsize(file_path)
    filename   = os.path.basename(file_path)
    boundary   = uuid.uuid4().hex

    # ── local HTTP connection setup ──
    local_host = cfg.get("ipfs_api_host", "127.0.0.1")
    local_port = cfg.get("ipfs_api_port", 5001)
    params     = f"pin=true&chunker={IPFS_CHUNKER}&quiet=true"

    hdr = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    ftr = f"\r\n--{boundary}--\r\n".encode()

    conn = http.client.HTTPConnection(local_host, local_port, timeout=7200)
    conn.connect()
    conn.putrequest("POST", f"/api/v0/add?{params}")
    conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
    conn.putheader("Content-Length", str(len(hdr) + file_size + len(ftr)))
    conn.endheaders()

    # ── VPS SSH process ──
    vps_cmd = _ssh_cmd(cfg) + [f"ipfs add -Q --pin --chunker={IPFS_CHUNKER}"]
    vps_proc = subprocess.Popen(
        vps_cmd, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **_popen_kwargs()
    )

    q_local = queue.Queue(maxsize=QUEUE_DEPTH)
    q_vps   = queue.Queue(maxsize=QUEUE_DEPTH)
    _DONE   = object()   # sentinel

    local_err = [None]
    vps_err   = [None]

    def write_local():
        try:
            conn.send(hdr)
            while True:
                chunk = q_local.get()
                if chunk is _DONE:
                    break
                conn.send(chunk)
            conn.send(ftr)
        except Exception as e:
            local_err[0] = e

    def write_vps():
        try:
            while True:
                chunk = q_vps.get()
                if chunk is _DONE:
                    break
                vps_proc.stdin.write(chunk)
                vps_proc.stdin.flush()
            vps_proc.stdin.close()
        except Exception as e:
            vps_proc.kill()
            vps_err[0] = e

    t_local = threading.Thread(target=write_local, daemon=True)
    t_vps   = threading.Thread(target=write_vps,   daemon=True)
    t_local.start()
    t_vps.start()

    bucket = _TokenBucket(rate_mb)
    sent   = 0
    log.info(f"Parallel tee: {filename} → local + {cfg.get('vps_host')}")
    try:
        with open(file_path, "rb") as f:
            while True:
                buf = f.read(READ_CHUNK)
                if not buf:
                    break
                q_local.put(buf)
                q_vps.put(buf)
                sent += len(buf)
                bucket.throttle(len(buf))
                if progress_cb:
                    progress_cb(sent, file_size)
    finally:
        q_local.put(_DONE)
        q_vps.put(_DONE)

    t_local.join(timeout=600)
    t_vps.join(timeout=600)

    if local_err[0]:
        raise UploadError(f"Local write thread failed: {local_err[0]}")

    # ── collect results ──
    resp       = conn.getresponse()
    body       = resp.read().decode()
    conn.close()

    try:
        vps_stdout, vps_stderr = vps_proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        vps_proc.kill()
        vps_stdout, vps_stderr = b"", b""

    if resp.status != 200:
        raise UploadError(f"Local IPFS API {resp.status}: {body[:300]}")

    local_cid = ""
    for line in reversed(body.strip().splitlines()):
        try:
            local_cid = json.loads(line)["Hash"]
            break
        except Exception:
            continue
    if not local_cid:
        raise UploadError(f"Cannot parse local CID from: {body[:300]}")

    if vps_proc.returncode != 0:
        log.warning(f"VPS add non-zero exit ({vps_proc.returncode}): "
                    f"{vps_stderr.decode(errors='replace')[:200]}")
    else:
        vps_cid = vps_stdout.decode(errors="replace").strip().splitlines()
        vps_cid = vps_cid[-1].strip() if vps_cid else ""
        if vps_cid and vps_cid != local_cid:
            log.warning(f"CID mismatch — local={local_cid} vps={vps_cid}")

    if vps_err[0]:
        log.warning(f"VPS write thread error: {vps_err[0]}")

    return local_cid


# ── public interface ──────────────────────────────────────────────────────────

def efficient_add(
    file_path: str,
    cfg: dict,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    rate_mb: float = 0,
    force_strategy: str = "",
    vps_only: bool = False,
) -> tuple:
    """
    Upload file_path using the most disk-efficient strategy available.

    Parameters
    ----------
    file_path       : absolute path to the video file
    cfg             : runtime config dict (from config.load_config())
    progress_cb     : optional (bytes_done, bytes_total) callback
    rate_mb         : I/O cap in MB/s; 0 = unlimited
    force_strategy  : override auto-selection with one of:
                      'parallel-tee', 'filestore', 'vps-stream',
                      'filestore+vps-fetch', 'streaming'
    vps_only        : if True, skip local IPFS add (VPS stream only)

    Returns
    -------
    (cid: str, strategy: str)
    """
    vps_on   = bool(cfg.get("vps_enabled") and cfg.get("vps_host"))
    fs_on    = filestore_enabled()
    host     = cfg.get("ipfs_api_host", "127.0.0.1")
    port     = cfg.get("ipfs_api_port", 5001)

    strategy = force_strategy or _pick_strategy(vps_on, fs_on, vps_only)
    log.info(f"efficient_add strategy={strategy} rate={rate_mb} MB/s "
             f"vps={vps_on} filestore={fs_on}")

    if strategy == "parallel-tee":
        cid = _parallel_tee(file_path, cfg, progress_cb, rate_mb)

    elif strategy == "filestore+vps-fetch":
        # 1. Add locally with nocopy (0 block writes)
        cid = _local_http_add(file_path, host, port, progress_cb,
                               rate_mb, nocopy=True)
        # 2. Ask VPS to pull it over P2P (non-critical)
        threading.Thread(
            target=_vps_pin, args=(cid, cfg), daemon=True
        ).start()

    elif strategy == "vps-stream":
        cid = _vps_stream(file_path, cfg, progress_cb, rate_mb)
        if not vps_only:
            # Also add locally so the search index / serving works.
            # Progress already shown; pass None to avoid double reporting.
            try:
                local_cid = _local_http_add(file_path, host, port,
                                             rate_mb=rate_mb)
                if local_cid != cid:
                    log.warning(f"CID mismatch local={local_cid} vps={cid}")
            except Exception as e:
                log.warning(f"Local add after VPS stream failed: {e}")

    elif strategy == "filestore":
        cid = _local_http_add(file_path, host, port, progress_cb,
                               rate_mb, nocopy=True)

    else:  # streaming (default fallback)
        cid = _local_http_add(file_path, host, port, progress_cb, rate_mb)

    return cid, strategy


def _pick_strategy(vps_on: bool, fs_on: bool, vps_only: bool) -> str:
    if vps_only:
        return "vps-stream"
    if vps_on and not fs_on:
        # parallel-tee: 1 read, simultaneous local + VPS
        return "parallel-tee"
    if vps_on and fs_on:
        # nocopy local, VPS fetches via P2P (0 local writes)
        return "filestore+vps-fetch"
    if fs_on:
        return "filestore"
    return "streaming"


# ── CLI entry-point ───────────────────────────────────────────────────────────

def _cli():
    import argparse
    ap = argparse.ArgumentParser(
        description="Disk-efficient IPFS uploader for large files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("file",          help="Path to video file")
    ap.add_argument("--rate-limit",  type=float, default=0, metavar="MB",
                    help="Limit local disk read to MB megabytes/sec (0=unlimited)")
    ap.add_argument("--strategy",    default="",
                    choices=["parallel-tee", "filestore", "vps-stream",
                             "filestore+vps-fetch", "streaming"],
                    help="Force a specific upload strategy")
    ap.add_argument("--vps-only",    action="store_true",
                    help="Upload to VPS only; skip local IPFS add")
    ap.add_argument("--config",      default="data/config.json",
                    help="Path to config.json")
    ap.add_argument("--verbose",     action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s: %(message)s",
    )

    cfg_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        args.config,
    )
    try:
        with open(cfg_path) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}

    if not os.path.isfile(args.file):
        print(f"Error: file not found: {args.file}", file=sys.stderr)
        sys.exit(1)

    size_mb = os.path.getsize(args.file) / 1024 / 1024

    last = [0]
    def progress(done, total):
        pct = done * 100 // total if total else 0
        mb  = done / 1024 / 1024
        if pct != last[0]:
            print(f"\r  {pct:3d}%  {mb:.1f}/{total/1024/1024:.1f} MB", end="", flush=True)
            last[0] = pct

    print(f"Uploading {os.path.basename(args.file)} ({size_mb:.1f} MB)")
    t0 = time.monotonic()

    try:
        cid, strategy = efficient_add(
            args.file, cfg,
            progress_cb=progress,
            rate_mb=args.rate_limit,
            force_strategy=args.strategy,
            vps_only=args.vps_only,
        )
    except UploadError as e:
        print(f"\nUpload failed: {e}", file=sys.stderr)
        sys.exit(1)

    elapsed = time.monotonic() - t0
    speed   = size_mb / elapsed if elapsed > 0 else 0
    print(f"\nCID:      {cid}")
    print(f"Strategy: {strategy}")
    print(f"Time:     {elapsed:.1f}s  ({speed:.1f} MB/s avg)")


if __name__ == "__main__":
    _cli()
