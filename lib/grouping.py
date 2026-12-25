# -*- coding: utf-8 -*-
# Module: grouping
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

import re
from collections import Counter

import xbmc
import xbmcaddon
from lib.logging import log_debug, log_error, log_warning
from lib.parsing import (clean_series_name, legacy_names, parse_episode_info, parse_movie_info,
                         extract_language_tag, extract_dual_names, get_display_name,
                         match_episode_marker, has_episode_marker, LEGACY_EPISODE_MARKER_ANYWHERE,
                         extract_season_from_text, apply_season_readings, apply_title_years,
                         is_part_numbered, settle_dated_parts,
                         legacy_site_prefix_key, parse_quality_metadata,
                         strip_site_prefix, core_title, adopt_episodes, movie_title, title_segments)
from lib.matching import (Group, compact, movie_survivors, numbers_of, only_collisions, sequels_differ,
                          series_survivors, title_words, without_edition)
from lib.api import api, parse_xml, is_ok
from lib.utils import todict

# NONE_WHAT lives in lib.keys (single source of truth); keys has no
# intra-package imports so this top-level import cannot cause a cycle.
from lib.keys import NONE_WHAT, alias_keys, normalize_series_key, normalize_movie_key

_addon = xbmcaddon.Addon()

# Check if dual names available
try:
    from csfd_scraper import create_canonical_from_dual_names, format_display_name
    DUAL_NAMES_AVAILABLE = True
except ImportError:
    DUAL_NAMES_AVAILABLE = False

# "Alias (Original) - 10": the name part of an absolute-numbered file whose
# name ends in a bracketed second name (extract_dual_names rejects years/tags).
_PATTERN_ABSOLUTE_ALIAS = re.compile(
    r'^(.+?\s*[\(\[][^\)\]]+[\)\]])\s*-\s*(?:ep?\.?\s*)?\d{1,3}(?!\d)', re.IGNORECASE)

# Compiled patterns for display name cleaning (used in pick_best_display_name_from_list)
_RE_FILE_EXT = re.compile(r'\.(mkv|mp4|avi|rar|zip|7z|ts|iso|m4v|flac|mp3)$', re.IGNORECASE)
_RE_QUALITY = re.compile(r'\b(480p|720p|1080p|2160p|4K|UHD|FHD|HD)\b', re.IGNORECASE)
_RE_SOURCE = re.compile(r'\b(BluRay|Blu-ray|WEB-DL|WEBDL|WEBRip|HDTV|BRRip|DVDRip|REMUX|Theatrical)\b', re.IGNORECASE)
_RE_CODEC = re.compile(r'\b(x264|x265|H\.?264|H\.?265|HEVC|XviD|AAC|AC3|DTS|DD5\.1|Atmos|TrueHD)\b', re.IGNORECASE)
_RE_LANG_LABEL = re.compile(r'\b(CZ|EN|SK|MULTi)\s+(DABING|dabing|TITULKY|titulky|sub|dub)\b', re.IGNORECASE)
_RE_LANG_CODE = re.compile(r'\s+(CZ|EN|SK)\b', re.IGNORECASE)
_RE_INNER_HYPHEN = re.compile(r'(?<=\w)-(?=\w)')
_RE_DANGLING_HYPHEN = re.compile(r'(?<=\w)-(?=\s|$)')
_RE_LEADING_HYPHEN = re.compile(r'(?:^|\s)-\w')
_RE_LANG_CODE_TAIL = re.compile(r'\s+(CZ|EN|SK)$', re.IGNORECASE)
_RE_UNCLOSED_TAIL = re.compile(r'\s*[\(\[](?![^\)\]]*[^\W\d_]{2})[^\)\]]*$')
_RE_BRACKET_GROUP = re.compile(r'\s*[\(\[][^\)\]]{0,40}[\)\]]$')
_RE_TRAILING_NUM = re.compile(r'[-\s]+\d{1,3}(?:\.\d+)?(\s+(serie|série|season|sezona|disk))?\s*(dab|BEZ HESLA)?$', re.IGNORECASE)
_RE_SE_MARKER = re.compile(r'\s*[Ss]\d{1,2}[Ee]\d{1,3}.*$')
_RE_NxN_MARKER = re.compile(r'\s*\d{1,2}x\d{1,3}.*$')
_RE_TRAILING_SEP = re.compile(r'[\s\-_\.]+$')
_RE_MULTI_SPACE = re.compile(r'\s+')
_RE_MULTI_DASH = re.compile(r'-{2,}')


_RE_YEAR_TOKEN = re.compile(r'^\d{4}$')
_FILTER_STOP_WORDS = {'the', 'a', 'an', 'of', 'and', 'or', 'in', 'on', 'at', 'to', 'for', 'is', 'it', 'by'}


def _dual_canonical(name1, name2, clean=clean_series_name):
    """Build (canonical_key, display_name) from a dual-name pair.

    The one dual-key algorithm: clean both names like every series key
    (clean_series_name), a name inside the other gives the longer one,
    otherwise the two are pipe-joined sorted. The key never depends on whether
    csfd_scraper is importable; csfd only words the display name. Returns
    (None, None) when the pair is not a usable dual name.
    """
    c1 = clean(name1)
    c2 = clean(name2)
    if not c1 or not c2 or c1 == c2:
        return None, None
    if c1 in c2:
        return c2, name2
    if c2 in c1:
        return c1, name1
    display = format_display_name(name1, name2) if DUAL_NAMES_AVAILABLE else '{} / {}'.format(name1, name2)
    return '|'.join(sorted([c1, c2])), display


def _legacy_dual_key(name1, name2):
    """The key csfd_scraper's own cleaning built for this pair before dual keys shared
    clean_series_name ("penguin, the|tucnak", "star wars ii|..."), else None. Rows
    stored under it resolve through the group's aliases."""
    if not DUAL_NAMES_AVAILABLE:
        return None
    try:
        found = create_canonical_from_dual_names(name1, name2)
    except Exception as e:
        log_error(f'Dual names processing error: {e}')
        return None
    return found.get('canonical_key') if found else None


def _old_dual_keys(dual_names):
    """Dual keys older versions built for this name pair (aliases)."""
    if not dual_names:
        return []
    name1, name2 = dual_names[:2]
    old = [_dual_canonical(name1, name2, clean)[0]
           for clean in (lambda n: min(legacy_names(n)), lambda n: max(legacy_names(n)))]
    return [k for k in (*old, _legacy_dual_key(name1, name2)) if k]


def _safe_size(v):
    """A file dict's (or raw) 'size' as int; 0 for anything unparseable (Webshare XML
    gives strings, lists or nothing). Via float: "1685758999.0" must not read as 0."""
    s = v.get('size') if isinstance(v, dict) else v
    if isinstance(s, (list, tuple)):
        s = s[0] if s else None
    if s is None:
        return 0
    try:
        # Parse via float so a decimal-form byte string ("1685758999.0")
        # ranks correctly. int(str(s)) raised ValueError on those and returned
        # 0, collapsing the sort key so the version list ended up unsorted even
        # though sizelize() (which uses float()) still rendered the size label.
        return int(float(str(s).strip()))
    except (ValueError, TypeError):
        return 0


def _version_sort_key(v):
    """(quality_score, size, ident), used with reverse=True; ident makes the order independent of
    input order. The parsed quality is cached as 'quality_meta', which series_ui reads too."""
    if not isinstance(v, dict):
        return (50, 0, '')
    meta = v.get('quality_meta')
    if not isinstance(meta, dict):
        try:
            meta = parse_quality_metadata(v.get('name', '') or '')
        except Exception:
            meta = {'quality_score': 50}
        v['quality_meta'] = meta
    score = meta.get('quality_score', 50)
    return (score, _safe_size(v), str(v.get('ident') or ''))




# Module-level unidecode for _filter_irrelevant (avoid re-import per call)
try:
    from unidecode import unidecode as _unidecode_filter
except ImportError:
    import unicodedata as _unicodedata_filter
    def _unidecode_filter(text):
        return ''.join(c for c in _unicodedata_filter.normalize('NFKD', text) if not _unicodedata_filter.combining(c))


def _filter_irrelevant(files, query):
    """Drop files sharing no significant word with the query (all kept if that drops everything)."""
    query_words = set(_unidecode_filter(query).lower().split())
    # Remove stop words, very short words, and year-like tokens
    query_words = {w for w in query_words
                   if len(w) >= 3 and w not in _FILTER_STOP_WORDS and not _RE_YEAR_TOKEN.match(w)}

    if not query_words:
        return files

    # Also add stems (strip trailing s/es for plural matching)
    stems = set()
    for w in query_words:
        stems.add(w)
        if w.endswith('es') and len(w) > 4:
            stems.add(w[:-2])
        elif w.endswith('s') and len(w) > 3:
            stems.add(w[:-1])

    def _acronyms(words):
        # runs of single letters: "C.S.I." matches "csi"
        out, run = set(), []
        for w in words:
            if len(w) == 1:
                run.append(w)
            else:
                if len(run) >= 2:
                    out.add(''.join(run))
                run = []
        if len(run) >= 2:
            out.add(''.join(run))
        return out

    def _matches(stem, words, acronyms):
        # prefix at the word start only: "man" finds "Manifest", "her" not "mother"
        for w in words:
            if w == stem or (len(stem) >= 3 and w.startswith(stem)):
                return True
        return stem in acronyms

    filtered = []
    for f in files:
        name = f.get('name', '')
        # Strip leading bracket tags (fansub/release groups like "[Blade]", "(Lena)")
        # so they don't false-match the query
        stripped = re.sub(r'^[\(\[][^\)\]]*[\)\]]\s*', '', name)
        folded = _unidecode_filter(stripped).lower()
        # Tokenize on any non-alphanumeric run ("c.s.i. new york" -> c,s,i,new,york)
        words = [w for w in re.split(r'[^a-z0-9]+', folded) if w]
        acronyms = _acronyms(words)
        # A title glued to an upload counter ("1Dune") also matches as "dune".
        words += [re.sub(r'^\d+', '', w) for w in words if re.match(r'\d+[a-z]', w)]
        if any(_matches(s, words, acronyms) for s in stems):
            filtered.append(f)

    dropped = len(files) - len(filtered)
    if dropped > 0:
        log_debug(f'Relevance filter: dropped {dropped}/{len(files)} files (no query word match)')

    return filtered if filtered else files


def _carry_aliases(target, source_key, source):
    """Record that `source_key` (and everything already merged into it) is now
    part of `target`: any of them may have been a user's stored key."""
    target.setdefault('aliases', []).extend([source_key] + source.get('aliases', []))


def _carry_dual_name_aliases(series):
    """A dual key ("starcom|u s space force") also answers to each of its names:
    rows stored before the name pair was known sit under one of them. A name is
    skipped when another group holds it as its key or in a dual key of its own
    (a franchise stub, or one name shared by two shows): it would be ambiguous."""
    claims = {}
    for key in series:
        for name in set(key.split('|')) if '|' in key else ():
            claims[name] = claims.get(name, 0) + 1
    for key, group in series.items():
        if '|' in key:
            group.setdefault('aliases', []).extend(
                n for n in key.split('|') if n not in series and claims[n] == 1)


def _separate_colliding_identities(series):
    """Give dual groups of different shows distinct state identities.

    A group's playback state and favorite sit under its identity, the LAST `|`
    segment of its key (keys.normalize_series_key). "odboj|star wars" and
    "povstalci|star wars" (and the plain "star wars") all read "star wars": one
    show's S01E01 would mark the others'. Groups that share an identity AND hold
    different uploads at the same episodes (matching.only_collisions) are different shows:
    each dual one moves its own name (a part no other key mentions) to the end.
    The old key stays an alias. No such name: the key is left as it is.
    """
    by_identity = {}
    for key in series:
        by_identity.setdefault(normalize_series_key(key), []).append(key)
    mentioned = {}
    for key in series:
        for part in key.split('|'):
            mentioned[part] = mentioned.get(part, 0) + 1
    coords = {k: _coord_sizes(g) for k, g in series.items()}
    for keys in by_identity.values():
        large = [k for k in keys if len(coords[k]) >= 3]  # fewer can never collide
        for key in sorted(large):
            if '|' not in key or not any(only_collisions(coords[key], coords[o]) for o in large if o != key):
                continue
            parts = key.split('|')
            own = [p for p in parts[:-1] if mentioned[p] == 1]
            if own:
                new_key = '|'.join([p for p in parts if p != own[0]] + [own[0]])
                series[new_key] = series.pop(key)
                series[new_key].setdefault('aliases', []).append(key)


def _owned_elsewhere(series):
    """Predicate (group key, old key): the old key's identity is that of another
    show (a group holding other uploads at the same episodes), so rows stored
    under it belong to that group, not to this one."""
    coords = {k: _coord_sizes(g) for k, g in series.items()}
    holders = {}
    for key in series:
        if len(coords[key]) >= 3:  # fewer can never collide
            holders.setdefault(normalize_series_key(key), []).append(key)

    def owned_elsewhere(key, old):
        identity = normalize_series_key(old)
        return identity != normalize_series_key(key) and len(coords[key]) >= 3 and any(
            only_collisions(coords[key], coords[o]) for o in holders.get(identity, ()))
    return owned_elsewhere


# "part 2|2003": half of "Dune - Part 2", which names no film
_RE_PART_KEY = re.compile(r'^(?:part|pt|d[ií]l|[cč]ast) ?\d{1,2}(?:\||$)')


def _finalize_aliases(groups, normalize, owned_elsewhere=None):
    """Every group exposes `aliases` (sorted list; see keys.alias_keys), minus
    any `owned_elsewhere(group key, alias)`."""
    for key, group in groups.items():
        group['aliases'] = [a for a in alias_keys(key, group.get('aliases', ()), normalize)
                            if a not in groups and not _RE_PART_KEY.match(a)
                            and not (owned_elsewhere and owned_elsewhere(key, a))]


def _coord_sizes(group):
    """{(season, episode): known file sizes} of a group."""
    return {(s, e): {_safe_size(v) for v in vs} - {0}
            for s, eps in group['seasons'].items() for e, vs in eps.items()}


def _absorb_series(series, survivors):
    """Merge each loser into its survivor (sorted: deterministic version lists), then vote the
    survivors' display names once over every member file's name."""
    for source_key in sorted(survivors):
        target_key = survivors[source_key]
        log_debug(f'Series merge: "{source_key}" → "{target_key}"')
        target, source = series[target_key], series.pop(source_key)
        merge_season_data(target, source)
        target['display_name_candidates'].extend(source['display_name_candidates'])
        _carry_aliases(target, source_key, source)
    for key in set(survivors.values()):
        series[key]['display_name'] = (pick_best_display_name_from_list(series[key]['display_name_candidates'])
                                       or series[key]['display_name'])


def merge_series(grouped):
    """Merge the series keys lib.matching decides are one show."""
    series = grouped.get('series', {})
    groups = {}
    for key, data in series.items():
        files = sum(len(vs) for eps in data['seasons'].values() for vs in eps.values())
        groups[key] = Group(key, key, files, coords=_coord_sizes(data))
    _absorb_series(series, series_survivors(groups))
    return grouped


def _strip_display_metadata(name, strip_trailing_num):
    """Strip filename metadata (extension, quality/source/codec/language tags,
    bracketed release/year tags, episode markers, separators) from a name.

    The single shared cleaning pipeline behind both display-name passes. The ONLY difference
    is `strip_trailing_num`:
      - True  -> GROUPING-vote key: also strips a trailing number so different
                 encodings of one title vote together. NOT shown to the user.
      - False -> USER-FACING string: KEEPS title numbers (sequel/season numbers
                 and number-titles like "Cobra Kai 3", "The 4400",
                 "Blade Runner 2049") so the displayed title stays faithful
                 (#8/#26/#3) while still dropping "1080p BluRay" noise.
    """
    cleaned = _RE_FILE_EXT.sub('', name)
    # Replace dots and underscores with spaces (scene naming: "Movie.Name.2010")
    cleaned = cleaned.replace('.', ' ').replace('_', ' ')
    # Normalize multiple dashes/hyphens to single space
    cleaned = _RE_MULTI_DASH.sub(' ', cleaned)
    cleaned = _unhyphenate(cleaned)
    cleaned = _RE_QUALITY.sub('', cleaned)
    cleaned = _RE_SOURCE.sub('', cleaned)
    cleaned = _RE_CODEC.sub('', cleaned)
    cleaned = _RE_LANG_LABEL.sub('', cleaned)
    cleaned = _RE_LANG_CODE.sub('', cleaned)
    cleaned = _RE_BRACKET_GROUP.sub('', cleaned)
    cleaned = _RE_UNCLOSED_TAIL.sub('', cleaned)
    if strip_trailing_num:
        cleaned = _RE_TRAILING_NUM.sub('', cleaned)
    cleaned = _RE_SE_MARKER.sub('', cleaned)
    cleaned = _RE_NxN_MARKER.sub('', cleaned)
    cleaned = _RE_TRAILING_SEP.sub('', cleaned)
    cleaned = _RE_MULTI_SPACE.sub(' ', cleaned)
    return cleaned.strip()


def _unhyphenate(name):
    """Scene names use hyphens as word separators ("Barbie-a-ruzove-balerinky").
    Hyphens inside words are separators when there are at least two and they
    outnumber the spaces; otherwise ("Spider-Man", "Gekijo-ban Chenso Man Reze-hen")
    they are part of the title."""
    inner = len(_RE_INNER_HYPHEN.findall(name))
    if inner >= 2 and inner > name.count(' '):
        return _RE_INNER_HYPHEN.sub(' ', name)
    return name


def _pick_majority(pairs):
    """Pick the display string from (vote_key, display) pairs.

    The vote key groups spellings of one title (hyphens fold into spaces so
    "Fight-Club" counts for "Fight Club"); the biggest group wins, ties go to
    the shorter key. Inside the winning group the most common display wins, so
    the result depends only on the multiset of pairs, never on their order.
    """
    key_counts = Counter(vk for vk, _ in pairs)
    best_key = min(key_counts, key=lambda k: (-key_counts[k], len(k), k))
    shown = Counter(d for vk, d in pairs if vk == best_key)
    return min(shown, key=lambda d: (-shown[d], d.isupper(), d.count('-'), len(d), d))


def _fold_hyphens(name):
    return _RE_MULTI_SPACE.sub(' ', name.replace('-', ' ')).strip()


def pick_best_display_name_from_list(names):
    """Pick the display name by majority vote over ALL candidate names.

    Each candidate is cleaned aggressively (trailing number stripped) to group
    encodings of one title; the winner is shown in its lightly cleaned form,
    which keeps title numbers ("Cobra Kai 3", "Blade Runner 2049").

    Args:
        names: List of candidate names

    Returns:
        Best name choice
    """
    if not names:
        return None

    pairs = []
    for n in names:
        heavy = _strip_display_metadata(n, strip_trailing_num=True)
        light = _strip_display_metadata(n, strip_trailing_num=False)
        if heavy and len(heavy) >= 2 and light:
            pairs.append((_fold_hyphens(heavy), light))

    if not pairs:
        # Every candidate cleaned to nothing usable — fall back to the lightly
        # cleaned first candidate, not the raw filename.
        first = min(names)
        return _strip_display_metadata(first, strip_trailing_num=False) or first

    display = _pick_majority(pairs)
    log_debug(f'Name picker: "{display}" of {len(names)} candidates')
    return display


def merge_season_data(target, source):
    """Merge the seasons/episodes of `source` into `target`; versions are deduplicated later."""
    # Merge seasons
    for season_num in source['seasons']:
        if season_num not in target['seasons']:
            # New season - copy entirely
            target['seasons'][season_num] = source['seasons'][season_num]
        else:
            # Season exists in both - merge episodes
            for ep_num in source['seasons'][season_num]:
                if ep_num not in target['seasons'][season_num]:
                    target['seasons'][season_num][ep_num] = source['seasons'][season_num][ep_num]
                else:
                    # Just extend — dedup/sort happens once after all merges
                    target['seasons'][season_num][ep_num].extend(source['seasons'][season_num][ep_num])

    target['total_episodes'] = sum(len(episodes) for episodes in target['seasons'].values())


def deduplicate_versions(versions):
    """Order-preserving dedup by ident; by (name, size) only when the ident is missing or 'unknown'.
    Mirrors (same name and size, other ident) are kept so a live copy is not lost to a dead one."""
    if not versions:
        return []

    seen_idents = set()
    seen_name_size = set()
    result = []

    for v in versions:
        is_duplicate = False

        # Primary: by ident (valid, non-'unknown'). A distinct ident is a
        # distinct file — do NOT fall through to the name+size check, or two
        # genuine mirrors of the same scene release (same name+size, different
        # ident) would be collapsed and a live copy dropped for a dead one.
        ident = v.get('ident')
        has_ident = bool(ident) and ident != 'unknown'
        if has_ident:
            if ident in seen_idents:
                is_duplicate = True
            else:
                seen_idents.add(ident)
        else:
            # Fallback only when ident is absent/unknown: dedup by name+size,
            # or by name alone when size is missing. Sizes are normalized to a
            # hashable int (a list/garbage size never raises here).
            name = v.get('name')
            if name:
                key = (name, _safe_size(v))
                if key in seen_name_size:
                    is_duplicate = True
                else:
                    seen_name_size.add(key)

        if not is_duplicate:
            result.append(v)

    return result


def _file_series_keys(filename, ep_info, legacy_site=False):
    """(canonical_key, display_name, legacy_keys) a parsed series file is grouped under.

    `legacy_keys` are the keys it had before its alias / dual name was read: rows stored under
    them resolve through the group's aliases. `legacy_site` reads the name with the site-prefix
    list older versions used (key derivation for `_site_legacy_series_keys`).
    """
    series = ep_info['series_name']
    canonical_key = series
    legacy_keys = []    # keys this file had before its alias was read
    display_name = get_display_name(ep_info['original_name'])

    # Extract raw name for dual-name detection (works even when CSFD disabled)
    bare = strip_site_prefix(filename, legacy_site)
    match = match_episode_marker(bare)
    alias_read_from_parens = not match
    if not match:  # season text ("S3") is not part of the name the alias key is built from
        match = _PATTERN_ABSOLUTE_ALIAS.match(extract_season_from_text(bare)[1])
    if match:
        raw_name = match.group(1)
        if '\u2013' in raw_name or '\u2014' in raw_name:
            # keys used to keep the text after an en/em dash ("peaky
            # blinders – gangy z birminghamu"): rows stored under it
            legacy_keys.extend(sorted(legacy_names(raw_name) - {series}))
        dual_names = extract_dual_names(core_title(raw_name))
        old_duals = _old_dual_keys(extract_dual_names(raw_name))

        # Priority 1: Dual names in filename
        if dual_names:
            dual_ck, dual_dn = _dual_canonical(dual_names[0], dual_names[1])
            if dual_ck:
                canonical_key = dual_ck
                if alias_read_from_parens:
                    legacy_keys.append(series)
                if dual_dn:
                    display_name = dual_dn
                log_debug(f'Dual names detected: {dual_names[0]} / {dual_names[1]}')

        legacy_keys.extend(old_duals)

    return canonical_key, display_name, [k for k in legacy_keys if k]


def _site_legacy_series_keys(filename):
    """Keys this file had before its release-site prefix was recognised (group aliases).

    The key that was only the site ("7hitmovies best") is left out: it names every title of that
    site, so no row or favorite under it can be attributed to this series.
    """
    if strip_site_prefix(filename) == strip_site_prefix(filename, legacy=True):
        return []
    old_info = parse_episode_info(filename, legacy_site=True)
    if not old_info or not old_info['is_series']:
        return []
    old_key, _, old_legacy = _file_series_keys(filename, old_info, legacy_site=True)
    site_only = legacy_site_prefix_key(filename)
    return [k for k in (old_key, *old_legacy, old_info.get('legacy_series_name')) if k and k != site_only]


def group_by_series(files, token=None, enable_csfd=True, search_query=None):
    """Group files into series and movies.

    Returns {'series': {key: {'display_name', 'seasons': {season: {episode: [file]}},
    'total_episodes', 'aliases'}}, 'movies': see group_movies, 'non_series': [file]};
    versions are sorted best first."""
    xbmc.log(f'[yeplaya] group_by_series: Processing {len(files)} files', xbmc.LOGDEBUG)

    # Pre-filter irrelevant results if search query provided and setting enabled
    if search_query:
        try:
            filter_enabled = _addon.getSettingBool('filter_irrelevant')
        except (ValueError, AttributeError, TypeError):
            filter_enabled = True

        if filter_enabled:
            files = _filter_irrelevant(files, search_query)

    result = {'series': {}, 'movies': {}, 'non_series': []}

    # Parse everything first: "Name NN - MM" is season NN only given the show's other files.
    parsed, dated = [], {}
    for file_dict in files:
        filename = file_dict.get('name', '')
        movie_info = parse_movie_info(filename) if filename else None
        # a file with a year is a series only with a real episode marker ("Series 2016 (S01E01)")
        ep_info = None
        if filename and movie_info and is_part_numbered(filename) and not has_episode_marker(filename):
            dated[len(parsed)] = movie_info['year']
        if filename and (not movie_info or has_episode_marker(filename) or len(parsed) in dated):
            ep_info = parse_episode_info(filename)
        parsed.append((movie_info, ep_info))
    movie_infos, episodes = [m for m, _ in parsed], [e for _, e in parsed]
    apply_season_readings(episodes)
    apply_title_years(episodes)
    settle_dated_parts(episodes, dated)
    # a file with a release year stays a movie
    adopt_episodes(['' if movie else f.get('name', '') for f, movie in zip(files, movie_infos)], episodes)
    parsed = list(zip(movie_infos, episodes))

    for index, file_dict in enumerate(files):  # no zip(strict=): Kodi 19 ships Python < 3.10
        movie_info, ep_info = parsed[index]
        filename = file_dict.get('name', '')
        if not filename:  # Handle empty/None filenames
            result['non_series'].append(file_dict)
            continue

        # If it's a series match, process it
        if ep_info and ep_info['is_series']:
            season = ep_info['season']
            episode = ep_info['episode']

            canonical_key, display_name, legacy_keys = _file_series_keys(filename, ep_info)

            # Initialize series structure if needed (use canonical_key)
            if canonical_key not in result['series']:
                series_meta = {
                    'display_name': display_name,
                    'display_name_candidates': [display_name],
                    'seasons': {},
                    'total_episodes': 0
                }
                result['series'][canonical_key] = series_meta
            else:
                # Add this episode's display name as candidate
                result['series'][canonical_key]['display_name_candidates'].append(display_name)
            # keys this file had before its season marker was parsed ("suits s03")
            for old_key in (*legacy_keys, ep_info.get('legacy_series_name'), *ep_info.get('legacy_names', ()),
                            *_site_legacy_series_keys(filename)):
                if old_key and old_key != canonical_key:
                    result['series'][canonical_key].setdefault('aliases', []).append(old_key)

            # Initialize season dict if needed
            if season not in result['series'][canonical_key]['seasons']:
                result['series'][canonical_key]['seasons'][season] = {}

            if movie_info and not LEGACY_EPISODE_MARKER_ANYWHERE.search(filename):
                # a movie until its marker spelling was recognised ("Show.S03.E01.2025"): playback
                # state stored under that movie key resolves for the episode (state.resolve_state_key)
                file_dict['legacy_movie_key'] = _movie_key_and_display(movie_info)[0]

            # Add episode and metadata to file dict
            file_dict['episode'] = episode
            file_dict['season'] = season
            file_dict['series_name'] = canonical_key

            # Defer quality metadata parsing — computed on demand in version dialogs

            # Extract language tag for metadata storage
            file_dict['language'] = extract_language_tag(filename)

            # Initialize episode list if needed (for duplicates)
            if episode not in result['series'][canonical_key]['seasons'][season]:
                result['series'][canonical_key]['seasons'][season][episode] = []

            # Duplicates (same ident) are collapsed by deduplicate_versions below;
            # same name+size with a distinct ident is a mirror and is kept.
            result['series'][canonical_key]['seasons'][season][episode].append(file_dict)
        else:
            result['non_series'].append(file_dict)

    # Sort versions by quality score (highest first) and calculate unique episode counts
    for _series_key, series_data in result['series'].items():
        unique_episodes = set()
        for season_num, episodes in series_data['seasons'].items():
            for ep_num, versions in episodes.items():
                # Deduplicate versions (final cleanup). Sorting is deferred to
                # the single post-merge pass below — sorting here too would just
                # be redone after merges.
                series_data['seasons'][season_num][ep_num] = deduplicate_versions(versions)

                # Track unique episodes
                unique_episodes.add((season_num, ep_num))

        # Update total with unique count
        series_data['total_episodes'] = len(unique_episodes)

        # Pick best display name from all candidates
        # Candidates are kept: merges re-vote over every member file's name.
        best_name = pick_best_display_name_from_list(series_data['display_name_candidates'])
        if best_name:
            series_data['display_name'] = best_name

    merge_series(result)

    _separate_colliding_identities(result['series'])
    _carry_dual_name_aliases(result['series'])
    owned_elsewhere = _owned_elsewhere(result['series'])
    _finalize_aliases(result['series'], normalize_series_key, owned_elsewhere)


    # Single dedup+sort pass after all merges (avoids redundant per-merge dedup)
    for group_key, series_data in result['series'].items():
        unique_episodes = set()
        for season_num, episodes in series_data['seasons'].items():
            for ep_num, versions in episodes.items():
                # Merges re-key groups after series_name was set. Rebind each
                # member to its final group key so the state key built from the
                # file (list time) equals the one play() builds from the URL.
                for v in versions:
                    if v.get('series_name') != group_key:
                        if not owned_elsewhere(group_key, v.get('series_name') or ''):
                            v['premerge_series_name'] = v.get('series_name')
                        v['series_name'] = group_key
                    # list-item state lookup (utils.tolistitem) resolves rows
                    # stored under any key this group was merged from
                    v['series_aliases'] = series_data['aliases']
                episodes[ep_num] = deduplicate_versions(versions)
                episodes[ep_num].sort(
                    key=_version_sort_key,
                    reverse=True)
                unique_episodes.add((season_num, ep_num))
        series_data['total_episodes'] = len(unique_episodes)

    # Group remaining files as movies (if setting enabled)
    try:
        group_movies_enabled = _addon.getSettingBool('group_movies')
    except (ValueError, AttributeError, TypeError):
        group_movies_enabled = True  # Default to enabled

    if group_movies_enabled:
        try:
            # "the_witcher.avi" next to the series The Witcher names no film
            shows = {name for key in result['series'] for name in key.split('|')}
            movies_result = group_movies(
                [f for f in result['non_series']
                 if not shows or parse_movie_info(f.get('name', ''))
                 or movie_title(f.get('name') or '')[0] not in shows])
            result['movies'] = movies_result['movies']

            # Update non_series to exclude grouped movies. Use .get('ident')
            # throughout: a file with no <ident> (removed/edge entries under
            # maybe_removed) must not abort the whole exclusion step (which
            # would leave grouped movies duplicated in the flat list).
            grouped_movie_idents = set()
            grouped_movie_obj_ids = set()
            for movie_data in movies_result['movies'].values():
                for version in movie_data['versions']:
                    ident = version.get('ident')
                    if ident:
                        grouped_movie_idents.add(ident)
                    else:
                        # Ident-less versions can't be excluded by ident; fall
                        # back to object identity (the movie pipeline reuses the
                        # same dicts from non_series, never copies) so they don't
                        # stay duplicated in the flat list.
                        grouped_movie_obj_ids.add(id(version))

            result['non_series'] = [
                f for f in result['non_series']
                if f.get('ident') not in grouped_movie_idents
                and id(f) not in grouped_movie_obj_ids
            ]

            # CSFD movie enrichment removed (feature disabled)
        except Exception as e:
            log_debug(f"Error grouping movies: {e}")
            # Continue without movie grouping

    return result


def _movie_key_and_display(movie_info):
    """Canonical key "title|year" and raw display title of one parsed movie file."""
    canonical_key = f"{movie_info['title']}|{movie_info['year']}"
    display_name = movie_info['raw_title']
    # Handle dual names (deterministic regardless of csfd availability).
    if movie_info['dual_names']:
        dual_ck, dual_dn = _dual_canonical(
            movie_info['dual_names'][0], movie_info['dual_names'][1])
        if dual_ck:
            canonical_key = f"{dual_ck}|{movie_info['year']}"
            if dual_dn:
                display_name = dual_dn
    return canonical_key, display_name


def _vote_movie_display(key, movie_data):
    """Display name voted over the member files of a (merged) movie group.

    Every version's own title is cleaned and votes; only files whose own key is
    the group's key count (an edition/alias merged in cannot rename the group),
    falling back to everyone. Versions survive merges, so counts do too.
    """
    own, every = [], []
    for v in movie_data['versions']:
        info = parse_movie_info(v.get('name', ''))
        if not info:
            continue
        k, display = _movie_key_and_display(info)
        cleaned = _clean_movie_display_name(display)
        if cleaned:
            every.append((_fold_hyphens(cleaned), cleaned))
            if k == key:
                own.append(every[-1])
    pairs = own or every
    if not pairs:
        return _clean_movie_display_name(movie_data['display_name'])
    return _pick_majority(pairs)


def _site_legacy_movie_keys(filename):
    """Keys this file had before its release-site prefix was recognised (group aliases)."""
    if strip_site_prefix(filename) == strip_site_prefix(filename, legacy=True):
        return []
    old_info = parse_movie_info(filename, legacy_site=True)
    if not old_info:
        return []
    old_key = _movie_key_and_display(old_info)[0]
    return [k for k in (old_key, *('{}|{}'.format(t, old_info['year'])
                                   for t in _old_dual_keys(old_info['legacy_dual_names']))) if k]


def group_movies(files):
    """Group movie files by title and year: {'movies': {'inception|2010': {'display_name', 'year',
    'versions', 'canonical_key', 'aliases'}}}."""
    result = {'movies': {}}
    undated = []

    for file_dict in files:
        movie_info = parse_movie_info(file_dict.get('name', ''))

        if not movie_info:
            undated.append(file_dict)
            continue

        canonical_key, display_name = _movie_key_and_display(movie_info)

        # Initialize movie entry
        if canonical_key not in result['movies']:
            result['movies'][canonical_key] = {
                'display_name': display_name,
                'year': movie_info['year'],
                'versions': [],
                'canonical_key': canonical_key
            }
        old_titles = _old_dual_keys(movie_info['legacy_dual_names']) or movie_info['legacy_titles']
        old_keys = [*_site_legacy_movie_keys(file_dict.get('name', '')),
                    *('{}|{}'.format(t, movie_info['year']) for t in old_titles if t)]
        result['movies'][canonical_key].setdefault('aliases', []).extend(
            k for k in old_keys if k and k != canonical_key)

        # Add version
        result['movies'][canonical_key]['versions'].append(file_dict)

    # Deduplicate and sort versions by size (largest first)
    for movie_data in result['movies'].values():
        # Deduplicate versions (final cleanup)
        movie_data['versions'] = deduplicate_versions(movie_data['versions'])

        # Sort by size
        movie_data['versions'].sort(
            key=_version_sort_key,
            reverse=True
        )

    merge_movies(result)
    attach_undated_movies(result['movies'], undated)

    # Display names: majority vote over every member file's cleaned title
    for key, movie_data in result['movies'].items():
        movie_data['display_name'] = _vote_movie_display(key, movie_data)

    _finalize_aliases(result['movies'], normalize_movie_key)
    return result


def _finalize_merged_versions(movies, target_keys):
    """Dedup + quality-sort each merge target's versions once, after all moves."""
    for key in target_keys:
        if key in movies:
            versions = deduplicate_versions(movies[key].get('versions', []))
            versions.sort(key=_version_sort_key, reverse=True)
            movies[key]['versions'] = versions


def _absorb_movies(movies, survivors):
    """Merge each loser's versions into its survivor, then dedup+sort once."""
    for source_key in sorted(survivors):
        target_key = survivors[source_key]
        log_debug(f'Movie merge: "{source_key}" → "{target_key}"')
        movies[target_key]['versions'].extend(movies[source_key]['versions'])
        _carry_aliases(movies[target_key], source_key, movies[source_key])
        del movies[source_key]
    _finalize_merged_versions(movies, set(survivors.values()))


def _clean_movie_display_name(name):
    """Clean a movie display name: dots→spaces, fix artifacts, fix reversed dual names."""
    cleaned = name
    cleaned = cleaned.replace('.', ' ').replace('_', ' ')
    cleaned = _RE_MULTI_DASH.sub(' ', cleaned)  # Multiple dashes → space
    cleaned = _unhyphenate(cleaned)
    # Release tags are not part of the title ("BRrip CZ dabing", "1080p")
    for tag in (_RE_QUALITY, _RE_SOURCE, _RE_CODEC, _RE_LANG_LABEL, _RE_LANG_CODE_TAIL):
        cleaned = tag.sub('', cleaned)
    # Unclosed bracket tail with no word in it ("Barbie (2023") is a cut-off year/tag
    cleaned = _RE_UNCLOSED_TAIL.sub('', cleaned)
    if not _RE_LEADING_HYPHEN.search(cleaned):  # "-Title-" pairs are kept
        cleaned = _RE_DANGLING_HYPHEN.sub('', cleaned)  # "dvířka-" left by a removed tag

    # Fix reversed dual names: "Something / Main Title" → "Main Title"
    # Keep only the part that looks like a proper title (longer, no parenthesized metadata)
    if ' / ' in cleaned:
        parts = cleaned.split(' / ', 1)
        # Pick the part that is shorter and cleaner (fewer artifacts)
        p0_clean = parts[0].strip().lstrip('(').rstrip(',')
        p1_clean = parts[1].strip().lstrip('(').rstrip(',')
        # If one part is mostly metadata (actors, language codes), use the other
        if len(p0_clean) > 0 and len(p1_clean) > 0:
            # Heuristic: if one part starts with lowercase or has commas (actor list), it's metadata
            p0_meta = p0_clean[0].islower() or p0_clean.count(',') >= 2
            p1_meta = p1_clean[0].islower() or p1_clean.count(',') >= 2
            if p0_meta and not p1_meta:
                cleaned = p1_clean
            elif p1_meta and not p0_meta:
                cleaned = p0_clean

    # Strip leading/trailing separators
    cleaned = re.sub(r'^[\s\-]+', '', cleaned)
    cleaned = re.sub(r'[\s\-,]+$', '', cleaned)

    # Remove only consecutive duplicate words: "Blade -Blade" → "Blade", "Matrix Matrix" → "Matrix"
    # Preserves non-consecutive: "Run Lola Run", "New York New York", "Sing Sing"
    words = cleaned.split()
    if len(words) >= 2:
        deduped = [words[0]]
        for w in words[1:]:
            if w.lower().strip('-[]()') != deduped[-1].lower().strip('-[]()'):
                deduped.append(w)
        cleaned = ' '.join(deduped)

    cleaned = _RE_MULTI_SPACE.sub(' ', cleaned).strip()
    return cleaned


def merge_movies(result):
    """Merge the movie keys lib.matching decides are one film."""
    movies = result.get('movies', {})
    groups = {}
    for key, data in movies.items():
        segments = set()
        for v in data['versions']:
            info = parse_movie_info(v.get('name', ''))
            if info:
                segments.update(title_segments(info['raw_title']))
        groups[key] = Group(key, key.rsplit('|', 1)[0], len(data['versions']), year=data['year'],
                            segments=segments)
    _absorb_movies(movies, movie_survivors(groups))
    return result


def attach_undated_movies(movies, files):
    """Add each file that states no year to the dated group of its title.

    Several years carrying the title: only a clearly dominant one (3x the files) takes it,
    otherwise it stays ungrouped. `movies` is updated in place.
    """
    index, size = {}, {k: len(g['versions']) for k, g in movies.items()}
    for key, group in movies.items():
        # only whole titles: "Simpsonovi.avi" is not "Simpsonovi - To jsme my"
        for known in (key, *group.get('aliases', ())):
            names = known.rsplit('|', 1)[0].split('|')
            # "blade|trinity" may be one title with a dash
            if len(names) <= 2:
                index.setdefault(compact(title_words(' '.join(names))), set()).add(key)
    touched = set()
    for file_dict in files:
        title, raw = movie_title(file_dict.get('name') or '')
        words = title_words(title)
        if len(compact(words)) < 2:
            continue
        # "Parazit / Parasite" may join through its parts only when every part points there; a
        # lone "Barbie - Subtitle" names another film than "Barbie"
        # "Blade 3 Trinity" answers to "Blade Trinity"
        inner = [w for i, w in enumerate(words) if not (w.isdigit() and 0 < i < len(words) - 1)]
        numbers = numbers_of(words)
        found = index.get(compact(words)) or index.get(compact(without_edition(words)))
        if not found and len(inner) >= 2 and index.get(compact(inner)):
            found, numbers = index[compact(inner)], frozenset()
        found = (found
                 or set.intersection(*([set(index.get(compact(title_words(t)), ())) for t in title_segments(raw)]
                                       or [set()])))
        ranked = sorted((k for k in found
                         if not sequels_differ(numbers, numbers_of(title_words(k.rsplit('|', 1)[0])))),
                        key=lambda k: (-size[k], k))
        if ranked and (len(ranked) == 1 or size[ranked[0]] >= 3 * size[ranked[1]]):
            movies[ranked[0]]['versions'].append(file_dict)
            touched.add(ranked[0])
    _finalize_merged_versions(movies, touched)


def fetch_and_group_series(token, what, category, sort, limit=500, max_pages=20, cancel_callback=None, first_page_files=None, first_page_total=None):
    """Fetch up to `max_pages` pages of search results and group them (see group_by_series).
    `first_page_files` / `first_page_total` avoid fetching the first page twice."""
    all_files = []
    offset = 0
    page = 0

    # Relevance filtering is meaningless for the browse sentinel — pass '' so
    # group_by_series does not run _filter_irrelevant against the literal
    # '%#NONE#%' token (wasted work; would drop everything but for a fallback).
    filter_query = '' if what == NONE_WHAT else what

    # Use pre-fetched first page if provided
    if first_page_files is not None:
        all_files.extend(first_page_files)
        if first_page_total is not None and len(first_page_files) >= first_page_total:
            return group_by_series(all_files, token=token, enable_csfd=False, search_query=filter_query) if all_files else None
        offset = len(first_page_files)
        page = 1

    consecutive_short = 0
    # True once the fetch stopped for a NATURAL/error reason (reached the
    # reported total, empty/short pages, cancellation, API error) rather than
    # by hitting the page cap. Used to suppress a spurious truncation warning
    # on a clean, complete fetch that happened to use the last allowed page
    reached_end = False

    while page < max_pages:
        # Check for cancellation
        if cancel_callback and cancel_callback():
            log_debug('fetch_and_group_series: cancelled by callback')
            reached_end = True
            break

        response = api('search', {
            'what': '' if what == NONE_WHAT else what,
            'category': category,
            'sort': sort,
            'limit': limit,
            'offset': offset,
            'wst': token,
            'maybe_removed': 'true'
        })

        if response is None:
            reached_end = True
            break

        xml = parse_xml(response.content)
        if not is_ok(xml):
            reached_end = True
            break

        # Collect files from this page
        page_files = []
        for file in xml.iter('file'):
            item = todict(file)
            page_files.append(item)

        if not page_files:
            reached_end = True
            break

        all_files.extend(page_files)

        # Read the server's total result count.
        try:
            total = int(xml.find('total').text)
        except (AttributeError, ValueError, TypeError):
            total = None

        # Advance by the ACTUAL number of files returned, not by `limit`. The
        # server may hand back a short page mid-stream; advancing by `limit`
        # would skip the unreturned [len(page_files), limit) slice.
        offset += len(page_files)
        page += 1

        # Done when we've reached the reported total.
        if total is not None and offset >= total:
            reached_end = True
            break

        # Runaway guard (NOT the old aggressive <10% early-stop, which dropped
        # legitimate mid-stream short pages — #11): only stop early if several
        # consecutive pages are essentially empty AND we have no total to trust.
        if len(page_files) < 5:
            consecutive_short += 1
            if consecutive_short >= 3 and total is None:
                log_debug('fetch_and_group_series: stop (tiny pages, no total)')
                reached_end = True
                break
        else:
            consecutive_short = 0

    # Warn ONLY when the page cap actually truncated a larger result set — i.e.
    # the loop exited because it ran out of allowed pages, not because the fetch
    # completed naturally.
    if page >= max_pages and not reached_end:
        log_warning('fetch_and_group_series: hit max_pages={} cap at {} files; '
                    'results may be incomplete'.format(max_pages, len(all_files)))

    # Group by series and movies
    return group_by_series(all_files, token=token, enable_csfd=False, search_query=filter_query) if all_files else None

