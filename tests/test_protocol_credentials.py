import base64
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import yaml

from owned_process import OwnedProcess
from pipeline import prepare_converter_config
from protocol_credentials import wrap_decode


class HysteriaCredentialTests(unittest.TestCase):
    def node(self, password="MiXeD%2BPass", **values):
        return {"name": "fixture", "type": "hysteria2", "server": "198.51.100.9",
                "port": 443, "password": password, "auth": password, **values}

    def uri(self, password="MiXeD%2BPass", scheme="hysteria2", name="fixture"):
        return f"{scheme}://{password}@198.51.100.9:443?sni=Fixture.Example#{name}"

    def convert(self, text, nodes):
        def original(source, *args, **kwargs):
            self.assertEqual(source, text)
            return copy.deepcopy(nodes)
        return wrap_decode(original)(text, program="unused-fixture")

    def test_encoded_auth_decodes_once_with_case_and_plus_preserved(self):
        for scheme in ("hysteria2", "hy2"):
            for raw, expected in (("MiXeD%2BPass", "MiXeD+Pass"),
                                  ("MiXeD+Pass", "MiXeD+Pass"),
                                  ("MiXeD%252BPass", "MiXeD%2BPass"),
                                  ("User%3APaSs%40Host", "User:PaSs@Host")):
                with self.subTest(scheme=scheme, raw=raw):
                    node = self.convert(self.uri(raw, scheme), [self.node(raw)])[0]
                    self.assertEqual(node["password"], expected)
                    self.assertEqual(node["auth"], expected)

    def test_base64_uri_has_original_evidence(self):
        text = base64.b64encode(self.uri().encode()).decode()
        self.assertEqual(self.convert(text, [self.node()])[0]["password"], "MiXeD+Pass")

    def test_yaml_json_and_base64_yaml_literal_percent_are_unchanged(self):
        node = self.node()
        document = yaml.safe_dump({"proxies": [node]})
        for text in (document, json.dumps({"proxies": [node]}),
                     base64.b64encode(document.encode()).decode()):
            with self.subTest(format=text[:15]):
                self.assertEqual(self.convert(text, [node]), [node])

    def test_other_protocol_or_nonmatching_password_is_unchanged(self):
        for node in (self.node(type="ss", cipher="aes-128-gcm"),
                     self.node(password="Already+Decoded", auth="Already+Decoded"),
                     self.node(server="198.51.100.10"), self.node(port=8443)):
            with self.subTest(node=node):
                self.assertEqual(self.convert(self.uri(), [node]), [node])
        self.assertEqual(self.convert(self.uri(scheme="trojan"), [self.node()]), [self.node()])

    def test_ambiguous_source_or_output_is_unchanged(self):
        duplicated_source = self.uri() + "\n" + self.uri(name="another-name")
        self.assertEqual(self.convert(duplicated_source, [self.node()]), [self.node()])
        nodes = [self.node(), self.node(name="another-name")]
        self.assertEqual(self.convert(self.uri(), nodes), nodes)

    def test_mixed_document_and_invalid_encoding_are_not_inferred(self):
        for text in ("proxies:\n" + self.uri(), self.uri("MiXeD%FFPass")):
            node = self.node("MiXeD%FFPass") if "%FF" in text else self.node()
            self.assertEqual(self.convert(text, [node]), [node])

    def test_wrapper_install_is_idempotent(self):
        nodes = [self.node("MiXeD%252BPass"), self.node(name="other-name")]
        text = self.uri("MiXeD%252BPass") + "\n" + self.uri(name="other-name")
        def original(source):
            return copy.deepcopy(nodes)
        once = wrap_decode(original)
        twice = wrap_decode(once)
        self.assertIs(once, twice)
        self.assertEqual([item["password"] for item in twice(text)], ["MiXeD%2BPass", "MiXeD+Pass"])

    def test_fixed_converter_auth_and_merged_yaml_decode_only_once(self):
        root = Path(__file__).resolve().parents[1]
        source = root / "upstream/aggregator/source/subconverter"
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            stage = work / "subconverter"
            shutil.copytree(source, stage, ignore=shutil.ignore_patterns("*.log", "__pycache__"))
            prepare_converter_config(stage / "pref.toml")
            script = work / "verify.py"
            script.write_text('''import base64, json, pathlib, sys, yaml
from owned_process import OwnedProcess
from protocol_credentials import install
import airport, subconverter
work = pathlib.Path(sys.argv[1])
airport.PATH = subconverter.PATH = str(work)
index = 0
def owned_convert(binname, artifact=""):
    global index
    index += 1
    with OwnedProcess([str(work / "subconverter" / binname), "-g", "--artifact", artifact], cwd=work / "subconverter", log_path=work / f"convert-{index}.private.log") as child:
        return child.process.wait(timeout=20) == 0
subconverter.convert = owned_convert
install()
first_hook = airport.AirPort.decode
install()
assert airport.AirPort.decode is first_hook
for index_case, (raw, expected, alias) in enumerate((("MiXeD%2BPass", "MiXeD+Pass", False), ("MiXeD%252BPass", "MiXeD%2BPass", True))):
    scheme = "hy2" if alias else "hysteria2"
    uri = f"{scheme}://{raw}@198.51.100.9:443?sni=Fixture.Example#fixture"
    text = base64.b64encode(uri.encode()).decode() if alias else uri
    nodes = airport.AirPort.decode(text, "subconverter-windows-amd.exe", artifact=f"source-{index_case}", special=True, do_verify=False)
    assert len(nodes) == 1
    assert nodes[0]["password"] == expected
    merged = yaml.safe_dump({"proxies": nodes})
    again = airport.AirPort.decode(merged, "subconverter-windows-amd.exe", artifact=f"merged-{index_case}", special=True, do_verify=False)
    assert len(again) == 1
    assert again[0]["password"] == expected
(work / "result.json").write_text(json.dumps({"state": "passed", "cases": 2, "real_conversions": index}), encoding="utf8")
''', encoding="utf8")
            environment = os.environ.copy()
            environment["PYTHONPATH"] = os.pathsep.join([
                str(root), str(root / "upstream/aggregator/source/subscribe")])
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            with OwnedProcess([sys.executable, "-B", str(script), str(work)], cwd=work,
                              log_path=work / "harness.private.log", env=environment) as child:
                self.assertEqual(child.process.wait(timeout=30), 0)
            result = json.loads((work / "result.json").read_text(encoding="utf8"))
            self.assertEqual(result, {"state": "passed", "cases": 2, "real_conversions": 4})


if __name__ == "__main__":
    unittest.main()