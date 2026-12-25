# -*- coding: utf-8 -*-
# Module: series_ui
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Series browsing, version selection, and movie UI functions."""

import random

import xbmc
import xbmcgui
import xbmcplugin

from lib.api import revalidate
from lib.utils import get_url, popinfo, tolistitem, get_handle, get_addon, set_webshare_id, apply_playback_state
from lib.state import state_key_for, build_mv_state_key, resolve_state_key
from lib.keys import normalize_series_key, normalize_movie_key, identity_set
from lib.parsing import parse_quality_metadata
from lib.cache import get_or_fetch_grouped, save_random_played, load_random_played
from lib.grouping import deduplicate_versions, _safe_size
from lib.metadata import enrich_file_metadata
from lib.logging import log_debug
from lib.playback import resolve_and_play
from lib.ui import _build_version_metadata

_handle = get_handle()
_addon = get_addon()


def _resolve_drifted_key(bucket, stored_key, fav_display_name, normalize):
    """Resolve a favorite's (possibly drifted) key to a live grouping bucket key.

    Dual-name detection can emit a different canonical_key from one fetch to
    the next, so a favorite's stored key may be absent from the current
    `bucket` (grouped['series'] or grouped['movies']). Resolution order:

    1. The key itself.
    2. An alias — a key the live group was merged from (its `aliases`), i.e. a
       key an older, order-dependent merge may have chosen as the survivor.
    3. The same '|' parts in another order.
    4. Normalized-key equality — the same identity the favorites/state layers
       use; collapses dual-name prefix drift (e.g. "mestecko|south park" and
       "tucnak|south park" both normalize to "south park"). It comes after the
       above: "povstalci|star wars" must not open plain "star wars".
    5. Normalized identity of an alias.
    6. Case-insensitive EXACT display_name match — last resort for the case
       where the aliases differ so much the normalized keys can't bridge.

    Substring matching is deliberately NOT used: it wrongly conflated sibling
    titles like "Panic" and "Panic at the Disco". Returns the matched live key,
    or the original stored_key if nothing matches.
    """
    if not bucket or stored_key in bucket:
        return stored_key
    if stored_key:
        for k, v in bucket.items():
            if stored_key in (v.get('aliases') or ()):
                return k
        parts = sorted(stored_key.split('|'))
        for k in bucket:
            if sorted(k.split('|')) == parts:
                return k
    target_norm = normalize(stored_key) if stored_key else None
    if target_norm:
        for k in bucket:
            if normalize(k) == target_norm:
                return k
    if target_norm:
        for k, v in bucket.items():
            if target_norm in identity_set(k, v.get('aliases'), normalize):
                return k
    target_name = (fav_display_name or '').lower()
    if target_name:
        for k, v in bucket.items():
            display = (v.get('display_name') or '').lower()
            if display and display == target_name:
                return k
    return stored_key


def _add_random_episode_row(label_id, **url_params):
    listitem = xbmcgui.ListItem(label=_addon.getLocalizedString(label_id))
    listitem.setArt({'icon': 'DefaultTVShows.png'})
    # Deliberately NO IsPlayable property ('false' is not the same and broke the
    # dialog). With IsPlayable='true' Kodi treats the click as playback and, as
    # nothing gets resolved, tears the playlist down - killing the episode
    # _play_via_handoff had just started.
    xbmcplugin.addDirectoryItem(_handle, get_url(action='random_episode', **url_params),
                                listitem, False)


def browse_series(params):
    """Display seasons for selected series."""
    series_name = params.get('series')
    if not series_name:
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.endOfDirectory(_handle)
        return
    xbmcplugin.setPluginCategory(_handle, series_name)
    xbmcplugin.setContent(_handle, 'seasons')

    token = revalidate()
    _, grouped = get_or_fetch_grouped(params, token, check_key=series_name, check_type='series')

    # A favorite's stored key may have drifted out of the current grouping.
    if grouped and series_name not in grouped.get('series', {}):
        series_name = _resolve_drifted_key(
            grouped.get('series', {}), series_name,
            params.get('fav_display_name'), normalize_series_key)

    if not grouped or series_name not in grouped.get('series', {}):
        popinfo(_addon.getLocalizedString(30431), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.endOfDirectory(_handle)
        return

    series_data = grouped['series'][series_name]

    if 'true' == _addon.getSetting('random_episode') and series_data.get('total_episodes', 0) > 0:
        _add_random_episode_row(30434, series=series_name, what=params['what'],
                                category=params.get('category'), sort=params.get('sort'))

    for season_num in sorted(series_data['seasons'].keys()):
        episodes = series_data['seasons'][season_num]
        episode_count = len(episodes)
        episode_word = _addon.getLocalizedString(30416 if episode_count == 1 else 30417)
        label = _addon.getLocalizedString(30403).format(
            season_num, episode_count, episode_word)

        listitem = xbmcgui.ListItem(label=label)
        listitem.setArt({'icon': 'DefaultTVShows.png'})

        url = get_url(action='browse_season', series=series_name,
                     season=season_num, what=params['what'],
                     category=params.get('category'),
                     sort=params.get('sort'))
        xbmcplugin.addDirectoryItem(_handle, url, listitem, True)

    xbmcplugin.endOfDirectory(_handle)


def browse_season(params):
    """Display episodes for selected season."""
    token = revalidate()

    series_name = params['series']
    try:
        season_num = int(params['season'])
    except (ValueError, TypeError, KeyError):
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.endOfDirectory(_handle)
        return
    category = params.get('category', '')
    sort_val = params.get('sort', '')

    xbmcplugin.setPluginCategory(_handle,
        _addon.getLocalizedString(30404).format(series_name, season_num))
    xbmcplugin.setContent(_handle, 'episodes')

    _, grouped = get_or_fetch_grouped(params, token, check_key=series_name, check_type='series')

    if grouped and series_name in grouped.get('series', {}):
        series_data = grouped['series'][series_name]

        if season_num in series_data['seasons']:
            episodes_dict = series_data['seasons'][season_num]

            if 'true' == _addon.getSetting('random_episode') and episodes_dict:
                _add_random_episode_row(30435, series=series_name, season=season_num,
                                        what=params['what'], category=category, sort=sort_val)

            for ep_num in sorted(episodes_dict.keys()):
                versions = episodes_dict[ep_num]

                if not versions:
                    continue

                label = _addon.getLocalizedString(30405).format(ep_num)

                if len(versions) == 1:
                    ep_data = versions[0]
                    commands = []
                    commands.append((
                        _addon.getLocalizedString(30214),
                        'RunPlugin(' + get_url(
                            action='toqueue', toqueue=ep_data['ident']) + ')'
                    ))

                    listitem = tolistitem(ep_data, commands)
                    listitem.setLabel(label)
                    xbmcplugin.addDirectoryItem(_handle,
                        get_url(action='play', ident=ep_data['ident'],
                               name=ep_data['name'],
                               series=series_name, season=season_num,
                               episode=ep_num),
                        listitem, False)
                else:
                    label = _addon.getLocalizedString(30406).format(ep_num, len(versions))

                    listitem = xbmcgui.ListItem(label=label)
                    listitem.setProperty('IsPlayable', 'true')
                    set_webshare_id(listitem, versions[0]['ident'])
                    if versions[0].get('img'):
                        listitem.setArt({'thumb': versions[0]['img']})

                    ep_state_key = resolve_state_key({
                        'series_name': series_name,
                        'season': season_num,
                        'episode': ep_num,
                        'idents': [v.get('ident') for v in versions],
                        'legacy_movie_key': next(
                            (v['legacy_movie_key'] for v in versions if v.get('legacy_movie_key')), None),
                    }, series_data.get('aliases'))
                    state_cmds = apply_playback_state(listitem, ep_state_key)

                    commands = []
                    for v in versions:
                        commands.append((
                            _addon.getLocalizedString(30214),
                            'RunPlugin(' + get_url(
                                action='toqueue', toqueue=v['ident']) + ')'
                        ))
                    commands.extend(state_cmds)
                    listitem.addContextMenuItems(commands)

                    url = get_url(action='select_version', series=series_name,
                                 season=season_num, episode=ep_num,
                                 what=params['what'], category=category,
                                 sort=sort_val)

                    xbmcplugin.addDirectoryItem(_handle, url, listitem, False)

    xbmcplugin.endOfDirectory(_handle)


def _rank_versions(versions):
    """Order versions best-first: file size, then quality score as tiebreak.

    Size-first is the pick lists' long-standing order; it deliberately differs
    from grouping._version_sort_key (quality first), which feeds merging.
    `quality_meta` comes from the filename, so ranking costs no API call.
    """
    for v in versions:
        if 'quality_meta' not in v:
            v['quality_meta'] = parse_quality_metadata(v.get('name', ''))

    versions.sort(
        key=lambda v: (_safe_size(v), v.get('quality_meta', {}).get('quality_score', 50)),
        reverse=True)

    return versions


def _prepare_episode_versions(versions, token):
    """Rank in place, then enrich the top five (one API call each).

    Used by both version pickers (episode and movie) and the random dialog, on
    an already-deduplicated list, only once the user asks to see it.
    """
    _rank_versions(versions)

    TOP_FILES_TO_ENRICH = 5
    for idx in range(min(TOP_FILES_TO_ENRICH, len(versions))):
        if 'file_info' not in versions[idx]:
            enrich_file_metadata(versions[idx], versions[idx].get('ident'), token)

    return versions


def _enrich_displayed_version(file_dict, token):
    """Fetch track metadata for the one version shown on the Play row."""
    if not file_dict or 'file_info' in file_dict:
        return
    try:
        enrich_file_metadata(file_dict, file_dict.get('ident'), token)
    except Exception as exc:
        log_debug('_enrich_displayed_version failed: {}'.format(exc))


def _build_version_listitems(versions):
    """label = filename, label2 = joined version metadata."""
    listitems = []
    for file_dict in versions:
        label = file_dict.get('name', 'Unknown')
        meta_parts = _build_version_metadata(file_dict)
        listitem = xbmcgui.ListItem(label=label)
        if meta_parts:
            listitem.setLabel2(' | '.join(meta_parts))
        listitems.append(listitem)
    return listitems


def select_version(params):
    """Show popup dialog to select episode version."""
    log_debug('select_version called with params: {}'.format(params))
    token = revalidate()
    log_debug('token: {}'.format('OK' if token else 'NONE'))

    series_name = params['series']
    try:
        season_num = int(params['season'])
        episode_num = int(params['episode'])
    except (ValueError, TypeError, KeyError):
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return
    log_debug('Looking for: {} S{}E{}'.format(series_name, season_num, episode_num))

    _, grouped = get_or_fetch_grouped(params, token, check_key=series_name, check_type='series')
    log_debug('grouped keys: {}'.format(grouped.keys() if grouped else 'EMPTY'))

    versions = []
    if grouped and series_name in grouped.get('series', {}):
        series_data = grouped['series'][series_name]
        if season_num in series_data['seasons']:
            episodes_dict = series_data['seasons'][season_num]
            if episode_num in episodes_dict:
                versions = episodes_dict[episode_num]

    if not versions:
        xbmcgui.Dialog().ok(_addon.getLocalizedString(30407), _addon.getLocalizedString(30408))
        # IsPlayable row: every error path must resolve as failed.
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    versions = deduplicate_versions(versions)
    versions = _prepare_episode_versions(versions, token)
    listitems = _build_version_listitems(versions)

    display_name = grouped.get('series', {}).get(series_name, {}).get('display_name', series_name)
    dialog = xbmcgui.Dialog()
    selected = dialog.select(
        '{0} - S{1:02d}E{2:02d}'.format(display_name, season_num, episode_num),
        listitems, useDetails=True)

    if selected >= 0:
        chosen_file = versions[selected]
        ep_state_key = state_key_for({
            'series_name': series_name,
            'season': season_num,
            'episode': episode_num,
        })
        resolve_and_play(chosen_file['ident'], chosen_file['name'], token, state_key=ep_state_key)
    else:
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())


def select_movie_version(params):
    """Show version selection dialog for movies."""
    token = revalidate()
    movie_key = params.get('movie_key')
    if not movie_key:
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    _, grouped = get_or_fetch_grouped(params, token, check_key=movie_key, check_type='movies')

    # Drifted canonical_key fallback — see browse_series.
    if grouped and movie_key not in grouped.get('movies', {}):
        movie_key = _resolve_drifted_key(
            grouped.get('movies', {}), movie_key,
            params.get('fav_display_name'), normalize_movie_key)

    if not grouped or movie_key not in grouped.get('movies', {}):
        xbmcgui.Dialog().ok(_addon.getLocalizedString(30407), _addon.getLocalizedString(30409))
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    movie_data = grouped['movies'][movie_key]
    versions = movie_data['versions']
    display_name = f"{movie_data['display_name']} ({movie_data['year']})"

    versions = deduplicate_versions(versions)
    versions = _prepare_episode_versions(versions, token)
    listitems = _build_version_listitems(versions)

    dialog = xbmcgui.Dialog()
    selected = dialog.select(display_name, listitems, useDetails=True)
    log_debug('Movie dialog: selected index = {}'.format(selected))

    if selected >= 0:
        selected_version = versions[selected]
        log_debug('Playing movie: {} [ident={}]'.format(selected_version['name'], selected_version['ident']))
        state_key = build_mv_state_key(movie_key)
        resolve_and_play(selected_version['ident'], selected_version['name'], token, state_key=state_key)
    else:
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())


def _flatten_episode_keys(series_data, season_num=None):
    """[(season, episode), ...] for every episode with at least one version.

    Optionally restricted to a single season. Episodes that parsed but ended
    up with an empty version list are skipped — they are not selectable.
    """
    keys = []
    for s_num, episodes_dict in series_data.get('seasons', {}).items():
        if season_num is not None and s_num != season_num:
            continue
        for ep_num, versions in episodes_dict.items():
            if versions:
                keys.append((s_num, ep_num))
    return sorted(keys)


def _pick_random(all_keys, excluded):
    """Pick a uniformly-random unseen key. Returns (key, exhausted).

    Never resets `excluded`: the caller offers "Start over" instead.
    """
    remaining = [k for k in all_keys if k not in excluded]
    if not remaining:
        return None, True
    return random.choice(remaining), False


def _build_dialog_rows(best, season_num, ep_num, pool_state, version_count):
    """Assemble the dialog rows plus the parallel action list.

    Returns (listitems, actions) where actions[i] names what selecting row i
    does, so row order and dispatch can never drift apart.
    """
    listitems = []
    actions = []

    label = 'S{0:02d}E{1:02d} - {2}'.format(season_num, ep_num, best.get('name', 'Unknown'))
    play_item = xbmcgui.ListItem(label=label)
    meta_parts = _build_version_metadata(best)
    if meta_parts:
        play_item.setLabel2(' | '.join(meta_parts))
    listitems.append(play_item)
    actions.append('play')

    if version_count > 1:
        listitems.append(xbmcgui.ListItem(label=_addon.getLocalizedString(30443).format(version_count)))
        actions.append('pick_version')

    if pool_state == 'reroll':
        listitems.append(xbmcgui.ListItem(label=_addon.getLocalizedString(30437)))
        actions.append('reroll')
    elif pool_state == 'start_over':
        start_over_item = xbmcgui.ListItem(label=_addon.getLocalizedString(30442))
        start_over_item.setLabel2(_addon.getLocalizedString(30441))
        listitems.append(start_over_item)
        actions.append('start_over')

    listitems.append(xbmcgui.ListItem(label=_addon.getLocalizedString(30438)))
    actions.append('cancel')

    return listitems, actions


def _random_scope(series_name, season_num):
    """Played-set scope key: one set per series, or per season when restricted."""
    return '{0}|{1}'.format(series_name, 'all' if season_num is None else season_num)


def _random_next_mode():
    """`random_episode_next` setting: 1 = ask, 2 = autoplay, 0 = off/unset."""
    try:
        mode = int(_addon.getSetting('random_episode_next'))
    except (ValueError, TypeError):
        return 0
    return mode if mode in (1, 2) else 0


def _random_next_extra(params, season_num):
    """Extra play-URL params that let a natural end continue the random chain.

    Empty when the setting is off, so the URL (and the Kodi resume bookmark
    keyed on it) is unchanged by default. `what`/`category`/`sort` rebuild the
    grouping in the next process; `rseason` keeps a season-scoped chain.
    """
    if not _random_next_mode():
        return {}
    extra = {'rnd': '1', 'what': params.get('what'), 'category': params.get('category'),
             'sort': params.get('sort'), 'rseason': season_num}
    return {k: v for k, v in extra.items() if v is not None}


def _play_via_handoff(version, series_name=None, season=None, episode=None, extra=None):
    """Play `version` through the normal `play` action via PlayMedia.

    Kodi keys its resume bookmark on the URL that started playback, so
    resolving against the picker's URL collapsed every episode onto one
    bookmark. Do NOT also call setResolvedUrl(False): the failed resolve lands
    in the same playlist and Kodi tears it down, killing the new playback.

    series/season/episode are required for tracking: without all three play()
    records a `file:` key that doesn't follow the episode across versions.
    """
    url = get_url(action='play', ident=version['ident'], name=version['name'],
                  series=series_name, season=season, episode=episode, **(extra or {}))
    xbmc.executebuiltin('PlayMedia({})'.format(url))


def show_random_episode_dialog(params):
    """Pick a random episode and offer Play / Reroll / Cancel in one dialog.

    Series-wide without a `season` param, otherwise that season only. Repeat
    avoidance lives only for this process, so re-entering starts fresh.
    """
    log_debug('show_random_episode_dialog called with params: {}'.format(params))
    token = revalidate()

    series_name = params.get('series')
    if not series_name:
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    try:
        season_num = int(params['season']) if 'season' in params else None
    except (ValueError, TypeError):
        popinfo(_addon.getLocalizedString(30107), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    _, grouped = get_or_fetch_grouped(params, token, check_key=series_name, check_type='series')

    if not grouped or series_name not in grouped.get('series', {}):
        popinfo(_addon.getLocalizedString(30431), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    series_data = grouped['series'][series_name]
    display_name = series_data.get('display_name') or series_name

    all_keys = _flatten_episode_keys(series_data, season_num)
    if not all_keys:
        popinfo(_addon.getLocalizedString(30440), icon=xbmcgui.NOTIFICATION_WARNING)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    _random_picker_loop(series_name, display_name, series_data, all_keys, set(), token,
                        season_num=season_num,
                        extra=_random_next_extra(params, season_num))


def _random_picker_loop(series_name, display_name, series_data, all_keys, excluded, token,
                        resolve_handle=True, heading=None, extra=None, season_num=None):
    """The pick / Play / Pick version / Reroll / Start over dialog loop.

    `excluded` is mutated in place. `resolve_handle=False` skips every
    setResolvedUrl(False): the end-of-episode continuation runs in a `play`
    process whose handle is already resolved. `heading` overrides the dialog
    title. `extra` is merged into the handoff URL (see _random_next_extra).
    """
    last_pick = None
    shown_best = shown_season = shown_ep = None
    shown_versions = None

    def _handoff(version, s_num, e_num):
        # Persist what was shown (incl. rerolls) so the continuation never
        # repeats it; skipped entirely when random-next is Off.
        if extra:
            save_random_played(_random_scope(series_name, season_num), excluded)
        _play_via_handoff(version, series_name, s_num, e_num, extra=extra or None)

    def _abort():
        if resolve_handle:
            xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())

    while True:
        picked, exhausted = _pick_random(all_keys, excluded)
        if exhausted:
            # Nothing was ever displayable — every key's version list turned
            # out empty. Bail like the pool==0 case instead of looping on a
            # Start over that can never produce anything.
            if shown_best is None:
                popinfo(_addon.getLocalizedString(30440), icon=xbmcgui.NOTIFICATION_WARNING)
                _abort()
                return
            # Keep the current pick on screen, but swap Reroll -> Start over
            # so clearing the exclusion set is an explicit user choice.
            pool_state = 'start_over'
        else:
            s_num, e_num = picked
            excluded.add(picked)
            last_pick = picked
            versions = deduplicate_versions(series_data['seasons'][s_num][e_num])
            if not versions:
                popinfo(_addon.getLocalizedString(30440), icon=xbmcgui.NOTIFICATION_WARNING)
                continue
            _rank_versions(versions)
            shown_versions = versions
            shown_best, shown_season, shown_ep = versions[0], s_num, e_num
            _enrich_displayed_version(shown_best, token)
            pool_state = 'reroll' if len(all_keys) > 1 else 'none'

        # Inner redraw loop: lets the user open the version picker for the
        # CURRENT pick and come back to the same episode on back-out, without
        # re-entering the outer pick loop (which would draw a new episode).
        while True:
            version_count = len(shown_versions)
            listitems, actions = _build_dialog_rows(
                shown_best, shown_season, shown_ep, pool_state, version_count)
            selected = xbmcgui.Dialog().select(heading or display_name, listitems, useDetails=True)
            action = actions[selected] if 0 <= selected < len(actions) else 'cancel'

            if action == 'play':
                _handoff(shown_best, shown_season, shown_ep)
                return

            if action == 'pick_version':
                ordered = _prepare_episode_versions(list(shown_versions), token)
                version_listitems = _build_version_listitems(ordered)
                version_heading = '{0} - S{1:02d}E{2:02d}'.format(display_name, shown_season, shown_ep)
                version_selected = xbmcgui.Dialog().select(version_heading, version_listitems, useDetails=True)
                if version_selected >= 0:
                    _handoff(ordered[version_selected], shown_season, shown_ep)
                    return
                # Backed out of the picker — redraw the same episode's rows,
                # no setResolvedUrl (we haven't resolved anything yet).
                continue

            if action == 'reroll':
                break
            if action == 'start_over':
                excluded.clear()
                if last_pick is not None:
                    excluded.add(last_pick)
                break

            _abort()
            return


def continue_random_episode(params):
    """Follow-up after a random episode ended naturally (`play` process).

    `params` is the finished episode's play query (series/season/episode plus
    the `what`/`category`/`sort`/`rseason` context from _random_next_extra).
    Setting Off: nothing. Ask: the random dialog again. Autoplay: next unplayed
    episode, no dialog. Never raises — it runs during playback teardown.
    """
    try:
        _continue_random_episode(params)
    except Exception as e:
        xbmc.log("yeplaya: continue_random_episode failed: " + str(e), xbmc.LOGERROR)


def _continue_random_episode(params):
    mode = _random_next_mode()
    if not mode:
        return

    series_name = params.get('series')
    if not series_name:
        return
    season_num = int(params['rseason']) if 'rseason' in params else None

    token = revalidate()
    if not token:
        popinfo(_addon.getLocalizedString(30102), icon=xbmcgui.NOTIFICATION_ERROR)
        return
    _, grouped = get_or_fetch_grouped(params, token, check_key=series_name, check_type='series')
    if not grouped or series_name not in grouped.get('series', {}):
        popinfo(_addon.getLocalizedString(30431), icon=xbmcgui.NOTIFICATION_WARNING)
        return

    series_data = grouped['series'][series_name]
    display_name = series_data.get('display_name') or series_name
    all_keys = _flatten_episode_keys(series_data, season_num)
    if not all_keys:
        popinfo(_addon.getLocalizedString(30440), icon=xbmcgui.NOTIFICATION_WARNING)
        return

    excluded = load_random_played(_random_scope(series_name, season_num))
    try:
        excluded.add((int(params['season']), int(params['episode'])))
    except (KeyError, ValueError, TypeError):
        pass
    if all(k in excluded for k in all_keys):
        popinfo(_addon.getLocalizedString(30441), icon=xbmcgui.NOTIFICATION_INFO)
        return

    extra = _random_next_extra(params, season_num)
    if mode == 1:
        _random_picker_loop(series_name, display_name, series_data, all_keys, excluded, token,
                            resolve_handle=False,
                            heading=_addon.getLocalizedString(30460).format(display_name),
                            extra=extra, season_num=season_num)
        return

    while True:
        picked, exhausted = _pick_random(all_keys, excluded)
        if exhausted:
            popinfo(_addon.getLocalizedString(30441), icon=xbmcgui.NOTIFICATION_INFO)
            return
        excluded.add(picked)
        versions = deduplicate_versions(series_data['seasons'][picked[0]][picked[1]])
        if versions:
            break
    _rank_versions(versions)
    save_random_played(_random_scope(series_name, season_num), excluded)
    _play_via_handoff(versions[0], series_name, picked[0], picked[1], extra=extra or None)
