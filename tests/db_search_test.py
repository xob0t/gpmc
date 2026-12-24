import tempfile
import unittest
from pathlib import Path

from gpmc.db import Storage
from gpmc.models import MediaItem


def make_item(media_key: str, file_name: str) -> MediaItem:
    return MediaItem(
        media_key=media_key,
        file_name=file_name,
        dedup_key=media_key,
        is_canonical=True,
        type=1,
        caption="",
        collection_id="",
        size_bytes=1,
        quota_charged_bytes=0,
        origin="",
        content_version=1,
        utc_timestamp=0,
        server_creation_timestamp=0,
    )


class TestSearchFilenames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "storage.db"
        with Storage(self.db_path) as storage:
            storage.update(
                [
                    make_item("k1", "Été.jpg"),
                    make_item("k2", "100%_real.png"),
                    make_item("k3", "plain.jpg"),
                    make_item("k4", "back\\slash.jpg"),
                ]
            )

    def tearDown(self):
        self.tmp.cleanup()

    def test_unicode_case_insensitive_search(self):
        with Storage(self.db_path) as storage:
            self.assertEqual(storage.search_filenames("été"), [("Été.jpg", "k1")])
            self.assertEqual(storage.search_filenames("ÉTÉ"), [("Été.jpg", "k1")])

    def test_literal_wildcards_and_backslash(self):
        with Storage(self.db_path) as storage:
            self.assertEqual(storage.search_filenames("%"), [("100%_real.png", "k2")])
            self.assertEqual(storage.search_filenames("_"), [("100%_real.png", "k2")])
            self.assertEqual(storage.search_filenames("back\\slash"), [("back\\slash.jpg", "k4")])

    def test_limit_preserved(self):
        with Storage(self.db_path) as storage:
            self.assertEqual(storage.search_filenames(".jpg", limit=2), [("back\\slash.jpg", "k4"), ("plain.jpg", "k3")])


if __name__ == "__main__":
    unittest.main()
