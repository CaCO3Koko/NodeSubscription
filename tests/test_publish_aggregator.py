import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import publish_aggregator as pub


class Response(io.BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()


class PublishConfigTests(unittest.TestCase):
    def run_main(self, args, env_backend=None):
        env = {k: v for k, v in os.environ.items() if k != "NODE_SUBSCRIPTION_BACKEND_URL"}
        if env_backend is not None:
            env["NODE_SUBSCRIPTION_BACKEND_URL"] = env_backend
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["publish_aggregator.py"] + args), contextlib.redirect_stdout(out):
            code = pub.main()
        return code, out.getvalue()

    def test_missing_backend_fails_without_network(self):
        with mock.patch.object(pub, "opener", side_effect=AssertionError("network attempted")):
            code, out = self.run_main([])
        self.assertEqual(code, 2)
        self.assertIn("backend URL is missing or not HTTPS", out)

    def test_plain_http_and_capability_are_not_echoed(self):
        token = "fake-capability-must-not-appear"
        with mock.patch.object(pub, "opener", side_effect=AssertionError("network attempted")):
            code, out = self.run_main([], "http://127.0.0.1:9/" + token)
        self.assertEqual(code, 2)
        self.assertNotIn(token, out)

    def test_patch_then_readback_without_logging_backend(self):
        token = "fake-capability-must-not-appear"
        content = "proxies:\n  - name: example\n    type: http\n    server: 127.0.0.1\n    port: 1\n"
        requests = []
        class Opener:
            def open(self, req, timeout):
                requests.append((req.get_method(), req.full_url))
                if req.get_method() == "PATCH":
                    body = json.loads(req.data.decode("utf-8"))
                    self.assert_payload(body, content)
                    return Response(json.dumps({"status": "success"}).encode())
                return Response(json.dumps({"data": {"content": content}}).encode())
            @staticmethod
            def assert_payload(body, expected):
                assert body["content"] == expected and body["noCache"] is True
        backend = "https://example.invalid/" + token
        with tempfile.TemporaryDirectory() as td:
            verified = Path(td) / "verified.yaml"
            verified.write_text(content, encoding="utf-8")
            with mock.patch.object(pub, "opener", return_value=Opener()):
                code, out = self.run_main(["--backend", backend, "--verified", str(verified)])
        self.assertEqual(code, 0)
        self.assertIn("publish OK -> Aggregator", out)
        self.assertNotIn(token, out)
        self.assertEqual([m for m, _ in requests], ["PATCH", "GET"])
        self.assertTrue(all(token + "/api/sub/Aggregator" in url for _, url in requests))

    def test_empty_payload_never_contacts_backend(self):
        with tempfile.TemporaryDirectory() as td:
            verified = Path(td) / "verified.yaml"
            verified.write_text("proxies: []\n", encoding="utf-8")
            with mock.patch.object(pub, "opener", side_effect=AssertionError("network attempted")):
                code, out = self.run_main(["--backend", "https://example.invalid/fake", "--verified", str(verified)])
        self.assertEqual(code, 2)
        self.assertIn("no proxies", out)

    def test_readback_retries_stale_copy_until_update_is_visible(self):
        token = "fake-capability-must-not-appear"
        content = "proxies:\n  - name: fresh\n    type: http\n    server: 127.0.0.1\n    port: 1\n"
        stale = "proxies:\n  - name: stale\n    type: http\n    server: 127.0.0.1\n    port: 1\n"
        class Opener:
            reads = 0
            def open(self, req, timeout):
                if req.get_method() == "PATCH":
                    return Response(json.dumps({"status": "success"}).encode())
                self.reads += 1
                return Response(json.dumps({"data": {"content": stale if self.reads < 3 else content}}).encode())
        backend = "https://example.invalid/" + token
        with tempfile.TemporaryDirectory() as td:
            verified = Path(td) / "verified.yaml"
            verified.write_text(content, encoding="utf-8")
            op = Opener()
            with mock.patch.object(pub, "opener", return_value=op), mock.patch.object(pub.time, "sleep") as sleep:
                code, out = self.run_main(["--backend", backend, "--verified", str(verified)])
        self.assertEqual(code, 0)
        self.assertIn("publish OK -> Aggregator", out)
        self.assertEqual(op.reads, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertNotIn(token, out)

    def test_readback_eventual_consistency_wait_is_bounded(self):
        token = "fake-capability-must-not-appear"
        stale = "proxies:\n  - name: stale\n    type: http\n    server: 127.0.0.1\n    port: 1\n"
        class Opener:
            reads = 0
            def open(self, req, timeout):
                if req.get_method() == "PATCH":
                    return Response(json.dumps({"status": "success"}).encode())
                self.reads += 1
                return Response(json.dumps({"data": {"content": stale}}).encode())
        backend = "https://example.invalid/" + token
        with tempfile.TemporaryDirectory() as td:
            verified = Path(td) / "verified.yaml"
            verified.write_text(stale.replace("stale", "fresh"), encoding="utf-8")
            op = Opener()
            with mock.patch.object(pub, "opener", return_value=op), mock.patch.object(pub, "READBACK_ATTEMPTS", 3), mock.patch.object(pub.time, "sleep") as sleep:
                code, out = self.run_main(["--backend", backend, "--verified", str(verified)])
        self.assertEqual(code, 2)
        self.assertIn("FAILED: VERIFY FAILED content differs", out)
        self.assertEqual(op.reads, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertNotIn(token, out)


if __name__ == "__main__":
    unittest.main()
