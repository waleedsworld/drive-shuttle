import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from download_from_drive import (
    DownloadCheckpoint,
    STATE_CORRUPT,
    STATE_DOWNLOADING,
    STATE_EXPORTED,
    STATE_FAILED,
    STATE_PENDING,
    STATE_SKIPPED,
    STATE_VERIFIED,
    STATE_VERIFYING,
)


def make_checkpoint(tmpdir):
    return DownloadCheckpoint(str(Path(tmpdir) / "checkpoint.pkl"))


class GetStateTests(unittest.TestCase):
    def test_unknown_file_is_pending(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            self.assertEqual(cp.get_state("missing"), STATE_PENDING)

    def test_is_done_reflects_terminal_states(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_VERIFIED)
            cp.set_state("b", STATE_EXPORTED)
            cp.set_state("c", STATE_SKIPPED)
            cp.set_state("d", STATE_FAILED)
            self.assertTrue(cp.is_done("a"))
            self.assertTrue(cp.is_done("b"))
            self.assertTrue(cp.is_done("c"))
            self.assertFalse(cp.is_done("d"))
            self.assertFalse(cp.is_done("unknown"))


class CounterTransitionTests(unittest.TestCase):
    def test_counters_bump_on_entry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_VERIFIED)
            cp.set_state("b", STATE_CORRUPT)
            cp.set_state("c", STATE_FAILED)
            self.assertEqual(cp.state["verified_count"], 1)
            self.assertEqual(cp.state["corrupt_count"], 1)
            self.assertEqual(cp.state["failed_count"], 1)

    def test_counter_moves_when_state_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_FAILED)
            self.assertEqual(cp.state["failed_count"], 1)
            cp.set_state("a", STATE_VERIFIED)
            self.assertEqual(cp.state["failed_count"], 0)
            self.assertEqual(cp.state["verified_count"], 1)

    def test_counters_never_go_negative(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            # Directly enter and leave repeatedly; count must stay bounded at 0.
            cp.set_state("a", STATE_VERIFIED)
            cp.set_state("a", STATE_PENDING)
            cp.set_state("a", STATE_PENDING)
            self.assertEqual(cp.state["verified_count"], 0)


class VerifiedSizeTrackingTests(unittest.TestCase):
    def test_verified_size_accumulates_and_releases(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_VERIFIED, size=1000)
            cp.set_state("b", STATE_VERIFIED, size=500)
            self.assertEqual(cp.state["verified_size"], 1500)
            # Demoting a verified file releases its recorded size.
            cp.set_state("a", STATE_CORRUPT)
            self.assertEqual(cp.state["verified_size"], 500)

    def test_reverify_does_not_double_count_size(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_VERIFIED, size=1000)
            cp.set_state("a", STATE_VERIFIED, size=1000)
            self.assertEqual(cp.state["verified_size"], 1000)
            self.assertEqual(cp.state["verified_count"], 1)


class ResetInProgressTests(unittest.TestCase):
    def test_in_flight_states_revert_to_pending(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            cp.set_state("a", STATE_DOWNLOADING)
            cp.set_state("b", STATE_VERIFYING)
            cp.set_state("c", STATE_VERIFIED)
            cp.reset_in_progress()
            self.assertEqual(cp.get_state("a"), STATE_PENDING)
            self.assertEqual(cp.get_state("b"), STATE_PENDING)
            # Terminal states are left untouched.
            self.assertEqual(cp.get_state("c"), STATE_VERIFIED)


class PersistenceTests(unittest.TestCase):
    def test_state_survives_reload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "checkpoint.pkl")
            cp = DownloadCheckpoint(path)
            cp.set_state("a", STATE_VERIFIED, size=42)

            with redirect_stdout(StringIO()):
                reloaded = DownloadCheckpoint(path)

            self.assertEqual(reloaded.get_state("a"), STATE_VERIFIED)
            self.assertEqual(reloaded.state["verified_count"], 1)

    def test_reset_removes_checkpoint_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "checkpoint.pkl"
            cp = DownloadCheckpoint(str(path))
            cp.set_state("a", STATE_VERIFIED)
            self.assertTrue(path.exists())
            cp.reset()
            self.assertFalse(path.exists())
            self.assertEqual(cp.state["verified_count"], 0)


if __name__ == "__main__":
    unittest.main()
