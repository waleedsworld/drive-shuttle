import json
import os
import pickle
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import drive_shuttle_cli
from drive_shuttle_config import __version__, config_path, resolve_client_file
from download_from_drive import DownloadCheckpoint, GoogleDriveDownloader
from download_web import load_persisted_stats
from upload_to_drive import GoogleDriveUploader


@contextmanager
def temporary_cwd(path: str):
    old_cwd = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old_cwd)


class DownloadCheckpointScopeTests(unittest.TestCase):
    def test_bind_scope_resets_checkpoint_when_scope_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_file = Path(tmpdir) / "checkpoint.pkl"
            checkpoint = DownloadCheckpoint(str(checkpoint_file))
            checkpoint.state["files"] = {"file-1": {"state": "verified", "size": 123}}
            checkpoint.state["verified_count"] = 1
            checkpoint.state["requested_source_id"] = "root"
            checkpoint.state["destination_path"] = str(Path(tmpdir) / "old-destination")
            checkpoint.save()

            with redirect_stdout(StringIO()):
                checkpoint.bind_scope("folder-123", Path(tmpdir) / "new-destination")

            self.assertEqual(checkpoint.state["files"], {})
            self.assertEqual(checkpoint.state["verified_count"], 0)
            self.assertEqual(checkpoint.state["requested_source_id"], "folder-123")
            self.assertEqual(
                checkpoint.state["destination_path"],
                str((Path(tmpdir) / "new-destination").resolve()),
            )

    def test_bind_scope_resets_legacy_checkpoint_without_scope_metadata(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_file = Path(tmpdir) / "checkpoint.pkl"
            checkpoint = DownloadCheckpoint(str(checkpoint_file))
            checkpoint.state["files"] = {"file-1": {"state": "verified"}}
            checkpoint.state["verified_count"] = 1
            checkpoint.save()

            with redirect_stdout(StringIO()):
                checkpoint.bind_scope("root", Path(tmpdir) / "destination")

            self.assertEqual(checkpoint.state["files"], {})
            self.assertEqual(checkpoint.state["verified_count"], 0)


class DownloadNameSafetyTests(unittest.TestCase):
    def test_case_colliding_names_are_made_unique(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            downloader = GoogleDriveDownloader(destination_path=tmpdir, source_folder_id="folder-123")
            used_names = set()

            first = downloader._make_unique_child_name("Case.txt", "idAAAA111", used_names)
            second = downloader._make_unique_child_name("case.txt", "idBBBB222", used_names)

            self.assertEqual(first, "Case.txt")
            self.assertTrue(second.startswith("case__idBBBB22"))
            self.assertNotEqual(first.casefold(), second.casefold())


class PersistedStatsScopeTests(unittest.TestCase):
    def test_load_persisted_stats_ignores_mismatched_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            with open(".download_checkpoint.pkl", "wb") as f:
                pickle.dump(
                    {
                        "files": {"file-1": {"state": "verified"}},
                        "verified_count": 99,
                        "verified_size": 12345,
                        "requested_source_id": "other-folder",
                        "destination_path": str(Path(tmpdir) / "somewhere-else"),
                    },
                    f,
                )

            stats = load_persisted_stats(str(Path(tmpdir) / "backup"), "folder-123")

            self.assertEqual(stats["verified"], 0)
            self.assertEqual(stats["verified_size"], 0)


class ConfigPathTests(unittest.TestCase):
    def test_config_path_uses_config_dir_when_set(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {"DRIVE_SHUTTLE_CONFIG_DIR": tmpdir}, clear=False):
                path = Path(config_path("token_download.pickle"))
                self.assertEqual(path, Path(tmpdir) / "token_download.pickle")

    def test_resolve_client_file_prefers_local_client_json(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            local_client = Path(tmpdir) / "client.json"
            local_client.write_text("{}", encoding="utf-8")
            with tempfile.TemporaryDirectory() as config_tmpdir:
                with mock.patch.dict(os.environ, {"DRIVE_SHUTTLE_CONFIG_DIR": config_tmpdir}, clear=False):
                    self.assertEqual(Path(resolve_client_file()).resolve(), local_client.resolve())


class UploadConfigurationTests(unittest.TestCase):
    def test_uploader_stores_configurable_root_folder_name(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            uploader = GoogleDriveUploader(tmpdir, root_folder_name="My Backup Root")
            self.assertEqual(uploader.root_folder_name, "My Backup Root")
            self.assertIsNone(uploader.destination_folder_id)


class DoctorDiagnosticsTests(unittest.TestCase):
    def test_json_output_is_parseable_and_reports_unhealthy_without_client(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            with mock.patch.dict(os.environ, {"DRIVE_SHUTTLE_CONFIG_DIR": tmpdir}, clear=False):
                buffer = StringIO()
                with redirect_stdout(buffer):
                    exit_code = drive_shuttle_cli._print_doctor(as_json=True)

            payload = json.loads(buffer.getvalue())
            self.assertEqual(exit_code, 0)
            self.assertFalse(payload["healthy"])
            self.assertEqual(payload["version"], __version__)
            keys = {check["key"] for check in payload["checks"]}
            self.assertIn("oauth_client", keys)
            self.assertTrue(payload["next_steps"])

    def test_strict_exits_nonzero_when_required_check_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            with mock.patch.dict(os.environ, {"DRIVE_SHUTTLE_CONFIG_DIR": tmpdir}, clear=False):
                with redirect_stdout(StringIO()):
                    exit_code = drive_shuttle_cli._print_doctor(strict=True)
            self.assertEqual(exit_code, 1)

    def test_strict_passes_when_oauth_client_present(self):
        with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
            (Path(tmpdir) / "client.json").write_text("{}", encoding="utf-8")
            with mock.patch.dict(os.environ, {"DRIVE_SHUTTLE_CONFIG_DIR": tmpdir}, clear=False):
                with redirect_stdout(StringIO()):
                    exit_code = drive_shuttle_cli._print_doctor(strict=True)
            self.assertEqual(exit_code, 0)


class VersionCommandTests(unittest.TestCase):
    def test_version_subcommand_prints_version(self):
        buffer = StringIO()
        with redirect_stdout(buffer):
            exit_code = drive_shuttle_cli.main(["version"])
        self.assertEqual(exit_code, 0)
        self.assertIn(__version__, buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
