import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from runner import RuntimeLock


class RuntimeLockTests(unittest.TestCase):
    def test_other_process_is_rejected_then_lock_is_released(self):
        script = '''import json, pathlib, sys
from runner import RuntimeLock
try:
    with RuntimeLock(pathlib.Path(sys.argv[1])):
        print(json.dumps({"locked": True}))
except BlockingIOError:
    print(json.dumps({"locked": False}))
    sys.exit(2)
'''
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "runtime.lock"

            def probe():
                return subprocess.run([sys.executable, "-c", script, str(path)],
                                      capture_output=True, text=True, timeout=10,
                                      cwd=Path(__file__).resolve().parents[1])

            with RuntimeLock(path):
                blocked = probe()
                self.assertEqual(blocked.returncode, 2, blocked.stderr)
                self.assertFalse(json.loads(blocked.stdout)["locked"])
            available = probe()
            self.assertEqual(available.returncode, 0, available.stderr)
            self.assertTrue(json.loads(available.stdout)["locked"])
