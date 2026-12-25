# -*- coding: utf-8 -*-
# Module: parsing
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html

import datetime
import functools
import re
import unicodedata

from lib.keys import season_in_key

_CURRENT_YEAR = datetime.datetime.now().year

# Max filename length fed to the lazy `(.+?)[sep]+` parsing regexes. Beyond
# this they backtrack quadratically; real Webshare filenames are < 260 chars.
_MAX_PARSE_LEN = 300

try:
    from unidecode import unidecode
except ImportError:
    def unidecode(text):
        return _strip_marks(text)

# Compiled regex patterns for performance
# A separator run is entered at its start only ("(?<!...)" before "[...]+"): without it a long
# run is retried from every position, quadratic on "a........".
_NAME_THEN_SEP = r'^(.+?)(?<![\s_\.\-])[\s_\.\-]+'
# Season/episode marker, groups (season, episode): "S01E05", "S01 E001", "S03.E13", "S02 EP01",
# "S01EP02", "S3 Ep 05", "S04xE13", "S1x25", "SE1 EP035" (but not the codec in "S01x265" or the "S0XE01" placeholder). A gap or
# dot between the season and episode part is still ONE marker, else the season digits leak into
# the series name.
_SE_MARKER = r'[Ss][Ee]?(\d{1,2})(?:(?<![Ss]0)[xX](?!26[45])[Ee]?|[\s_.\-]{0,3}[Ee][Pp]?[\s.]?)(\d{1,3})'
_PATTERN_S00E00 = re.compile(_NAME_THEN_SEP + r'[\(\[]?' + _SE_MARKER + r'[\)\]]?')
# The marker anywhere (movie-vs-series gate): a bracketed/gapped marker next to a year still routes to series.
EPISODE_MARKER_ANYWHERE = re.compile(
    r'(?<![A-Za-z0-9])(?:' + _SE_MARKER + r'|\d{1,2}x\d{1,3})(?![A-Za-z0-9])')
# The marker gate before gap/dot/EP spellings were recognised: with a release year such a file was a movie
# (legacy movie-key derivation only).
LEGACY_EPISODE_MARKER_ANYWHERE = re.compile(
    r'(?<![A-Za-z0-9])(?:[Ss]\d{1,2}[Ee]\d{1,3}|\d{1,2}x\d{1,3})(?![A-Za-z0-9])')
_PATTERN_S00E00_REVERSED = re.compile(r'^' + _SE_MARKER + r'[\s_\.\-]+(.+?)$')  # Episode marker first
_PATTERN_0x00 = re.compile(_NAME_THEN_SEP + r'[\(\[]?(\d{1,2})x(\d{1,3})[\)\]]?')
# The marker format before the gap/dot/EP spellings were recognised (legacy-key derivation only).
_PATTERN_S00E00_LEGACY = re.compile(r'^(.+?)[\s_\.\-]+[\(\[]?[Ss](\d{1,2})[Ee](\d{1,3})[\)\]]?')
_PATTERN_ABSOLUTE_EP = re.compile(r'^(.+?)[\s_\.\-]+(?:ep?\.?\s*)?(\d{1,3})(?!\d)', re.IGNORECASE)
# "Bleach 008 - 17th June": a zero-padded number before the dash is the episode, the rest its title.
_PATTERN_PADDED_BEFORE_DASH = re.compile(r'^(.+?)(?<![\s_\.])[\s_\.]+(0\d{1,2})\s+-\s+(?=\d{1,3}\.[^\W\d_]{4}|\D)')
# Czech/Slovak "5. díl" = episode 5.
_PATTERN_DIL = re.compile(r'^(.+?)(?<![\s_\.\-\(])[\s_\.\-\(]+(\d{1,3})\.\s*(?:d[ií]l|epizoda)(?![a-z])', re.IGNORECASE)
# "Dark Matter 1-09": season 1, episode 9.
# the lookahead only spares the quadratic "(.*x.*?)" a name with no such number at all
_PATTERN_SEASON_DASH_EP = re.compile(r'^(?=.*[1-9]-[0-4]\d)(.*[^\W\d_].*?)(?<![\s_\.])[\s_\.]+([1-9])-(0[1-9]|[1-4]\d)(?![\d\-])')
# "06x08 Title": marker first.
_PATTERN_0x00_REVERSED = re.compile(r'^(\d{1,2})x(\d{1,3})(?![\dA-Za-z])[\s_\.\-]+(.+)$')
# A title ends where release tags begin ("Squid Game 2021 HD CZ tit ...", "Film-akcni-cz").
# Genre words also occur in titles ("Total Drama"): they are tags only when set off by a
# delimiter ("Film-horor") or listed with another genre ("akcni komedie").
_GENRES = r'ak[cč]n[ií]|komedie|horor|krimi|dobrodru[zž]n[yý]|muzik[aá]l|sci[\s._-]?fi|thriller|drama'
_RE_JUNK = re.compile(
    r'(?<![^\W_])(?:cz|sk|en|eng|cze|czdab|cztit|dab|dabing|titulky|tit|subs?|dub|hd|fullhd|fhd|uhd|uhdrdv|4k|'
    r'480p|720p|1080p|2160p|web[\s._-]?(?:dl|rip)|bd[\s._-]?rip|br[\s._-]?rip|dvd[\s._-]?rip|hdtv|bluray|'
    r'multisubs|novinka|novinky|a[\s._]k[\s._]a|aka|(?P<genre>multi|' + _GENRES + r'))(?![^\W_])', re.IGNORECASE)
_RE_NEXT_GENRE = re.compile(r'[\s._,\-]+(?:' + _GENRES + r')(?![^\W_])', re.IGNORECASE)
# Trailing uploader credit: "... by Dyk", "... od zilvar13".
_RE_UPLOADER = re.compile(r'(?<=[^\s._\-])[\s._\-]+(?:by[\s._]+[^\W_]+|od[\s._]+[^\W\d_]*\d\w*)[\s\-\'._]*$', re.IGNORECASE)
_RE_SEGMENT = re.compile(r'(\s+-\s+|\s*/\s*)')
_PUNCT = {ord(c): r for chars, r in (
    ('\u2010\u2011\u2012\u2013\u2014\u2015\u2212', '-'), ('\u2018\u2019\u201a\u2032\u00b4', "'"),
    ('\u201c\u201d\u201e\u2033\u00ab\u00bb', '"'), ('\ua789\u2236\u02d0\ufe55', ':'), ('\u2044\u2215', '/'),
    ('\u00d7', 'x')) for c in chars}
_PUNCT.update({ord(a): b for a, b in zip('øØłŁđĐı', 'oOlLdDi')})
_PUNCT.update({ord('ß'): 'ss', ord('æ'): 'ae', ord('Æ'): 'AE', ord('œ'): 'oe', ord('Œ'): 'OE'})


def fold_text(text):
    """Diacritics and typographic punctuation to ASCII, identical with and without unidecode.

    Letters of other scripts are dropped from a name that also has a Latin one ("电锯人 Chainsaw
    Man"), and kept as they are in a name that has none.
    """
    try:
        text.encode('ascii')
        return text
    except UnicodeEncodeError:
        pass
    chars = [c for c in unicodedata.normalize('NFKD', text.translate(_PUNCT))
             if not unicodedata.combining(c)]
    latin = any(c.isascii() and c.isalpha() for c in chars)
    return ''.join(c if c.isascii() or (c.isalnum() and not latin) else ' ' for c in chars)


@functools.lru_cache(maxsize=4096)
def core_title(raw_name):
    """`raw_name` without release tags, cast lists and uploader credits.

    Cut per " - " / "/" segment, so a second title after a tag is kept. The leading word is
    never a tag ("En route"). Returns the input when nothing would be left.
    """
    name = raw_name
    name = re.sub(r'\((?!\d)[^()]*$', '', name)  # unclosed "(Actor, Actor-"; "(2 díl" tells parts apart
    name = re.sub(r'\([^()]*,[^()]*,[^()]*\)', ' ', name)
    out = []
    for index, part in enumerate(_RE_SEGMENT.split(name)):
        if index % 2:
            out.append(part)
            continue
        for match in _RE_JUNK.finditer(part):
            if match.group('genre') and not (part[:match.start()].rstrip(' ')[-1:] in '-([,|'
                                             or _RE_NEXT_GENRE.match(part, match.end())):
                continue
            if index or len(part[:match.start()].strip(' ._-([')) >= 2:
                part = part[:match.start()].rstrip(' ._-([{,')
                break
        out.append(part)
    name = ''.join(out)
    credit = _RE_UPLOADER.search(name)
    # "Naruto Movie 3 by Dyk", "... od zilvar13"; "Kiss Me by Moonlight" is a title: a credit needs
    # a digit in the name, a gap / dash before it or a number / bracket right before it
    if credit and len(re.findall(r'[^\W_]+', name[:credit.start()])) >= 2 and (
            re.search(r'\d', credit.group()) or credit.group()[:2] in ('  ', ' -')
            or name[:credit.start()].rstrip(' ._-')[-1:] in '0123456789)]'):
        name = name[:credit.start()]
    name = re.sub(r'(?:\s+-\s+|\s*/\s*)+$', '', name).lstrip(' ._-,').rstrip(' ._-,([')
    return name if len(name) >= 2 else raw_name
# Prefer a spaced " - N" dash before the general pattern so titles with an
# earlier bare number ("Show - Part 2 - 05") bind the episode after the LAST
# " - " rather than the first number. Strictly more restrictive, so it only
# reorders which number binds; when it doesn't match, the general one is used.
_PATTERN_ABSOLUTE_EP_DASH = re.compile(r'^(.+?)[\s_]+-[\s_]+(?:ep?\.?\s*)?(\d{1,3})(?!\d)', re.IGNORECASE)
# `Name NN - MM`: the 1-2 digit token before the dash is either the season or a part of the name.
_PATTERN_BARE_SEASON_BEFORE_DASH = re.compile(r'^(.*\S)\s+(\d{1,2})$')
# "Season 2", "2nd Season", and the bare "S3" / "S 3" token ("Jujutsu Kaisen S3 - 01"). A digit
# or letter glued behind it ("S1080", "S3P1", "S7EN") is not a season.
_PATTERN_SEASON_TEXT = re.compile(
    r'(?:Season\s*(\d{1,2})|(\d{1,2})(?:st|nd|rd|th)\s*Season|(?:^|\s)S\s*(\d{1,2})(?![\dA-Za-z])(?!\s*[Ee]))',
    re.IGNORECASE)
# What counted as season text before the bare "S3" token (legacy-key derivation only).
_PATTERN_SEASON_TEXT_LEGACY = re.compile(
    r'(?:Season\s*(\d{1,2})|(\d{1,2})(?:st|nd|rd|th)\s*Season|(?:^|\s)S(?:eason)?\s+(\d{1,2})(?!\s*[Ee]))',
    re.IGNORECASE)
# Single-word title glued to a 3-digit absolute number: "Naruto006.mkv", "Naruto066-067.mkv".
# Needs zero padding or a "-NNN" range as evidence, so "Fahrenheit451.mkv" / "Catch22" stay titles.
_PATTERN_ABSOLUTE_GLUED = re.compile(r'^([^\W\d_]{4,})(\d{3})(-\d{3})?\.[A-Za-z0-9]{2,4}$')
_PATTERN_QUALITY = re.compile(r'\b(1080p|720p|2160p|4K|BluRay|WEB-DL|HDTV|WEBRip|BRRip)\b', re.IGNORECASE)
_PATTERN_CODEC = re.compile(r'\b(x264|x265|H\.?264|H\.?265|HEVC|XviD)\b', re.IGNORECASE)
_PATTERN_AUDIO = re.compile(r'\b(DD5\.1|DTS|AC3|AAC)\b', re.IGNORECASE)
# A release year (19xx/20xx) not touching other digits: "The.4400" and "Show 123456" keep their digits.
_PATTERN_YEAR = re.compile(r'(?<!\d)\[?(?:19|20)\d{2}\]?(?!\d)')
# WxH pixel size ("1920x1080"); stripped before the year so it leaves no stray "x" in a key.
_PATTERN_PIXELS = re.compile(r'(?<!\d)\d{3,4}x\d{3,4}(?!\d)')
# Release-site prefix ("7HitMovies.cool - ", "www.site.org - "): a domain followed by a spaced dash.
# Only TLDs that are neither English words nor plausible title endings ("The.Net", "Reality.TV"):
# the TLD alone is evidence enough. Every other site TLD needs the host evidence below.
_RE_SITE_PREFIX = re.compile(
    r'^\s*(?:www\.)?[\w-]+(?:\.[\w-]+)*\.(?:com|org|xyz|cc|ws|io|eu)\s+-\s+',
    re.IGNORECASE)
# The pre-word-TLD list incl. its word TLDs, ungated: only for deriving older keys (`legacy`).
_RE_SITE_PREFIX_LEGACY = re.compile(
    r'^\s*(?:www\.)?[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|info|biz|cool|club|site|top|vip|xyz|live|cc|ws|tv|to|me|io|eu)\s+-\s+',
    re.IGNORECASE)
# Junk-site TLDs that are also English words ("The.Dead.Zone - S01E01", "Danger.Zone - 05"), so the
# TLD alone is no evidence: lowercase TLD, ONE host label, and a host that looks like a site name
# (a digit or capital after its first character: "7HitMovies", "SkyMoviesHD", "bolly4u").
# "com.de" is a two-label suffix, but the host in front of it is still ONE label, so the guard holds.
_RE_SITE_PREFIX_WORD_TLD = re.compile(
    r'^\s*(?:[wW]{3}\.)?[\w-](?=[\w-]*[\dA-Z])[\w-]*\.(?:dad|forum|buzz|diy|best|moe|zone|watch|green|com\.de|cool|club|site|top|live|to|me|net|info|biz|tv|vip)\s+-\s+')
# Audio channels ("5.1") or bit depth ("10bit") where an absolute episode number would sit.
_RE_SPEC_NOT_EPISODE = re.compile(r'[2567]\.[01](?!\d)|\d+\s?-?bit\b', re.IGNORECASE)
# A bare language tag or release-kind label is not a second title.
_RE_LANG_ONLY = re.compile(
    r'^(?:CZ|EN|SK|DE|FR|ES|IT|PL|RU|JP|KR)(?:[\s._-]*(?:dab(?:ing)?|tit(?:ulky)?|sub(?:s|titles)?|dub))?$',
    re.IGNORECASE)
# Upload tag leading a "second name" ("Dark.Feed.2013-CZ-NOVINKA"): upper-case only, so
# real titles that merely start like a code ("En route", "It") stay possible aliases.
_RE_LANG_LEAD = re.compile(r'^(?:CZ|SK|EN)(?=[\s._-]|$)')
_RE_RELEASE_LABEL = re.compile(
    r'^(?:(?:the\s+)?(?:movie|film|ova|oad|ona|special|specials|extras?|bonus|complete|collection|trailer|sample)'
    r'|(?:part|pt|d[ií]l|[cč]ast)\b.*)$',   # "Dune - Part Two" is one title
    re.IGNORECASE)
_RE_DOTTED_DASH = re.compile(r'[._]-[._]')
_RE_SPACED_DASH = re.compile(r'\s[-\u2013\u2014]\s')
_RE_UPPER_START = re.compile(r'[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ]')
_PATTERN_LANG = re.compile(r'\b(CZ|EN|SK|DE|FR|ES|IT|PL|RU|JP|KR)\b|[\(\[](?:CZ|EN|SK|DE|FR|ES|IT|PL|RU|JP|KR)[\)\]]', re.IGNORECASE)
_PATTERN_SEPARATORS = re.compile(r'[\-_\.\,\:\;]+')
_PATTERN_EPISODE_MARKER = re.compile(r'\b[Ss]\d{1,2}[Ee]\d{1,3}\b')
_RE_RELEASE_GROUP = re.compile(r'[-\s]+(sparks|fgt|yify|yts|rarbg|etrg|ettv|fum|shitbox|ion10|fleet|cmrg|evo|geckos|playnow|demand|ntb|drones|strife|megusta|nogrp|mkvcage|galaxytv|stuttershit|lama|tbs|nhanc3|afg|qoq|wrd|joy|cinefile|fle|dr|lena)\s*$', re.IGNORECASE)


# ============================================================================
# Quality Parsing
# ============================================================================

# Resolution tokens. `\b` cannot be used: "_" is a word char, so "Dune_720p" and
# "peaky_blinders.2x03.720p_hdtv" never matched, and a letter-glued "odevzdanosti1080p"
# is a real upload style. Instead the token must not touch a digit on the left
# (rejects "21080p") nor a letter/digit on the right (rejects "1080pm").
_RES_P_OR_4K = re.compile(
    r'(?:(?<![0-9])(2160p|1080p|720p|480p)(?![A-Za-z0-9])|(?<![A-Za-z0-9])(4K)(?![A-Za-z0-9]))',
    re.IGNORECASE)
_RES_WXH = re.compile(r'(?<![A-Za-z0-9])(3840x2160|1920x1080|1280x720|720x480)(?![A-Za-z0-9])', re.IGNORECASE)
# Marketing tags, weaker than an explicit pixel token: only used when none is present.
_RES_TAG = re.compile(r'(?<![A-Za-z0-9])(?:(FULL\s?HD|FHD)|(UHD(?:RDV|R)?))(?![A-Za-z0-9])', re.IGNORECASE)
_RES_WXH_LABEL = {'3840x2160': '2160p', '1920x1080': '1080p', '1280x720': '720p', '720x480': '480p'}


def _detect_resolution(filename):
    """Return '2160p'/'4k'/'1080p'/'720p'/'480p' or None. Precedence: p-token/4K, WxH, FullHD/FHD/UHD."""
    m = _RES_P_OR_4K.search(filename)
    if m:
        return (m.group(1) or m.group(2)).lower()
    m = _RES_WXH.search(filename)
    if m:
        return _RES_WXH_LABEL[m.group(1).lower()]
    m = _RES_TAG.search(filename)
    if m:
        return '1080p' if m.group(1) else '2160p'
    return None

def parse_quality_metadata(filename):
    """Extract quality metadata from filename for ranking duplicates.

    Returns dict with:
    {
        'quality': str,      # '2160p', '1080p', '720p', '480p', or None
        'source': str,       # 'BluRay', 'WEB-DL', 'HDTV', etc., or None
        'codec': str,        # 'x265', 'x264', 'HEVC', etc., or None
        'audio': str,        # 'DTS', 'DD5.1', 'AC3', 'AAC', or None
        'quality_score': int # 0-125 ranking (higher = better quality)
    }
    """
    result = {
        'quality': None,
        'source': None,
        'codec': None,
        'audio': None,
        'quality_score': 50
    }

    # Extract quality/resolution
    quality = _detect_resolution(filename)
    if quality:
        result['quality'] = quality

        if quality in ('2160p', '4k'):
            result['quality_score'] = 100
        elif quality == '1080p':
            result['quality_score'] = 80
        elif quality == '720p':
            result['quality_score'] = 60
        elif quality == '480p':
            result['quality_score'] = 40

    # Extract source type
    source_match = re.search(r'\b(BluRay|Blu-Ray|WEB-DL|WEBDL|HDTV|WEBRip|BRRip|DVDRip)\b', filename, re.IGNORECASE)
    if source_match:
        source = source_match.group(1).upper()
        if source in ('BLU-RAY', 'BLURAY'):
            source = 'BluRay'
        elif source in ('WEB-DL', 'WEBDL'):
            source = 'WEB-DL'
        elif source == 'WEBRIP':
            source = 'WEBRip'
        elif source == 'BRRIP':
            source = 'BRRip'
        elif source == 'DVDRIP':
            source = 'DVDRip'

        result['source'] = source

        if source == 'BluRay':
            result['quality_score'] += 15
        elif source == 'WEB-DL':
            result['quality_score'] += 10
        elif source == 'HDTV':
            result['quality_score'] += 5
        elif source == 'WEBRip':
            result['quality_score'] += 3

    # Extract codec
    codec_match = re.search(r'\b(x265|x264|H\.?265|H\.?264|HEVC|XviD)\b', filename, re.IGNORECASE)
    if codec_match:
        codec = codec_match.group(1).upper()
        if codec in ('X265', 'H.265', 'H265', 'HEVC'):
            codec = 'x265'
            result['quality_score'] += 5
        elif codec in ('X264', 'H.264', 'H264'):
            codec = 'x264'
        elif codec == 'XVID':
            codec = 'XviD'

        result['codec'] = codec

    # Extract audio
    audio_match = re.search(r'\b(DTS-HD|DTS|DD5\.1|DD5|AC3|AAC)\b', filename, re.IGNORECASE)
    if audio_match:
        audio = audio_match.group(1).upper()
        if audio in ('DD5.1', 'DD5'):
            audio = 'DD5.1'

        result['audio'] = audio

        if 'DTS' in audio:
            result['quality_score'] += 5
        elif audio == 'DD5.1':
            result['quality_score'] += 3
        elif audio == 'AC3':
            result['quality_score'] += 2
        elif audio == 'AAC':
            result['quality_score'] += 1

    return result


# ============================================================================
# Dual Name Detection
# ============================================================================

_RE_EP_TITLE_ARTICLE = re.compile(r'^(a|an|the)\s', re.IGNORECASE)


# Older versions read "Dune [Part 1]" as two names (alias derivation only).
_RE_LEGACY_PART = re.compile(r'^(.+?)(?:\s*[\[(]|\s+-\s+)((?:part|pt|d[ií]l|[cč]ast)\b[^\])]*)', re.IGNORECASE)


def _norm_title_eq(name1, name2):
    """True for one title written differently ("Spider-Man"/"SpiderMan", "The Batman"/"Batman")."""
    from unicodedata import normalize

    def norm(s):
        s = normalize('NFKD', s.lower()).encode('ASCII', 'ignore').decode()
        s = re.sub(r'[^a-z0-9]+', '', _RE_EP_TITLE_ARTICLE.sub('', s))
        return s

    return norm(name1) == norm(name2)


def _looks_like_episode_title(name2):
    """Three or more words read as an episode title, not a second name of the show."""
    return len(name2.split()) >= 3


def strip_site_prefix(filename, legacy=False):
    """Drop a leading release-site domain ("7HitMovies.cool - Show.S01E01") from a filename.

    `legacy` is the list before the word TLDs: only for deriving the keys older versions gave a file.
    """
    if legacy:
        return _RE_SITE_PREFIX_LEGACY.sub('', filename, count=1)
    stripped = _RE_SITE_PREFIX.sub('', filename, count=1)
    if stripped != filename:
        return stripped
    return _RE_SITE_PREFIX_WORD_TLD.sub('', filename, count=1)


def legacy_site_prefix_key(filename):
    """Key the old parser built from a site prefix alone ("7hitmovies best"), else None.

    Only a prefix the word-TLD pattern recognises counts. That key names every title the site
    posted, so it can identify none of them and is never kept as an alias.
    """
    stripped = strip_site_prefix(filename)
    if stripped == strip_site_prefix(filename, legacy=True):
        return None
    return clean_series_name(filename[:len(filename) - len(stripped)])


def _strip_episode_title_suffix(raw_name):
    """"Sherlock - A Study in Pink" -> "Sherlock"; dual names ("The Penguin - Tucnak") stay."""
    # an en/em dash between spaces is the same separator as ' - '
    parts = _RE_SPACED_DASH.split(raw_name, maxsplit=1)
    if len(parts) != 2:
        return raw_name
    head, tail = parts
    if (head.strip() and _looks_like_episode_title(tail.strip())
            and not extract_dual_names(raw_name)):
        return head.strip()
    return raw_name


def _dual_name2_is_false_positive(name2):
    """True if the second half of a candidate dual-name pair is actually
    metadata (episode number/marker, quality/codec, year) or an episode title
    rather than a real alias."""
    if re.match(r'^\d{1,3}(\.\d)?(\s+[A-Z]{2})?(\s+\d+\.\s*serie)?$', name2, re.IGNORECASE):
        return True
    if re.match(r'^[Ss]\d{1,2}[Ee]\d{1,3}', name2):
        return True
    if re.match(r'^(?:19|20)\d{2}$', name2):
        return True
    if _RE_LANG_ONLY.match(name2) or _RE_LANG_LEAD.match(name2) or _RE_RELEASE_LABEL.match(name2):
        return True
    quality_keywords = ['720p', '1080p', '2160p', '4k', 'x264', 'x265', 'hevc',
                        'h264', 'h265', 'bluray', 'webrip', 'webdl', 'hdtv',
                        'aac', 'dts', 'ac3']
    if any(kw in name2.lower() for kw in quality_keywords):
        return True
    return _looks_like_episode_title(name2)


def extract_dual_names(raw_name):
    """Detect and extract dual names from filename.

    Patterns detected:
    - "Original - Czech" (dash with spaces)
    - "Original-Czech" (dash without spaces)
    - "Original / Czech" (slash separator)
    - "Czech (Original)" (parentheses)
    - "Original (Czech)" (parentheses reverse)
    - "Czech [Original]" (brackets)
    - "Original [Czech]" (brackets reverse)
    - "Original  Czech" (multi-space separator 2+)

    Returns: (name1, name2) tuple or None if not dual-name format
    """
    # "The.Penguin.-.Tučňák": dots/underscores stand for spaces around the dash.
    if _RE_DOTTED_DASH.search(raw_name):
        raw_name = re.sub(r'[._]+', ' ', raw_name)

    # Try brackets format: "Name1 [Name2]"
    bracket_match = re.match(r'^(.+?)\s*\[([^\]]+)\]', raw_name)
    if bracket_match:
        name1 = bracket_match.group(1).strip()
        name2 = bracket_match.group(2).strip()

        quality_keywords = ['720p', '1080p', '2160p', '480p', '360p', 'hd', 'fps', 'x264', 'x265', 'hevc', 'aac', 'dts', 'bluray', 'webrip']
        is_quality = any(kw in name2.lower() for kw in quality_keywords)
        is_hex_hash = bool(re.match(r'^[0-9A-Fa-f]{6,8}$', name2))  # Release group hashes
        is_year = bool(re.match(r'^(?:19|20)\d{2}$', name2))  # Years like 2009, 2024

        # Apply the same shared false-positive guard as the dash/slash/multi-space
        # branches: an episode marker ("Show [S01E05]") or a wordy episode title
        # ("Sherlock [A Study in Pink]") in the brackets is not a dual-name alias.
        if (name1 and name2 and len(name1) > 1 and len(name2) > 1
                and not is_quality and not is_hex_hash and not is_year
                and not _dual_name2_is_false_positive(name2)):
            return (name1, name2)

    # Try parentheses format: "Name1 (Name2)"
    paren_match = re.match(r'^(.+?)\s*\(([^)]+)\)', raw_name)
    if paren_match:
        name1 = paren_match.group(1).strip()
        name2 = paren_match.group(2).strip()

        is_year = re.match(r'^\d{4}$', name2)
        quality_keywords = ['720p', '1080p', '2160p', '480p', '360p', 'hd', 'fps', 'x264', 'x265', 'hevc', 'aac', 'dts', 'bluray', 'webrip']
        is_quality = any(kw in name2.lower() for kw in quality_keywords)
        is_lang_only = re.match(r'^[A-Z]{2,3}$', name2)

        if name1 and name2 and len(name1) > 1 and len(name2) > 1 and not is_year and not is_quality and not is_lang_only:
            return (name1, name2)

    # Try dash separator with spaces: " - "
    if ' - ' in raw_name:
        parts = raw_name.split(' - ', 1)
        if len(parts) == 2:
            name1 = parts[0].strip()
            name2 = parts[1].strip()

            if re.search(r'[IVX]+\s*\(\d+\)', name1):
                return None

            if _norm_title_eq(name1, name2):
                return None

            # Reject name2 that is actually metadata (episode number/marker,
            # quality/codec, year) or a descriptive episode title rather than a
            # CzSk alias. Single source of truth: _dual_name2_is_false_positive
            if _dual_name2_is_false_positive(name2):
                return None

            if name1 and name2 and len(name1) > 1 and len(name2) > 1:
                return (name1, name2)

    # Try dash separator without spaces
    head, _, tail = raw_name.partition('-')
    if len(head) > 1 and _RE_UPPER_START.match(head) and _RE_UPPER_START.match(tail):
        name1 = head.strip()
        name2 = tail.strip()

        if re.search(r'[IVX]+\s*\(\d+\)', name1):
            return None

        # Same-title-written-differently and metadata false positives must be
        # rejected here too — this branch previously had no metadata guard and
        # used a raw NFKD compare instead of the shared helpers.
        if _norm_title_eq(name1, name2) or _dual_name2_is_false_positive(name2):
            return None

        # A trailing language tag ("Shadows.CZ") must not make a one-word title look
        # like a second name through its capital letters.
        core2 = _PATTERN_LANG.sub('', name2).strip(' ._-')
        if (name1 and name2 and len(name1) > 1 and len(name2) > 1 and
            (' ' in name1 or ' ' in core2 or
             sum(1 for c in name1 if c.isupper()) > 1 or
             sum(1 for c in core2 if c.isupper()) > 1)):
            return (name1, name2)

    # Try slash separator
    if ' / ' in raw_name:
        parts = raw_name.split(' / ', 1)
        if len(parts) == 2:
            name1 = parts[0].strip()
            name2 = parts[1].strip()
            # Apply the same false-positive guards as the other branches: a
            # slash before metadata ("Inception / 1080p", "/ 2010", "/ S01E01")
            # or an episode title is not a dual-name pair.
            if (name1 and name2 and len(name1) > 1 and len(name2) > 1
                    and not _norm_title_eq(name1, name2)
                    and not _dual_name2_is_false_positive(name2)):
                return (name1, name2)

    # Try multi-space separator (2+ spaces)
    multi_space_match = re.match(r'^(.+?)\s{2,}(.+)$', raw_name)
    if multi_space_match:
        name1 = multi_space_match.group(1).strip()
        name2 = multi_space_match.group(2).strip()

        if (name1 and name2 and len(name1) > 1 and len(name2) > 1 and
            any(c.isupper() for c in name1) and any(c.isupper() for c in name2)):

            # Reject same-title and metadata false positives via the shared
            # helpers (this branch had no metadata guard — round-2 #5/#20).
            if (not _norm_title_eq(name1, name2)
                    and not _dual_name2_is_false_positive(name2)):
                return (name1, name2)

    return None


# ============================================================================
# Name Cleaning
# ============================================================================

_ROMAN_MAP = {
    'ii': '2', 'iii': '3', 'iv': '4', 'v': '5',
    'vi': '6', 'vii': '7', 'viii': '8', 'ix': '9', 'x': '10',
    'xi': '11', 'xii': '12', 'xiii': '13',
}
# Only match ii+ (skip standalone "i" which conflicts with articles/pronouns)
_RE_ROMAN = re.compile(r'\b(xiii|xii|xi|ix|viii|vii|vi|iv|iii|ii)\b')


def _normalize_roman_numerals(name):
    """Convert Roman numerals (II+) to Arabic in canonical keys.

    "part iii" → "part 3", "season ii" → "season 2"
    Skips standalone "i" (too ambiguous — article/pronoun).
    """
    def replace_roman(m):
        roman = m.group(1).lower()
        return _ROMAN_MAP.get(roman, m.group(0))

    return _RE_ROMAN.sub(replace_roman, name)


# "Office (US)" tells two shows apart: the tag outlives the bracket stripping.
_RE_COUNTRY_TAG = re.compile(r'[\(\[](US|UK|AU|NZ)[\)\]]')


# Title spans repeat across the versions of one file: the three cleaners are cached (pure functions).
@functools.lru_cache(maxsize=4096)
def clean_series_name(name):
    """Canonical form of a title: fold_text first, then the cleaning below."""
    return _clean_name(_RE_COUNTRY_TAG.sub(r' \1 ', fold_text(name)))


def legacy_names(name):
    """What clean_series_name gave before fold_text, with and without unidecode (aliases only)."""
    if name.isascii():  # both transliterations leave ASCII alone
        return {_clean_name(name)}
    return {_clean_name(name, unidecode), _clean_name(name, _strip_marks)}


def _strip_marks(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c))


def legacy_name(name):
    """The pre-fold_text key as this installation computed it."""
    return _clean_name(name, unidecode)


@functools.lru_cache(maxsize=4096)
def _clean_name(name, transliterate=None):
    """Aggressively normalize series name for grouping.

    Removes: quality, codec, audio, language tags, separators, year tags
    Handles: Czech special characters and other Unicode
    Returns: lowercase normalized name for consistent grouping
    """
    name = _PATTERN_EPISODE_MARKER.sub('', name)
    name = _PATTERN_QUALITY.sub('', name)
    name = _PATTERN_CODEC.sub('', name)
    name = _PATTERN_AUDIO.sub('', name)
    name = _PATTERN_LANG.sub('', name)
    name = _PATTERN_PIXELS.sub('', name)
    # Strip years, but preserve if the name IS a year (e.g., series "1883")
    name_before_year_strip = name
    name = _PATTERN_YEAR.sub('', name)
    if not name.strip():
        name = name_before_year_strip  # Restore — name was entirely a year
    name = _PATTERN_SEPARATORS.sub(' ', name)
    name = ' '.join(name.split())
    # Strip bracket groups: "(...)" and "[...]" (release tags like [FLE], [YIFY])
    name = re.sub(r'[\(\[][^)\]]*[\)\]]', '', name)
    name = ' '.join(name.split())
    # Strip release group tags from end
    name = _RE_RELEASE_GROUP.sub('', name)
    if transliterate:
        name = transliterate(name)
    name = name.strip().lower()

    # Normalize Roman numerals to Arabic (only standalone: I, II, III, IV, V, etc.)
    name = _normalize_roman_numerals(name)

    # Strip a leading English article — but only if a non-trivial remainder is
    # left, so short titles aren't eaten ("A Team"->"team" yes; "A-ha"->"a ha"
    # kept because "ha" is too short; "A.I."->"a i" kept).
    for article, cut in (('the ', 4), ('a ', 2), ('an ', 3)):
        if name.startswith(article):
            remainder = name[cut:]
            if len(remainder.replace(' ', '')) >= 3:
                name = remainder
            break

    # Strip a trailing reordered 'the' ("Walking Dead The" / "Walking Dead,
    # The" -> reorder of "The Walking Dead"; the comma is already a space by
    # now via _PATTERN_SEPARATORS). Trailing 'a'/'an' are NOT stripped — a
    # title ending in "a" is common (esp. Czech) and rarely a reorder artifact.
    if name.endswith(' the'):
        name = name[:-4]

    # Remove inline ' the ' (rarely meaningful). Do NOT remove inline ' a '/
    # ' an ': in Czech/Slovak 'a' is the conjunction "and" ("Tom a Jerry"),
    # and English titles use 'a' meaningfully ("King a Queen").
    name = name.replace(' the ', ' ')
    name = ' '.join(name.split())

    return name.strip()


def extract_language_tag(filename):
    """Extract language code from filename.

    Returns language code string ('CZ', 'EN', etc.) or None.
    """
    # Require a word boundary (or explicit brackets) around the code so codes
    # embedded in ordinary words don't false-match ("GENESIS"→ES, "SPIRIT"→IT,
    # "SEVEN"→EN). Mirrors _PATTERN_LANG. Bracketed group is captured separately.
    match = re.search(
        r'\b(CZ|EN|SK|DE|FR|ES|IT|PL|RU|JP|KR)\b'
        r'|[\(\[](CZ|EN|SK|DE|FR|ES|IT|PL|RU|JP|KR)[\)\]]',
        filename, re.IGNORECASE)
    if not match:
        return None
    return (match.group(1) or match.group(2)).upper()


def get_display_name(filename):
    """Extract display-friendly series name (preserves case)."""
    match = match_episode_marker(filename)
    glued = _match_glued_episode(filename)
    reverse = _PATTERN_S00E00_REVERSED.match(filename) or _PATTERN_0x00_REVERSED.match(filename)
    if reverse and not match:
        raw_name = re.sub(r'\.\w{2,4}$|[\s_]+-[\s_].*$', '', reverse.group(3)).strip(' .-_')
    elif match:
        raw_name = _strip_episode_title_suffix(match.group(1))
    elif glued:
        raw_name = glued.group(1)
    else:
        # Absolute numbering ("Mashle - 01", "One.Piece.009"): the title is what
        # precedes the number, as in parse_episode_info.
        _, unseasoned = extract_season_from_text(filename)
        match = (_PATTERN_ABSOLUTE_EP_DASH.match(unseasoned)
                 or _PATTERN_ABSOLUTE_EP.match(unseasoned))
        raw_name = match.group(1) if match else None
    if raw_name is not None:
        name = raw_name.replace('.', ' ').replace('_', ' ')
        name = _PATTERN_QUALITY.sub('', name)
        name = _PATTERN_CODEC.sub('', name)
        name = _PATTERN_AUDIO.sub('', name)
        name = _PATTERN_LANG.sub('', name)
        name = ' '.join(name.split())
        return name.strip()
    return filename


# ============================================================================
# Season Text Extraction
# ============================================================================

def extract_season_from_text(filename):
    """(season, filename without the text) for "2nd Season" / "Season 2" / "S3", else (None, filename)."""
    return _strip_season_text(filename, _PATTERN_SEASON_TEXT, first_only=False)


def _strip_season_text(filename, pattern, first_only):
    """(first season number found, filename without the season text spans)."""
    season = None
    while True:
        match = pattern.search(filename)
        if not match:
            return season, filename
        if season is None:
            season = int(next(g for g in match.groups() if g))
        # Remove the season text span, keeping the head (series name) and tail
        # (episode separator + number) intact. Tidy ONLY the seam left by the
        # removal — do NOT collapse separators across the whole string, which
        # corrupted the episode dash and re-inserted it at the wrong position.
        head = filename[:match.start()].rstrip(' -_.')
        tail = filename[match.end():].lstrip(' _.')  # keep a leading '-' on the tail
        cleaned = '{} {}'.format(head, tail) if (head and tail) else (head or tail)
        filename = re.sub(r'\s{2,}', ' ', cleaned).strip()
        if first_only:
            return season, filename


# ============================================================================
# Episode & Movie Parsing
# ============================================================================

def match_episode_marker(text):
    """Match of the S##E## / ##x## marker that comes first in `text` (groups: name, season, episode).

    The earlier marker wins ("Big.Bang.Theory-07x18 (S07E18)" is 07x18); S##E## on a tie.
    """
    found = [m for m in (_PATTERN_S00E00.match(text), _PATTERN_0x00.match(text)) if m]
    return min(found, key=lambda m: len(m.group(1))) if found else None


def _match_glued_episode(filename):
    match = _PATTERN_ABSOLUTE_GLUED.match(filename)
    return match if match and (match.group(3) or match.group(2).startswith('0')) else None


def _with_legacy_name(info, legacy_raw, leaked_season=None):
    """Record the series key the parser used before season markers were parsed as coordinates.

    A marker it could not read ("S03.E13", "S3 - 11", "Naruto066-067") used to stay in the name
    ("suits s03", "attack on titan s3", "naruto066") with season 1. Rows and favorites stored
    under such a key resolve through the group aliases, so a changed key is reported as
    `legacy_series_name`. `legacy_raw` is the old name text (None: key unchanged). With
    `leaked_season` the old name only counts when it carried that season's token: otherwise
    the old parser bound the number elsewhere or rejected the file, and no such key existed.
    """
    legacy = legacy_name(legacy_raw) if legacy_raw else None
    if legacy and leaked_season is not None and season_in_key(legacy) != leaked_season:
        return info
    if legacy and legacy != info['series_name']:
        info['legacy_series_name'] = legacy
    return info


def _legacy_absolute_name(filename, until=None):
    """Raw series text the absolute-numbering fallback bound before season markers were read."""
    _, cleaned = _strip_season_text(filename, _PATTERN_SEASON_TEXT_LEGACY, first_only=True)
    if cleaned == until:
        return None
    old = _PATTERN_ABSOLUTE_EP_DASH.match(cleaned) or _PATTERN_ABSOLUTE_EP.match(cleaned)
    return old.group(1) if old else None


def _season_reading(raw_name):
    """The `Name NN - MM` season reading of a dash-bound name ({'series_name', 'season'}), else None."""
    found = _PATTERN_BARE_SEASON_BEFORE_DASH.match(raw_name.rstrip(' .-_'))
    base = clean_series_name(core_title(found.group(1))) if found else None
    if not base or len(base) < 2 or not int(found.group(2)):
        return None
    return {'series_name': base, 'season': int(found.group(2))}


def apply_season_readings(infos):
    """Settle `Name NN - MM` files (parse_episode_info's `season_reading`) as season NN or absolute.

    "Peaky Blinders  02 - 05" is season 2 episode 5, "Mashle 05 - 12" is absolute episode 12 of a
    show named "mashle 05": season NN only when the show has a season >= NN in files that carry
    no such ambiguity. Those files are the evidence, so the answer depends neither on the ambiguous
    files themselves nor on their order. `infos` (parse results, None allowed) is updated in place;
    a switched file keeps its absolute-reading name as `legacy_series_name` so rows and favorites
    stored under it still resolve.
    """
    # A weak reading ("Barbie a 12 tancicich princezen": title goes on after a bare number) stands
    # only next to another file of that name.
    firm = {i['series_name'] for i in infos if i and i.get('is_series') and not i.get('weak')}
    for index, info in enumerate(infos):
        if info and info.get('weak') and info['series_name'] not in firm:
            infos[index] = None
    seen = {}
    for info in infos:
        if info and info.get('is_series') and 'season_reading' not in info:
            seen[info['series_name']] = max(seen.get(info['series_name'], 0), info['season'])
    for info in infos:
        reading = info.get('season_reading') if info else None
        if reading and reading['season'] <= seen.get(reading['series_name'], 0):
            info.setdefault('legacy_series_name', info['series_name'])
            info['series_name'] = reading['series_name']
            info['season'] = reading['season']


def apply_title_years(infos):
    """Two shows of one title ("Doctor Who 1963" / "2005"): when years five or more apart each
    start a season 1, the less common ones keep their year in the key. `infos` is updated in place.
    """
    shows = {}
    for info in infos:
        if info and info.get('title_year'):
            years = shows.setdefault(info['series_name'], {})
            count, first = years.get(info['title_year'], (0, False))
            years[info['title_year']] = (count + 1, first or info['season'] == 1)
    for info in infos:
        year = info.get('title_year') if info else None
        years = shows.get(info['series_name']) if year else None
        if not years or not all(first for _, first in years.values()):
            continue
        main = min(years, key=lambda y: (-years[y][0], -y))
        if year != main and abs(year - main) >= 5:
            info.setdefault('legacy_series_name', info['series_name'])
            info['series_name'] = '{} {}'.format(info['series_name'], year)


def _series_info(raw_name, season, episode, filename, old_name=None):
    """Result dict of one episode file; records the keys the uncut / unfolded name gave."""
    name = clean_series_name(core_title(raw_name))
    name = re.sub(r'(?<=\S) v\d$', '', name)  # release version, "Solo Leveling V2"
    info = {'is_series': True, 'series_name': name, 'season': season, 'episode': episode,
            'original_name': filename}
    year = _PATTERN_YEAR.search(raw_name)
    if year and re.search(r'[^\W\d_]', name):
        info['title_year'] = int(year.group().strip('[]'))
    old = (legacy_names(old_name or raw_name) | {clean_series_name(raw_name)}) - {name, ''}
    if old:
        info['legacy_names'] = sorted(old)
    return info


# A number glued to the title or four digits long ("Naruto176", "one piece 1029").
_PATTERN_SIBLING = re.compile(r'^(.*?[^\W\d_])[\s_.\-]*(\d{3,4})(?:\s*-\s*\d{3,4})?\.[A-Za-z0-9]{2,4}$')


def adopt_episodes(names, infos):
    """Read a bare 3-4 digit number as an episode when other files already form that series.

    Alone such a name says nothing ("Apollo13", "Fahrenheit451"), so two siblings are needed and a
    year-like number never counts. `infos` is updated in place.
    """
    seen = {}
    for info in infos:
        if info and info.get('is_series'):
            seen[info['series_name']] = seen.get(info['series_name'], 0) + 1
    for index, filename in enumerate(names):
        if infos[index] is None and filename:
            filename = re.sub(r'^[\(\[][^)\]]*[\)\]]\s*', '', strip_site_prefix(filename[:_MAX_PARSE_LEN]))
            found = _PATTERN_SIBLING.match(filename)
            if found and not 1900 <= int(found.group(2)) <= 2099 and int(found.group(2)):
                info = _series_info(found.group(1), 1, int(found.group(2)), filename)
                if seen.get(info['series_name'], 0) >= 2:
                    infos[index] = info


def movie_title(filename):
    """(title key, core raw title) of a movie file name that states no year."""
    name = _RE_LIST_INDEX.sub('', strip_site_prefix(filename[:_MAX_PARSE_LEN]))
    name = re.sub(r'^(?:[\(\[][^)\]]*[\)\]]\s*)+', '', _RE_FILE_EXT_STRIP.sub('', name))
    raw = core_title(name)
    return clean_series_name(raw), raw


def title_segments(raw_title):
    """The parts of a title written with " - ", "/" or brackets, each cleaned."""
    title = core_title(raw_title).replace('_', ' ')
    parts = re.split(r'\s+[-\u2013\u2014]\s+|\s*/\s*|[()\[\]]', title)
    halves = title.split('-')
    if len(halves) == 2 and clean_series_name(halves[0]) == clean_series_name(halves[1]):
        parts = halves  # "joker-joker"

    return {clean_series_name(p) for p in parts} - {''}


def has_episode_marker(filename):
    """An episode coordinate that outweighs a release year in the same name."""
    return bool(EPISODE_MARKER_ANYWHERE.search(filename) or _PATTERN_SEASON_DASH_EP.match(filename))


def is_part_numbered(filename):
    """Czech "N. dil": an episode, or with a release year one half of a film."""
    return bool(_PATTERN_DIL.match(filename))


def settle_dated_parts(infos, dated):
    """`dated` {index: year} of "N. dil" files that state a year: episodes only when the show has
    another part of that year or ordinary episodes, else films (`infos` entry dropped)."""
    parts, plain = {}, set()
    for index, info in enumerate(infos):
        if info and info.get('is_series'):
            if index in dated:
                parts.setdefault((info['series_name'], dated[index]), set()).add(info['episode'])
            else:
                plain.add(info['series_name'])
    for index, year in dated.items():
        info = infos[index]
        if info and len(parts[info['series_name'], year]) < 2 and info['series_name'] not in plain:
            infos[index] = None


def parse_episode_info(filename, legacy_site=False):
    """{'is_series', 'series_name', 'season', 'episode', 'original_name'} of an episode file, else None.
    `legacy_site` (key derivation only): the site-prefix list older versions used."""
    # Cap length before regex work: the lazy `(.+?)[\s_.\-]+` patterns below
    # backtrack O(n^2) on pathological separator runs. Real filenames are well
    # under this; the cap keeps a crafted/decorative name from freezing the UI.
    if filename and len(filename) > _MAX_PARSE_LEN:
        filename = filename[:_MAX_PARSE_LEN]

    # Strip leading release group tags like "[SubsPlease] " or "(Lena) "
    # Only strips if at the very start of filename
    filename = re.sub(r'^[\(\[]([^)\]]+)[\)\]]\s*', '', filename)
    filename = strip_site_prefix(filename, legacy_site)

    # Try S##E## format (normal: series name first; an earlier ##x## marker wins)
    match = _PATTERN_S00E00.match(filename)
    if match:
        match = match_episode_marker(filename)
        raw_name = match.group(1)
        try:
            season = int(match.group(2))
            episode = int(match.group(3))
        except (ValueError, TypeError):
            return None
        strict = _PATTERN_S00E00_LEGACY.match(filename)
        if strict:
            legacy_raw = _strip_episode_title_suffix(strict.group(1))
        else:  # gap/dot/EP spelling: the season stayed in the name
            legacy_raw = _legacy_absolute_name(filename) if match.re is _PATTERN_S00E00 else None
        info = _series_info(_strip_episode_title_suffix(raw_name), season, episode, filename)
        return _with_legacy_name(info, legacy_raw, None if strict else season)

    # Try S##E## format (reversed: episode marker first, like "S01E02 Chainsaw Man")
    match = _PATTERN_S00E00_REVERSED.match(filename)
    if match:
        try:
            season = int(match.group(1))
            episode = int(match.group(2))
        except (ValueError, TypeError):
            return None
        raw_name = match.group(3)
        # Remove file extension
        raw_name = re.sub(r'\.(mkv|avi|mp4|m4v|wmv|flv|webm|mov)$', '', raw_name, flags=re.IGNORECASE)
        # Remove quality markers and everything after them
        raw_name = re.sub(r'[\s_\.\-]*(?:1080p|720p|2160p|4K|BluRay|WEB-DL|HDTV|WEBRip|BRRip|x264|x265|HEVC).*$', '', raw_name, flags=re.IGNORECASE)
        # Remove dash and anything after (often episode titles)
        raw_name = re.sub(r'[\s_]*-[\s_].*$', '', raw_name)
        raw_name = raw_name.strip(' .-_')
        # Guard against bare markers like "S01E01.mkv": after stripping the
        # extension and quality junk, nothing but a container extension remains,
        # which would otherwise yield a phantom series named "mkv"/"avi".
        if re.match(r'^(mkv|avi|mp4|m4v|wmv|flv|webm|mov)$', raw_name, re.IGNORECASE):
            raw_name = ''
        info = _series_info(raw_name, season, episode, filename)
        if len(info['series_name']) >= 2:  # Make sure we got a valid series name
            return info

    # Try ##x## format
    match = _PATTERN_0x00.match(filename)
    if match:
        raw_name = match.group(1)
        try:
            season = int(match.group(2))
            episode = int(match.group(3))
        except (ValueError, TypeError):
            return None
        return _series_info(_strip_episode_title_suffix(raw_name), season, episode, filename)

    match = _PATTERN_0x00_REVERSED.match(filename)
    if match:
        info = _series_info(re.sub(r'\.\w{2,4}$|\s+-\s.*$', '', match.group(3)),
                            int(match.group(1)), int(match.group(2)), filename)
        if len(info['series_name']) >= 2:
            return info

    for pattern, season in ((_PATTERN_DIL, None), (_PATTERN_SEASON_DASH_EP, 2)):
        match = pattern.match(filename)
        if match:
            found = int(match.group(season)) if season else 1
            info = _series_info(match.group(1), found, int(match.group(3 if season else 2)), filename)
            if len(info['series_name']) >= 2:
                return info

    # Single word glued to its zero-padded absolute number ("Naruto066-067.mkv"): first number
    # of a range is the episode.
    glued = _match_glued_episode(filename)
    if glued:
        return _with_legacy_name({
            'is_series': True,
            'series_name': clean_series_name(glued.group(1)),
            'season': 1,
            'episode': int(glued.group(2)),
            'original_name': filename
        }, glued.group(1) + glued.group(2) if glued.group(3) else None)

    # Try absolute episode number format (e.g., "Mashle - 01", "Series 12", "mashle ep9")
    # First check for season text markers
    season_from_text, cleaned_filename = extract_season_from_text(filename)

    if _RE_DATE.search(cleaned_filename):
        return None

    match = (_PATTERN_PADDED_BEFORE_DASH.match(cleaned_filename)
             or _PATTERN_ABSOLUTE_EP_DASH.match(cleaned_filename)
             or _PATTERN_ABSOLUTE_EP.match(cleaned_filename))
    if match:
        raw_name = match.group(1)
        episode_str = match.group(2)

        # Check if this looks like a quality/codec/audio marker
        match_end = match.end(2)

        if _RE_SPEC_NOT_EPISODE.match(cleaned_filename, match.start(2)):
            return None

        # Skip quality markers like "720p", "1080p"
        if match_end < len(cleaned_filename) and cleaned_filename[match_end:match_end+1].lower() == 'p':
            return None

        # "... 10b" is a bit depth, "Movie - 06" numbers a film.
        if (re.match(r'b(?![^\W_])', cleaned_filename[match_end:])
                or re.search(r'(?<![^\W_])movie[\s_.\-]*$', cleaned_filename[:match.start(2)], re.IGNORECASE)):
            return None

        # Skip audio channel markers like "AAC5.1", "DD5.1", "AC3 5.1", "DD7.1"
        # Pattern: series name ends with audio codec, then our matched "episode" is a channel number
        if raw_name and raw_name[-1].isdigit():
            last_char = raw_name[-1]
            # Common audio: AC3 (3.x), 2.0, 2.1, 5.1, 7.1
            # If series ends with 2,3,5,7 and episode is 0,1, likely audio marker
            if last_char in ('2', '3', '5', '7') and episode_str in ('0', '1'):
                return None
            # Also skip if episode is 1,7 and series ends with 3 (AC3.7.1 pattern)
            if last_char == '3' and episode_str in ('1', '7'):
                return None

        # Skip if raw_name ends with known audio codec and episode is a channel number
        # Catches: "AC3 5.1", "DTS 5.1", "DD 5.1", "AAC 2.0"
        raw_name_upper = raw_name.rstrip(' .-_').upper() if raw_name else ''
        if raw_name_upper and episode_str in ('1', '2', '5', '7'):
            if any(raw_name_upper.endswith(codec) for codec in ('AC3', 'DTS', 'DD', 'AAC', 'EAC3', 'TRUEHD')):
                return None

        # Parse episode number (may have decimal like "6.5")
        try:
            if '.' in episode_str:
                episode = float(episode_str)
            else:
                episode = int(episode_str)
        except (ValueError, TypeError):
            return None

        # Validate episode number range (1-999)
        if episode < 1 or episode > 999:
            return None

        # Use extracted season or default to 1
        season = season_from_text if season_from_text else 1

        series_name = clean_series_name(core_title(raw_name))

        # Additional validation: series name should not be empty
        if not series_name or len(series_name) < 2:
            return None

        # For absolute episode numbers without explicit markers (ep, episode),
        # require series name to be reasonably long to avoid false positives
        # like "Blade 01" being mistaken for episode 1 instead of movie
        # Require a real "ep"/"episode" token, not any word containing the
        # letters "ep" ("Deep 2", "Steep 3", "Sleepers"), which would otherwise
        # bypass the sequel-number guard below and mis-parse a movie as a series.
        has_ep_marker = bool(re.search(r'\bep\b|\bep\.?\s*\d|\bepisode\b|\bepizoda\b',
                                       cleaned_filename, re.IGNORECASE))
        gap = cleaned_filename[match.end(1):match.start(2)]
        padded = episode_str.startswith('0') and len(episode_str) > 1
        if not has_ep_marker and not (padded and '-' in gap):
            # Require either multiple words OR longer single word (6+ chars)
            words = series_name.split()
            if len(words) == 1 and len(series_name) < 6:
                return None

            # Reject movie-sequel-like names ("Avatar 2", "Top Gun 2"): a single
            # non-zero digit with NO dash separator and NO ep marker is almost
            # always a sequel number, not an absolute episode (which are
            # zero-padded "01", multi-digit, dash-separated, or marker-tagged).
            if ('-' not in gap and len(episode_str) == 1 and episode_str != '0'):
                return None

        info = _series_info(raw_name, season,
                            int(episode) if isinstance(episode, float) and episode.is_integer() else episode, filename)
        info = _with_legacy_name(info, _legacy_absolute_name(filename, until=cleaned_filename), season_from_text)
        tail = _RE_FILE_EXT_STRIP.sub('', cleaned_filename[match_end:])
        if ('-' not in gap and not has_ep_marker and not padded and len(episode_str) < 3
                and not re.match(r'[\s_.]*[-\u2013\u2014:]', tail)
                and sum(not _RE_JUNK.fullmatch(w) for w in re.findall(r'[^\W\d_]{2,}', tail)) >= 2):
            info['weak'] = True
        reading = _season_reading(raw_name) if match.re is _PATTERN_ABSOLUTE_EP_DASH and not season_from_text else None
        if reading:
            info['season_reading'] = reading
        return info

    return None


# A 4-digit (19xx|20xx) token, with optional surrounding ()/[]; used to find
# the RELEASE year rather than a title-embedded number like "2049"/"2000".
# The `(?!x\d{3,4})` lookahead rejects a WIDTH that is part of a resolution
# ("1920x1080", "2020x1080") so the resolution width is never read as the
# release year.
# "1920i"/"1080p"-style interlaced/progressive tokens are not years either.
_RE_YEAR_TOKEN_SCAN = re.compile(r'[\(\[]?(?<!\d)((?:19|20)\d{2})(?!\d|x\d{3,4}|[ip](?![A-Za-z]))[\)\]]?')
_RE_BRACKETED_YEAR = re.compile(r'[\(\[]((?:19|20)\d{2})(?!x\d{3,4})[\)\]]')
# Known video/archive extensions only — used to strip a trailing extension from
# a "(year) Title.ext" title without eating dotted sequel suffixes ("Rocky.IV").
_RE_FILE_EXT_STRIP = re.compile(
    r'\.(mkv|mp4|avi|rar|zip|7z|ts|iso|m4v|flac|mp3|wmv|mov|mpg|mpeg)$',
    re.IGNORECASE)


# "18.Barbie - ...": the place in an uploader's list ("12.Angry.Men" is a dotted title)
_RE_LIST_INDEX = re.compile(r'^(\d{1,2})\.(?=[^\W\d_]{3,}(?:[ \-]|\.\1\.))')  # or "2.Blade.2." 
# "Attack on Titan 2015 Part2": the half is named after the year
_RE_PART_AFTER_YEAR = re.compile(r'[\)\]]?[\s._\-]*((?:part|pt)[\s._]?\d)(?![^\W_])', re.IGNORECASE)
# "r.2020" is Czech "rok 2020"
_RE_YEAR_WORD = re.compile(r'(?<=[^\W_])[\s._]+r\.?$')
# "15.01.2024": a day, not an episode
_RE_DATE = re.compile(r'\d{2}[\s._\-]\d{2}[\s._\-](?:19|20)\d{2}(?!\d)')
# A date before the year is a broadcast, not a title: "The Daily Show 15.01.2024"
_RE_BROADCAST_DATE = re.compile(r'(?<!\d)(?:0[1-9]|[12]\d|3[01])[\s._\-](?:0[1-9]|1[0-2])$')


def _select_movie_year(filename):
    """(title text, release year) or None. A bracketed year wins ("Death Race 2000 (1975)"),
    else the last plausible bare one; so a bare trailing number reads as the year."""
    # Strip leading release-group tags ("[FLE] ", "(Lena) ", "[FLE][YIFY] ")
    # so they don't leak into the title or get mistaken for the year token.
    # A bracket whose content is JUST a year ("(2010)") is NOT a release-group
    # tag — it is the release year for a "(2010) Title" name — so the lookahead
    # leaves it in place for rule 1 to consume.
    filename = re.sub(
        r'^(?:[\(\[](?!(?:19|20)\d{2}[\)\]])[^)\]]*[\)\]]\s*)+', '', filename)
    filename = _RE_LIST_INDEX.sub('', filename)

    # 1. bracketed year wins (it's an explicit release-year tag)
    bm = _RE_BRACKETED_YEAR.search(filename)
    if bm:
        year = int(bm.group(1))
        if year <= _CURRENT_YEAR + 2:
            raw_title = filename[:bm.start()].strip(' .-_([')
            after = _RE_FILE_EXT_STRIP.sub('', filename[bm.end():]).strip(' .-_)]')
            if raw_title and filename[:bm.start()].rstrip(' ([').endswith(' -') and len(core_title(after)) >= 2 \
                    and not _RE_JUNK.match(after):
                return '{} - {}'.format(raw_title, after), year
            if raw_title:
                return raw_title, year
            # "(2010) Title": nothing precedes the year — the title follows it.
            # Strip a trailing file extension here, which the normal
            # title-before-year path never carries (the year precedes it). Only
            # a KNOWN extension is stripped — a blanket ".<2-4 alnum>$" would
            # also eat dotted sequel suffixes ("Rocky.IV" -> "Rocky").
            if after:
                return after, year

    # 2. choose the rightmost plausible bare year token; everything before it
    #    is the title. This keeps in-title numbers in the title when a later
    #    real year exists, and avoids binding to an early title number.
    candidates = [(m.start(), int(m.group(1))) for m in _RE_YEAR_TOKEN_SCAN.finditer(filename)]
    plausible = [(pos, y) for pos, y in candidates if y <= _CURRENT_YEAR + 2]
    if plausible:
        pos, year = plausible[-1]
        raw_title = filename[:pos].strip(' .-_([')
        if raw_title:
            part = _RE_PART_AFTER_YEAR.match(filename, pos + len(str(year)))
            raw_title = _RE_YEAR_WORD.sub('', raw_title)  # "Tenet r.2020"
            return ('{} {}'.format(raw_title, part.group(1)) if part else raw_title), year
        # "2024 - Title": a leading year with the title after it
        after = _RE_FILE_EXT_STRIP.sub('', filename)[pos:].lstrip('([')[4:].strip(' .-_)]')
        if len(plausible) == 1 and after:
            return after, year
    return None


@functools.lru_cache(maxsize=8192)  # read again by the movie passes; callers never mutate it
def parse_movie_info(filename, legacy_site=False):
    """{'is_movie', 'title', 'year', 'raw_title', 'dual_names', ...} of a file stating a year, else None.
    `legacy_site` (key derivation only): the site-prefix list older versions used."""
    if filename and len(filename) > _MAX_PARSE_LEN:
        filename = filename[:_MAX_PARSE_LEN]
    filename = strip_site_prefix(filename, legacy_site)
    selected = _select_movie_year(filename)
    index = _RE_LIST_INDEX.match(filename)
    if selected and not _RE_BROADCAST_DATE.search(selected[0]):
        raw_title, year = selected

        # Validate title: must have at least 2 alphanumeric chars
        # Rejects malformed extractions like "(", "13-", "9|"
        alnum_chars = sum(1 for c in raw_title if c.isalnum())
        if alnum_chars < 2:
            return None

        clean_title = clean_series_name(core_title(raw_title))

        # Handle year-as-name edge case (e.g., movie "2012", series "1883")
        # If cleaning removed everything and raw title IS a 4-digit year, preserve it
        if len(clean_title) < 2:
            raw_stripped = raw_title.strip().replace('.', ' ').replace('-', ' ').strip()
            if re.match(r'^\d{4}$', raw_stripped):
                clean_title = raw_stripped
            else:
                return None

        dual_names = extract_dual_names(core_title(raw_title))

        part = _RE_LEGACY_PART.match(raw_title)
        info = {
            'is_movie': True,
            'title': clean_title,
            'year': year,
            'raw_title': raw_title,
            'dual_names': dual_names,
            # "Director - (2019) Title" used to be keyed by what preceded the year
            'legacy_titles': sorted(legacy_names(raw_title) | (
                legacy_names(index.group() + raw_title) if index else set())),
            'legacy_dual_names': part.groups() if part else extract_dual_names(raw_title),
        }
        if ' - ' in raw_title and raw_title not in filename:
            # "Director - (2019) Title" used to be keyed by what preceded the year
            info.update(legacy_titles=sorted(legacy_names(raw_title.split(' - ')[0])), legacy_dual_names=None)
        return info
    return None

