# -*- coding: utf-8 -*-
# Module: default
# Author: cache
# Created on: 10.5.2020
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

import sys
import traceback
from urllib.parse import parse_qsl

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from lib.routing import router

# Actions Kodi opens as a resolve: an unhandled error must answer them with
# setResolvedUrl(False), every other action with endOfDirectory(False), or the
# spinner stays up. 'random_episode' is absent on purpose: its row is not
# playable and it hands off via PlayMedia (lib/series_ui.py:_play_via_handoff).
_RESOLVE_ACTIONS = {'play', 'select_version', 'select_movie_version',
                    'newsearch', 'random_movie'}

if __name__ == '__main__':
    try:
        if len(sys.argv) > 2:
            router(sys.argv[2][1:])
        else:
            xbmc.log("yeplaya: Invalid arguments", xbmc.LOGERROR)
    except Exception as e:
        xbmc.log("yeplaya fatal error: " + str(e), xbmc.LOGERROR)
        traceback.print_exc()
        # Last resort: each step is guarded, the failure path must never raise.
        try:
            xbmcgui.Dialog().notification(
                'Ye-Playa',
                '{} ({})'.format(xbmcaddon.Addon().getLocalizedString(30117),
                                 type(e).__name__),
                xbmcgui.NOTIFICATION_ERROR)
        except Exception:
            pass
        try:
            handle = int(sys.argv[1])
            action = dict(parse_qsl(sys.argv[2][1:])).get('action', '') \
                if len(sys.argv) > 2 else ''
            if action in _RESOLVE_ACTIONS:
                xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
            else:
                xbmcplugin.endOfDirectory(handle, succeeded=False)
        except Exception:
            pass
