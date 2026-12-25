# -*- coding: utf-8 -*-
# Module: random_movie_ui
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Random-movie picker: one-click search fill from the WDQS-backed pool.

Rerolls in-process over an in-memory `excluded` set of Q-ids, so backing out
and re-entering deliberately starts fresh (same contract as random episode).
"""

import threading
import time

import xbmc
import xbmcgui
import xbmcplugin

from lib.utils import popinfo, get_handle, get_addon, set_video_info
from lib.logging import log_debug
from lib.movie_pool import pick_random, load_pool
from lib.playback import acquire_lock
from lib.wdqs import REQUEST_TIMEOUT
from lib.search_ui import storesearch, default_search_url

_handle = get_handle()
_addon = get_addon()

_LOCK_FILENAME = 'yeplaya-randommovie.lock'

# Grace period for the fetch worker when Kodi is shutting down: WDQS request
# timeout plus the pool write. Bounded so a hung socket can't wedge the exit.
_ABORT_JOIN_SECONDS = 5.0

# A pick that finishes within this grace shows no progress dialog at all (warm
# pool: a disk read). Anything slower — cold pool, weekly stale-pool refresh,
# top-up after many rerolls — gets the dialog almost at once, so a click is
# never followed by silence.
_PROGRESS_GRACE_SECONDS = 0.25

# Progress sweep tick; also the granularity of cancel/abort checks.
_SWEEP_STEP_SECONDS = 0.3

# Toast duration when the progress dialog is unavailable: covers the worst
# measured cold fetch (~31s).
_FALLBACK_NOTICE_MS = 31000


def _display_title(item):
    """The one title shown and searched: Czech if known, else English."""
    return item.get('cs') or item.get('en')


def _build_dialog_rows(title, year=None):
    """(listitems, actions) for the fixed three rows: film / Reroll / Cancel.

    Always three rows, whatever the film's record holds. `year` is display
    only: appending it to the search string would wreck Webshare results.
    """
    row_text = '{} ({})'.format(title, year) if year else title
    film_item = xbmcgui.ListItem(label=_addon.getLocalizedString(30450).format(row_text))
    if year:
        set_video_info(film_item, {'year': year})
    listitems = [
        film_item,
        xbmcgui.ListItem(label=_addon.getLocalizedString(30448)),
        xbmcgui.ListItem(label=_addon.getLocalizedString(30449)),
    ]
    actions = [('search', title), ('reroll', None), ('cancel', None)]
    return listitems, actions


def _run_search(title):
    """Hand off `title` to a new search action, as newsearch() does.

    random_movie is invoked via PlayMedia, so there is no directory handle to
    render into: resolve this call away and let Container.Update open the
    listing. That also means an empty result can't be seen from here.
    """
    storesearch(title)
    url = default_search_url(title)
    xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
    xbmc.executebuiltin("Container.Update({})".format(url))


_DONE, _CANCELLED, _ABORTED = 'done', 'cancelled', 'aborted'


def _open_progress():
    """Open the modal progress dialog; on failure fall back to a long toast.

    Modal and centred (not DialogProgressBG's corner bar): the user is
    waiting on exactly this, so it is the thing to look at, and it carries a
    Cancel button. It is closed before the picker dialog opens, so the two
    never compete for focus.
    """
    try:
        progress = xbmcgui.DialogProgress()
        progress.create(_addon.getLocalizedString(30446),
                        _addon.getLocalizedString(30455))
        return progress
    except Exception as e:
        log_debug('progress dialog unavailable: {}'.format(e))
        # Only feedback left during a 5-31s fetch; popinfo's 3s default would
        # leave ~28s of silence, so hold it for the measured worst case.
        popinfo(_addon.getLocalizedString(30455), icon=xbmcgui.NOTIFICATION_INFO,
                time=_FALLBACK_NOTICE_MS)
        return None


def _progress_message(elapsed):
    # Elapsed seconds are the honest progress signal: WDQS emits no progress
    # events and its latency spans 5-31s, so a percentage or ETA would be
    # fiction (lib/wdqs.py evidence archive; orig. doc §2.1).
    return '{}\n{} s'.format(_addon.getLocalizedString(30455), int(elapsed))


def _pick_with_progress(excluded):
    """Run pick_random() on a worker thread; show progress if it is slow.

    Returns (status, item, worker): status _DONE with the picked item (or
    None), or _CANCELLED / _ABORTED with the still-running worker for the
    caller to reap via _reap_worker() once the action has been resolved.

    The bar sweeps 0->95 purely to show motion — a fixed percentage beside
    Kodi's spinner reads as HUNG (user-reported) — and never claims 100
    while still waiting. Falls back to a plain synchronous call if the
    thread can't be started, so the feature never depends on the animation.
    """
    result = {}

    def _worker():
        try:
            result['item'] = pick_random(excluded)
        except Exception as e:  # surface via result, never kill the thread silently
            result['error'] = e

    try:
        worker = threading.Thread(target=_worker)
        worker.daemon = True
        worker.start()
    except Exception as e:
        log_debug('progress worker unavailable, fetching inline: {}'.format(e))
        return _DONE, pick_random(excluded), None

    worker.join(_PROGRESS_GRACE_SECONDS)
    if worker.is_alive():
        status = _wait_with_progress(worker)
        if status != _DONE:
            return status, None, worker

    if 'error' in result:
        raise result['error']
    return _DONE, result.get('item'), None


def _wait_with_progress(worker):
    """Show the progress dialog until `worker` ends, Cancel, or Kodi quits."""
    progress = _open_progress()
    monitor = xbmc.Monitor()
    started = time.time()
    percent = 0
    try:
        while worker.is_alive():
            # waitForAbort doubles as the tick sleep AND the shutdown check.
            if monitor.waitForAbort(_SWEEP_STEP_SECONDS):
                return _ABORTED
            if progress is None:
                continue
            if progress.iscanceled():
                return _CANCELLED
            percent = min(percent + 1, 95)
            progress.update(percent, _progress_message(time.time() - started))
        return _DONE
    finally:
        if progress is not None:
            try:
                progress.close()
            except Exception:
                pass


def _reap_worker(worker, aborted):
    """Wait, after the action is resolved, for a cancelled/aborted pick.

    The worker may be inside movie_pool._mutate — holding the pool's file
    lock, part-way through an atomic write. On Cancel it may run to its own
    ceiling (wdqs.REQUEST_TIMEOUT) so the fetched pool is saved and the next
    click is fast; the UI is already free because the action was resolved
    first. On Kodi quit only a short grace, so a hung socket can never wedge
    Kodi's exit.
    """
    if worker is None:
        return
    if aborted:
        worker.join(_ABORT_JOIN_SECONDS)
    else:
        deadline = time.time() + REQUEST_TIMEOUT + _ABORT_JOIN_SECONDS
        monitor = xbmc.Monitor()
        while worker.is_alive() and time.time() < deadline:
            if monitor.waitForAbort(_SWEEP_STEP_SECONDS):
                worker.join(_ABORT_JOIN_SECONDS)
                break
    if worker.is_alive():
        # The pool write is flock-guarded and atomic (movie_pool._save_envelope),
        # so abandoning it cannot tear the file; log so the case is visible.
        log_debug('pick worker still running after join; abandoning wait')


def show_random_movie_dialog(params):
    """Pick a random movie from the WDQS pool and let the user confirm it."""
    log_debug('show_random_movie_dialog called with params: {}'.format(params))

    # Repeated clicks during a slow cold fetch would otherwise stack dialogs.
    lock = acquire_lock(_LOCK_FILENAME)
    if lock is None:
        popinfo(_addon.getLocalizedString(30454), icon=xbmcgui.NOTIFICATION_INFO)
        xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
        return

    pending = None  # cancelled/aborted pick worker, reaped after resolving
    aborted = False
    try:
        excluded = set()
        while True:
            # Every pick goes through the progress wrapper: whether it is slow
            # (cold pool, stale refresh, top-up) is only known by waiting.
            status, item, pending = _pick_with_progress(excluded)
            if status != _DONE:
                aborted = status == _ABORTED
                xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
                return
            if item is None:
                # Non-empty pool: every film was excluded. Empty: fetch failed.
                if load_pool():
                    popinfo(_addon.getLocalizedString(30447), icon=xbmcgui.NOTIFICATION_WARNING)
                else:
                    popinfo(_addon.getLocalizedString(30453), icon=xbmcgui.NOTIFICATION_WARNING)
                xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
                return

            excluded.add(item['id'])

            title = _display_title(item)
            if not title:
                continue

            listitems, actions = _build_dialog_rows(title, item.get('y'))
            selected = xbmcgui.Dialog().select(
                _addon.getLocalizedString(30446), listitems, useDetails=False)
            action, chosen_title = actions[selected] if 0 <= selected < len(actions) else ('cancel', None)

            if action == 'reroll':
                continue
            if action == 'search':
                _run_search(chosen_title)
            else:
                xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
            return
    finally:
        # Release the picker lock BEFORE reaping a cancelled fetch, so a new
        # click right after Cancel opens a picker instead of the "already
        # open" notice. The pool file has its own lock, so that is safe.
        if lock != 'noflock':
            lock.close()
        _reap_worker(pending, aborted)
