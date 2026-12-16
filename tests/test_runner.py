import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runner import (CandidateStore, InputFeedStore, LocalFeedServer, RunJournal,
                    prepare_subs_check_config, run_command)  # noqa: E402


class CandidateStoreTests(unittest.TestCase):
    def test_failed_run_cannot_serve_previous_subscription(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = CandidateStore(root)
            store.publish_success("old.yaml", b"proxies:\n- name: old\n")
            self.assertEqual(store.status()["state"], "ready")

            store.publish_failure("aggregator_failed")

            self.assertEqual(store.status()["state"], "failed")
            self.assertFalse(store.servable())
            self.assertEqual((root / "published" / "subscription.yaml").read_bytes(),
                             b"proxies:\n- name: old\n")

    def test_success_is_atomic_and_empty_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            store = CandidateStore(Path(temp))
            with self.assertRaises(ValueError):
                store.publish_success("empty.yaml", b"\n  \n")
            store.publish_success("ok.yaml", b"proxies:\n- name: ok\n")
            self.assertTrue(store.servable())
            self.assertEqual(store.status()["run_id"], "ok.yaml")


class LocalFeedServerTests(unittest.TestCase):
    def test_server_is_loopback_only_and_returns_current_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            store = CandidateStore(Path(temp))
            store.publish_success("run-1", b"proxies:\n- name: one\n")
            server = LocalFeedServer(store, port=0)
            server.start()
            try:
                self.assertEqual(server.address[0], "127.0.0.1")
                with urlopen(server.url("subscription.yaml"), timeout=2) as response:
                    self.assertEqual(response.read(), b"proxies:\n- name: one\n")
                store.publish_failure("new_run_failed")
                with self.assertRaises(HTTPError) as raised:
                    urlopen(server.url("subscription.yaml"), timeout=2)
                self.assertEqual(raised.exception.code, 503)
            finally:
                server.close()

    def test_candidate_feed_is_invalidated_when_collection_has_no_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            feed = InputFeedStore(Path(temp))
            feed.publish(b"proxies:\n- name: candidate\n")
            server = LocalFeedServer(feed, port=0)
            server.start()
            try:
                with urlopen(server.url(), timeout=2) as response:
                    self.assertIn(b"candidate", response.read())
                feed.invalidate("empty_collection")
                with self.assertRaises(HTTPError) as raised:
                    urlopen(server.url(), timeout=2)
                self.assertEqual(raised.exception.code, 503)
            finally:
                server.close()


class RunJournalTests(unittest.TestCase):
    def test_status_is_durable_and_json_safe(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = RunJournal(Path(temp))
            journal.write("running", run_id="r1", stage="collect")
            journal.write("failed", run_id="r1", stage="collect", error="no candidates")
            data = json.loads((Path(temp) / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(data["state"], "failed")
            self.assertEqual(data["error"], "no candidates")


class CommandTests(unittest.TestCase):
    def test_command_is_no_shell_and_timeout_is_reported(self):
        with self.assertRaises(TimeoutError):
            run_command([sys.executable, "-c", "import time; time.sleep(2)"],
                        cwd=Path.cwd(), timeout=0.05)

    def test_subs_check_config_uses_feed_url_and_absolute_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            template = root / "template.yaml"
            output = root / "final output"
            destination = root / "generated.yaml"
            template.write_text(
                'listen-port: "127.0.0.1:8199"\n'
                'output-dir: "runtime/final"\n'
                'sub-urls: []\n', encoding="utf-8")
            prepare_subs_check_config(template, destination, output,
                                      "http://127.0.0.1:43123/subscription.yaml",
                                      listen_port=43210)
            content = yaml.safe_load(destination.read_bytes())
            self.assertEqual(content["listen-port"], "127.0.0.1:43210")
            self.assertEqual(content["output-dir"], output.as_posix())
            self.assertEqual(content["sub-urls"], ["http://127.0.0.1:43123/subscription.yaml"])



if __name__ == "__main__":
    unittest.main()
