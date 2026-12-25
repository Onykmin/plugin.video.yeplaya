#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for YePlayer state tracking — mocked Kodi."""
import sys
import os
import tempfile
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

from tests.conftest import MockPlayer, MockMonitor, get_mock_addon


def _ensure_xbmc_mocks():
    xbmc = sys.modules.get('xbmc')
    if xbmc is not None:
        try:
            if not isinstance(xbmc.Player, type) or not issubclass(xbmc.Player, MockPlayer):
                xbmc.Player = MockPlayer
        except (TypeError, AttributeError):
            xbmc.Player = MockPlayer
        try:
            if not isinstance(xbmc.Monitor, type) or not issubclass(xbmc.Monitor, MockMonitor):
                xbmc.Monitor = MockMonitor
        except (TypeError, AttributeError):
            xbmc.Monitor = MockMonitor


class _Harness:
    def __init__(self, state_key='ep:x|S01E01', tracking_enabled=True, settings=None):
        _ensure_xbmc_mocks()

        # Wire addon settings (shared mock addon from conftest)
        mock_addon = get_mock_addon()
        mock_addon._settings = {}
        if settings:
            for k, v in settings.items():
                mock_addon._settings[k] = v
        # Ensure xbmcaddon.Addon() returns our configured mock (other tests may
        # have replaced it with a different MagicMock).
        xbmcaddon = sys.modules.get('xbmcaddon')
        if xbmcaddon is not None:
            xbmcaddon.Addon = MagicMock(return_value=mock_addon)
        self.mock_addon = mock_addon

        # Tempfile DB for state module
        self.tmpdir = tempfile.mkdtemp()
        self.dbpath = os.path.join(self.tmpdir, 'state.db')
        if 'lib.state' in sys.modules:
            del sys.modules['lib.state']
        from lib import state as _state
        _state._reset_for_tests(self.dbpath)
        _state._get_db_path = lambda: self.dbpath
        self.state = _state

        # Reload player module
        if 'lib.player' in sys.modules:
            del sys.modules['lib.player']
        from lib.player import YePlayer
        self.player = YePlayer(state_key=state_key, tracking_enabled=tracking_enabled)

    def cleanup(self):
        self.state._reset_for_tests()
        if 'lib.state' in sys.modules:
            del sys.modules['lib.state']
        try:
            os.remove(self.dbpath)
        except OSError:
            pass
        try:
            os.rmdir(self.tmpdir)
        except OSError:
            pass


class TestPlayerStateTracking:
    def test_stopped_writes_resume(self):
        h = _Harness()
        h.player.getTime = MagicMock(return_value=120.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None
        assert st['resume_seconds'] == 120
        assert st['watched'] == 0
        h.cleanup()

    def test_ended_forces_watched(self):
        h = _Harness()
        h.player.getTime = MagicMock(return_value=500.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackEnded()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None
        assert st['watched'] == 1
        h.cleanup()

    def test_error_blocks_write(self):
        h = _Harness()
        h.player.getTime = MagicMock(return_value=100.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackError()
        h.player.onPlayBackStopped()  # should NOT write
        st = h.state.get_state('ep:x|S01E01')
        assert st is None
        h.cleanup()

    def test_live_stream_total_zero(self):
        h = _Harness()
        h.player.getTime = MagicMock(return_value=100.0)
        h.player.getTotalTime = MagicMock(return_value=0.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is None
        h.cleanup()

    def test_tracking_disabled_no_write(self):
        h = _Harness(tracking_enabled=False)
        h.player.getTime = MagicMock(return_value=500.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is None
        h.cleanup()


    def test_gettime_raises_no_crash(self):
        h = _Harness()
        h.player.getTime = MagicMock(side_effect=RuntimeError("boom"))
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        # Must not raise, and with no readable position nothing is persisted
        h.player.onPlayBackStopped()
        assert h.state.get_state('ep:x|S01E01') is None
        h.cleanup()

    def test_ended_even_when_gettime_raises(self):
        """Fix D: onPlayBackEnded must write watched=1 even if getTime() raises."""
        h = _Harness()
        h.player.getTime = MagicMock(side_effect=RuntimeError("boom"))
        h.player.getTotalTime = MagicMock(side_effect=RuntimeError("boom"))
        h.player.onPlayBackEnded()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None, "force_watched path must persist even when getTime fails"
        assert st['watched'] == 1
        h.cleanup()

    def test_stopped_uses_polled_position_when_gettime_dead(self):
        """Resume must use the position polled during playback even when
        getTime() returns 0/raises at stop time (real-Kodi behaviour)."""
        h = _Harness()
        # Simulate a mid-playback poll capturing a valid position...
        h.player.getTime = MagicMock(return_value=200.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player._poll_position()
        # ...then getTime dies once playback stops.
        h.player.getTime = MagicMock(side_effect=RuntimeError("stopped"))
        h.player.getTotalTime = MagicMock(side_effect=RuntimeError("stopped"))
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None, "polled position must survive a dead getTime() at stop"
        assert st['resume_seconds'] == 200
        assert st['watched'] == 0
        h.cleanup()


class TestPerConcernGating:
    """Fix F: track_resume and track_watched must gate independently."""

    def test_resume_disabled_watched_on_mid_playback(self):
        """resume=false, watched=true: stop at 30% → no row written."""
        h = _Harness(settings={'track_resume': 'false', 'track_watched': 'true'})
        h.player.getTime = MagicMock(return_value=300.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is None, "resume must be suppressed when track_resume=false"
        h.cleanup()

    def test_resume_disabled_watched_on_end_of_playback(self):
        """resume=false, watched=true: onPlayBackEnded → watched=1."""
        h = _Harness(settings={'track_resume': 'false', 'track_watched': 'true'})
        h.player.getTime = MagicMock(return_value=1000.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackEnded()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None
        assert st['watched'] == 1
        h.cleanup()

    def test_watched_disabled_resume_on_high_pct(self):
        """watched=false, resume=true: stop at 95% → no watched row written."""
        h = _Harness(settings={'track_resume': 'true', 'track_watched': 'false'})
        h.player.getTime = MagicMock(return_value=950.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is None, "watched must be suppressed when track_watched=false"
        h.cleanup()

    def test_watched_disabled_resume_on_mid_playback(self):
        """watched=false, resume=true: stop at 30% → resume row written."""
        h = _Harness(settings={'track_resume': 'true', 'track_watched': 'false'})
        h.player.getTime = MagicMock(return_value=300.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        st = h.state.get_state('ep:x|S01E01')
        assert st is not None
        assert st['watched'] == 0
        assert st['resume_seconds'] == 300
        h.cleanup()

    def test_both_disabled_no_write(self):
        """resume=false, watched=false: nothing written at any point."""
        h = _Harness(settings={'track_resume': 'false', 'track_watched': 'false'})
        h.player.getTime = MagicMock(return_value=300.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.onPlayBackStopped()
        h.player.onPlayBackEnded()
        assert h.state.get_state('ep:x|S01E01') is None
        h.cleanup()


class TestStaleResumeWithWatchedOff:
    """watched=false, resume=true: finishing must drop the old resume point."""

    def _finish(self, callback, pos):
        h = _Harness(settings={'track_watched': 'false'})
        h.state.record_playback('ep:x|S01E01', 300, 1000)
        h.player.getTime = MagicMock(return_value=pos)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        getattr(h.player, callback)()
        st = h.state.get_state('ep:x|S01E01')
        h.cleanup()
        return st

    def test_natural_end_clears_resume(self):
        assert self._finish('onPlayBackEnded', 1000.0)['resume_seconds'] == 0

    def test_stop_past_threshold_clears_resume(self):
        st = self._finish('onPlayBackStopped', 950.0)
        assert st['resume_seconds'] == 0 and st['watched'] == 0


class TestWaitForPlayback:
    """The plugin script must stay alive while media plays (so stop/end
    callbacks fire) and must never hang."""

    def test_keepalive_polls_until_stop_then_resume_uses_polled_position(self):
        h = _Harness()
        h.player._av_started = True
        h.player.getTime = MagicMock(return_value=200.0)
        h.player.getTotalTime = MagicMock(return_value=1000.0)
        h.player.isPlaying = MagicMock(side_effect=[True, True, False])
        h.player.wait_for_playback(timeout=1)
        assert h.player.isPlaying.call_count == 3
        # Kodi's own getTime is dead by the time the stop callback fires
        h.player.getTime = MagicMock(side_effect=RuntimeError("stopped"))
        h.player.onPlayBackStopped()
        assert h.state.get_state('ep:x|S01E01')['resume_seconds'] == 200
        h.cleanup()

    def test_returns_on_kodi_abort_while_waiting_for_start(self):
        h = _Harness()
        h.player._monitor.waitForAbort = MagicMock(return_value=True)
        h.player.getTime = MagicMock(return_value=1.0)
        h.player.wait_for_playback(timeout=5)
        h.player._monitor.waitForAbort.assert_called_once()
        h.player.getTime.assert_not_called()
        h.cleanup()

    def test_gives_up_when_playback_never_starts(self):
        h = _Harness()
        h.player.getTime = MagicMock(return_value=1.0)
        h.player.wait_for_playback(timeout=1)  # MockMonitor never aborts
        h.player.getTime.assert_not_called()
        h.cleanup()

    def test_playback_error_during_start_wait_returns_without_keepalive(self):
        h = _Harness()
        h.player.onPlayBackError()
        h.player.isPlaying = MagicMock(return_value=True)
        h.player.wait_for_playback(timeout=5)
        h.player.isPlaying.assert_not_called()
        h.cleanup()

    def test_long_pause_does_not_trip_the_backstop(self):
        """Paused time must not count: the script has to stay alive for the
        stop callback, or the resume point is lost."""
        h = _Harness()
        h.player._av_started = True
        h.player.getTime = MagicMock(return_value=50.0)
        h.player.getTotalTime = MagicMock(return_value=100.0)
        h.player.isPlaying = MagicMock(return_value=True)
        ticks = []

        def tick(timeout=None):
            ticks.append(1)
            if len(ticks) == 1:
                h.player.onPlayBackPaused()
            if len(ticks) == 2000:  # well past duration + 900s
                h.player.onPlayBackStopped()
            return False

        h.player._monitor.waitForAbort = tick
        h.player.wait_for_playback()
        assert len(ticks) == 2000
        assert h.state.get_state('ep:x|S01E01')['resume_seconds'] == 50
        h.cleanup()

    def test_backstop_still_ends_a_stuck_stream_after_resume(self):
        h = _Harness()
        h.player._av_started = True
        h.player.getTime = MagicMock(return_value=50.0)
        h.player.getTotalTime = MagicMock(return_value=100.0)
        h.player.isPlaying = MagicMock(return_value=True)
        h.player.onPlayBackPaused()
        h.player.onPlayBackResumed()
        h.player._monitor.waitForAbort = MagicMock(return_value=False)
        h.player.wait_for_playback()
        assert h.player._monitor.waitForAbort.call_count == 1001
        h.cleanup()
