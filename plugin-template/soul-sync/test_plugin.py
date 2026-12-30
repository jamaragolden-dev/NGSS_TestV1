import unittest
from pathlib import Path
from tempfile import gettempdir

from plugin import Plugin, SoulSyncError, _copy_shared_path, decode_ref, encode_ref


class SoulSyncPluginTests(unittest.TestCase):
    def test_reference_round_trip_preserves_track_metadata(self):
        track = {
            "id": "spotify-id",
            "title": "Around the World",
            "artist": "Daft Punk",
            "album": "Homework",
            "duration_ms": 428000,
            "cover_url": "https://example.test/cover.jpg",
        }

        self.assertEqual(decode_ref(encode_ref(track)), track)

    def test_search_maps_soul_sync_tracks_to_plugin_results(self):
        plugin = Plugin()
        plugin.config = {"audio_format": "flac"}
        plugin.api_request = lambda *_args, **_kwargs: {
            "data": {
                "tracks": [
                    {
                        "id": "spotify-id",
                        "name": "Around the World",
                        "artists": ["Daft Punk"],
                        "album": "Homework",
                        "duration_ms": 428000,
                        "image_url": "https://example.test/cover.jpg",
                    },
                    {"id": "incomplete", "name": "Missing metadata"},
                ]
            }
        }

        results = plugin.search({"query": "Daft Punk Around the World", "limit": 10})

        self.assertEqual(len(results["results"]), 1)
        self.assertEqual(results["results"][0]["title"], "Around the World")
        self.assertEqual(results["results"][0]["duration_secs"], 428)
        self.assertEqual(results["results"][0]["container"], "flac")

    def test_path_mapping_requires_both_prefixes(self):
        with self.assertRaisesRegex(SoulSyncError, "both music path prefixes must be absolute"):
            _copy_shared_path("/app/music/song.flac", "/app/music", "")

    def test_path_mapping_rejects_paths_outside_soul_sync_prefix(self):
        with self.assertRaisesRegex(SoulSyncError, "outside the configured"):
            _copy_shared_path("/other/song.flac", "/app/music", "/music")

    def test_path_mapping_rejects_parent_segments(self):
        with self.assertRaisesRegex(SoulSyncError, "outside the configured music path prefix"):
            _copy_shared_path(
                "/app/music/../outside/song.flac",
                "/app/music",
                "/music",
            )

    def test_path_mapping_translates_between_container_mounts(self):
        self.assertEqual(
            _copy_shared_path(
                "/app/music/song.flac", "/app/music", gettempdir()
            ),
            Path(gettempdir()) / "song.flac",
        )

    def test_empty_query_returns_no_results_without_requesting_soul_sync(self):
        plugin = Plugin()
        plugin.api_request = lambda *_args, **_kwargs: self.fail("unexpected API request")

        self.assertEqual(plugin.search({"query": "   "}), {"results": []})


if __name__ == "__main__":
    unittest.main()
