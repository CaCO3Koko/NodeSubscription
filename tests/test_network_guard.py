import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch


class UpstreamGuardTests(unittest.TestCase):
    def guard(self):
        path = Path(__file__).resolve().parents[1] / "network_guard.py"
        spec = importlib.util.spec_from_file_location("network_guard", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_only_public_https_github_requests_are_accepted(self):
        guard = self.guard()
        with patch.object(guard.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("140.82.112.4", 443))]):
            guard.validate_url("https://raw.githubusercontent.com/owner/repo/main/list.yaml")
            for value in ("http://raw.githubusercontent.com/a", "https://raw.githubusercontent.com.evil.invalid/a", "file:///private", "https://user:pass@github.com/a", "https://github.com:444/a", "http://127.0.0.1/private"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    guard.validate_url(value)
        with patch.object(guard.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(ValueError):
                guard.validate_url("https://github.com/a")

    def test_external_header_expressions_are_never_executed(self):
        guard = self.guard()
        self.assertEqual(guard.header_number(" 1234 "), 1234)
        for value in ("__import__('os').system('echo bad')", "1+1", "-9", "NaN"):
            with self.assertRaises(ValueError):
                guard.header_number(value)

    def test_upstream_read_none_fetches_body_within_limit(self):
        guard = self.guard()
        stream = guard.BoundedResponse(io.BytesIO(b"fixture body"), limit=20)
        self.assertEqual(stream.read(None), b"fixture body")

    def test_gzip_output_is_bounded_after_decompression(self):
        import gzip
        guard = self.guard()
        compressed = gzip.compress(b"x" * 5000)
        self.assertLess(len(compressed), 100)
        with self.assertRaises(ValueError):
            guard.bounded_gzip_decompress(compressed, limit=100)
        self.assertEqual(guard.bounded_gzip_decompress(gzip.compress(b"fixture"), limit=100), b"fixture")

    def test_reads_are_bounded_including_incremental_reads(self):
        guard = self.guard()
        stream = guard.BoundedResponse(io.BytesIO(b"123456789"), limit=5)
        self.assertEqual(stream.read(3), b"123")
        with self.assertRaises(ValueError):
            stream.read(3)


if __name__ == '__main__':
    unittest.main()
