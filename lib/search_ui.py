# -*- coding: utf-8 -*-
# Module: search_ui
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Search, display series list, and new search UI functions."""

import xbmc
import xbmcgui
import xbmcplugin

from lib.api import api, parse_xml, is_ok, revalidate
from lib.utils import todict, get_url, popinfo, ask, tolistitem, get_handle, get_addon, set_webshare_id, set_video_info, apply_playback_state
from lib.cache import loadsearch, storesearch, build_cache_key, cache_set
from lib.state import build_mv_state_key, get_states, resolve_state_key
from lib.grouping import fetch_and_group_series
from lib.search import calculate_search_relevance
from lib.logging import log_debug
from lib.ui import NONE_WHAT, CATEGORIES, SORTS
from lib.favorites_ui import add_favorite_context_entry

_handle = get_handle()
_addon = get_addon()

_ITEMS_PER_PAGE = 25


def _setting_int(key, default):
    """Read int setting with fallback for empty/garbage values."""
    try:
        raw = _addon.getSetting(key)
        if raw is None or raw == '':
            return default
        return int(raw)
    except (ValueError, TypeError):
        return default


def default_search_url(what):
    """URL of a first-page search for `what` with the user's default filters."""
    return get_url(action='search', what=what,
                   category=CATEGORIES[_setting_int('scategory', 0)],
                   sort=SORTS[_setting_int('ssort', 0)],
                   limit=_setting_int('slimit', 25), offset=0)


def dosearch(token, what, category, sort, limit, offset, params=None):
    """Run a search and render the series view or the flat file list."""
    params = params or {}
    response = api('search',{'what':'' if what == NONE_WHAT else what, 'category':category, 'sort':sort, 'limit': limit, 'offset': offset, 'wst':token, 'maybe_removed':'true'})
    if response is None:
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.endOfDirectory(_handle, succeeded=False)
        return
    xml = parse_xml(response.content)
    if not is_ok(xml):
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.endOfDirectory(_handle)
        return

    files = [todict(file) for file in xml.iter('file')]
    if not files and offset == 0:
        popinfo(_addon.getLocalizedString(30108), icon=xbmcgui.NOTIFICATION_INFO)
        xbmcplugin.endOfDirectory(_handle)
        return

    try:
        total = int(xml.find('total').text)
    except (AttributeError, ValueError, TypeError):
        total = None

    # default_view setting: '0' = series view, anything else = flat.
    flat = 'flat' in params or _addon.getSetting('default_view') != '0'
    # The series view paginates with 'page', the flat view with 'offset'.
    if not flat and files and (offset == 0 or 'page' in params):
        grouped = fetch_and_group_series(token, what, category, sort,
                                         first_page_files=files, first_page_total=total)
        if grouped and (grouped['series'] or grouped.get('movies')):
            cache_set(build_cache_key(what, category, sort), grouped)
            display_series_list(grouped, what, category, sort, limit,
                                int(params.get('page', 0)))
            return

    if offset > 0: #prev page
        listitem = xbmcgui.ListItem(label=_addon.getLocalizedString(30206))
        listitem.setArt({'icon': 'DefaultAddonsSearch.png'})
        xbmcplugin.addDirectoryItem(_handle, get_url(action='search', what=what, category=category, sort=sort, limit=limit, offset=max(offset - limit, 0), flat=1), listitem, True)

    for item in files:
        commands = [(_addon.getLocalizedString(30214), 'RunPlugin(' + get_url(action='toqueue', toqueue=item['ident']) + ')')]
        listitem = tolistitem(item,commands)
        xbmcplugin.addDirectoryItem(_handle, get_url(action='play',ident=item['ident'],name=item['name']), listitem, False)

    if total is not None and offset + limit < total: #next page
        listitem = xbmcgui.ListItem(label=_addon.getLocalizedString(30207))
        listitem.setArt({'icon': 'DefaultAddonsSearch.png'})
        xbmcplugin.addDirectoryItem(_handle, get_url(action='search', what=what, category=category, sort=sort, limit=limit, offset=offset+limit), listitem, True)

    xbmcplugin.endOfDirectory(_handle)


def _queue_command(ident):
    return (_addon.getLocalizedString(30214),
            'RunPlugin(' + get_url(action='toqueue', toqueue=ident) + ')')


def _add_series_row(series_name, series_data, what, category, sort):
    seasons = series_data['seasons']
    season_count = len(seasons)
    episode_count = series_data['total_episodes']
    display_name = series_data.get('display_name', series_name.title())
    single = season_count == 1 and episode_count == 1

    # A lone episode with a lone version is shown as a plain file.
    if single:
        season_num, episodes = next(iter(seasons.items()))
        ep_num, versions = next(iter(episodes.items()))
        if not versions:
            return
        if len(versions) == 1:
            ep_data = versions[0]
            listitem = tolistitem(ep_data, [_queue_command(ep_data['ident'])])
            listitem.setLabel(display_name)
            xbmcplugin.addDirectoryItem(_handle,
                get_url(action='play', ident=ep_data['ident'], name=ep_data['name'],
                        series=series_name, season=season_num, episode=ep_num),
                listitem, False)
            return

    season_word = _addon.getLocalizedString(30414 if season_count == 1 else 30415)
    episode_word = _addon.getLocalizedString(30416 if episode_count == 1 else 30417)
    listitem = xbmcgui.ListItem(label='{0} ({1} {2}, {3} {4})'.format(
        display_name, season_count, season_word, episode_count, episode_word))
    listitem.setArt({'icon': 'DefaultTVShows.png'})

    if not single:
        listitem.addContextMenuItems([add_favorite_context_entry({
            'type': 'series',
            'canonical_key': series_name,
            'aliases': series_data.get('aliases'),
            'display_name': display_name,
            'search_query': what,
            'category': category,
            'sort': sort,
        })])

    url_params = {'series': series_name, 'what': what, 'category': category, 'sort': sort}
    url = get_url(action='browse_series', **{k: v for k, v in url_params.items() if v})
    xbmcplugin.addDirectoryItem(_handle, url, listitem, True)


def _add_movie_row(movie_key, movie_data, what, category, sort):
    versions = movie_data['versions']
    year = movie_data['year']
    display_name = movie_data['display_name']

    label = f"{display_name} ({year})"
    if len(versions) > 1:
        label += f" [{len(versions)} {_addon.getLocalizedString(30419)}]"

    listitem = xbmcgui.ListItem(label=label)
    listitem.setArt({'icon': 'DefaultVideo.png'})
    if movie_data.get('plot'):
        set_video_info(listitem, {'plot': movie_data['plot']})

    state_key = resolve_state_key({'canonical_key': movie_key,
                                   'idents': [v.get('ident') for v in versions]},
                                  movie_data.get('aliases'))
    state_cmds = apply_playback_state(listitem, state_key)
    fav_entry = add_favorite_context_entry({
        'type': 'movie',
        'canonical_key': movie_key,
        'aliases': movie_data.get('aliases'),
        'display_name': display_name,
        'search_query': what,
        'year': year,
        'category': category,
        'sort': sort,
    })
    listitem.addContextMenuItems(state_cmds + [fav_entry])
    listitem.setProperty('IsPlayable', 'true')
    set_webshare_id(listitem, versions[0]['ident'])

    if len(versions) == 1:
        url = get_url(action='play', ident=versions[0]['ident'],
                      name=versions[0]['name'], movie_key=movie_key)
    else:
        url = get_url(action='select_movie_version', movie_key=movie_key,
                      what=what, category=category, sort=sort)
    xbmcplugin.addDirectoryItem(_handle, url, listitem, False)


def display_series_list(grouped, what, category, sort, limit, page=0):
    """Display list of series with counts."""
    log_debug("=== DISPLAY_SERIES_LIST called with page={} ===".format(page))
    xbmcplugin.setContent(_handle, 'tvshows')

    # Series, movies and ungrouped files in one list, sorted by relevance.
    # NONE_WHAT (Newest / Biggest browse) is not a query: scoring against it
    # would scramble the alphabetical order.
    has_query = bool(what) and what != NONE_WHAT
    all_items = []

    for item_type, bucket in (('series', grouped['series']),
                              ('movie', grouped.get('movies') or {})):
        for k, v in bucket.items():
            score = calculate_search_relevance(v['display_name'], what, k) if has_query else -1
            all_items.append((item_type, k, v, score))

    for file_data in grouped.get('non_series') or []:
        score = calculate_search_relevance(file_data['name'], what) if has_query else -1
        all_items.append(('file', file_data['name'], file_data, score))

    if has_query:
        all_items.sort(key=lambda x: (-x[3], x[0] != 'movie', x[1]))
    else:
        all_items.sort(key=lambda x: x[2].get('display_name', x[2].get('name', '')).lower())

    total_items = len(all_items)
    total_pages = max(1, (total_items + _ITEMS_PER_PAGE - 1) // _ITEMS_PER_PAGE)

    original_page = page
    page = min(max(page, 0), total_pages - 1)
    if page != original_page:
        log_debug("Page {} out of bounds, clamped to {}".format(original_page, page))
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)

    start_idx = page * _ITEMS_PER_PAGE
    end_idx = start_idx + _ITEMS_PER_PAGE

    # Back to search menu button (only on page 2+, since ".." works on page 1)
    if page > 0:
        back_url = get_url(action='goto_page', target_url=get_url(action='search'))
        listitem = xbmcgui.ListItem(label='[{}]'.format(_addon.getLocalizedString(30400)))
        listitem.setArt({'icon': 'DefaultFolderBack.png'})
        listitem.setProperty('IsPlayable', 'false')
        xbmcplugin.addDirectoryItem(_handle, back_url, listitem, False)

    # Flat-view switch. goto_page REPLACES this listing; a plain folder link
    # would stack both views of one search, needing two Backs to leave.
    flat_url = get_url(action='search', what=what, category=category,
                       sort=sort, limit=limit, flat=1)
    listitem = xbmcgui.ListItem(label='[{}]'.format(_addon.getLocalizedString(30401)))
    listitem.setArt({'icon': 'DefaultFile.png'})
    listitem.setProperty('IsPlayable', 'false')
    xbmcplugin.addDirectoryItem(_handle,
        get_url(action='goto_page', target_url=flat_url),
        listitem, False)

    page_items = all_items[start_idx:end_idx]
    # Prime playback state for this page's movie rows in one batched query.
    movie_keys = [k for t, k, _d, _s in page_items if t == 'movie']
    if movie_keys:
        get_states([build_mv_state_key(k) for k in movie_keys])

    for item_type, key, data, _score in page_items:
        if item_type == 'series':
            _add_series_row(key, data, what, category, sort)
        elif item_type == 'movie':
            _add_movie_row(key, data, what, category, sort)
        else:
            listitem = tolistitem(data, [_queue_command(data['ident'])])
            xbmcplugin.addDirectoryItem(_handle,
                get_url(action='play', ident=data['ident'], name=data['name']),
                listitem, False)

    if end_idx < total_items:
        next_url = get_url(action='search', what=what, category=category,
                           sort=sort, limit=limit, page=page+1)
        log_debug("Creating NEXT page button (direct): {}".format(next_url))
        listitem = xbmcgui.ListItem(label='[{}]'.format(_addon.getLocalizedString(30402)))
        listitem.setArt({'icon': 'DefaultAddonsSearch.png'})
        xbmcplugin.addDirectoryItem(_handle, next_url, listitem, True)

    xbmcplugin.endOfDirectory(_handle)


def search(params):
    log_debug("search() called with params: {}".format(params))
    xbmcplugin.setPluginCategory(_handle, _addon.getAddonInfo('name') + " \\ " + _addon.getLocalizedString(30201))
    token = revalidate()

    what = params.get('what')
    if what is not None:
        log_debug("what from params: {}".format(what))
        category = params['category'] if 'category' in params else CATEGORIES[_setting_int('scategory', 0)]
        sort = params['sort'] if 'sort' in params else SORTS[_setting_int('ssort', 0)]
        limit = int(params['limit']) if 'limit' in params else _setting_int('slimit', 25)
        offset = int(params['offset']) if 'offset' in params else 0
        # History only on first entry: 'page' or 'offset' means pagination.
        if offset == 0 and 'page' not in params and what != NONE_WHAT:
            storesearch(what)
        xbmcplugin.setContent(_handle, 'files')
        dosearch(token, what, category, sort, limit, offset, params)
        return

    listitem = xbmcgui.ListItem(label=_addon.getLocalizedString(30205))
    listitem.setArt({'icon': 'DefaultAddSource.png'})
    xbmcplugin.addDirectoryItem(_handle, get_url(action='newsearch'), listitem, False)

    if 'true' == _addon.getSetting('random_movie'):
        listitem = xbmcgui.ListItem(label=_addon.getLocalizedString(30446))
        listitem.setArt({'icon': 'DefaultPlaylist.png'})
        xbmcplugin.addDirectoryItem(_handle, get_url(action='random_movie'), listitem, False)

    for s in loadsearch():
        listitem = xbmcgui.ListItem(label=s)
        listitem.setArt({'icon': 'DefaultAddonsSearch.png'})
        listitem.addContextMenuItems([
            (_addon.getLocalizedString(30213), 'RunPlugin(' + get_url(action='remove_search',remove=s) + ')'),
            add_favorite_context_entry({'type': 'search', 'query': s}),
        ])
        xbmcplugin.addDirectoryItem(_handle, get_url(action='search',what=s), listitem, True)
    xbmcplugin.endOfDirectory(_handle, cacheToDisc=False)


def newsearch(params):
    """Handle new search: keyboard prompt, store term, navigate to results.

    The menu row is not a folder, so Kodi invokes this via PlayMedia and
    expects setResolvedUrl, not endOfDirectory. succeeded=False means "nothing
    to play", letting Container.Update win without a parent-path race.
    """
    what = ask(None)
    if not what:
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return
    storesearch(what)
    url = default_search_url(what)
    xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
    xbmc.executebuiltin("Container.Update({})".format(url))
