import unittest
from datetime import timedelta

from download_from_drive import DownloadTimeEstimator
from upload_to_drive import TimeEstimator

MB = 1024 * 1024


class EstimatorContract:
    """Shared behavioural contract for the upload and download time estimators.

    Both classes are structurally identical; the same expectations must hold for
    each so a regression in one is caught even if the other is edited.
    """

    estimator_cls = None
    progress_attr = None  # name of the "last size" attribute updated by update()

    def make(self):
        return self.estimator_cls()

    def test_no_estimate_before_minimum_data(self):
        est = self.make()
        # Only 1 MB of progress: below the 10 MB floor -> no estimate.
        est.update(0, 0.0)
        est.update(1 * MB, 1.0)
        self.assertIsNone(est.estimate_time(100 * MB))

    def test_estimate_after_enough_data_and_samples(self):
        est = self.make()
        # Feed a steady ~10 MB/s stream well past the 10 MB minimum with
        # enough samples (>=3) to unlock an estimate.
        t = 0.0
        size = 0
        est.update(size, t)
        for _ in range(6):
            t += 1.0
            size += 10 * MB
            est.update(size, t)
        estimate = est.estimate_time(100 * MB)
        self.assertIsInstance(estimate, timedelta)
        # ~10 MB/s over 100 MB remaining -> roughly 10 seconds; allow slack.
        self.assertGreater(estimate.total_seconds(), 5)
        self.assertLess(estimate.total_seconds(), 20)

    def test_current_speed_zero_without_history(self):
        est = self.make()
        self.assertEqual(est.get_current_speed(), 0.0)

    def test_current_speed_positive_with_history(self):
        est = self.make()
        t = 0.0
        size = 0
        est.update(size, t)
        for _ in range(4):
            t += 1.0
            size += 5 * MB
            est.update(size, t)
        self.assertGreater(est.get_current_speed(), 0.0)

    def test_zero_time_delta_does_not_crash_or_record(self):
        est = self.make()
        est.update(0, 5.0)
        # Same timestamp twice: dt == 0 must be ignored rather than dividing by zero.
        est.update(100 * MB, 5.0)
        self.assertEqual(len(est.speed_history), 0)


class DownloadEstimatorTests(EstimatorContract, unittest.TestCase):
    estimator_cls = DownloadTimeEstimator


class UploadEstimatorTests(EstimatorContract, unittest.TestCase):
    estimator_cls = TimeEstimator


if __name__ == "__main__":
    unittest.main()
