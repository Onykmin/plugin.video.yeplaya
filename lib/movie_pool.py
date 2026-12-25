# -*- coding: utf-8 -*-
# Module: movie_pool
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Persistent random-movie title pool, backed by lib.wdqs.

Kodi runs one process per menu action, so the pool lives on disk (same shape as
lib.favorites: versioned JSON envelope, atomic write, locked read-modify-write).
A large batch is prefetched and topped up only when exhausted or stale, which
keeps WDQS's slow and sometimes failing queries off the per-pick path.
"""

import os
import json
import time
import random

from lib.cache import (locked_read_text, atomic_write_text, profile_dir,
                       file_lock)
from lib.logging import log_warning, log_debug
from lib import wdqs


POOL_FILE = 'random_movie_pool'
# Not bumped for the optional 'y' (year) field: a bump would discard a user's
# usable pool, possibly while WDQS is down.
ENVELOPE_VERSION = 1

PREFETCH_BATCH = 2000
TOPUP_BATCH = 200

# When to prefer a refresh; a stale pool stays usable.
DEFAULT_TTL_SECONDS = 7 * 24 * 60 * 60

# Per-process: (fetched_at, items) once loaded.
_cached_pool = None


def invalidate_cache():
    """Drop the in-memory cache. Used by save/refresh and tests."""
    global _cached_pool
    _cached_pool = None


def _pool_path():
    return os.path.join(profile_dir(), POOL_FILE)


def _is_valid_item(item):
    """A record needs a string id and at least one of cs/en."""
    if not isinstance(item, dict):
        return False
    if not isinstance(item.get('id'), str) or not item.get('id'):
        return False
    cs = item.get('cs')
    en = item.get('en')
    if cs is not None and not isinstance(cs, str):
        return False
    if en is not None and not isinstance(en, str):
        return False
    return cs or en


def _parse_envelope_raw(raw):
    """Parse stored JSON into (fetched_at, items); (0, []) if unusable."""
    if not raw:
        return 0, []
    try:
        data = json.loads(raw)
    except ValueError as e:
        log_warning("movie_pool: corrupt JSON (size={}): {}".format(len(raw), e))
        return 0, []

    if not isinstance(data, dict):
        log_warning("movie_pool: top-level not a dict ({}); resetting".format(
            type(data).__name__))
        return 0, []

    if data.get('version') != ENVELOPE_VERSION:
        log_warning("movie_pool: unknown envelope version {!r}; resetting".format(
            data.get('version')))
        return 0, []

    items = data.get('items', [])
    if not isinstance(items, list):
        log_warning("movie_pool: 'items' not a list ({}); resetting".format(
            type(items).__name__))
        return 0, []

    valid = [it for it in items if _is_valid_item(it)]
    if len(valid) != len(items):
        log_warning("movie_pool: dropped {} invalid item(s)".format(
            len(items) - len(valid)))

    fetched_at = data.get('fetched_at')
    if not isinstance(fetched_at, (int, float)):
        fetched_at = 0

    log_debug("movie_pool: loaded {} valid items (fetched_at={})".format(
        len(valid), fetched_at))
    return fetched_at, valid


def _cached_envelope():
    """Return (fetched_at, items) from the in-memory cache, loading once."""
    global _cached_pool
    if _cached_pool is None:
        _cached_pool = _parse_envelope_raw(locked_read_text(_pool_path()))
    return _cached_pool


def _save_envelope(fetched_at, items):
    """Atomically write the envelope, compact and with literal diacritics."""
    invalidate_cache()
    envelope = {'version': ENVELOPE_VERSION, 'fetched_at': int(fetched_at),
                'items': items}
    atomic_write_text(_pool_path(),
                      json.dumps(envelope, ensure_ascii=False,
                                 separators=(',', ':')))


def _dedupe_merge(existing, new_items):
    """Append new_items not already held (by id); existing entries win.

    WDQS OFFSET pages overlap, so a batch can repeat titles.
    """
    seen = {it['id'] for it in existing}
    merged = list(existing)
    for it in new_items:
        if it['id'] not in seen:
            merged.append(it)
            seen.add(it['id'])
    return merged


def _mutate(fn):
    """Read-modify-write the pool file under a cross-process lock.

    fn(fetched_at, items) returns (new_fetched_at, new_items, result);
    new_fetched_at None means "no write".
    """
    with file_lock(_pool_path() + '.lock'):
        invalidate_cache()
        fetched_at, items = _parse_envelope_raw(locked_read_text(_pool_path()))
        new_fetched_at, new_items, result = fn(fetched_at, items)
        if new_fetched_at is not None:
            _save_envelope(new_fetched_at, new_items)
        invalidate_cache()
        return result


def _is_stale(fetched_at, ttl_seconds):
    if not fetched_at:
        return True
    return (time.time() - fetched_at) > ttl_seconds


def refresh_pool(ttl_seconds=DEFAULT_TTL_SECONDS, force=False):
    """Merge a fresh batch into the pool if stale (or force=True).

    A failed fetch leaves the pool on disk untouched. Returns True only if
    records were fetched and merged.
    """
    fetched_at, items = _cached_envelope()
    if not force and not _is_stale(fetched_at, ttl_seconds):
        log_debug("movie_pool: refresh skipped, pool still fresh")
        return False

    new_records = wdqs.fetch_candidates(PREFETCH_BATCH)
    if not new_records:
        log_warning("movie_pool: refresh fetch returned nothing; keeping "
                    "existing pool ({} items)".format(len(items)))
        return False

    def _do(cur_fetched_at, cur_items):
        return int(time.time()), _dedupe_merge(cur_items, new_records), True

    return _mutate(_do)


def _topup():
    """Merge one small batch in, for when every held title is excluded."""
    new_records = wdqs.fetch_candidates(TOPUP_BATCH)
    if not new_records:
        log_warning("movie_pool: top-up fetch returned nothing")
        return False

    def _do(cur_fetched_at, cur_items):
        # A top-up is not a refresh: keep the existing timestamp.
        stamp = cur_fetched_at or int(time.time())
        return stamp, _dedupe_merge(cur_items, new_records), True

    return _mutate(_do)


def load_pool():
    """A copy of the pool items {'id','cs','en'} from disk, never fetching.

    'y' (int year) is present only when known: use .get('y').
    """
    _, items = _cached_envelope()
    return list(items)


def ensure_pool(ttl_seconds=DEFAULT_TTL_SECONDS):
    """The pool, fetched first if empty or stale; [] if that fails.

    Call before a pick, never at import: Kodi imports modules on every action.
    """
    items = load_pool()
    if not items:
        refresh_pool(ttl_seconds=ttl_seconds, force=True)
        items = load_pool()
    elif _is_stale(_cached_envelope()[0], ttl_seconds):
        refresh_pool(ttl_seconds=ttl_seconds)
        items = load_pool()
    return items


def pick_random(excluded, ttl_seconds=DEFAULT_TTL_SECONDS):
    """A random pool item whose id is not in `excluded` (never mutated).

    Tries one top-up when everything held is excluded; None if still exhausted.
    Resetting `excluded` is the caller's decision.
    """
    items = ensure_pool(ttl_seconds=ttl_seconds)
    remaining = [it for it in items if it['id'] not in excluded]
    if remaining:
        return random.choice(remaining)

    if _topup():
        remaining = [it for it in load_pool() if it['id'] not in excluded]
        if remaining:
            return random.choice(remaining)

    log_debug("movie_pool: pick_random exhausted ({} excluded)".format(
        len(excluded)))
    return None
