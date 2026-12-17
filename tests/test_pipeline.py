import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

import yaml

from runner import CandidateStore, LocalFeedServer, prepare_subs_check_config


NODE = {"name": "fixture", "type": "ss", "server": "1.1.1.1", "port": 443,
        "cipher": "aes-128-gcm", "password": "fixture-only"}
PAYLOAD = yaml.safe_dump({"proxies": [NODE]}).encode()


class PublicationBoundaryTests(unittest.TestCase):
    def test_template_list_is_replaced_not_appended(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "template.yaml"
            source.write_text('sub-urls:\n  - https://old.invalid/private\nlisten-port: ":8199"\n', encoding="utf8")
            target = base / "generated.yaml"
            prepare_subs_check_config(source, target, base / "out", "http://127.0.0.1:1234/subscription.yaml", listen_port=8765)
            data = yaml.safe_load(target.read_bytes())
            self.assertEqual(data["sub-urls"], ["http://127.0.0.1:1234/subscription.yaml"])
            self.assertEqual(data["sub-store-port"], "")

    def test_foreign_host_cannot_read_local_subscription(self):
        import http.client
        with tempfile.TemporaryDirectory() as temp:
            store = CandidateStore(Path(temp))
            store.publish_success("r1", PAYLOAD)
            server = LocalFeedServer(store)
            server.start()
            try:
                conn = http.client.HTTPConnection(*server.address, timeout=2)
                conn.request("GET", "/subscription.yaml", headers={"Host": "untrusted.invalid"})
                response = conn.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
                conn.close()
            finally:
                server.close()


class ConverterYamlTests(unittest.TestCase):
    def test_converter_string_tag_keeps_numeric_password_a_string(self):
        from pipeline import load_proxies
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "candidate.yaml"
            path.write_text('proxies: [{name: fixture, type: ss, server: 198.51.100.9, port: 443, cipher: aes-128-gcm, password: !<str> 0123}]', encoding="utf8")
            self.assertEqual(load_proxies(path)[0]["password"], "0123")

    def test_python_object_and_unknown_tags_are_rejected(self):
        from pipeline import RoundError, load_proxies
        from unittest.mock import patch
        for tag in ('!!python/object/apply:os.system ["echo unsafe"]', '!<unknown> value'):
            with self.subTest(tag=tag), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "candidate.yaml"
                path.write_text("proxies: [{name: fixture, type: ss, server: 198.51.100.9, port: 443, password: " + tag + "}]", encoding="utf8")
                with patch("os.system") as execute, self.assertRaises(RoundError):
                    load_proxies(path)
                execute.assert_not_called()

    def test_invalid_node_diagnostics_report_structure_without_values(self):
        from pipeline import RoundError, load_proxies
        nodes = [
            NODE,
            {"name": "private-label", "type": "wireguard", "server": "private.example", "port": "51820", "secret-key": "do-not-log"},
            {"name": "private-label", "type": "hysteria2", "server": "private.example", "port": 70000},
            {"name": "private-label", "type": "socks5", "port": 443},
            {"name": "private-label", "type": "bad type with secret", "port": 443},
            "do-not-log",
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checked.yaml"
            path.write_text(yaml.safe_dump({"proxies": nodes}), encoding="utf8")
            with self.assertRaises(RoundError) as caught:
                load_proxies(path)
        error = caught.exception
        self.assertEqual(str(error), "invalid_nodes")
        details = error.details
        self.assertEqual(details["invalid_count"], 5)
        self.assertEqual(details["failures"], {
            "wireguard:port_type:str": 1,
            "hysteria2:port_out_of_range": 1,
            "socks5:missing_server": 1,
            "<str>:missing_server": 1,
            "str:not_mapping": 1,
        })
        self.assertEqual(details["examples"][0], {"index": 1, "protocol": "wireguard", "reasons": ["port_type:str"]})
        rendered = json.dumps(details)
        for private_value in ("private-label", "private.example", "do-not-log", "secret-key", "51820"):
            self.assertNotIn(private_value, rendered)

    def test_missing_or_blank_names_get_deterministic_unique_labels(self):
        from pipeline import load_proxies
        nodes = [
            {"name": "unnamed-vmess-2", "type": "ss", "server": "198.51.100.1", "port": 443},
            {"type": "vmess", "server": "198.51.100.2", "port": 443, "uuid": "fixture-id", "cipher": "auto"},
            {"name": " \t", "type": "vmess", "server": "198.51.100.3", "port": 8443},
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checked.yaml"
            path.write_text(yaml.safe_dump({"proxies": nodes}), encoding="utf8")
            loaded = load_proxies(path)
        self.assertEqual([node["name"] for node in loaded], [
            "unnamed-vmess-2", "unnamed-vmess-2-2", "unnamed-vmess-3",
        ])
        self.assertEqual(loaded[1]["uuid"], "fixture-id")
        self.assertEqual(loaded[2]["port"], 8443)
        self.assertEqual(len({node["name"] for node in loaded}), len(loaded))

    def test_missing_name_does_not_hide_structural_failure(self):
        from pipeline import RoundError, load_proxies
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checked.yaml"
            path.write_text(yaml.safe_dump({"proxies": [
                {"type": "vmess", "server": "198.51.100.2", "port": "443"},
            ]}), encoding="utf8")
            with self.assertRaises(RoundError) as caught:
                load_proxies(path)
        self.assertEqual(str(caught.exception), "invalid_nodes")
        self.assertEqual(caught.exception.details["failures"], {"vmess:missing_name,port_type:str": 1})


class PublicEndpointTests(unittest.TestCase):
    def test_duplicate_endpoints_share_dns_only_within_one_filter_stage(self):
        from pipeline import public_proxies
        from unittest.mock import patch
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
        nodes = [dict(NODE, name=f"fixture-{index}", server="fixture.invalid") for index in range(20)]
        with patch("pipeline.socket.getaddrinfo", return_value=[public]) as resolve:
            self.assertEqual(public_proxies(nodes), nodes)
            self.assertEqual(resolve.call_count, 1)
            self.assertEqual(public_proxies(nodes), nodes)
            self.assertEqual(resolve.call_count, 2)

    def test_literal_non_public_nodes_are_rejected(self):
        from pipeline import public_endpoint
        for address in ("127.0.0.1", "192.168.1.1", "10.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fc00::1"):
            with self.subTest(address=address):
                self.assertFalse(public_endpoint({"server": address, "port": 7890}))
        self.assertTrue(public_endpoint({"server": "1.1.1.1", "port": 443}))

    def test_all_resolved_addresses_must_be_public(self):
        from pipeline import public_endpoint
        from unittest.mock import patch
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
        private = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0))
        with patch("pipeline.socket.getaddrinfo", return_value=[public, private]):
            self.assertFalse(public_endpoint({"server": "fixture.invalid", "port": 443}))
        with patch("pipeline.socket.getaddrinfo", return_value=[public]):
            self.assertTrue(public_endpoint({"server": "fixture.invalid", "port": 443}))
        with patch("pipeline.socket.getaddrinfo", side_effect=OSError):
            self.assertFalse(public_endpoint({"server": "fixture.invalid", "port": 443}))


class RoundTests(unittest.TestCase):
    def setup_pipeline(self, root, collect_mode="ok", check_mode="ok"):
        import pipeline
        collector = root / "collector.py"
        collector.write_text('''import os, pathlib, sys, time
out = pathlib.Path(os.environ["LOCAL_BASEDIR"])
out.mkdir(parents=True, exist_ok=True)
mode = sys.argv[1]
if mode == "exit": sys.exit(7)
if mode == "missing": sys.exit(0)
if mode == "timeout": time.sleep(20)
(out / "candidate.yaml").write_text("proxies: []\\n" if mode == "empty" else ''' + repr(PAYLOAD.decode()) + ''', encoding="utf8")
''', encoding="utf8")
        checker = root / "checker.py"
        checker.write_text('''import pathlib, sys, time, yaml
config = yaml.safe_load(pathlib.Path(sys.argv[-1]).read_bytes())
output = pathlib.Path(config["output-dir"])
output.mkdir(parents=True, exist_ok=True)
mode = sys.argv[1]
if mode == "exit": sys.exit(8)
if mode == "timeout": time.sleep(20)
(output / "all.yaml").write_text("proxies: []\\n" if mode == "empty" else ''' + repr(PAYLOAD.decode()) + ''', encoding="utf8")
if mode == "unfinished": time.sleep(20)
print("保存本地成功", flush=True)
print("下次检查时间", flush=True)
time.sleep(20)
''', encoding="utf8")
        template = root / "checker.yaml"
        template.write_text("sub-urls: []\n", encoding="utf8")
        settings = {
            "aggregator": {"source_dir": str(root), "config": str(root / "collect.json"), "timeout_seconds": 1.5, "threads": 2},
            "subs_check": {"executable": str(checker), "config": str(template), "timeout_seconds": 1.5, "listen_port": 0},
            "feed": {"host": "127.0.0.1", "port": 0},
            "paths": {"runtime": "runtime"},
        }
        (root / "collect.json").write_text("{}", encoding="utf8")
        return pipeline.Pipeline(root, settings,
            serve=True,
            collector_command=[sys.executable, str(collector), collect_mode],
            checker_command=[sys.executable, str(checker), check_mode])

    def test_complete_round_and_same_address_refresh(self):
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            with instance:
                url = instance.url
                first = instance.run_round()
                self.assertEqual(first["state"], "ready")
                self.assertEqual(first["candidate_count"], 1)
                self.assertEqual(first["passed_count"], 1)
                with urlopen(url, timeout=2) as response:
                    self.assertEqual(len(yaml.safe_load(response.read())["proxies"]), 1)
                second = instance.run_round()
                self.assertNotEqual(first["run_id"], second["run_id"])
                self.assertEqual(instance.url, url)
                with urlopen(url, timeout=2) as response:
                    self.assertEqual(len(yaml.safe_load(response.read())["proxies"]), 1)
                self.assertNotIn("fixture-only", (Path(temp)/"runtime"/"status.json").read_text())

    def test_collection_failures_invalidate_previous_success(self):
        for mode in ("exit", "missing", "empty", "timeout"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                instance = self.setup_pipeline(Path(temp), collect_mode=mode)
                with instance:
                    instance.store.publish_success("old", PAYLOAD)
                    report = instance.run_round()
                    self.assertEqual(report["state"], "failed")
                    self.assertEqual(report["stage"], "collect")
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(instance.url, timeout=2)
                    self.assertEqual(caught.exception.code, 503)

    def test_checker_empty_failed_or_unfinished_output_is_never_published(self):
        for mode in ("exit", "empty", "unfinished", "timeout"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                instance = self.setup_pipeline(Path(temp), check_mode=mode)
                with instance:
                    instance.store.publish_success("old", PAYLOAD)
                    report = instance.run_round()
                    self.assertEqual(report["state"], "failed")
                    self.assertEqual(report["stage"], "check")
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(instance.url, timeout=2)
                    self.assertEqual(caught.exception.code, 503)

    def test_private_candidate_is_rejected_before_checker_is_called(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            with instance, patch.object(instance, "collect", return_value=[dict(NODE, server="127.0.0.1", port=7890)]), patch.object(instance, "check") as check:
                report = instance.run_round()
                self.assertEqual(report["state"], "failed")
                self.assertEqual(report["error"], "no_public_nodes")
                check.assert_not_called()

    def test_round_publishes_unnamed_checked_proxy_with_generated_label(self):
        from unittest.mock import patch
        from pipeline import load_proxies
        unnamed = {"type": "vmess", "server": "1.1.1.1", "port": 443,
                   "uuid": "fixture-id", "cipher": "auto", "alterId": 0}
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            checked = Path(temp) / "checked-without-name.yaml"
            checked.write_text(yaml.safe_dump({"proxies": [unnamed]}), encoding="utf8")
            with instance, patch.object(instance, "collect", return_value=[NODE]), \
                    patch.object(instance, "check", side_effect=lambda _run: load_proxies(checked)):
                report = instance.run_round()
            self.assertEqual(report["state"], "ready", report)
            self.assertEqual(report["passed_count"], 1)
            published = yaml.safe_load(instance.store.payload_path.read_bytes())
            self.assertEqual(published["proxies"][0]["name"], "unnamed-vmess-1")
            self.assertEqual(published["proxies"][0]["uuid"], "fixture-id")
            self.assertEqual(published["proxy-groups"][0]["proxies"], ["unnamed-vmess-1"])

    def test_checker_output_is_revalidated_before_publication(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            with instance, patch.object(instance, "check", return_value=[dict(NODE, server="127.0.0.1")]):
                report = instance.run_round()
                self.assertEqual(report["state"], "failed")
                with self.assertRaises(HTTPError) as caught:
                    urlopen(instance.url, timeout=2)
                self.assertEqual(caught.exception.code, 503)

    def test_occupied_subscription_port_does_not_run_collector(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            instance = self.setup_pipeline(root)
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            instance.settings["feed"]["port"] = sock.getsockname()[1]
            try:
                with self.assertRaises(OSError):
                    instance.__enter__()
                self.assertFalse((root / "runtime" / "runs").exists())
            finally:
                sock.close()

    def test_file_export_survives_shutdown_without_any_http_dependency(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            instance = self.setup_pipeline(root)
            instance.serve = False
            with instance:
                self.assertIsNone(instance.feed)
                input_address = instance.input_feed.address
                report = instance.run_round()
                self.assertEqual(report["state"], "ready")
            self.assertFalse(instance.store.servable())
            with socket.socket() as client:
                self.assertNotEqual(client.connect_ex(input_address), 0)
            exported = Path(report["verified_file"])
            document = yaml.safe_load(exported.read_bytes())
            self.assertEqual(document["proxies"], [NODE])
            self.assertNotIn("proxy-providers", document)
            self.assertEqual(hashlib.sha256(exported.read_bytes()).hexdigest(), report["sha256"])
            self.assertTrue(Path(report["candidates_file"]).is_file())
            latest = json.loads((root / "output" / "latest.json").read_text(encoding="utf8"))
            self.assertEqual(latest["run_id"], report["run_id"])
            self.assertEqual(latest["state"], "ready")

    def test_next_failed_round_retains_history_without_claiming_previous_file(self):
        from unittest.mock import patch
        from pipeline import RoundError
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            instance = self.setup_pipeline(root)
            with instance:
                success = instance.run_round()
                previous = Path(success["verified_file"]).read_bytes()
                with patch.object(instance, "check", side_effect=RoundError("fixture_failure")):
                    failed = instance.run_round()
            self.assertEqual(failed["state"], "failed")
            self.assertNotIn("verified_file", failed)
            self.assertNotEqual(success["run_id"], failed["run_id"])
            self.assertTrue(Path(failed["candidates_file"]).is_file())
            self.assertEqual(Path(success["verified_file"]).read_bytes(), previous)
            latest = json.loads((root / "output" / "latest.json").read_text(encoding="utf8"))
            self.assertEqual(latest["state"], "failed")
            self.assertNotIn("verified_file", latest)

    def test_export_failure_never_reports_ready(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            with instance, patch.object(instance, "export_payload", side_effect=OSError("fixture_write_error")):
                report = instance.run_round()
            self.assertEqual(report["state"], "failed")
            self.assertNotIn("verified_file", report)
            self.assertFalse(instance.store.servable())

    def test_late_failure_or_cancel_removes_only_this_rounds_verified_file(self):
        from unittest.mock import patch
        for operation in ("publish_success", "record_result", "export_payload"):
            for error_type in (OSError, KeyboardInterrupt):
                with self.subTest(operation=operation, error=error_type.__name__), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    instance = self.setup_pipeline(root)
                    historical = root / "output/previous/verified.yaml"
                    historical.parent.mkdir(parents=True)
                    historical.write_bytes(PAYLOAD)
                    original_record = instance.record_result
                    original_export = instance.export_payload

                    def record(run, directory, result):
                        if result["state"] == "ready":
                            raise error_type("fixture_late_record_failure")
                        original_record(run, directory, result)

                    def export(directory, name, payload):
                        path = original_export(directory, name, payload)
                        if name == "verified.yaml":
                            raise error_type("fixture_after_atomic_file_write")
                        return path

                    if operation == "publish_success":
                        failure = patch.object(instance.store, operation, side_effect=error_type("fixture_late_publish_failure"))
                    elif operation == "record_result":
                        failure = patch.object(instance, operation, side_effect=record)
                    else:
                        failure = patch.object(instance, operation, side_effect=export)
                    with instance, patch.object(instance, "collect", return_value=[NODE]), \
                            patch.object(instance, "check", return_value=[NODE]), failure:
                        if error_type is KeyboardInterrupt:
                            with self.assertRaises(KeyboardInterrupt):
                                instance.run_round()
                        else:
                            instance.run_round()
                        self.assertFalse(instance.store.servable())
                    latest = json.loads((root / "output/latest.json").read_text(encoding="utf8"))
                    self.assertEqual(latest["state"], "failed")
                    self.assertNotIn("verified_file", latest)
                    self.assertFalse((Path(latest["output_directory"]) / "verified.yaml").exists())
                    self.assertTrue(Path(latest["candidates_file"]).is_file())
                    self.assertEqual(historical.read_bytes(), PAYLOAD)

    def test_large_candidate_batch_is_not_silently_limited_to_300(self):
        from pipeline import load_proxies
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            instance = self.setup_pipeline(Path(temp))
            nodes = [dict(NODE, name=f"candidate-{index}") for index in range(1500)]
            with instance, patch.object(instance, "collect", return_value=nodes), \
                    patch.object(instance, "check", return_value=[NODE]):
                report = instance.run_round()
                self.assertEqual(len(yaml.safe_load(instance.input_store.payload_path.read_bytes())["proxies"]), 1500)
            self.assertEqual(report["candidate_count"], 1500)
            self.assertEqual(report["public_count"], 1500)
            self.assertEqual(report["tested_count"], 1500)
            self.assertEqual(len(load_proxies(Path(report["candidates_file"]))), 1500)

    def test_overlapping_default_instances_cannot_share_candidate_files(self):
        from pipeline import RoundError
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = self.setup_pipeline(root)
            second = self.setup_pipeline(root)
            first.serve = second.serve = False
            with first:
                first.input_store.publish(PAYLOAD, run_id="first")
                original = first.input_store.payload_path.read_bytes()
                with self.assertRaisesRegex(RoundError, "already_running"):
                    with second:
                        pass
                self.assertEqual(first.input_store.payload_path.read_bytes(), original)
                self.assertEqual(first.input_store.status()["state"], "ready")
            with second:
                self.assertIsNotNone(second.input_feed)


if __name__ == "__main__":
    unittest.main()
