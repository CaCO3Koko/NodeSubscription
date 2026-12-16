import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from pipeline import Pipeline, RoundError, stage_mihomo_probe


class MihomoProbeTests(unittest.TestCase):
    def test_special_collection_reads_lock_and_stages_only_a_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "upstream" / "fixture"
            (source / "subscribe").mkdir(parents=True)
            (source / "subconverter").mkdir()
            template = Path(__file__).resolve().parents[1] / "upstream/aggregator/source/subconverter/pref.toml"
            (source / "subconverter/pref.toml").write_bytes(template.read_bytes())
            (source / "subscribe/process.py").write_text('''import os, pathlib, sys
assert "--special-protocols" in sys.argv
assert "--no-special-protocols" not in sys.argv
assert "--skip-alive-check" in sys.argv
assert pathlib.Path("clash/clash-windows-amd.exe").read_bytes() == b"probe-fixture"
out = pathlib.Path(os.environ["LOCAL_BASEDIR"])
(out / "candidate.yaml").write_text("proxies: [{name: fixture, type: vless, server: 1.1.1.1, port: 443}]", encoding="utf8")
''', encoding="utf8")
            probe = root / "upstream/probe.exe"
            probe.write_bytes(b"probe-fixture")
            (root / "upstream.lock.json").write_text(json.dumps({"mihomo_probe": {
                "path": "upstream/probe.exe", "sha256": hashlib.sha256(probe.read_bytes()).hexdigest()
            }}), encoding="utf-8-sig")
            run = root / "run"
            run.mkdir()
            instance = Pipeline(root, {"aggregator": {
                "source_dir": "upstream/fixture", "config": "unused.json", "special_protocols": True,
                "timeout_seconds": 5,
            }})
            self.assertEqual(instance.collect(run)[0]["type"], "vless")

    def test_only_hash_matching_project_copy_is_staged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "upstream" / "probe.exe"
            source.parent.mkdir()
            source.write_bytes(b"fixture-probe-only")
            destination = root / "clash"
            destination.mkdir()
            lock = {"mihomo_probe": {"path": "upstream/probe.exe",
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}
            stage_mihomo_probe(root, destination, lock)
            self.assertEqual((destination / "clash-windows-amd.exe").read_bytes(), source.read_bytes())
            source.write_bytes(b"modified-fixture")
            with self.assertRaisesRegex(RoundError, "hash_mismatch"):
                stage_mihomo_probe(root, destination, lock)

    def test_probe_must_be_inside_the_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(RoundError, "invalid_mihomo_probe_path"):
                stage_mihomo_probe(root, root, {"mihomo_probe": {
                    "path": "../external.exe", "sha256": "0" * 64}})
