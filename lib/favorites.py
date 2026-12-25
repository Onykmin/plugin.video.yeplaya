# -*- coding: utf-8 -*-
# Module: favorites
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Persistent favorites: search queries, series, movies.

Persistence (atomic write, locked read, profile dir) is shared with
lib.cache. Series/movie identity is normalized via lib.keys so favorites
survive dual-name canonical_key drift the same way playback state does.
"""

import os
import json
import time

from lib.cache import (locked_read_text, atomic_write_text, profile_dir,
                       file_lock)
from lib.keys import normalize_series_key, normalize_movie_key, identity_set
from lib.search import _normalize
from lib.logging import log_warning, log_debug


FAVORITES = 'favorites'
ENVELOPE_VERSION = 1
MAX_FAVORITES = 200

_VALID_TYPES = ('search', 'series', 'movie')

# canonical_key drifts across fetches (dual-name detection emits a different
# pipe-prefix depending on which alias files are present), so identity is the
# normalized form, the same one playback state uses. Movie keys keep |year.
_NORMALIZERS = {'series': normalize_series_key, 'movie': normalize_movie_key}

# Per-process in-memory cache. Reset on each Kodi addon invocation
# (matches Kodi lifecycle), so cross-process staleness is not possible.
_cached_items = None


def invalidate_cache():
    """Drop the in-memory cache. Used by save_favorites and tests."""
    global _cached_items
    _cached_items = None


def _favorites_path():
    return os.path.join(profile_dir(), FAVORITES)


def _target_key(type_, key):
    """Identity tuple for a (type, raw canonical_key or query)."""
    if type_ == 'search':
        # Like search history: 'Avatar' and 'avatar' are one favorite.
        return ('search', _normalize(key or ''))
    if type_ in _NORMALIZERS:
        return (type_, _NORMALIZERS[type_](key))
    return None


def _entry_key(entry):
    """Identity tuple of a stored entry."""
    t = entry.get('type')
    return _target_key(t, entry.get('query' if t == 'search' else 'canonical_key'))


def _is_valid_entry(entry):
    """Strict structural validation for a single favorite."""
    if not isinstance(entry, dict):
        return False
    t = entry.get('type')
    if t not in _VALID_TYPES:
        return False
    value = entry.get('query' if t == 'search' else 'canonical_key')
    return isinstance(value, str) and bool(value)


def _parse_favorites_raw(raw):
    """Parse stored JSON text into a list of valid entries (best-effort)."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError as e:
        log_warning("load_favorites: corrupt JSON: {}".format(e))
        return []

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get('items', [])
        if not isinstance(items, list):
            log_warning("load_favorites: 'items' not a list ({}); resetting".format(
                type(items).__name__))
            return []
    else:
        log_warning("load_favorites: top-level not list/dict ({}); resetting".format(
            type(data).__name__))
        return []

    valid = []
    for entry in items:
        if _is_valid_entry(entry):
            valid.append(entry)
        else:
            log_warning("load_favorites: dropping invalid entry: {!r}".format(entry))
    log_debug("load_favorites: {} valid items".format(len(valid)))
    return valid


def _cached_list():
    """The in-memory favorites list, NOT copied: for read-only callers, which
    run once per menu row."""
    global _cached_items
    if _cached_items is None:
        _cached_items = _parse_favorites_raw(locked_read_text(_favorites_path()))
    return _cached_items


def load_favorites():
    """A copy of the valid stored entries (empty on missing/corrupt file).

    The legacy bare-list format is accepted and rewritten on the next save.
    """
    return list(_cached_list())


def save_favorites(items):
    """Atomic write of envelope {version, items} to disk."""
    invalidate_cache()
    envelope = {'version': ENVELOPE_VERSION, 'items': items}
    atomic_write_text(_favorites_path(), json.dumps(envelope))


def _mutate(fn):
    """Run a read-modify-write of the favorites list under a cross-process lock.

    fn(items) returns (new_list, result); new_list None means no write. The
    lock keeps separate Kodi processes from losing each other's update.
    """
    with file_lock(_favorites_path() + '.lock'):
        invalidate_cache()  # force a fresh read from disk inside the lock
        new_items, result = fn(load_favorites())
        if new_items is not None:
            save_favorites(new_items)
        return result


def add_favorite(entry):
    """Add (or move-to-front) a favorite entry. Caps total at MAX_FAVORITES."""
    if not _is_valid_entry(entry):
        log_warning("add_favorite: invalid entry: {!r}".format(entry))
        return False
    entry = dict(entry)
    entry.setdefault('added_at', int(time.time()))
    key = _entry_key(entry)

    def _do(items):
        others = [it for it in items if _entry_key(it) != key]
        return ([entry] + others)[:MAX_FAVORITES], True

    return _mutate(_do)


def remove_favorite(type_, key):
    """Remove the favorite identified by (type, canonical_key|query)."""
    if type_ not in _VALID_TYPES or not key:
        return False
    target = _target_key(type_, key)

    def _do(items):
        new_items = [it for it in items if _entry_key(it) != target]
        if len(new_items) == len(items):
            return None, False
        return new_items, True

    return _mutate(_do)


def is_favorited(type_, key):
    """Boolean lookup, used by UI to toggle context-menu label."""
    if type_ not in _VALID_TYPES or not key:
        return False
    target = _target_key(type_, key)
    return any(_entry_key(it) == target for it in _cached_list())


def find_favorite_by_aliases(type_, key, aliases):
    """The favorite stored under `key` or any of its group's `aliases`, else None.

    Merges used to pick a group's key by input order, so a favorite may be
    stored under a key the group was merged from. Returns the stored entry
    (callers remove it by its own stored key).
    """
    if type_ not in _NORMALIZERS or not key:
        return None
    normalize = _NORMALIZERS[type_]
    identities = identity_set(key, aliases, normalize)
    for it in _cached_list():
        if it.get('type') == type_ and normalize(it.get('canonical_key')) in identities:
            return it
    return None


def find_favorite_by_name(type_, display_name):
    """Last-resort drift fallback: the favorite with this type and display_name.

    For aliases too different for keys to bridge (an English-only fetch keyed
    "the penguin" vs a Czech-only one keyed "tucnak"). Exact, case-insensitive:
    substring matching removed the wrong sibling ("Panic" / "Panic at the Disco").
    """
    if type_ not in ('series', 'movie') or not display_name:
        return None
    target = display_name.lower()
    for it in _cached_list():
        if it.get('type') != type_:
            continue
        existing = (it.get('display_name') or '').lower()
        if existing and existing == target:
            return it
    return None
