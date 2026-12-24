import sys
import unittest
from unittest.mock import call, patch

from gpmc import cli


class TestSyncCacheCLI(unittest.TestCase):
    def test_sync_cache_shows_live_progress(self):
        """--sync-cache should display live cache sync progress even without --progress."""
        with patch.object(cli, "Client") as mock_client_class, patch.object(sys, "argv", ["gpmc", "--sync-cache"]):
            cli.main()

        mock_client = mock_client_class.return_value
        mock_client.update_cache.assert_called_once()
        kwargs = mock_client.update_cache.call_args.kwargs
        self.assertTrue(kwargs["show_progress"])
        self.assertTrue(kwargs["console"].stderr)
        mock_client.upload.assert_not_called()

    def test_sync_cache_with_search_keeps_progress(self):
        """--sync-cache --search should sync with live progress and then print matches."""
        with (
            patch.object(cli, "Client") as mock_client_class,
            patch.object(sys, "argv", ["gpmc", "--sync-cache", "--search", "IMG_"]),
            patch("builtins.print") as mock_print,
        ):
            mock_client_class.return_value.search_cache.return_value = [("IMG_1.jpg", "key_1")]
            cli.main()

        mock_client = mock_client_class.return_value
        mock_client.update_cache.assert_called_once()
        kwargs = mock_client.update_cache.call_args.kwargs
        self.assertTrue(kwargs["show_progress"])
        self.assertTrue(kwargs["console"].stderr)
        mock_client.search_cache.assert_called_once_with("IMG_", limit=50)
        mock_print.assert_called_once_with("IMG_1.jpg\tkey_1")

    def test_search_output_escapes_special_filename_characters(self):
        """Tabs, newlines, carriage returns, and backslashes in filenames are escaped."""
        with (
            patch.object(cli, "Client") as mock_client_class,
            patch.object(sys, "argv", ["gpmc", "--search", "IMG_"]),
            patch("builtins.print") as mock_print,
        ):
            mock_client_class.return_value.search_cache.return_value = [
                ("IMG_\\tab\tline\nbreak\r.jpg", "key_1"),
                ("IMG_plain.jpg", "key_2"),
            ]
            cli.main()

        self.assertEqual(
            mock_print.call_args_list,
            [
                call("IMG_\\\\tab\\tline\\nbreak\\r.jpg\tkey_1"),
                call("IMG_plain.jpg\tkey_2"),
            ],
        )

    def test_empty_search_query_rejected_before_upload(self):
        """An explicitly empty --search query must not fall through to upload."""
        with (
            patch.object(cli, "Client") as mock_client_class,
            patch.object(sys, "argv", ["gpmc", "media", "--search", ""]),
            self.assertRaises(SystemExit),
        ):
            cli.main()

        mock_client_class.assert_not_called()

    def test_empty_search_query_with_sync_cache_rejected(self):
        """Even with --sync-cache, an explicit empty --search query is rejected."""
        with (
            patch.object(cli, "Client") as mock_client_class,
            patch.object(sys, "argv", ["gpmc", "--sync-cache", "--search", ""]),
            self.assertRaises(SystemExit),
        ):
            cli.main()

        mock_client_class.assert_not_called()


if __name__ == "__main__":
    unittest.main()
