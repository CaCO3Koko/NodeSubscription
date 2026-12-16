"""Small, fail-closed primitives for the node subscription verifier.

The module deliberately owns only the local hand-off boundary.  Upstream
collectors and the subscription checker run as separate processes and are
wired in ``run.py`` once their pinned configurations have been verified.
"""

from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading
from typing import Mapping, Sequence
from urllib.parse import urlsplit

import yaml


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    try:
        temporary.write_bytes(payload)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


class RuntimeLock:
    """An OS-released Windows lock for one runtime's entire lifetime."""

    def __init__(self, path: Path):
        self.path = path
        self.stream = None

    def __enter__(self) -> "RuntimeLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        try:
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            stream.close()
            raise BlockingIOError("runtime_already_running") from exc
        self.stream = stream
        return self

    def __exit__(self, *args: object) -> None:
        if self.stream is not None:
            # Closing the owned descriptor releases the OS lock, including
            # when the application is terminated. The lock file stays in place.
            self.stream.close()
            self.stream = None


class CandidateStore:
    """Keeps the current candidate payload and its publication state.

    A failed round invalidates the HTTP feed even when an older file remains on
    disk.  This prevents a stale successful subscription from masquerading as
    the result of a failed refresh.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.published = self.root / "published"
        self.payload_path = self.published / "subscription.yaml"
        self.status_path = self.root / "status.json"
        self._lock = threading.RLock()
        self._state: dict[str, object] = self._read_state()

    def _read_state(self) -> dict[str, object]:
        try:
            value = json.loads(self.status_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return {"state": "idle", "run_id": None, "stage": "idle"}
        return value if isinstance(value, dict) else {"state": "idle"}

    def _write_state(self, values: Mapping[str, object]) -> None:
        data = json.dumps(dict(values), ensure_ascii=False, sort_keys=True).encode("utf-8")
        _atomic_write(self.status_path, data)

    def status(self) -> dict[str, object]:
        with self._lock:
            return dict(self._state)

    def servable(self) -> bool:
        with self._lock:
            return self._state.get("state") == "ready" and self.payload_path.is_file()

    def payload(self) -> bytes:
        with self._lock:
            if not self.servable():
                raise RuntimeError("subscription is not ready")
            return self.payload_path.read_bytes()

    def publish_success(self, run_id: str, payload: bytes) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be non-empty")
        if not isinstance(payload, bytes) or not payload.strip():
            raise ValueError("candidate payload must be non-empty")
        with self._lock:
            _atomic_write(self.payload_path, payload)
            self._state = {
                "state": "ready",
                "run_id": run_id,
                "stage": "published",
                "updated_at": _timestamp(),
                "bytes": len(payload),
            }
            self._write_state(self._state)

    def publish_failure(self, error: str, *, run_id: str | None = None) -> None:
        safe_error = str(error).strip() or "unknown_error"
        with self._lock:
            self._state = {
                "state": "failed",
                "run_id": run_id,
                "stage": "failed",
                "error": safe_error,
                "updated_at": _timestamp(),
            }
            self._write_state(self._state)


class InputFeedStore(CandidateStore):
    """Candidate-side naming for the same fail-closed publication boundary."""

    def publish(self, payload: bytes, *, run_id: str = "candidate") -> None:
        self.publish_success(run_id, payload)

    def invalidate(self, error: str, *, run_id: str | None = None) -> None:
        self.publish_failure(error, run_id=run_id)


class RunJournal:
    """Persists a small JSON status record for the current run."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "status.json"
        self._lock = threading.RLock()

    def write(self, state: str, **fields: object) -> dict[str, object]:
        if not isinstance(state, str) or not state.strip():
            raise ValueError("state must be non-empty")
        data: dict[str, object] = {"state": state, "updated_at": _timestamp()}
        data.update(fields)
        with self._lock:
            _atomic_write(self.path, json.dumps(data, ensure_ascii=False,
                                                 sort_keys=True).encode("utf-8"))
        return data


def run_command(command: Sequence[str], *, cwd: Path, timeout: float,
                env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run one owned process without invoking a shell."""

    if not command or any(not isinstance(item, str) or not item for item in command):
        raise ValueError("command must be a non-empty sequence of strings")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    try:
        return subprocess.run(
            list(command),
            cwd=Path(cwd),
            env=dict(env) if env is not None else None,
            shell=False,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"command timed out after {timeout:g}s") from exc


def prepare_subs_check_config(template: Path, destination: Path, output_dir: Path,
                              feed_url: str, *, listen_port: int) -> None:
    """Create one run-specific subs-check YAML without mutating the template."""

    address = urlsplit(feed_url)
    if address.scheme != "http" or address.hostname != "127.0.0.1" or address.username or address.password:
        raise ValueError("feed_url must be loopback HTTP")
    if not (1 <= int(listen_port) <= 65535):
        raise ValueError("listen_port out of range")
    values = yaml.safe_load(Path(template).read_bytes()) or {}
    if not isinstance(values, dict):
        raise ValueError("checker template must be a mapping")
    values.update({
        "listen-port": f"127.0.0.1:{int(listen_port)}",
        "output-dir": str(Path(output_dir).resolve()).replace("\\", "/"),
        "sub-urls": [feed_url], "sub-urls-remote": [], "sub-store-port": "",
        "mihomo-overwrite-url": "", "mihomo-api-url": "", "callback-script": "",
        "apprise-api-server": "", "recipient-url": [], "keep-days": 0,
        "save-method": "local", "cron-expression": "", "check-interval": 10080,
        "print-progress": False, "dns": {"enable": False},
    })
    # JSON is valid YAML, with unambiguous escaping for local paths and URLs.
    _atomic_write(Path(destination), json.dumps(values, ensure_ascii=False, indent=2).encode("utf-8"))


class _FeedHandler(BaseHTTPRequestHandler):
    server: "_FeedHTTPServer"

    def do_GET(self) -> None:  # noqa: N802
        authority = self.headers.get("Host", "")
        expected = f"127.0.0.1:{self.server.server_port}"
        if authority not in {expected, f"localhost:{self.server.server_port}"}:
            self.send_error(403)
            return
        if self.headers.get("Origin") not in {None, f"http://{expected}", f"http://localhost:{self.server.server_port}"}:
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path != "/subscription.yaml":
            self.send_error(404)
            return
        try:
            payload = self.server.store.payload()
        except RuntimeError:
            self.send_error(503, "subscription is not ready")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/yaml; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


class _FeedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, store: CandidateStore, port: int):
        super().__init__(("127.0.0.1", port), _FeedHandler)
        self.store = store


class LocalFeedServer:
    """Serve only the current successful subscription over loopback HTTP."""

    def __init__(self, store: CandidateStore, *, port: int = 0):
        self.store = store
        self._server = _FeedHTTPServer(store, port)
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address
        return str(host), int(port)

    def url(self, name: str = "subscription.yaml") -> str:
        if name != "subscription.yaml":
            raise ValueError("only subscription.yaml is exposed")
        return f"http://127.0.0.1:{self.address[1]}/subscription.yaml"

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name="node-subscription-feed", daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self._thread is not None:
            self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
