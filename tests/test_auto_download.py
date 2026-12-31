import os
import tempfile
import unittest

import auto_download


class CatalogueParserTests(unittest.TestCase):
    def test_crunchyroll_catalogue(self):
        output = """[Z:ABC123] Example Series (Seasons: 1, EPs: 2)
[S:SEASON1] Season 1 (Season: 1)
[E1] [2026-01-01] Example Series - Season 1 - Episode 1
- Versions: Japanese, English
[E2] [2026-01-08] Example Series - Season 1 - Episode 2
- Versions: Japanese
"""
        result = auto_download.parse_catalogue("crunchy", output)
        self.assertEqual(result["series_id"], "ABC123")
        episodes = result["seasons"][0]["episodes"]
        self.assertEqual([x["episode_number"] for x in episodes], ["1", "2"])
        self.assertEqual(episodes[0]["dubs"], ["jpn", "eng"])
        self.assertEqual(episodes[1]["dubs"], ["jpn"])

    def test_hidive_flat_episode_mapping(self):
        output = """[Z.12345] Example HIDIVE Series (1 Season)
[S.5678] Season 1 (2 Episodes)
[E.9001] First Episode
- Versions: Japanese, English
[E.9002] Second Episode
- Versions: Japanese
[S01 E01] First Episode
[S01 E02] Second Episode
"""
        result = auto_download.parse_catalogue("hidive", output)
        episodes = result["seasons"][0]["episodes"]
        self.assertEqual([x["episode_number"] for x in episodes], ["1", "2"])
        self.assertEqual(episodes[0]["dubs"], ["jpn", "eng"])


class PersistentStateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_path = auto_download.DB_PATH
        auto_download.DB_PATH = os.path.join(self.temp_dir.name, "auto.sqlite3")
        auto_download.init_db()

    def tearDown(self):
        auto_download.DB_PATH = self.old_path
        self.temp_dir.cleanup()

    def test_new_episode_and_later_dub_update(self):
        baseline = {
            "series_id": "ABC123",
            "title": "Example Series",
            "seasons": [{"season_id": "SEASON1", "season_number": "1", "episodes": []}],
        }
        sub_id = auto_download.add_subscription("crunchy", baseline, -100123, 123)

        first_scan = {
            "series_id": "ABC123",
            "title": "Example Series",
            "seasons": [{
                "season_id": "SEASON1", "season_number": "1",
                "episodes": [{
                    "episode_number": "1", "title": "Episode 1", "dubs": ["jpn"]
                }],
            }],
        }
        jobs = auto_download.apply_catalogue(
            auto_download.list_subscriptions(-100123)[0], first_scan
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["kind"], "new")
        auto_download.mark_job_result(jobs[0], True)

        later_scan = {
            "series_id": "ABC123",
            "title": "Example Series",
            "seasons": [{
                "season_id": "SEASON1", "season_number": "1",
                "episodes": [{
                    "episode_number": "1", "title": "Episode 1", "dubs": ["jpn", "eng", "hin"]
                }],
            }],
        }
        jobs = auto_download.apply_catalogue(
            auto_download.list_subscriptions(-100123)[0], later_scan
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["kind"], "dub_update")
        self.assertEqual(set(jobs[0]["available_dubs"]), {"jpn", "eng", "hin"})


if __name__ == "__main__":
    unittest.main()
