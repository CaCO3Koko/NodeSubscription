from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


class OwnedProcessTests(unittest.TestCase):
    def test_cleanup_stops_owned_grandchild_and_leaves_unrelated_process(self):
        from owned_process import OwnedProcess
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pulse = root / "pulse.txt"
            worker = root / "worker.py"
            worker.write_text('import pathlib,sys,time\np=pathlib.Path(sys.argv[1])\nwhile True:\n p.write_text(str(time.time()))\n time.sleep(.05)\n', encoding="utf8")
            command = [sys.executable, '-c', 'import subprocess,sys,time; subprocess.Popen([sys.executable,sys.argv[1],sys.argv[2]]); time.sleep(30)', str(worker), str(pulse)]
            unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            try:
                with OwnedProcess(command, cwd=root, log_path=root / "private.log"):
                    deadline = time.monotonic() + 4
                    while not pulse.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue(pulse.exists())
                time.sleep(.1)
                before = pulse.read_text()
                time.sleep(.2)
                self.assertEqual(pulse.read_text(), before)
                self.assertIsNone(unrelated.poll())
            finally:
                unrelated.terminate()
                unrelated.wait(timeout=3)


if __name__ == '__main__':
    unittest.main()
