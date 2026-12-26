"""python -m hub all-on: turns every off-by-default feature on, leaves the ask-first ones alone unless named."""
import contextlib
import io
import unittest

from hub import __main__ as cli
from hub import config as cfg
from tests.helpers import make_config


class AllOnTest(unittest.TestCase):
    def setUp(self):
        config, root = make_config()
        self.path = root / "hub.json"
        cfg.save(config, self.path)

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--config", str(self.path), "all-on", *argv])
        return rc, out.getvalue()

    def test_turns_everything_on_except_ask_first(self):
        rc, out = self.run_cli()
        self.assertEqual(rc, 0)
        loaded = cfg.load(self.path)
        for key in cli.ALL_ON:
            self.assertIs(getattr(loaded, key), True, key)
        for key in cli.ASK_FIRST:
            self.assertIs(getattr(loaded, key), False, key)
        self.assertIn("Still off", out)
        self.assertIn("Restart the hub", out)

    def test_second_run_changes_nothing(self):
        self.run_cli()
        before = self.path.read_bytes()
        rc, out = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn("Nothing to change", out)
        self.assertEqual(self.path.read_bytes(), before)

    def test_also_turns_on_only_the_named_ones(self):
        rc, _ = self.run_cli("--also", "formfill_enabled,meetings_enabled")
        self.assertEqual(rc, 0)
        loaded = cfg.load(self.path)
        self.assertTrue(loaded.formfill_enabled and loaded.meetings_enabled)
        self.assertFalse(loaded.full_control or loaded.computeruse_enabled or loaded.gmail_company_ai_allowed)

    def test_also_refuses_other_names_and_changes_nothing(self):
        before = self.path.read_bytes()
        rc, out = self.run_cli("--also", "panic_active")
        self.assertEqual(rc, 1)
        self.assertIn("--also takes only", out)
        self.assertEqual(self.path.read_bytes(), before)

    def test_every_name_is_a_real_switch_that_starts_off(self):
        fresh = cfg.Config(token_hash="x", session_secret=b"0" * 32, roots={}, notes_dir="n", inbox_dir="i")
        for key in (*cli.ALL_ON, *cli.ASK_FIRST):
            self.assertIs(getattr(fresh, key), False, key)
        self.assertFalse(set(cli.ALL_ON) & set(cli.ASK_FIRST))


if __name__ == "__main__":
    unittest.main()
