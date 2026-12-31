#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lib.search_ui.dosearch: every exit closes the directory, with the right toast.

  1. response is None          -> API error toast, endOfDirectory
  2. empty files at offset 0   -> 30108, endOfDirectory
  3. is_ok(xml) False          -> 30112, endOfDirectory
  4. flat render               -> no toast, endOfDirectory
  5. series render             -> display_series_list owns endOfDirectory
"""

import unittest
import unittest.mock as mock

import tests.conftest  # noqa: F401 — installs Kodi mocks

import lib.search_ui as search_ui
import lib.utils as utils


def _make_response(xml_bytes):
    resp = mock.MagicMock()
    resp.content = xml_bytes
    return resp


_OK_EMPTY_XML = (
    b'<response><status>OK</status><total>0</total></response>'
)

_OK_ONE_FILE_XML = (
    b'<response><status>OK</status><total>1</total>'
    b'<file><ident>abc123</ident><name>Some.Movie.2020.1080p.mkv</name>'
    b'<size>123456</size></file>'
    b'</response>'
)

_NOT_OK_XML = (
    b'<response><status>FATAL</status></response>'
)


class DosearchTestBase(unittest.TestCase):
    def setUp(self):
        self._saved_api = search_ui.api
        self._saved_display_series_list = search_ui.display_series_list
        self._saved_fetch_and_group_series = search_ui.fetch_and_group_series
        self._saved_popinfo = search_ui.popinfo
        self._saved_utils_popinfo = utils.popinfo
        self._saved_get_addon_setting = search_ui._addon.getSetting

        self.popinfo_calls = []
        # notify_api_error looks popinfo up in lib.utils at call time.
        search_ui.popinfo = utils.popinfo = (
            lambda message, **kw: self.popinfo_calls.append(message))

        xbmcplugin_mod = search_ui.xbmcplugin
        self._saved_end_of_directory = xbmcplugin_mod.endOfDirectory
        self.end_of_directory_calls = []
        xbmcplugin_mod.endOfDirectory = lambda *a, **k: self.end_of_directory_calls.append((a, k))

        self._saved_add_directory_item = xbmcplugin_mod.addDirectoryItem
        xbmcplugin_mod.addDirectoryItem = lambda *a, **k: None

        # Force flat view by default so tests aren't tripped by the series
        # grouping path unless explicitly testing it. default_view='1' means
        # "Flat" per dosearch's own logic (prefer_series = default_view=='0').
        self._settings = {'default_view': '1'}
        search_ui._addon.getSetting = lambda key: self._settings.get(key, '')

    def tearDown(self):
        search_ui.api = self._saved_api
        search_ui.display_series_list = self._saved_display_series_list
        search_ui.fetch_and_group_series = self._saved_fetch_and_group_series
        search_ui.popinfo = self._saved_popinfo
        utils.popinfo = self._saved_utils_popinfo
        search_ui._addon.getSetting = self._saved_get_addon_setting
        search_ui.xbmcplugin.endOfDirectory = self._saved_end_of_directory
        search_ui.xbmcplugin.addDirectoryItem = self._saved_add_directory_item


    def _search(self):
        search_ui.dosearch('tok', 'foo', '', '', 25, 0)

    def _toasts(self, *ids):
        self.assertEqual(self.popinfo_calls,
                         [search_ui._addon.getLocalizedString(i) for i in ids])


class TestExitsWithoutListing(DosearchTestBase):
    def test_response_none(self):
        search_ui.api = lambda *a, **k: None
        self._search()
        self._toasts(30107)
        self.assertEqual(len(self.end_of_directory_calls), 1)
        self.assertIs(self.end_of_directory_calls[0][1]['succeeded'], False)

    def test_empty_at_offset_zero(self):
        search_ui.api = lambda *a, **k: _make_response(_OK_EMPTY_XML)
        self._search()
        self._toasts(30108)
        self.assertEqual(len(self.end_of_directory_calls), 1)

    def test_not_ok_xml(self):
        search_ui.api = lambda *a, **k: _make_response(_NOT_OK_XML)
        self._search()
        self._toasts(30112)
        self.assertEqual(len(self.end_of_directory_calls), 1)


class TestFlatRender(DosearchTestBase):
    def test_flat_render_closes_directory_without_toast(self):
        search_ui.api = lambda *a, **k: _make_response(_OK_ONE_FILE_XML)
        self._search()
        self._toasts()
        self.assertEqual(len(self.end_of_directory_calls), 1)


class TestSeriesRender(DosearchTestBase):
    def setUp(self):
        super(TestSeriesRender, self).setUp()
        # Prefer series view: default_view='0' means prefer_series=True.
        self._settings['default_view'] = '0'
        self.display_calls = []
        search_ui.display_series_list = lambda *a, **k: self.display_calls.append((a, k))
        grouped = {
            'series': {'some show': {
                'display_name': 'Some Show',
                'seasons': {1: {1: [{'ident': 'abc123', 'name': 'file.mkv'}]}},
                'total_episodes': 1,
            }},
            'movies': {},
        }
        search_ui.fetch_and_group_series = lambda *a, **k: grouped

    def test_series_render_delegates_and_does_not_close_twice(self):
        search_ui.api = lambda *a, **k: _make_response(_OK_ONE_FILE_XML)
        self._search()
        self._toasts()
        self.assertEqual(len(self.display_calls), 1)
        self.assertEqual(self.end_of_directory_calls, [])


if __name__ == '__main__':
    unittest.main()
