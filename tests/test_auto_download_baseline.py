import tempfile
import unittest
from pathlib import Path

import auto_download


class AutoDownloadBaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db_path = auto_download.DB_PATH
        auto_download.DB_PATH = str(Path(self.temp_dir.name) / "auto-test.sqlite3")
        auto_download.init_db()

    def tearDown(self):
        auto_download.DB_PATH = self.old_db_path
        self.temp_dir.cleanup()

    def catalogue(self, episodes):
        return {
            "series_id": "TEST123",
            "title": "Baseline Test",
            "seasons": [{
                "season_id": "SEASON1",
                "season_number": "1",
                "episodes": episodes,
            }],
        }

    def test_episode_without_audio_is_still_baselined(self):
        initial = self.catalogue([{
            "episode_number": "1",
            "title": "Already released",
            "dubs": [],
        }])
        sub_id = auto_download.add_subscription("crunchy", initial, -1001, 1001)
        sub = auto_download.list_subscriptions(-1001)[0]
        self.assertEqual(sub["id"], sub_id)

        refreshed = self.catalogue([{
            "episode_number": "1",
            "title": "Already released",
            "dubs": ["eng"],
        }])
        jobs = auto_download.apply_catalogue(sub, refreshed)

        self.assertEqual(jobs, [])

    def test_new_episode_is_queued_after_baseline(self):
        initial = self.catalogue([{
            "episode_number": "1",
            "title": "Already released",
            "dubs": ["jpn"],
        }])
        auto_download.add_subscription("crunchy", initial, -1001, 1001)
        sub = auto_download.list_subscriptions(-1001)[0]

        refreshed = self.catalogue([
            {
                "episode_number": "1",
                "title": "Already released",
                "dubs": ["jpn"],
            },
            {
                "episode_number": "2",
                "title": "New release",
                "dubs": ["jpn", "eng"],
            },
        ])
        jobs = auto_download.apply_catalogue(sub, refreshed)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["episode_number"], "2")
        self.assertEqual(jobs[0]["kind"], "new")

    def test_backfill_resets_misclassified_pending_episode(self):
        initial = self.catalogue([])
        auto_download.add_subscription("crunchy", initial, -1001, 1001)
        sub = auto_download.list_subscriptions(-1001)[0]

        current = self.catalogue([{
            "episode_number": "1",
            "title": "Existing episode",
            "dubs": ["jpn", "eng"],
        }])
        jobs = auto_download.apply_catalogue(sub, current)
        self.assertEqual(len(jobs), 1)
        auto_download.mark_job_result(jobs[0], False)

        added = auto_download.backfill_baseline(sub, current)
        self.assertEqual(added, 0)
        self.assertEqual(auto_download.apply_catalogue(sub, current), [])

    def test_existing_episode_with_audio_is_baselined(self):
        initial = self.catalogue([{
            "episode_number": "1",
            "title": "Already released",
            "dubs": ["jpn", "eng"],
        }])
        auto_download.add_subscription("crunchy", initial, -1001, 1001)
        sub = auto_download.list_subscriptions(-1001)[0]

        jobs = auto_download.apply_catalogue(sub, initial)
        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()
