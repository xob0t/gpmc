import hashlib
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from gpmc.client import Client
from gpmc.hash_cache import HashCache
from gpmc.network import is_network_error, wait_for_network
from gpmc.rate_limit import RateLimiter, parse_rate
from gpmc.stats import UploadRunStats, UploadStatsStore, summarize_run
from gpmc.upload_journal import UploadJournal

AUTH = "androidId=123&app=com.google.android.apps.photos&Email=test@gmail.com"


def make_client(test_dir: Path) -> Client:
    with patch("gpmc.client.Client._handle_auth_data", return_value=AUTH):
        client = Client(auth_data="dummy", hash_cache=test_dir / "sha1.cache.json")
    client.cache_dir = test_dir / "account"
    client.cache_dir.mkdir()
    client.db_path = client.cache_dir / "storage.db"
    client.api = MagicMock()
    client.api.find_remote_media_by_hash.return_value = None
    client.api.get_upload_token.return_value = "token"
    client.api.create_album.return_value = "album_key"
    client.api.upload_file.side_effect = lambda file, upload_token: file.read() and {"ok": True}
    return client


class TestHashCache(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())
        self.file = self.test_dir / "a.jpg"
        self.file.write_bytes(b"hello")

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_roundtrip_and_persistence(self):
        cache_path = self.test_dir / "cache.json"
        cache = HashCache(cache_path)
        digest = hashlib.sha1(b"hello").digest()
        self.assertIsNone(cache.get(self.file))
        cache.put(self.file, digest)
        self.assertEqual(cache.get(self.file), digest)
        cache.save()
        self.assertEqual(HashCache(cache_path).get(self.file), digest)

    def test_changed_file_is_not_reused(self):
        cache = HashCache(None)
        cache.put(self.file, b"x" * 20)
        self.file.write_bytes(b"hello, changed")
        self.assertIsNone(cache.get(self.file))

    def test_malformed_entries_are_misses(self):
        cache_path = self.test_dir / "cache.json"
        key = str(self.file.resolve())
        for entry in (5, {"size": 5, "mtime": self.file.stat().st_mtime_ns, "sha1": 7}, {"size": 5, "mtime": self.file.stat().st_mtime_ns, "sha1": "abc"}):
            cache_path.write_text(json.dumps({key: entry}))
            cache = HashCache(cache_path)
            self.assertIsNone(cache.get(self.file))
            cache.save()
            self.assertNotIn(key, json.loads(cache_path.read_text()))

    def test_corrupt_cache_file_is_ignored(self):
        cache_path = self.test_dir / "cache.json"
        cache_path.write_text("{not json")
        self.assertEqual(len(HashCache(cache_path)), 0)


class TestRateLimit(unittest.TestCase):
    def test_parse_rate(self):
        self.assertEqual(parse_rate("2M"), 2 * 1024 * 1024)
        self.assertEqual(parse_rate("500k"), 500 * 1024)
        self.assertEqual(parse_rate("1.5MB"), int(1.5 * 1024 * 1024))
        self.assertEqual(parse_rate("1000"), 1000)
        self.assertIsNone(parse_rate("0"))
        self.assertIsNone(parse_rate(None))
        with self.assertRaises(ValueError):
            parse_rate("fast")

    def test_limiter_slows_transfers(self):
        limiter = RateLimiter(100_000)
        started = time.monotonic()
        limiter.acquire(100_000)  # the bucket starts full
        limiter.acquire(50_000)
        self.assertGreaterEqual(time.monotonic() - started, 0.45)


class TestNetwork(unittest.TestCase):
    def test_is_network_error(self):
        self.assertTrue(is_network_error(requests.ConnectionError("boom")))
        self.assertTrue(is_network_error(Exception("Connection reset by peer")))
        self.assertFalse(is_network_error(ValueError("bad file")))
        self.assertFalse(is_network_error(requests.HTTPError("400 Client Error")))

    def test_wait_for_network(self):
        answers = iter([False, False, True])
        self.assertTrue(wait_for_network(5, interval=0.01, probe=lambda: next(answers)))
        self.assertFalse(wait_for_network(0.05, interval=0.01, probe=lambda: False))


class TestUploadFeatures(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())
        self.media_dir = self.test_dir / "media"
        self.media_dir.mkdir()
        self.files = []
        for i in range(3):
            path = self.media_dir / f"image{i}.jpg"
            path.write_bytes(f"image data {i}".encode())
            self.files.append(path)
        self.client = make_client(self.test_dir)
        self.client.api.commit_upload.side_effect = lambda **kwargs: f"key_{kwargs['file_name']}"

    def tearDown(self):
        shutil.rmtree(self.test_dir)
        Path("failed_skipped_files.log").unlink(missing_ok=True)

    def test_hash_cache_skips_rehash(self):
        self.client.upload(self.media_dir)
        with patch("gpmc.client.calculate_sha1_hash") as calc:
            self.client.upload(self.media_dir)
            calc.assert_not_called()
        self.assertEqual(self.client.last_run_stats.hashes_from_cache, 3)

    def test_successful_run_removes_journal_and_records_stats(self):
        result = self.client.upload(self.media_dir)
        self.assertEqual(len(result), 3)
        self.assertFalse(self.client.journal_path.exists())
        self.assertIsNone(self.client.pending_upload())
        stats = self.client.upload_stats()
        self.assertEqual(stats["uploaded"], 3)
        self.assertEqual(stats["runs"], 1)
        self.assertIn("Uploaded 3", summarize_run(self.client.last_run_stats))

    def test_resume_retries_failed_files_and_finishes_album(self):
        failing = self.files[1].name

        def commit(**kwargs):
            if kwargs["file_name"] == failing:
                raise requests.HTTPError("500 Server Error")
            return f"key_{kwargs['file_name']}"

        self.client.api.commit_upload.side_effect = commit
        self.client.api.create_album.return_value = "album_key"
        first = self.client.upload(self.media_dir, album_name="Trip")
        self.assertEqual(len(first), 2)
        self.client.api.create_album.assert_called_once()
        self.assertEqual(self.client.pending_upload(), {"pending": 0, "done": 2, "skipped": 0, "failed": 1})

        self.client.api.commit_upload.side_effect = lambda **kwargs: f"key_{kwargs['file_name']}"
        self.client.api.upload_file.reset_mock()
        resumed = self.client.resume_upload()
        self.assertEqual(self.client.api.upload_file.call_count, 1)
        self.assertEqual(len(resumed), 3)
        # The recovered file joins the album created by the first run
        self.client.api.create_album.assert_called_once()
        self.client.api.add_media_to_album.assert_called_once_with(album_media_key="album_key", media_keys=[f"key_{failing}"])
        self.assertFalse(self.client.journal_path.exists())

    def test_resume_reuses_album_after_failed_batch(self):
        self.client.api.create_album.return_value = "album_key"
        self.client.api.add_media_to_album.side_effect = requests.HTTPError("500 Server Error")
        with patch("gpmc.client.ALBUM_BATCH_SIZE", 2), self.assertRaises(requests.HTTPError):
            self.client.upload(self.media_dir, album_name="Trip")
        self.assertIsNotNone(self.client.pending_upload())

        self.client.api.add_media_to_album.side_effect = None
        with patch("gpmc.client.ALBUM_BATCH_SIZE", 2):
            self.client.resume_upload()
        self.client.api.create_album.assert_called_once()
        self.assertEqual(self.client.api.add_media_to_album.call_args.kwargs["album_media_key"], "album_key")
        self.assertEqual(len(self.client.api.add_media_to_album.call_args.kwargs["media_keys"]), 1)
        self.assertFalse(self.client.journal_path.exists())

    def test_resume_runs_unfinished_album_step(self):
        items = {path: {"hash": None} for path in self.files}
        journal = UploadJournal.create(self.client.journal_path, items, {"album_id": "album_1"})
        journal.mark(self.files[0], "done", media_key="key_0")
        journal.save(force=True)
        result = self.client.resume_upload()
        self.assertEqual(len(result), 3)
        added = [key for call in self.client.api.add_media_to_album.call_args_list for key in call.kwargs["media_keys"]]
        self.assertEqual(sorted(added), sorted(result.values()))
        self.assertFalse(self.client.journal_path.exists())

    def test_album_step_completes_when_every_file_is_skipped(self):
        with patch.object(self.client, "update_cache"), patch("gpmc.client.Storage") as storage:
            storage.return_value.__enter__.return_value.conn.execute.return_value.fetchall.return_value = [(p.name,) for p in self.files]
            result = self.client.upload(self.media_dir, album_name="Trip", skip_existing_filenames=True)
        self.assertEqual(result, {})
        self.assertIsNone(self.client.pending_upload())

    def test_resume_keeps_network_wait_of_original_run(self):
        self.client.api.commit_upload.side_effect = requests.HTTPError("500 Server Error")
        self.client.upload(self.files[0], network_wait=0)
        self.client.api.commit_upload.side_effect = None
        with patch.object(self.client, "_run_upload", return_value={}) as run:
            self.client.resume_upload()
        self.assertEqual(run.call_args.kwargs["network_wait"], 0)

    def test_media_key_is_saved_before_deleting_from_host(self):
        def unlink_checks_journal(path_self, *args, **kwargs):
            if path_self != self.files[0]:
                return
            saved = json.loads(self.client.journal_path.read_text())
            self.assertEqual(saved["items"][self.files[0].absolute().as_posix()]["media_key"], "key_image0.jpg")

        with patch("pathlib.Path.unlink", autospec=True, side_effect=unlink_checks_journal) as unlink:
            self.client.upload(self.files[0], delete_from_host=True, album_name="Trip")
        self.assertIn(self.files[0], [call.args[0] for call in unlink.call_args_list])

    def test_file_changed_while_hashing_is_not_cached(self):
        from gpmc.hash_handler import calculate_sha1_hash as real_calc

        calls = {"n": 0}

        def calc_then_modify(file_path, *args, **kwargs):
            result = real_calc(file_path, *args, **kwargs)
            calls["n"] += 1
            if calls["n"] == 1:
                file_path.write_bytes(b"modified during hashing, longer")
            return result

        with patch("gpmc.client.calculate_sha1_hash", side_effect=calc_then_modify):
            self.client.upload(self.files[0])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.client.hash_cache.get(self.files[0]), hashlib.sha1(b"modified during hashing, longer").digest())

    def test_journal_write_failure_is_reported(self):
        with patch("pathlib.Path.write_text", side_effect=OSError("disk full")), self.assertLogs(self.client.logger, "WARNING") as logs:
            result = self.client.upload(self.files[0])
        self.assertEqual(len(result), 1)
        self.assertTrue(any("cannot be resumed" in line for line in logs.output))
        self.assertIsNone(self.client.pending_upload())

    def test_resume_without_journal(self):
        with self.assertRaises(ValueError):
            self.client.resume_upload()

    def test_network_loss_waits_and_retries(self):
        calls = {"n": 0}

        def flaky(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise requests.ConnectionError("Connection aborted")
            return "key"

        self.client.api.commit_upload.side_effect = flaky
        with patch("gpmc.client.wait_for_network", return_value=True) as wait:
            result = self.client.upload(self.files[0], network_wait=60)
        wait.assert_called_once()
        self.assertEqual(list(result.values()), ["key"])
        self.assertEqual(self.client.last_run_stats.network_waits, 1)

    def test_network_wait_disabled_fails_file(self):
        self.client.api.commit_upload.side_effect = requests.ConnectionError("Connection aborted")
        with patch("gpmc.client.wait_for_network") as wait:
            result = self.client.upload(self.files[0], network_wait=0)
        wait.assert_not_called()
        self.assertEqual(result, {})
        self.assertEqual(self.client.last_run_stats.failed, 1)

    def test_limit_rate_passes_limiter(self):
        with patch("gpmc.client.RateLimiter") as limiter_class:
            self.client.upload(self.files[0], limit_rate="1M")
        limiter_class.assert_called_once_with(1024 * 1024)
        limiter_class.return_value.acquire.assert_called()

    def test_dry_run(self):
        uploaded_hash = hashlib.sha1(self.files[0].read_bytes()).digest()
        self.client.api.find_remote_media_by_hash.side_effect = lambda digest: "remote_key" if digest == uploaded_hash else None
        report = self.client.dry_run(self.media_dir)
        self.assertEqual(report["uploaded_count"], 1)
        self.assertEqual(report["upload_count"], 2)
        self.assertEqual(report["upload_bytes"], sum(p.stat().st_size for p in self.files[1:]))
        self.client.api.upload_file.assert_not_called()
        self.assertFalse(self.client.journal_path.exists())
        json.dumps(report)  # serializable for --json


class TestStats(unittest.TestCase):
    def test_totals_accumulate(self):
        test_dir = Path(tempfile.mkdtemp())
        try:
            store = UploadStatsStore(test_dir / "stats.json")
            run = UploadRunStats()
            run.record("uploaded", 1000)
            run.record("skipped", 50)
            run.record("failed")
            run.finish()
            store.add_run(run)
            totals = store.add_run(run)
            self.assertEqual(totals["runs"], 2)
            self.assertEqual(totals["uploaded_bytes"], 2000)
            self.assertEqual(totals["failed"], 2)
            self.assertIn("Files uploaded", UploadStatsStore.describe(totals))
            self.assertEqual(run.as_dict()["uploaded_bytes"], 1000)
        finally:
            shutil.rmtree(test_dir)


if __name__ == "__main__":
    unittest.main()
