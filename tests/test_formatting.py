import tempfile
import unittest

from download_from_drive import format_size, format_time
from upload_to_drive import GoogleDriveUploader


class FormatSizeTests(unittest.TestCase):
    def test_bytes_below_one_kib(self):
        self.assertEqual(format_size(0), "0.00 B")
        self.assertEqual(format_size(512), "512.00 B")
        self.assertEqual(format_size(1023), "1023.00 B")

    def test_unit_boundaries(self):
        self.assertEqual(format_size(1024), "1.00 KB")
        self.assertEqual(format_size(1024 ** 2), "1.00 MB")
        self.assertEqual(format_size(1024 ** 3), "1.00 GB")
        self.assertEqual(format_size(1024 ** 4), "1.00 TB")

    def test_petabyte_fallback(self):
        # Anything at or above 1024 TB overflows the unit list and is shown in PB.
        self.assertTrue(format_size(1024 ** 5).endswith(" PB"))
        self.assertEqual(format_size(1024 ** 5), "1.00 PB")

    def test_fractional_values(self):
        self.assertEqual(format_size(1536), "1.50 KB")


class FormatTimeTests(unittest.TestCase):
    def test_seconds_only(self):
        self.assertEqual(format_time(0), "0s")
        self.assertEqual(format_time(45), "45s")
        self.assertEqual(format_time(59.9), "59s")

    def test_minutes_and_seconds(self):
        self.assertEqual(format_time(60), "1m 0s")
        self.assertEqual(format_time(125), "2m 5s")

    def test_hours_minutes_seconds(self):
        self.assertEqual(format_time(3600), "1h 0m 0s")
        self.assertEqual(format_time(3661), "1h 1m 1s")
        self.assertEqual(format_time(7325), "2h 2m 5s")


class UploaderFormattingParityTests(unittest.TestCase):
    """The uploader carries its own formatters; they must agree with the downloader helpers."""

    def _uploader(self, tmpdir):
        return GoogleDriveUploader(tmpdir)

    def test_uploader_format_size_matches_download_helper(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            uploader = self._uploader(tmpdir)
            for value in (0, 500, 1024, 1536, 1024 ** 2, 1024 ** 3, 1024 ** 4):
                self.assertEqual(uploader.format_size(value), format_size(value))

    def test_uploader_format_time_matches_download_helper(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            uploader = self._uploader(tmpdir)
            for value in (0, 30, 60, 125, 3600, 3661, 7325):
                self.assertEqual(uploader.format_time(value), format_time(value))


if __name__ == "__main__":
    unittest.main()
