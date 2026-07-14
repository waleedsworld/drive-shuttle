import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from upload_to_drive import UploadCheckpoint


def make_checkpoint(tmpdir):
    return UploadCheckpoint(str(Path(tmpdir) / "upload_checkpoint.pkl"))


class MarkUploadedTests(unittest.TestCase):
    def test_mark_uploaded_updates_totals(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            self.assertFalse(cp.is_uploaded("/data/a.bin"))
            cp.mark_uploaded("/data/a.bin", 1000)
            cp.mark_uploaded("/data/b.bin", 500)
            self.assertTrue(cp.is_uploaded("/data/a.bin"))
            self.assertEqual(cp.state["processed_files"], 2)
            self.assertEqual(cp.state["uploaded_size"], 1500)
            self.assertEqual(cp.state["file_sizes"]["/data/a.bin"], 1000)


class FolderIdTests(unittest.TestCase):
    def test_folder_id_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            self.assertIsNone(cp.get_folder_id("photos"))
            cp.set_folder_id("photos", "drive-folder-42")
            self.assertEqual(cp.get_folder_id("photos"), "drive-folder-42")


class IntegrityTests(unittest.TestCase):
    def test_first_sight_records_size(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            target = Path(tmpdir) / "payload.bin"
            target.write_bytes(b"x" * 128)
            ok, err = cp.verify_file_integrity(str(target))
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(cp.state["file_sizes"][str(target)], 128)

    def test_size_mismatch_detected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            target = Path(tmpdir) / "payload.bin"
            target.write_bytes(b"x" * 128)
            cp.verify_file_integrity(str(target))
            # Simulate corruption / truncation between runs.
            target.write_bytes(b"x" * 64)
            ok, err = cp.verify_file_integrity(str(target))
            self.assertFalse(ok)
            self.assertIn("mismatch", err.lower())

    def test_missing_file_is_not_accessible(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cp = make_checkpoint(tmpdir)
            ok, err = cp.verify_file_integrity(str(Path(tmpdir) / "nope.bin"))
            self.assertFalse(ok)
            self.assertIn("not accessible", err.lower())


class PersistenceTests(unittest.TestCase):
    def test_state_reloads_from_disk(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = str(Path(tmpdir) / "upload_checkpoint.pkl")
            cp = UploadCheckpoint(path)
            cp.mark_uploaded("/data/a.bin", 10)
            cp.set_folder_id("root", "abc")

            with redirect_stdout(StringIO()):
                reloaded = UploadCheckpoint(path)

            self.assertTrue(reloaded.is_uploaded("/data/a.bin"))
            self.assertEqual(reloaded.get_folder_id("root"), "abc")

    def test_reset_clears_state_and_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "upload_checkpoint.pkl"
            cp = UploadCheckpoint(str(path))
            cp.mark_uploaded("/data/a.bin", 10)
            self.assertTrue(path.exists())
            cp.reset()
            self.assertFalse(path.exists())
            self.assertEqual(cp.state["processed_files"], 0)
            self.assertFalse(cp.is_uploaded("/data/a.bin"))


if __name__ == "__main__":
    unittest.main()
