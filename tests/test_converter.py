import base64
import shutil
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

import yaml

from owned_process import OwnedProcess
from pipeline import load_proxies, prepare_converter_config


class ConverterContractTests(unittest.TestCase):
    def test_pinned_binary_converts_local_fixture_with_hardened_full_config(self):
        source = Path(__file__).resolve().parents[1] / "upstream/aggregator/source/subconverter"
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp) / "converter"
            shutil.copytree(source, stage, ignore=shutil.ignore_patterns("*.log", "__pycache__"))
            prepare_converter_config(stage / "pref.toml")
            config = tomllib.loads((stage / "pref.toml").read_text(encoding="utf8"))
            self.assertIn("node_pref", config)
            self.assertFalse(config["ruleset"]["enabled"])
            self.assertFalse(config["advanced"]["print_debug_info"])
            self.assertEqual(config["server"]["listen"], "127.0.0.1")
            fixture = {"proxies": [{"name": "fixture", "type": "ss", "server": "198.51.100.9",
                "port": 443, "cipher": "aes-128-gcm", "password": "fixture-only"}]}
            (stage / "fixture.yaml").write_text(yaml.safe_dump(fixture), encoding="utf8")
            (stage / "generate.ini").write_text(
                "[fixture]\npath=converted.yaml\nurl=fixture.yaml\nexpand=false\ntarget=clash\nlist=true\nemoji=false\nadd_emoji=false\n",
                encoding="utf8")
            with OwnedProcess([str(stage / "subconverter-windows-amd.exe"), "-g", "--artifact", "fixture"],
                              cwd=stage, log_path=Path(temp) / "converter.log") as child:
                self.assertEqual(child.process.wait(timeout=20), 0)
            output = yaml.safe_load((stage / "converted.yaml").read_bytes())
            self.assertEqual(len(output["proxies"]), 1)
            self.assertEqual(output["proxies"][0]["password"], "fixture-only")


    def test_special_protocol_credentials_and_transports_survive_two_real_conversions(self):
        source = Path(__file__).resolve().parents[1] / "upstream/aggregator/source/subconverter"
        reality_uuid = "12345678-ABCD-4ABC-8ABC-1234567890AB"
        ws_uuid = "ABCDEF12-3456-4ABC-8DEF-1234567890AB"
        public_key = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
        password, obfs_password = "MiXeD-Password_9", "ObFs_PaSs_7"
        uris = [
            f"vless://{reality_uuid}@198.51.100.10:443?security=reality&type=tcp"
            f"&sni=Reality.Example&fp=chrome&pbk={public_key}&sid=a1b2c3d4"
            "&flow=xtls-rprx-vision#Fixture-Reality",
            f"vless://{ws_uuid}@198.51.100.11:443?encryption=none&security=tls"
            "&type=ws&host=Ws.Example&path=%2FMiXeD%2FPath%3FEd%3D2048"
            "&sni=Ws.Example#Fixture-WS",
            f"hysteria2://{password}@198.51.100.12:443?sni=Hy2.Example"
            f"&insecure=1&obfs=salamander&obfs-password={obfs_password}#Fixture-Hysteria2",
        ]
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp) / "converter"
            shutil.copytree(source, stage, ignore=shutil.ignore_patterns("*.log", "__pycache__"))
            prepare_converter_config(stage / "pref.toml")
            encoded = base64.b64encode("\n".join(uris).encode()).decode()
            (stage / "fixture.txt").write_text(encoded, encoding="utf8")
            for conversion in (1, 2):
                with self.subTest(conversion=conversion):
                    input_name = "fixture.txt" if conversion == 1 else "aggregate-input.yaml"
                    output_name = f"converted-{conversion}.yaml"
                    (stage / "generate.ini").write_text(
                        f"[fixture]\npath={output_name}\nurl={input_name}\nexpand=false\n"
                        "target=clash\nlist=true\nemoji=false\nadd_emoji=false\n",
                        encoding="utf8")
                    with OwnedProcess(
                        [str(stage / "subconverter-windows-amd.exe"), "-g", "--artifact", "fixture"],
                        cwd=stage, log_path=Path(temp) / f"converter-{conversion}.log",
                    ) as child:
                        self.assertEqual(child.process.wait(timeout=20), 0)
                    nodes = load_proxies(stage / output_name)
                    self.assertEqual(len(nodes), 3)
                    by_name = {node["name"]: node for node in nodes}
                    self.assertEqual(set(by_name), {"Fixture-Reality", "Fixture-WS", "Fixture-Hysteria2"})
                    reality = by_name["Fixture-Reality"]
                    self.assertEqual(reality["type"], "vless")
                    self.assertEqual(reality["uuid"], reality_uuid)
                    self.assertEqual(reality["network"], "tcp")
                    self.assertIs(reality["tls"], True)
                    self.assertEqual(reality["flow"], "xtls-rprx-vision")
                    self.assertEqual(reality["reality-opts"], {
                        "public-key": public_key, "short-id": "a1b2c3d4"})
                    self.assertEqual(reality["servername"], "Reality.Example")
                    self.assertEqual(reality["client-fingerprint"], "chrome")
                    ws = by_name["Fixture-WS"]
                    self.assertEqual(ws["type"], "vless")
                    self.assertEqual(ws["uuid"], ws_uuid)
                    self.assertEqual(ws["network"], "ws")
                    self.assertIs(ws["tls"], True)
                    self.assertEqual(ws["servername"], "Ws.Example")
                    self.assertEqual(ws["ws-opts"], {
                        "path": "/MiXeD/Path?Ed=2048", "headers": {"Host": "Ws.Example"}})
                    hysteria = by_name["Fixture-Hysteria2"]
                    self.assertEqual(hysteria["type"], "hysteria2")
                    self.assertEqual(hysteria["password"], password)
                    self.assertEqual(hysteria["obfs"], "salamander")
                    self.assertEqual(hysteria["obfs-password"], obfs_password)
                    self.assertEqual(hysteria["sni"], "Hy2.Example")
                    self.assertIs(hysteria["skip-cert-verify"], True)
                    # The aggregator parses and serializes the first output
                    # before passing the merged YAML to the converter again.
                    if conversion == 1:
                        (stage / "aggregate-input.yaml").write_text(
                            yaml.safe_dump({"proxies": nodes}, allow_unicode=True), encoding="utf8")

if __name__ == "__main__":
    unittest.main()
