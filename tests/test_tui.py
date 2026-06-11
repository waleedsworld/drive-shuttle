import unittest
from unittest import mock

import drive_shuttle_tui as tui
from drive_shuttle_cli import build_parser, doctor_checks


class DoctorChecksTests(unittest.TestCase):
    def test_doctor_checks_shape(self):
        checks = doctor_checks()
        self.assertTrue(checks)
        for entry in checks:
            self.assertEqual(len(entry), 3)
            label, ok, detail = entry
            self.assertIsInstance(label, str)
            self.assertIsInstance(ok, bool)
            self.assertIsInstance(detail, str)
        labels = {label for label, _, _ in checks}
        self.assertIn("Python", labels)
        self.assertIn("OAuth client file", labels)


class CliWiringTests(unittest.TestCase):
    def test_tui_subcommand_registered(self):
        parser = build_parser()
        args = parser.parse_args(["tui"])
        self.assertTrue(callable(args.func))


class TuiDispatchTests(unittest.TestCase):
    def test_quit_returns_false(self):
        for choice in ("q", "quit", "exit"):
            self.assertFalse(tui._dispatch(None, choice))

    def test_doctor_choice_renders_and_continues(self):
        with mock.patch.object(tui, "_render_doctor") as render, mock.patch.object(tui, "_console", return_value=None):
            self.assertTrue(tui._dispatch(None, "1"))
            render.assert_called_once()

    def test_menu_keys_are_unique(self):
        keys = [key for key, _, _ in tui.MENU]
        self.assertEqual(len(keys), len(set(keys)))

    def test_run_quits_immediately_on_q(self):
        with mock.patch.object(tui, "_RICH", False), \
                mock.patch.object(tui, "_console", return_value=None), \
                mock.patch.object(tui, "_render_header"), \
                mock.patch.object(tui, "_render_menu"), \
                mock.patch.object(tui, "_notify"), \
                mock.patch("os.system"), \
                mock.patch.object(tui, "_prompt", return_value="q"):
            self.assertEqual(tui.run(), 0)


if __name__ == "__main__":
    unittest.main()
