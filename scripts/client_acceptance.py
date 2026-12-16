"""Load and refresh the real fixed feed with an isolated mihomo client."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import shutil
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


def names_hash(nodes):
    return hashlib.sha256(json.dumps(sorted(node["name"] for node in nodes), ensure_ascii=False).encode()).hexdigest()


def snapshot(url, previous, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = json.loads((ROOT/"runtime/status.json").read_text(encoding="utf8"))
        if state.get("state") == "ready" and state.get("run_id") != previous:
            try:
                with HTTP.open(url, timeout=5) as response:
                    payload = response.read(LIMIT + 1)
                if len(payload) > LIMIT:
                    raise RuntimeError("oversize_subscription")
                nodes = yaml.safe_load(payload)["proxies"]
                after = json.loads((ROOT/"runtime/status.json").read_text(encoding="utf8"))
                if after.get("state") == "ready" and after["run_id"] == state["run_id"] and nodes:
                    return {"run_id": state["run_id"], "node_count": len(nodes),
                            "names_sha256": names_hash(nodes),
                            "payload_sha256": hashlib.sha256(payload).hexdigest()}
            except (OSError, ValueError, KeyError):
                pass
        if previous and state.get("state") == "failed" and state.get("run_id") != previous:
            raise RuntimeError("next_round_failed")
        time.sleep(.5)
    raise TimeoutError("no_new_published_round")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mihomo", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()
    settings = json.loads((ROOT/"config.example.json").read_text(encoding="utf8"))
    url = f'http://127.0.0.1:{settings["feed"]["port"]}/subscription.yaml'
    work = ROOT/"runtime/client-acceptance"/uuid4().hex
    work.mkdir(parents=True)
    executable = work/"mihomo.exe"
    shutil.copyfile(args.mihomo.resolve(), executable)
    binary_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    if binary_hash != hashlib.sha256(args.mihomo.read_bytes()).hexdigest():
        raise RuntimeError("client_copy_hash_mismatch")
    first = snapshot(url, None, args.timeout)
    port, secret = _port(), secrets.token_urlsafe(32)
    config = {"port": 0, "socks-port": 0, "mixed-port": 0, "redir-port": 0,
        "tproxy-port": 0, "allow-lan": False, "bind-address": "127.0.0.1",
        "mode": "rule", "log-level": "warning", "external-controller": f"127.0.0.1:{port}",
        "secret": secret, "ipv6": False, "geo-auto-update": False, "find-process-mode": "off",
        "dns": {"enable": False}, "tun": {"enable": False},
        "profile": {"store-selected": False, "store-fake-ip": False},
        "proxy-providers": {"verified": {"type": "http", "url": url,
            "path": "./providers/verified.yaml", "proxy": "DIRECT", "interval": 86400,
            "size-limit": LIMIT, "health-check": {"enable": False}}},
        "proxy-groups": [{"name": "验收", "type": "select", "use": ["verified"]}],
        "rules": ["MATCH,验收"]}
    config_path = work/"config.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf8")

    def api(path, method="GET"):
        request = Request(f"http://127.0.0.1:{port}{path}", method=method,
                          headers={"Authorization": f"Bearer {secret}"})
        with HTTP.open(request, timeout=5) as response:
            data = response.read(LIMIT + 1)
            return response.status, json.loads(data) if data else None

    def verify(expected):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                _, data = api("/providers/proxies/verified")
                nodes = data["proxies"]
                if len(nodes) == expected["node_count"] and names_hash(nodes) == expected["names_sha256"]:
                    cached = work/"providers/verified.yaml"
                    if hashlib.sha256(cached.read_bytes()).hexdigest() == expected["payload_sha256"]:
                        return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(.25)
        raise RuntimeError("provider_does_not_match_published_feed")

    with OwnedProcess([str(executable), "-d", str(work), "-f", str(config_path)],
                      cwd=work, log_path=work/"client.private.log") as child:
        verify(first)
        _, version = api("/version")
        print(json.dumps({"event": "client_imported", "pid": child.process.pid, **first}, ensure_ascii=False), flush=True)
        second = snapshot(url, first["run_id"], args.timeout)
        code, _ = api("/providers/proxies/verified", "PUT")
        if code != 204:
            raise RuntimeError("provider_refresh_failed")
        verify(second)
        result = {"state": "passed", "client_version": version, "binary_sha256": binary_hash,
                  "subscription_url": url, "first": first, "refresh": second, "refresh_http_status": code}
        _atomic_write(work/"summary.json", json.dumps(result, ensure_ascii=False, indent=2).encode())
        print(json.dumps({"event": "client_refreshed", **second}, ensure_ascii=False), flush=True)
        print(json.dumps({"event": "client_acceptance_passed", "evidence": str(work/"summary.json")}), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"state": "failed", "error": type(exc).__name__}), flush=True)
        raise SystemExit(1)
