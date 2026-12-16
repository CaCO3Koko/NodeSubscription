"""The normal command must finish without a subscription service."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import run


class CommandLifecycleTests(unittest.TestCase):
    def invoke(self, result, *arguments):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text("{}", encoding="utf8")
            instance = MagicMock()
            instance.url = "http://127.0.0.1:12345/subscription.yaml"
            if isinstance(result, BaseException):
                instance.run_round.side_effect = result
            elif isinstance(result, list):
                instance.run_round.side_effect = result
            else:
                instance.run_round.return_value = result
            instance.__enter__.return_value = instance
            with patch("run.Pipeline", return_value=instance) as factory, \
                    patch("run.signal.signal"), patch("run.threading.Event") as event, \
                    patch.object(sys, "argv", ["run.py", "--config", str(config), *arguments]), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                event.return_value.is_set.side_effect = [False, False, True]
                code = run.main()
            return code, instance, factory, event, output.getvalue()

    def test_default_runs_one_round_closes_context_and_never_waits(self):
        code, instance, factory, event, output = self.invoke(
            {"state": "ready", "verified_file": "fixture/verified.yaml"})
        self.assertEqual(code, 0)
        instance.run_round.assert_called_once_with()
        instance.__exit__.assert_called_once()
        self.assertFalse(factory.call_args.kwargs["serve"])
        event.return_value.wait.assert_not_called()
        self.assertIn("verified.yaml", output)
        self.assertNotIn("subscription_url", output)

    def test_failed_round_returns_nonzero_and_closes_context(self):
        code, instance, _, event, output = self.invoke({"state": "failed", "error": "no_nodes"})
        self.assertEqual(code, 1)
        instance.__exit__.assert_called_once()
        event.return_value.wait.assert_not_called()
        self.assertEqual(json.loads(output.splitlines()[-1])["state"], "failed")

    def test_cancel_returns_130_and_closes_context(self):
        code, instance, _, _, output = self.invoke(KeyboardInterrupt())
        self.assertEqual(code, 130)
        instance.__exit__.assert_called_once()
        self.assertIn("cancelled", output)

    def test_once_is_an_explicit_alias_for_normal_completion(self):
        code, instance, _, event, _ = self.invoke({"state": "ready"}, "--once")
        self.assertEqual(code, 0)
        instance.run_round.assert_called_once_with()
        event.return_value.wait.assert_not_called()

    def test_optional_service_retries_a_failed_round(self):
        code, instance, _, _, output = self.invoke(
            [{"state": "failed"}, {"state": "ready"}],
            "--serve", "--rounds", "2", "--interval", "0")
        self.assertEqual(code, 0)
        self.assertEqual(instance.run_round.call_count, 2)
        self.assertIn('"subscription_url"', output)
