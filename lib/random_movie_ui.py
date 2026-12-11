# -*- coding: utf-8 -*-
# Module: random_movie_ui
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Random-movie picker: one-click search fill from the WDQS-backed pool.

Mirrors lib.series_ui's random-episode picker's idiom (commit d6723f3):
an in-process reroll loop over an in-memory `excluded` set of Q-ids, scoped
to this single Kodi action only (Kodi is one-process-per-action, so backing
out and re-entering deliberately starts fresh — same contract as episodes).
"""

import io
import os
import threading
import time

import xbmc
import xbmcgui
import xbmcplugin

from lib.utils import popinfo, get_handle, get_addon, get_url, set_video_info
from lib.logging import log_debug
from lib.movie_pool import pick_random, load_pool
from lib.wdqs import REQUEST_TIMEOUT
from lib.search_ui import storesearch
from lib.ui import CATEGORIES, SORTS

try:
    from xbmcvfs import translatePath
except ImportError:
    from xbmc import translatePath

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None  # Non-POSIX (Windows): no cross-process guard available.

_handle = get_handle()
_addon = get_addon()

_LOCK_FILENAME = 'yeplaya-randommovie.lock'

# Grace period for reaping the fetch worker when Kodi is shutting down.
# Covers wdqs's own request ceiling (wdqs.REQUEST_TIMEOUT) plus the short
# atomic pool write that follows it, so the thread is not abandoned
# mid-write; bounded so a hung socket can never wedge Kodi's exit.
_ABORT_JOIN_SECONDS = 5.0

# A pick that finishes within this grace shows no progress dialog at all (warm
# pool: a disk read). Anything slower — cold pool, weekly stale-pool refresh,
# top-up after many rerolls — gets the dialog almost at once, so a click is
# never followed by silence.
_PROGRESS_GRACE_SECONDS = 0.25

# Progress sweep tick; also the granularity of cancel/abort checks.
_SWEEP_STEP_SECONDS = 0.3

# How long the degraded-path "preparing movie list" toast stays up when the
# progress dialog is unavailable. Sized to lib/wdqs.py evidence archive's measured
# worst-case cold fetch (~31s), not popinfo's 3s default.
_FALLBACK_NOTICE_MS = 31000


def _acquire_picker_lock():
    """Acquire an exclusive, cross-process lock guarding the picker dialog.

    Duplicated from lib.playback._acquire_cross_process_lock (module-private
    there) rather than imported, to avoid coupling this module to playback's
    internals for one helper — mirrors why _setting_int above is duplicated
    from lib.search_ui.

    Kodi spawns a fresh interpreter per plugin call: several rapid clicks on
    the cold path (WDQS prefetch can take 5-31s, see movie_pool.py) each
    start their own process, each blocks in pick_random(), and each then
    shows its own xbmcgui.Dialog().select() — closing one just pops the
    next. This is a single global feature (only one picker dialog should
    ever be in flight at a time), so a fixed lock filename is fine — no
    per-ident scoping needed.

    Returns an open file handle to keep for the dialog's duration (close to
    release), or None if the lock is already held (another picker is in
    flight). On non-POSIX platforms (no fcntl), or if the lock file can't be
    created, returns the string 'noflock' so the caller still proceeds —
    never wedge the feature on a path/platform problem, only a genuinely
    held lock means another picker is running.
    """
    if _fcntl is None:
        return 'noflock'
    lock_path = os.path.join(translatePath('special://temp/'), _LOCK_FILENAME)
    try:
        fh = io.open(lock_path, 'w')
    except (IOError, OSError) as e:
        xbmc.log("yeplaya: random-movie lock file unavailable, proceeding "
                 "without cross-process lock: " + str(e), xbmc.LOGWARNING)
        return 'noflock'
    try:
        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        return fh
    except (IOError, OSError):
        try:
            fh.close()
        except Exception:
            pass
        return None


def _setting_int(key, default):
    """Read int setting with fallback for empty/garbage values.

    Duplicated from lib.search_ui (module-private there) rather than
    imported, to avoid growing that module's public surface for one helper.
    """
    try:
        raw = _addon.getSetting(key)
        if raw is None or raw == '':
            return default
        return int(raw)
    except (ValueError, TypeError):
        return default


def _display_title(item):
    """Pick ONE title to show/search for this film — cs first, else en.

    How many language labels the underlying Wikidata record carries (one or
    two) is an internal data detail; the dialog and search behaviour must be
    byte-identical either way (user report: "I do not care if there is only
    one language?!; I should click and see random movie!"). cs is preferred
    over en because this addon is Czech/Slovak-facing (lib/language.py's
    audio/subtitle matching, and the cs/sk strings.po translations) — when a
    Czech title exists it is the more useful one to search Webshare with.
    Returns None only if the item has neither (structurally shouldn't happen,
    movie_pool guarantees at least one of cs/en is non-None).
    """
    return item.get('cs') or item.get('en')


def _build_dialog_rows(title, year=None):
    """Assemble the fixed 3-row dialog: film / Reroll / Cancel.

    Always exactly 3 rows, regardless of how many titles the drawn film's
    record actually has, and regardless of whether a year is known — no
    branching on title OR year count anywhere in this dialog's shape (the
    existing uniformity invariant: how many language labels a record
    carries must never be observable, and the same now holds for year
    presence — it can only ever change this one row's TEXT, never the row
    count). Mirrors this addon's existing picker idiom: both
    lib.series_ui's version-picker and the random-episode picker (commit
    d6723f3) show "the drawn item plus a reroll affordance"; this is the
    same shape, just for one drawn film instead of one drawn episode.

    `year`, when known, is DISPLAY-ONLY: it is folded into string 30450's
    row text as "Title (Year)" but never into `actions` — the search/store
    string must stay the bare title (appending "(1998)" would wreck
    Webshare search results). Reuses string 30450 for both cases (bare
    title vs "Title (Year)") rather than adding a new string id.

    Returns (listitems, actions) where actions[i] names what selecting row i
    does, so row order and dispatch can never drift apart — same contract as
    lib.series_ui._build_dialog_rows.
    """
    row_text = '{} ({})'.format(title, year) if year else title
    film_item = xbmcgui.ListItem(label=_addon.getLocalizedString(30450).format(row_text))
    if year:
        # Info-label only (Matrix-safe via set_video_info) — purely a Kodi
        # metadata annotation on this ListItem, never fed to search/store.
        set_video_info(film_item, {'year': year})
    listitems = [
        film_item,
        xbmcgui.ListItem(label=_addon.getLocalizedString(30448)),
        xbmcgui.ListItem(label=_addon.getLocalizedString(30449)),
    ]
    actions = [('search', title), ('reroll', None), ('cancel', None)]
    return listitems, actions


def _run_search(title):
    """Hand off `title` to a real search exactly as newsearch() does.

    `random_movie` is a resolve action (main.py's _RESOLVE_ACTIONS), invoked
    via PlayMedia — it is NOT a directory-listing context. dosearch() renders
    with addDirectoryItem/endOfDirectory into a handle Kodi never opened as a
    directory, so results are silently discarded (the reported bug: dialog
    closes, nothing renders). The fix is the same contract newsearch() uses:
    setResolvedUrl(False) to close out this resolve cleanly, then
    Container.Update to hand off to a NEW action that opens its own
    directory handle. storesearch() still runs here first so the picked
    title lands in history like a manual search ("like I would do").

    NOTE: because the search now happens in a separate, unobservable Kodi
    action, this function cannot know whether the search came back empty —
    do NOT re-add auto-reroll-on-empty here; that behaviour was removed
    precisely because it requires seeing dosearch()'s result in-process.
    """
    storesearch(title)
    category = CATEGORIES[_setting_int('scategory', 0)]
    sort = SORTS[_setting_int('ssort', 0)]
    limit = _setting_int('slimit', 25)
    url = get_url(action='search', what=title, category=category, sort=sort,
                  limit=limit, offset=0)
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
    """Pick a random movie from the WDQS pool and let the user confirm it.

    One click, one random movie, EVERY time — byte-identical dialog shape
    regardless of how many titles the drawn film's Wikidata record has (one
    or two). That title count is an internal data detail with zero
    observable effect: the dialog always has exactly 3 rows (film / Reroll
    / Cancel; see _build_dialog_rows), and _display_title always resolves
    to exactly one title to show and search. Two earlier designs are
    deliberately NOT used here: auto-searching straight through with no
    dialog when the film had only one title (silently skipped the
    confirmation step — the whole point of this feature — on the majority
    of picks, measured 58.7% of the live pool), and a dialog whose row
    count grew to two title rows for two-title films (let the user infer,
    from the UI, how many titles a record happened to carry). Both made the
    experience vary by data shape instead of being predictable.
    """
    log_debug('show_random_movie_dialog called with params: {}'.format(params))

    lock = _acquire_picker_lock()
    if lock is None:
        # Another random-movie picker is already in flight (e.g. a stacked
        # click during the slow cold-pool fetch below) — do NOT show a
        # second dialog on top of it; just resolve this extra invocation
        # away. This is the fix for the reported "closing the dialog makes
        # another one appear" symptom.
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
                # pick_random() returning None conflates two different causes:
                # a genuine pool exhaustion (every pool item already excluded)
                # vs. the pool itself being empty because the WDQS fetch failed
                # (e.g. an outage). load_pool() is a pure disk read — safe to
                # call again here just to tell the two apart for the user.
                if load_pool():
                    popinfo(_addon.getLocalizedString(30447), icon=xbmcgui.NOTIFICATION_WARNING)
                else:
                    popinfo(_addon.getLocalizedString(30453), icon=xbmcgui.NOTIFICATION_WARNING)
                xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
                return

            # Mark seen immediately so a reroll never re-offers the same film.
            excluded.add(item['id'])

            title = _display_title(item)
            if not title:
                # Structurally shouldn't happen (movie_pool guarantees at least
                # one of cs/en is non-None), but never search an empty string.
                continue

            listitems, actions = _build_dialog_rows(title, item.get('y'))
            selected = xbmcgui.Dialog().select(
                _addon.getLocalizedString(30446), listitems, useDetails=False)
            chosen_action, chosen_title = actions[selected] if 0 <= selected < len(actions) else ('cancel', None)

            if chosen_action == 'cancel':
                xbmcplugin.setResolvedUrl(_handle, False, xbmcgui.ListItem())
                return

            if chosen_action == 'reroll':
                continue

            # chosen_action == 'search': hand off to a real search action. This
            # ends the loop unconditionally — see _run_search's docstring for
            # why an empty-result reroll is no longer possible from here.
            _run_search(chosen_title)
            return
    finally:
        # Release the picker lock BEFORE reaping a cancelled fetch, so a new
        # click right after Cancel opens a picker instead of the "already
        # open" notice. The pool file has its own lock, so that is safe.
        if lock not in (None, 'noflock'):
            try:
                lock.close()
            except Exception:
                pass
        _reap_worker(pending, aborted)
