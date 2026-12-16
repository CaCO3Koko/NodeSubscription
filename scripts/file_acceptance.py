"""Verify an exported subscription with an owned, file-only mihomo client.

Only aggregate counts, hashes and lifecycle evidence are public diagnostics.
The generated configuration, provider payload and client log remain private.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import secrets
import shutil
import socket
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml
from owned_process import OwnedProcess
from pipeline import _port
from runner import _atomic_write

ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))
LIMIT = 16 * 1024 * 1024
PORT_KEYS = ("port", "socks-port", "mixed-port", "redir-port", "tproxy-port")


class AcceptanceError(Exception):
    """An explicitly safe diagnostic code, without upstream response text."""


def names_hash(nodes: list[dict]) -> str:
    return hashlib.sha256(json.dumps(sorted(node["name"] for node in nodes),
                                     ensure_ascii=False).encode("utf8")).hexdigest()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_subscription(path: Path) -> tuple[bytes, dict]:
    with path.open("rb") as stream:
        payload = stream.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise AcceptanceError("oversize_subscription")
    document = yaml.safe_load(payload)
    nodes = document.get("proxies") if isinstance(document, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise AcceptanceError("subscription_has_no_nodes")
    if any(not isinstance(node, dict) or not isinstance(node.get("name"), str)
           or not node["name"] for node in nodes):
        raise AcceptanceError("invalid_subscription_nodes")
    if len({node["name"] for node in nodes}) != len(nodes):
        raise AcceptanceError("duplicate_subscription_names")
    return payload, {"node_count": len(nodes), "names_sha256": names_hash(nodes),
                     "payload_sha256": hashlib.sha256(payload).hexdigest()}


def private_config(port: int, secret: str) -> dict:
    # Deliberately reconstruct the client configuration rather than trusting
    # listeners, providers, callbacks or DNS settings from the input document.
    return {
        **dict.fromkeys(PORT_KEYS, 0), "listeners": [], "allow-lan": False,
        "bind-address": "127.0.0.1", "mode": "rule", "log-level": "warning",
        "external-controller": f"127.0.0.1:{port}", "secret": secret,
        "ipv6": False, "geo-auto-update": False, "find-process-mode": "off",
        "dns": {"enable": False}, "tun": {"enable": False},
        "sniffer": {"enable": False},
        "profile": {"store-selected": False, "store-fake-ip": False},
        "proxy-providers": {"verified": {
            "type": "file", "path": "./providers/verified.yaml",
            "health-check": {"enable": False},
        }},
        "proxy-groups": [{"name": "验收", "type": "select", "use": ["verified"]}],
        "rules": ["MATCH,验收"],
    }


def runtime_listener_evidence(current: dict, port: int) -> dict:
    reported_ports = {key: current[key] for key in PORT_KEYS if key in current}
    if any(current.get(key) != 0 for key in ("port", "socks-port", "mixed-port")):
        raise AcceptanceError("runtime_proxy_port_enabled")
    if any(value != 0 for value in reported_ports.values()):
        raise AcceptanceError("runtime_proxy_port_enabled")
    if current.get("allow-lan") is not False:
        raise AcceptanceError("runtime_allow_lan_enabled")
    tun = current.get("tun")
    if not isinstance(tun, dict) or tun.get("enable") is not False:
        raise AcceptanceError("runtime_tun_not_disabled")
    return {
        "controller_host": "127.0.0.1", "controller_port": port,
        "configured_proxy_ports": dict.fromkeys(PORT_KEYS, 0),
        "runtime_reported_proxy_ports": reported_ports,
        "runtime_allow_lan": False, "runtime_tun_enabled": False,
        "configured_dns_enabled": False, "configured_geo_auto_update": False,
        "configured_provider_type": "file", "configured_health_check_enabled": False,
        "os_listener_inventory_verified": False,
        "scope": "Runtime API and generated configuration; no OS network sandbox claim.",
    }


def accept(mihomo: Path, subscription: Path, work: Path, timeout: float) -> dict:
    started = time.monotonic()
    payload, expected = read_subscription(subscription)
    provider_path = work / "providers" / "verified.yaml"
    _atomic_write(provider_path, payload)
    if file_hash(provider_path) != expected["payload_sha256"]:
        raise AcceptanceError("provider_copy_hash_mismatch")

    executable = work / ("mihomo.exe" if sys.platform == "win32" else "mihomo")
    source_binary_hash = file_hash(mihomo)
    shutil.copy2(mihomo, executable)
    binary_hash = file_hash(executable)
    if binary_hash != source_binary_hash or file_hash(mihomo) != source_binary_hash:
        raise AcceptanceError("client_copy_hash_mismatch")
    port, secret = _port(), secrets.token_urlsafe(32)
    config_path = work / "config.yaml"
    _atomic_write(config_path, json.dumps(private_config(port, secret),
                                         ensure_ascii=False, indent=2).encode("utf8"))

    def api(path: str) -> dict:
        request = Request(f"http://127.0.0.1:{port}{path}",
                          headers={"Authorization": f"Bearer {secret}"})
        with HTTP.open(request, timeout=min(timeout, 3)) as response:
            data = response.read(LIMIT + 1)
            if response.status != 200 or len(data) > LIMIT:
                raise AcceptanceError("invalid_client_response")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise AcceptanceError("invalid_client_response")
        return value

    with OwnedProcess([str(executable), "-d", str(work), "-f", str(config_path)],
                      cwd=work, log_path=work / "client.private.log") as child:
        deadline = time.monotonic() + timeout
        while True:
            if child.process.poll() is not None:
                raise AcceptanceError("client_exit_before_import")
            if time.monotonic() >= deadline:
                raise AcceptanceError("provider_does_not_match_subscription_file")
            try:
                data = api("/providers/proxies/verified")
                nodes = data.get("proxies")
                if (isinstance(nodes, list) and len(nodes) == expected["node_count"]
                        and names_hash(nodes) == expected["names_sha256"]):
                    break
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(.1)
        if file_hash(provider_path) != expected["payload_sha256"]:
            raise AcceptanceError("provider_file_changed_during_import")
        listeners = runtime_listener_evidence(api("/configs"), port)
        version = api("/version")
        # Do not persist arbitrary API fields that might contain private data.
        safe_version = {key: version[key] for key in ("version", "meta", "premium", "smart")
                        if key in version and isinstance(version[key], (str, bool, int))}
        process_id = child.process.pid
    process_exited = child.process.poll() is not None
    # Windows may briefly complete a queued TCP handshake after the process
    # exits. Bound the teardown observation rather than failing on one probe.
    close_deadline = time.monotonic() + 3
    controller_closed = False
    while time.monotonic() < close_deadline:
        with socket.socket() as probe:
            probe.settimeout(.3)
            controller_closed = probe.connect_ex(("127.0.0.1", port)) != 0
        if controller_closed:
            break
        time.sleep(.1)
    if not process_exited or not controller_closed:
        raise AcceptanceError("owned_client_cleanup_incomplete")
    listeners["controller_closed_after_exit"] = controller_closed
    return {
        "state": "passed", "subscription_file": str(subscription), **expected,
        "provider_file_sha256": file_hash(provider_path), "provider_transport": "file",
        "subscription_http_used": False, "client_version": safe_version,
        "binary_sha256": binary_hash, "owned_pid": process_id,
        "owned_process_exited": process_exited,
        "owned_process_exit_code": child.process.returncode,
        "listener_boundary": listeners, "seconds": round(time.monotonic() - started, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="独立验收导出文件，无需订阅 HTTP 服务")
    parser.add_argument("--mihomo", type=Path, required=True)
    parser.add_argument("--subscription", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=40)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be positive and finite")
    work = ROOT / "runtime" / "file-acceptance" / uuid4().hex
    work.mkdir(parents=True)
    try:
        result = accept(args.mihomo.resolve(strict=True),
                        args.subscription.resolve(strict=True), work, args.timeout)
    except (Exception, KeyboardInterrupt) as exc:
        code = (str(exc) if isinstance(exc, AcceptanceError)
                else "cancelled" if isinstance(exc, KeyboardInterrupt) else type(exc).__name__)
        result = {"state": "failed", "error": code}
    evidence = work / "summary.json"
    _atomic_write(evidence, json.dumps(result, ensure_ascii=False, indent=2).encode("utf8"))
    print(json.dumps({"event": "file_acceptance_" + result["state"],
                      "node_count": result.get("node_count", 0), "evidence": str(evidence),
                      **({"error": result["error"]} if "error" in result else {})},
                     ensure_ascii=False), flush=True)
    return 0 if result["state"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())