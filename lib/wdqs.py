# -*- coding: utf-8 -*-
# Module: wdqs
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

"""Wikidata Query Service (WDQS) client: random-movie title source.

The query shape and constants come from live measurements; re-measure before
changing them.

- GROUP BY ?film with MIN()/SAMPLE(), never bare DISTINCT: DISTINCT dedupes the
  whole row, so a film with several publication dates (P577) repeats
  (measured: 10 rows, 1 film).
- wdt:P31 wd:Q11424 directly; subclass traversal widens what counts as a film.
- No director/genre labels and no SERVICE wikibase:label: both hit HTTP 504 at
  about 65s.
- sitelinks >= 20 is a pool quality choice (8,937 films), not a speed lever:
  latency is not monotonic in the threshold.
- Latency varies widely (identical query: 7-31s) and OFFSET pages are not a
  stable partition, hence lib.movie_pool prefetches and dedupes on id.
  A 2000-row page took 2.7s.
"""

import random
import time

import requests
import xbmcaddon

from lib.logging import log_warning, log_error, log_debug


ENDPOINT = 'https://query.wikidata.org/sparql'

SITELINKS_MIN = 20

# Measured pool size at SITELINKS_MIN. The random OFFSET stays inside it:
# overshooting the end costs ~28s to return nothing, and COUNT takes 6-45s.
POOL_TOTAL = 8937

# The server's own hard query deadline.
REQUEST_TIMEOUT = 60

# Never hammer a throttled or failing service.
MAX_RETRIES = 1
RETRY_BACKOFF_SECONDS = 2

_QUERY_TEMPLATE = (
    "SELECT ?film (MIN(?date) AS ?d) (SAMPLE(?cs) AS ?csL) (SAMPLE(?en) AS ?enL) WHERE {{\n"
    "  ?film wdt:P31 wd:Q11424 ;\n"
    "        wikibase:sitelinks ?sl .\n"
    "  FILTER(?sl >= {sitelinks_min})\n"
    "  OPTIONAL {{ ?film wdt:P577 ?date }}\n"
    "  OPTIONAL {{ ?film rdfs:label ?cs . FILTER(LANG(?cs) = \"cs\") }}\n"
    "  OPTIONAL {{ ?film rdfs:label ?en . FILTER(LANG(?en) = \"en\") }}\n"
    "}}\n"
    "GROUP BY ?film\n"
    "LIMIT {limit} OFFSET {offset}"
)


def build_query(limit, offset):
    """SPARQL text for one LIMIT/OFFSET page of the film pool."""
    return _QUERY_TEMPLATE.format(sitelinks_min=SITELINKS_MIN,
                                  limit=int(limit), offset=int(offset))


def _addon_user_agent():
    """User-Agent for WDQS only.

    Wikimedia requires an informative UA with contact info and throttles by
    UA+IP, so lib.api's browser-like Webshare UA must never be sent here.
    https://foundation.wikimedia.org/wiki/Policy:User-Agent_policy
    """
    try:
        addon = xbmcaddon.Addon()
        addon_id = addon.getAddonInfo('id') or 'plugin.video.yeplaya'
        version = addon.getAddonInfo('version') or '0.0.0'
    except Exception:
        addon_id = 'plugin.video.yeplaya'
        version = '0.0.0'
    project_url = 'https://github.com/Onykmin/plugin.video.yeplaya'
    return '{addon_id}/{version} ({url}; Kodi addon) python-requests/{rv}'.format(
        addon_id=addon_id, version=version, url=project_url,
        rv=getattr(requests, '__version__', '?'))


def _headers():
    return {
        'User-Agent': _addon_user_agent(),
        'Accept': 'application/sparql-results+json',
    }


def _parse_bindings(payload):
    """Turn WDQS JSON bindings into [{'id', 'cs', 'en', 'y'?}, ...].

    Unmatched OPTIONALs are absent from a row, not null. Rows with neither
    label are dropped. 'y' (from the xsd:dateTime 'd') is omitted when unknown,
    never None.
    """
    records = []
    try:
        bindings = payload['results']['bindings']
    except (KeyError, TypeError) as e:
        log_warning("wdqs: unexpected payload shape: {}".format(e))
        return records

    for row in bindings:
        film_uri = row.get('film', {}).get('value', '')
        if not film_uri:
            continue
        cs = row.get('csL', {}).get('value') or None
        en = row.get('enL', {}).get('value') or None
        if cs is None and en is None:
            continue
        record = {'id': film_uri.rsplit('/', 1)[-1], 'cs': cs, 'en': en}
        d = row.get('d', {}).get('value')
        if d and d[:4].isdigit():
            record['y'] = int(d[:4])
        records.append(record)
    return records


def _get(params):
    """GET the endpoint. Returns the 200 response, else None; never raises.

    The status is checked before anyone parses the body (error bodies are not
    JSON). 403 means banned and is never retried; 429 honours Retry-After.
    """
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = requests.get(ENDPOINT, params=params, headers=_headers(),
                                timeout=REQUEST_TIMEOUT)
        except requests.Timeout:
            log_warning("wdqs: request timed out (attempt {})".format(attempt + 1))
            return None
        except requests.RequestException as e:
            log_warning("wdqs: request failed: {}".format(e))
            return None

        if resp.status_code == 200:
            return resp
        if resp.status_code == 403:
            log_error("wdqs: HTTP 403 (banned), not retrying")
            return None
        if attempt == MAX_RETRIES:
            break

        delay = RETRY_BACKOFF_SECONDS
        if resp.status_code == 429:
            try:
                delay = float(resp.headers.get('Retry-After', delay))
            except (TypeError, ValueError):
                pass
        log_warning("wdqs: HTTP {}, retrying in {}s".format(resp.status_code, delay))
        time.sleep(delay)

    log_warning("wdqs: HTTP {} after {} attempt(s), giving up".format(
        resp.status_code, MAX_RETRIES + 1))
    return None


def fetch_candidates(count):
    """Up to `count` film records from a random page of the pool.

    Returns [] on any network, status or payload failure.
    """
    count = int(count)
    if count <= 0:
        return []
    limit = min(count, POOL_TOTAL)
    offset = random.randint(0, POOL_TOTAL - limit)

    resp = _get({'query': build_query(limit, offset), 'format': 'json'})
    if resp is None:
        return []

    try:
        payload = resp.json()
    except ValueError as e:
        log_warning("wdqs: non-JSON response body: {}".format(e))
        return []

    records = _parse_bindings(payload)
    log_debug("wdqs: fetched {} usable records (limit={}, offset={})".format(
        len(records), limit, offset))
    return records
