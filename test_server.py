"""Playback regression tests. No Mac, live Spotify session or saved levels needed."""
import unittest
from unittest.mock import Mock, patch

import server


def snapshot(index, position=0, state="paused", volume=50):
    station = server.STATIONS[index]
    return dict(track=station["uri"], duration=station["durationMs"] / 1000,
                state=state, position=position, volume=volume)


class PlaybackTest(unittest.TestCase):
    def setUp(self):
        for target in ("log", "time.sleep", "Controller._save_levels"):
            mock = patch("server." + target)
            mock.start()
            self.addCleanup(mock.stop)
        stations = [
            dict(label=f"Station {i}", name="", song=f"Song {i}", artist="", art="",
                 durationMs=duration, uri=f"track-{i}")
            for i, duration in enumerate((202872, 119337))
        ]
        config = patch.object(server, "STATIONS", stations)
        config.start()
        self.addCleanup(config.stop)
        self.remote = server.Controller()
        self.remote.levels = {server.STATIONS[1]["uri"]: 61}
        self.player = self.remote.spotify = Mock(spec=server.Spotify)
        self.player.pause_or_mute.return_value = "paused"

    def test_rollover_after_first_paused_sample(self):
        # The old track looks paused, then the next one starts as Spotify catches up.
        self.player.status.side_effect = [
            snapshot(0, 202.8, volume=0), snapshot(1, 0.1, "playing", 0),
            snapshot(1, 0.2, volume=0), snapshot(1, 0.2, volume=0), snapshot(1, 0.2, volume=60),
        ]
        self.remote._do("auto_end", None)
        self.player.pause_or_mute.assert_called_once()
        self.player.set_volume.assert_called_with(61)
        self.assertEqual(self.remote.cued, 1)

    def test_volume_drops_after_pause(self):
        self.player.status.side_effect = [
            snapshot(1, volume=0), snapshot(1, volume=0),
            snapshot(1, volume=0), snapshot(1, volume=60),
        ]
        self.remote._do("auto_end", None)
        self.assertEqual(self.player.set_volume.call_count, 2)
        self.player.set_volume.assert_called_with(61)
        self.assertEqual(self.remote.snap["volume"], 60)

    def test_closing_stays_quiet_if_spotify_ignores_pause(self):
        self.remote.cued = 1
        self.player.status.return_value = snapshot(1, 119, "playing", 0)
        self.player.pause_or_mute.return_value = "muted"
        with self.assertRaisesRegex(server.SpotifyError, "Muted"):
            self.remote._do("recover", None)
        self.assertTrue(self.remote.state()["walkDone"])
        self.player.set_volume.assert_called_with(0)

    def test_delayed_mute_after_play_is_corrected_once(self):
        self.remote._ready(1)
        self.player.status.return_value = snapshot(1)
        with patch.object(self.remote, "_wait_moving", return_value=True):
            self.remote._do("toggle", None)
        self.remote._watch(snapshot(1, 1.0, "playing", 0))
        self.remote._watch(snapshot(1, 1.5, "playing", 0))
        self.player.set_volume.assert_called_once_with(61)

    def test_zero_saved_in_remote_is_respected(self):
        self.remote._ready(1)
        self.remote.set_volume(0)
        self.player.status.return_value = snapshot(1)
        with patch.object(self.remote, "_wait_moving", return_value=True):
            self.remote._do("toggle", None)
        self.remote._watch(snapshot(1, 1.0, "playing", 0))
        self.player.set_volume.assert_not_called()

    def test_ready_uses_cued_duration(self):
        self.player.status.return_value = snapshot(0, 202.8, volume=60)
        self.remote._do("auto_end", None)
        state = self.remote.state()
        self.assertEqual(state["position"], 0)
        self.assertEqual(state["duration"], snapshot(1)["duration"])

    def test_fresh_play_retry_never_resumes_rollover_position(self):
        self.remote._ready(1)
        self.player.status.return_value = snapshot(1, 27, volume=0)
        with patch.object(self.remote, "_wait_moving", side_effect=[False, True]):
            self.remote._do("toggle", None)
        self.player.start_track.assert_called_once_with(snapshot(1)["track"], 61, retry=True)
        self.player.seek.assert_not_called()

    def test_playing_with_frozen_clock_triggers_one_retry(self):
        self.remote._ready(1)
        self.player.status.side_effect = [
            snapshot(0), snapshot(1, 0, "playing"), snapshot(1, 0, "playing"),
            snapshot(1, 0, "playing"), snapshot(1, 0.5, "playing"),
        ]
        with patch("server.time.time", side_effect=range(30)):
            self.remote._do("toggle", None)
        self.assertEqual(self.player.start_track.call_count, 2)
        self.player.start_track.assert_called_with(snapshot(1)["track"], 61, retry=True)
        self.assertEqual(self.remote.state()["spotify"], "playing")

    def test_failed_start_keeps_play_available(self):
        self.remote._ready(1)
        self.player.status.return_value = snapshot(1, 12, "playing", 0)
        with patch.object(self.remote, "_wait_moving", return_value=False):
            with self.assertRaisesRegex(server.SpotifyError, "Tap Play"):
                self.remote._do("toggle", None)
        self.assertEqual(self.remote.state()["spotify"], "paused")
        self.assertEqual(self.remote.state()["position"], 0)

    def test_retry_after_a_real_pause_preserves_position(self):
        self.player.status.return_value = snapshot(0, 27)
        with patch.object(self.remote, "_wait_moving", side_effect=[False, True]):
            self.remote._do("toggle", None)
        self.player.seek.assert_called_once_with(27)

    def test_spotify_closed_during_end(self):
        self.player.status.return_value = dict(state="notrunning", track="", position=0, duration=0)
        self.remote._do("auto_end", None)
        self.assertEqual(self.remote.cued, 1)
        self.assertEqual(self.remote.state()["spotify"], "notrunning")
        self.player.set_volume.assert_not_called()

    def test_ready_ignores_background_playback_until_play(self):
        self.remote._ready(1)
        self.player.status.return_value = snapshot(1, 27, "playing", 0)
        self.remote._watch(self.remote._refresh())
        self.assertEqual(self.remote.state()["spotify"], "paused")
        self.assertEqual(self.remote.state()["position"], 0)
        self.remote.set_volume(64)
        self.player.set_volume.assert_not_called()
        with patch.object(self.remote, "_wait_moving", return_value=True):
            self.remote._do("toggle", None)
        self.player.start_track.assert_called_once_with(snapshot(1)["track"], 64, retry=True)


if __name__ == "__main__":
    unittest.main()
