import os
import tempfile
import unittest
from contextlib import contextmanager

from download_from_drive import GoogleDriveDownloader


@contextmanager
def temporary_cwd(path: str):
    old_cwd = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old_cwd)


@contextmanager
def make_downloader():
    with tempfile.TemporaryDirectory() as tmpdir, temporary_cwd(tmpdir):
        yield GoogleDriveDownloader(destination_path=tmpdir, source_folder_id="folder-123")


class SplitNameSuffixTests(unittest.TestCase):
    def test_single_extension(self):
        self.assertEqual(GoogleDriveDownloader._split_name_suffix("report.pdf"), ("report", ".pdf"))

    def test_compound_extension(self):
        self.assertEqual(
            GoogleDriveDownloader._split_name_suffix("archive.tar.gz"),
            ("archive", ".tar.gz"),
        )

    def test_no_extension(self):
        self.assertEqual(GoogleDriveDownloader._split_name_suffix("README"), ("README", ""))

    def test_dotfile_without_stem_is_not_split(self):
        # ".gitignore" has no stem, so Path treats it as having no suffix.
        self.assertEqual(GoogleDriveDownloader._split_name_suffix(".gitignore"), (".gitignore", ""))


class CanonicalRelPathTests(unittest.TestCase):
    def test_backslashes_normalized_and_casefolded(self):
        self.assertEqual(
            GoogleDriveDownloader._canonical_rel_path("Foo\\Bar\\Baz.TXT"),
            "foo/bar/baz.txt",
        )

    def test_empty_segments_dropped(self):
        self.assertEqual(GoogleDriveDownloader._canonical_rel_path("a//b/"), "a/b")


class SanitizeNameTests(unittest.TestCase):
    def test_path_separators_replaced(self):
        with make_downloader() as downloader:
            self.assertEqual(downloader._sanitize_name("a/b\\c"), "a_b_c")

    def test_whitespace_stripped(self):
        with make_downloader() as downloader:
            self.assertEqual(downloader._sanitize_name("  spaced  "), "spaced")

    def test_empty_name_gets_placeholder(self):
        with make_downloader() as downloader:
            self.assertEqual(downloader._sanitize_name("   "), "_unnamed_")


class MakeUniqueChildNameTests(unittest.TestCase):
    def test_first_use_returned_verbatim(self):
        with make_downloader() as downloader:
            used = set()
            self.assertEqual(downloader._make_unique_child_name("doc.txt", "idAAAA111", used), "doc.txt")
            self.assertIn("doc.txt", used)

    def test_collision_appends_id_prefix_before_extension(self):
        with make_downloader() as downloader:
            used = set()
            downloader._make_unique_child_name("doc.txt", "idAAAA111", used)
            second = downloader._make_unique_child_name("doc.txt", "idBBBB222", used)
            self.assertEqual(second, "doc__idBBBB22.txt")

    def test_double_collision_adds_serial(self):
        with make_downloader() as downloader:
            used = set()
            downloader._make_unique_child_name("doc.txt", "sameid00extra", used)
            # A second item sharing the same id[:8] forces the serial suffix.
            downloader._make_unique_child_name("doc.txt", "sameid00extra", used)
            third = downloader._make_unique_child_name("doc.txt", "sameid00extra", used)
            self.assertEqual(third, "doc__sameid00_2.txt")

    def test_whitespace_name_falls_back_to_placeholder(self):
        with make_downloader() as downloader:
            used = set()
            # Whitespace-only sanitizes to the "_unnamed_" placeholder.
            self.assertEqual(downloader._make_unique_child_name("   ", "idAAAA111", used), "_unnamed_")

    def test_slash_only_name_sanitizes_to_underscores(self):
        with make_downloader() as downloader:
            used = set()
            # "///" is not empty after replacing separators, so it is kept as underscores.
            self.assertEqual(downloader._make_unique_child_name("///", "idAAAA111", used), "___")


class OutputNameForItemTests(unittest.TestCase):
    def test_binary_file_kept_as_is(self):
        with make_downloader() as downloader:
            name, is_json, is_shortcut = downloader._output_name_for_item(
                {"mimeType": "image/png", "name": "photo.png"}
            )
            self.assertEqual((name, is_json, is_shortcut), ("photo.png", False, False))

    def test_google_doc_gets_export_extension(self):
        with make_downloader() as downloader:
            name, is_json, is_shortcut = downloader._output_name_for_item(
                {"mimeType": "application/vnd.google-apps.document", "name": "Notes"}
            )
            self.assertEqual((name, is_json, is_shortcut), ("Notes.docx", False, False))

    def test_shortcut_becomes_json_sidecar(self):
        with make_downloader() as downloader:
            name, is_json, is_shortcut = downloader._output_name_for_item(
                {"mimeType": "application/vnd.google-apps.shortcut", "name": "Link"}
            )
            self.assertEqual((name, is_shortcut), ("Link.shortcut.json", True))
            self.assertFalse(is_json)

    def test_unexportable_google_item_gets_json_stub(self):
        with make_downloader() as downloader:
            name, is_json, is_shortcut = downloader._output_name_for_item(
                {"mimeType": "application/vnd.google-apps.form", "name": "Survey"}
            )
            self.assertEqual((name, is_json, is_shortcut), ("Survey.google-item.json", True, False))


if __name__ == "__main__":
    unittest.main()
