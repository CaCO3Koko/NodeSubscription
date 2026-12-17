"""One collect/check/publish round with fresh workspaces and bounded children."""
from __future__ import annotations

from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import socket
import sys
import time
from uuid import uuid4

import yaml

from owned_process import OwnedProcess
from runner import CandidateStore, InputFeedStore, LocalFeedServer, RunJournal, RuntimeLock, _atomic_write, prepare_subs_check_config

MAX_PAYLOAD = 16 * 1024 * 1024


class RoundError(Exception):
    def __init__(self, code: str, *, details: dict | None = None):
        super().__init__(code)
        self.details = details


class _ConverterLoader(yaml.SafeLoader):
    """The converter's !<str> scalar is a string, never an object factory."""


_ConverterLoader.add_constructor("str", yaml.SafeLoader.construct_yaml_str)


_SAFE_PROTOCOL = re.compile(r"[a-z0-9][a-z0-9_.-]{0,23}")


def _valid_node(node: object) -> bool:
    return (isinstance(node, dict) and bool(node.get("name")) and bool(node.get("server"))
            and bool(node.get("type")) and isinstance(node.get("port"), int)
            and 0 < node["port"] <= 65535)


def _missing_or_blank_name(node: dict) -> bool:
    name = node.get("name")
    return name is None or (isinstance(name, str) and not name.strip())


def _generated_proxy_name(node: dict, index: int, used: set[str]) -> str:
    raw_type = node.get("type")
    protocol = raw_type if isinstance(raw_type, str) and _SAFE_PROTOCOL.fullmatch(raw_type) else "node"
    stem = f"unnamed-{protocol}-{index + 1}"
    name, suffix = stem, 2
    while name in used:
        name, suffix = f"{stem}-{suffix}", suffix + 1
    return name


def _invalid_node_details(proxies: list) -> dict:
    """Describe structural failures without copying proxy fields into public logs."""
    failures: dict[str, int] = {}
    examples: list[dict] = []
    for index, node in enumerate(proxies):
        if _valid_node(node):
            continue
        if not isinstance(node, dict):
            protocol, reasons = type(node).__name__, ["not_mapping"]
        else:
            raw_type = node.get("type")
            protocol = raw_type if isinstance(raw_type, str) and _SAFE_PROTOCOL.fullmatch(raw_type) else f"<{type(raw_type).__name__}>"
            reasons = [f"missing_{field}" for field in ("name", "server", "type") if not node.get(field)]
            port = node.get("port")
            if not isinstance(port, int):
                reasons.append(f"port_type:{type(port).__name__}")
            elif not 0 < port <= 65535:
                reasons.append("port_out_of_range")
        signature = protocol + ":" + ",".join(reasons)
        failures[signature] = failures.get(signature, 0) + 1
        if len(examples) < 16:
            examples.append({"index": index, "protocol": protocol, "reasons": reasons})
    return {"invalid_count": sum(failures.values()), "failures": failures, "examples": examples}


def load_proxies(path: Path) -> list[dict]:
    if not path.is_file():
        raise RoundError("missing_output")
    if path.stat().st_size > MAX_PAYLOAD:
        raise RoundError("oversize_output")
    try:
        document = yaml.load(path.read_bytes(), Loader=_ConverterLoader)
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise RoundError("invalid_yaml") from exc
    proxies = document.get("proxies") if isinstance(document, dict) else None
    if not isinstance(proxies, list) or not proxies:
        raise RoundError("no_nodes")
    # The checker can retain an otherwise usable proxy whose optional display
    # label is absent or blank. Supply a deterministic, collision-free label;
    # do not mask bad endpoints or other structural damage.
    used_names = {node.get("name") for node in proxies
                  if isinstance(node, dict) and isinstance(node.get("name"), str)}
    normalized: list = []
    for index, node in enumerate(proxies):
        if isinstance(node, dict) and _missing_or_blank_name(node):
            named = dict(node)
            named["name"] = _generated_proxy_name(node, index, used_names)
            if _valid_node(named):
                used_names.add(named["name"])
                node = named
        normalized.append(node)
    proxies = normalized
    if any(not _valid_node(node) for node in proxies):
        raise RoundError("invalid_nodes", details=_invalid_node_details(proxies))
    return proxies


def public_endpoint(node: dict) -> bool:
    host = node.get("server")
    if not isinstance(host, str) or not host or len(host) > 253 or any(char.isspace() for char in host):
        return False

    def allowed(address: str) -> bool:
        value = ipaddress.ip_address(address)
        return value.is_global and not value.is_multicast

    try:
        return allowed(host)
    except ValueError:
        try:
            addresses = socket.getaddrinfo(host, node["port"], type=socket.SOCK_STREAM)
            return bool(addresses) and all(allowed(item[4][0]) for item in addresses)
        except (OSError, ValueError, KeyError):
            return False


def public_proxies(nodes: list[dict]) -> list[dict]:
    # Cache only within this filtering stage: publication performs fresh DNS
    # validation rather than trusting collection-time answers.
    endpoints = {(node["server"], node["port"]): node for node in nodes
                 if isinstance(node.get("server"), str) and isinstance(node.get("port"), int)}
    with ThreadPoolExecutor(max_workers=16, thread_name_prefix="public-endpoint") as executor:
        allowed = dict(zip(endpoints, executor.map(public_endpoint, endpoints.values())))
    result = [node for node in nodes if isinstance(node.get("server"), str)
              and allowed.get((node["server"], node.get("port")), False)]
    if not result:
        raise RoundError("no_public_nodes")
    return result


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _check_port(port: int) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def subscription_payload(proxies: list[dict], *, group_name: str = "节点选择") -> bytes:
    names = [node["name"] for node in proxies]
    if len(set(names)) != len(names):
        raise RoundError("duplicate_names")
    values = {
        "mixed-port": 0, "allow-lan": False, "mode": "rule", "log-level": "warning",
        "proxies": proxies,
        "proxy-groups": [{"name": group_name, "type": "select", "proxies": names}],
        "rules": [f"MATCH,{group_name}"],
    }
    return yaml.safe_dump(values, allow_unicode=True, sort_keys=False).encode("utf8")


def prepare_converter_config(path: Path) -> None:
    """Keep the pinned converter schema and disable remote/default services."""
    text = path.read_text(encoding="utf8")
    overrides = {
        "common": {"enable_insert": "false", "proxy_config": '"NONE"',
                   "proxy_ruleset": '"NONE"', "proxy_subscription": '"NONE"'},
        "ruleset": {"enabled": "false"},
        "server": {"listen": '"127.0.0.1"', "port": "0"},
        "advanced": {"log_level": '"error"', "print_debug_info": "false"},
    }
    for section, values in overrides.items():
        section_pattern = rf"(?ms)(^\[{re.escape(section)}\]\s*\n)(.*?)(?=^\[|\Z)"
        matches = list(re.finditer(section_pattern, text))
        if len(matches) != 1:
            raise RoundError("converter_config_schema")
        match = matches[0]
        body = match.group(2)
        for key, value in values.items():
            body, count = re.subn(rf"(?m)^{re.escape(key)}\s*=.*$", f"{key} = {value}", body)
            if count != 1:
                raise RoundError("converter_config_schema")
        text = text[:match.start(2)] + body + text[match.end(2):]
    path.write_text(text, encoding="utf8")


def stage_mihomo_probe(root: Path, directory: Path, lock: dict) -> None:
    """Stage a hash-pinned copy used by upstream only for its -v probe."""
    probe = lock.get("mihomo_probe", {})
    relative = probe.get("path", "")
    expected = probe.get("sha256", "")
    if not relative or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise RoundError("missing_mihomo_probe_lock")
    source = (root / relative).resolve()
    if not source.is_relative_to(root.resolve()) or not source.is_file():
        raise RoundError("invalid_mihomo_probe_path")
    if hashlib.sha256(source.read_bytes()).hexdigest() != expected.lower():
        raise RoundError("mihomo_probe_hash_mismatch")
    target = directory / "clash-windows-amd.exe"
    shutil.copyfile(source, target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != expected.lower():
        raise RoundError("mihomo_probe_copy_mismatch")


class Pipeline:
    def __init__(self, root: Path, settings: dict, *, serve: bool = False,
                 collector_command: list[str] | None = None,
                 checker_command: list[str] | None = None):
        self.root = root.resolve()
        self.settings = settings
        self.runtime = self.resolve(settings.get("paths", {}).get("runtime", "runtime"))
        self.exports = self.resolve(settings.get("paths", {}).get("exports", "output"))
        self.serve = serve
        self.store = CandidateStore(self.runtime / "final")
        self.input_store = InputFeedStore(self.runtime / "input")
        self.journal = RunJournal(self.runtime)
        self.collector_command = collector_command
        self.checker_command = checker_command
        self.stack: ExitStack | None = None
        self.feed: LocalFeedServer | None = None
        self.input_feed: LocalFeedServer | None = None

    def resolve(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.root / path

    def __enter__(self) -> "Pipeline":
        # The checker always needs a temporary input feed. A fixed subscription
        # listener is optional and never required for an ordinary file export.
        if self.settings.get("feed", {}).get("host", "127.0.0.1") != "127.0.0.1":
            raise ValueError("subscription listener must use loopback")
        stack = ExitStack()
        try:
            try:
                stack.enter_context(RuntimeLock(self.runtime / "application.lock"))
            except BlockingIOError as exc:
                raise RoundError("already_running") from exc
            if self.serve:
                self.feed = LocalFeedServer(self.store, port=int(self.settings["feed"]["port"]))
                stack.callback(self.feed.close)
            self.input_feed = LocalFeedServer(self.input_store)
            stack.callback(self.input_feed.close)
            self.store.publish_failure("starting")
            self.input_store.invalidate("starting")
            if self.feed is not None:
                self.feed.start()
            self.input_feed.start()
            self.stack = stack
            return self
        except BaseException:
            stack.close()
            raise

    @property
    def url(self) -> str:
        if self.feed is None:
            raise RuntimeError("pipeline is not running")
        return self.feed.url()

    def __exit__(self, *args: object) -> None:
        try:
            self.store.publish_failure("stopped")
            self.input_store.invalidate("stopped")
        finally:
            if self.stack is not None:
                self.stack.close()
                self.stack = None

    def collect(self, run: Path) -> list[dict]:
        config = self.settings["aggregator"]
        output = run / "candidate"
        output.mkdir()
        env = os.environ.copy()
        for key in ("GH_TOKEN", "GH_COOKIE", "PUSH_TOKEN", "SUBSCRIBE_CONF", "WORKFLOW_MODE"):
            env.pop(key, None)
        env.update({"LOCAL_BASEDIR": str(output), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        if self.collector_command is None:
            # Upstream writes intermediates relative to its source tree: stage a
            # dedicated copy, never the pinned source or another round's files.
            source = self.resolve(config["source_dir"])
            stage = run / "collector"
            for name in ("subscribe", "subconverter"):
                shutil.copytree(source / name, stage / name,
                                ignore=shutil.ignore_patterns("__pycache__", "*.log"))
            (stage / "clash").mkdir()
            special = bool(config.get("special_protocols", False))
            if special:
                lock = json.loads((self.root / "upstream.lock.json").read_text(encoding="utf-8-sig"))
                stage_mihomo_probe(self.root, stage / "clash", lock)
            empty_env = run / "empty.env"
            empty_env.write_text("", encoding="utf8")
            prefs = stage / "subconverter" / "pref.toml"
            prepare_converter_config(prefs)
            env["PYTHONPATH"] = os.pathsep.join([str(self.root / "compat"), str(self.root), str(stage / "subscribe")])
            command = [sys.executable, str(stage / "subscribe" / "process.py"),
                       "-s", str(self.resolve(config["config"])), "-e", str(empty_env),
                       "-m", "0", "--overwrite", "--skip-alive-check", "--skip-remark",
                       "--special-protocols" if special else "--no-special-protocols",
                       "--invisible", "-n", str(config.get("threads", 4)), "-r", "1"]
            cwd = stage
        else:
            command = self.collector_command
            cwd = self.root
        deadline = time.monotonic() + float(config["timeout_seconds"])
        with OwnedProcess(command, cwd=cwd, log_path=run / "collector.private.log", env=env) as child:
            while child.process.poll() is None:
                if time.monotonic() >= deadline:
                    raise RoundError("collector_timeout")
                time.sleep(.05)
            if child.process.returncode != 0:
                raise RoundError("collector_exit")
        return load_proxies(output / "candidate.yaml")

    def check(self, run: Path) -> list[dict]:
        config = self.settings["subs_check"]
        port = int(config.get("listen_port", 0)) or _port()
        _check_port(port)
        generated = run / "checker.yaml"
        output = run / "checked"
        prepare_subs_check_config(self.resolve(config["config"]), generated, output,
                                  self.input_feed.url(), listen_port=port)
        command = self.checker_command or [str(self.resolve(config["executable"]))]
        command = [*command, "-f", str(generated)]
        log = run / "checker.private.log"
        env = os.environ.copy()
        env.update({"LOG_LEVEL": "info", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        deadline = time.monotonic() + float(config["timeout_seconds"])
        with OwnedProcess(command, cwd=run, log_path=log, env=env) as child:
            while True:
                if child.process.poll() is not None:
                    raise RoundError("checker_exit")
                if time.monotonic() >= deadline:
                    raise RoundError("checker_timeout")
                # Both messages are emitted after their corresponding actions.
                # A fresh directory and a successful write are required as well.
                text = log.read_bytes()[-256000:].decode("utf8", errors="replace")
                if "收到取消信号，已停止流水线" in text:
                    raise RoundError("checker_cancelled")
                if "下次检查时间" in text:
                    if "保存本地成功" not in text:
                        raise RoundError("checker_no_saved_nodes")
                    break
                time.sleep(.1)
        return load_proxies(output / "all.yaml")

    def export_payload(self, directory: Path, name: str, payload: bytes) -> str:
        path = directory / name
        _atomic_write(path, payload)
        return str(path.resolve())

    def record_result(self, run: Path, directory: Path, result: dict) -> None:
        data = json.dumps(result, ensure_ascii=False, indent=2).encode("utf8")
        _atomic_write(run / "summary.json", data)
        _atomic_write(directory / "report.json", data)
        _atomic_write(self.exports / "latest.json", data)
        self.journal.write(**result)

    def run_round(self) -> dict:
        if self.stack is None:
            raise RuntimeError("pipeline must be entered")
        run_id = uuid4().hex
        self.store.publish_failure("refreshing", run_id=run_id)
        self.input_store.invalidate("refreshing", run_id=run_id)
        run = self.runtime / "runs" / run_id
        run.mkdir(parents=True)
        exported = self.exports / f"{time.strftime('%Y%m%d-%H%M%S')}-{run_id[:8]}"
        verified_path = exported / "verified.yaml"
        started = time.monotonic()
        stage = "collect"
        counts: dict = {"candidate_count": 0, "public_count": 0,
                        "tested_count": 0, "passed_count": 0, "not_tested_count": 0}
        files: dict = {"output_directory": str(exported.resolve())}
        self.journal.write("running", run_id=run_id, stage=stage, **counts)
        _atomic_write(self.exports / "latest.json", json.dumps({
            "state": "running", "run_id": run_id, "stage": stage, **counts,
        }).encode("utf8"))
        try:
            proxies = self.collect(run)
            counts["candidate_count"] = len(proxies)
            proxies = public_proxies(proxies)
            counts["public_count"] = len(proxies)
            files["candidates_file"] = self.export_payload(
                exported, "candidates-unchecked.yaml",
                b"# Collected candidates; NOT verified.\n" + subscription_payload(proxies, group_name="候选（未经测活）"))
            limit = int(self.settings.get("max_candidates", 5000))
            if limit < 1:
                raise RoundError("invalid_candidate_limit")
            if len(proxies) > limit:
                proxies = random.Random(run_id).sample(proxies, limit)
            counts["tested_count"] = len(proxies)
            counts["not_tested_count"] = counts["public_count"] - len(proxies)
            self.input_store.publish(yaml.safe_dump({"proxies": proxies}, allow_unicode=True).encode("utf8"), run_id=run_id)
            stage = "check"
            self.journal.write("running", run_id=run_id, stage=stage, **counts)
            checked = public_proxies(self.check(run))
            counts["passed_count"] = len(checked)
            payload = subscription_payload(checked)
            stage = "export"
            files["verified_file"] = self.export_payload(exported, "verified.yaml", payload)
            self.store.publish_success(run_id, payload)
            result = {"state": "ready", "stage": "exported", "run_id": run_id,
                      **counts, **files, "seconds": round(time.monotonic() - started, 2),
                      "sha256": hashlib.sha256(payload).hexdigest()}
            self.record_result(run, exported, result)
        except (Exception, KeyboardInterrupt) as exc:
            code = str(exc) if isinstance(exc, RoundError) else ("cancelled" if isinstance(exc, KeyboardInterrupt) else type(exc).__name__)
            details = exc.details if isinstance(exc, RoundError) else None
            # A late record/publication failure must not leave a success-named
            # file in this round. Never touch historical directories or candidates.
            cleanup: dict = {}
            try:
                verified_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                cleanup["verified_cleanup_error"] = type(cleanup_error).__name__
            self.store.publish_failure(code, run_id=run_id)
            files.pop("verified_file", None)
            result = {"state": "failed", "stage": stage, "run_id": run_id,
                      **counts, **files, **cleanup, "error": code, "seconds": round(time.monotonic() - started, 2)}
            if details:
                result["error_details"] = details
            self.record_result(run, exported, result)
            if isinstance(exc, KeyboardInterrupt):
                raise
        finally:
            self.input_store.invalidate("round_ended", run_id=run_id)
        return result
