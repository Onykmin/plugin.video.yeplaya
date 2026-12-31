#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Playback: state-key derivation from play-URL params, cross-process download lock."""
import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

import tests.conftest  # noqa: F401 — installs Kodi mocks
from lib import playback


@pytest.mark.parametrize('params, expected', [
    # season/episode 0 are real (specials) and must not fall back to file:
    ({'series': 's', 'season': 0, 'episode': 0, 'ident': 'x'}, 'ep:s|S00E00'),
    # URL params arrive as strings
    ({'series': 's', 'season': '0', 'episode': '0', 'ident': 'x'}, 'ep:s|S00E00'),
    ({'series': 's', 'season': '', 'episode': 0, 'ident': 'x'}, 'file:x'),
    ({'ident': 'x'}, 'file:x'),
    ({'movie_key': 'inception|2010', 'ident': 'x'}, 'mv:inception|2010'),
])
def test_build_state_key(params, expected):
    assert playback._build_state_key(params) == expected


class TestCrossProcessDownloadLock:
    """The cross-process flock guard (Kodi runs each call in its own process)."""

    @pytest.fixture
    def pb(self, tmp_path, monkeypatch):
        if playback._fcntl is None:
            pytest.skip("no fcntl on this platform")
        monkeypatch.setattr(playback, 'translatePath', lambda p: str(tmp_path) + '/')
        return playback

    def test_second_acquire_blocks_while_held(self, pb):
        h1 = pb._acquire_cross_process_lock('ID1')
        assert h1 not in (None, 'noflock')
        assert pb._acquire_cross_process_lock('ID1') is None, "held lock must block"
        h1.close()
        h2 = pb._acquire_cross_process_lock('ID1')
        assert h2 not in (None, 'noflock'), "lock re-acquirable after release"
        h2.close()

    def test_distinct_idents_independent(self, pb):
        a = pb._acquire_cross_process_lock('A')
        b = pb._acquire_cross_process_lock('B')
        assert a not in (None, 'noflock') and b not in (None, 'noflock')
        a.close()
        b.close()

    def test_bad_lock_path_degrades_not_blocks(self, monkeypatch):
        """A missing/unwritable lock dir must NOT wedge downloads: degrade."""
        monkeypatch.setattr(playback, 'translatePath', lambda p: '/nonexistent_dir_xyz_zzz/')
        assert playback._acquire_cross_process_lock('X') == 'noflock'


class TestPlayEntry:
    """play(): every failure path must resolve the handle as failed (no hung
    spinner) and the happy path must hand the derived state key to playback."""

    @pytest.fixture
    def seams(self, monkeypatch):
        from unittest.mock import MagicMock
        s = type('S', (), {})()
        s.resolve = MagicMock()
        s.popinfo = MagicMock()
        s.set_resolved = MagicMock()
        monkeypatch.setattr(playback, 'resolve_and_play', s.resolve)
        monkeypatch.setattr(playback, 'popinfo', s.popinfo)
        monkeypatch.setattr(playback.xbmcplugin, 'setResolvedUrl', s.set_resolved)
        monkeypatch.setattr(playback, 'revalidate', lambda: 'tok')
        return s

    def test_success_passes_token_and_state_key(self, seams):
        playback.play({'ident': 'abc', 'name': 'f.mkv', 'series': 'show',
                       'season': '1', 'episode': '2'})
        seams.resolve.assert_called_once_with('abc', 'f.mkv', 'tok',
                                              state_key='ep:show|S01E02')
        seams.set_resolved.assert_not_called()

    def test_no_token_fails_resolve_without_a_second_toast(self, seams, monkeypatch):
        monkeypatch.setattr(playback, 'revalidate', lambda: None)
        playback.play({'ident': 'abc', 'name': 'f.mkv'})
        seams.resolve.assert_not_called()
        seams.popinfo.assert_not_called()  # revalidate already said why
        assert seams.set_resolved.call_args[0][1] is False

    def test_missing_ident_fails_resolve_without_playing(self, seams):
        playback.play({'name': 'f.mkv'})
        seams.resolve.assert_not_called()
        assert seams.set_resolved.call_args[0][1] is False

    def test_unexpected_error_notifies_and_fails_resolve(self, seams):
        seams.resolve.side_effect = RuntimeError('boom')
        playback.play({'ident': 'abc', 'name': 'f.mkv'})
        seams.popinfo.assert_called_once()
        assert seams.set_resolved.call_args[0][1] is False


class TestDownloadIntegrity:
    """_do_download must only ever produce a complete file of the right content."""

    @pytest.fixture
    def dl(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock
        addon = MagicMock()
        addon.getSetting.side_effect = {'dfolder': str(tmp_path)}.get
        addon.getLocalizedString.side_effect = str
        monkeypatch.setattr(playback, '_addon', addon)
        monkeypatch.setattr(playback.xbmcvfs, 'exists', lambda p: True)
        monkeypatch.setattr(playback, 'popinfo', MagicMock())
        monkeypatch.setattr(playback, 'getlink', lambda *a: 'https://host/f')
        info = MagicMock()
        info.find.return_value.text = 'Film.mkv'
        monkeypatch.setattr(playback, 'getinfo', lambda *a: info)
        session = MagicMock()
        monkeypatch.setattr(playback, '_session', session)

        def run(ident, *replies):
            responses = []
            for status, body, length in replies:
                r = MagicMock(status_code=status, headers={'content-length': str(length)})
                if status >= 400:
                    r.raise_for_status.side_effect = playback.requests.exceptions.HTTPError(status)
                r.iter_content.return_value = [body]
                responses.append(r)
            session.get.reset_mock()
            session.get.side_effect = responses
            playback._do_download({'ident': ident}, 'tok')
            return {f.name: f.read_bytes() for f in tmp_path.iterdir()}

        run.session = session
        run.info = info
        return run

    def test_name_near_the_filesystem_limit_still_downloads(self, dl):
        name = 'x' * 241 + '.mkv'  # 245 bytes, limit is 255
        dl.info.find.return_value.text = name
        assert dl('a' * 20, (200, b'ok', 2)) == {name: b'ok'}

    def test_http_error_page_is_not_saved_as_the_file(self, dl):
        assert dl('a', (404, b'<html>', 6)) == {}

    def test_short_read_keeps_part_and_resumes(self, dl):
        assert dl('a', (200, b'0123', 8)) == {'a.part': b'0123'}
        assert dl('a', (206, b'4567', 4)) == {'Film.mkv': b'01234567'}
        assert dl.session.get.call_args.kwargs['headers'] == {'Range': 'bytes=4-'}

    def test_partial_of_another_file_with_same_name_is_not_appended_to(self, dl):
        dl('a', (200, b'AAAA', 8))
        files = dl('b', (200, b'BBBB', 4))
        assert dl.session.get.call_args.kwargs['headers'] == {}
        assert files == {'Film.mkv': b'BBBB', 'a.part': b'AAAA'}

    def test_unsatisfiable_range_restarts_from_zero(self, dl):
        dl('a', (200, b'0123', 8))
        assert dl('a', (416, b'', 0), (200, b'fresh', 5)) == {'Film.mkv': b'fresh'}

    @pytest.mark.parametrize('reply, reason', [
        ((404, b'', 0), '30110'),        # server refused
        ((200, b'0123', 8), '30114'),    # stream ended early
    ])
    def test_failure_toast_names_the_reason_and_file(self, dl, reply, reason):
        dl('a', reply)
        text = playback.popinfo.call_args.args[0]
        assert reason in text and text.endswith(' - Film.mkv')

    def test_failed_remote_write_is_reported_not_completed(self, dl, monkeypatch):
        from unittest.mock import MagicMock
        monkeypatch.setattr(playback.os.path, 'exists', lambda p: False)  # non-local folder
        monkeypatch.setattr(playback.xbmcvfs, 'File',
                            lambda *a: MagicMock(write=lambda data: False))
        dl('a', (200, b'ok', 2))
        assert '30116' in playback.popinfo.call_args.args[0]
