# -*- coding: utf-8 -*-
# Module: matching
# Author: onykmin
# License: AGPL v.3 https://www.gnu.org/licenses/agpl-3.0.html
"""Which grouped keys are one work: one pair decision for series and movies.

A wrong merge hides content, a split is only untidy, so a pair merges only on
evidence and only while nothing forbids it:

links (evidence)                         strength
  the same words, in any order/spacing   SAME
  the same files at the same episodes    SAME     (series)
  both names seen together in a name     BRIDGE
  a longer title the data ties down      EXTENDS  (series)
  one letter off a dominant sibling      TYPO
  the same title a few years apart       YEAR     (movies, lopsided sizes)

cannot-link (checked against every member of a cluster, not only the pair):
  sequel/part numbers, country tags, release years far apart.

Candidates come from hash indexes, never from comparing all pairs; a bucket
larger than _CAP says nothing about any one pair in it and is skipped.
"""

import re

SAME, BRIDGE, EXTENDS, TYPO, YEAR = range(5)

_CAP = 40
_COUNTRIES = frozenset(('us', 'uk', 'au', 'nz'))
_SEASON_WORDS = frozenset(('season', 'series', 'serie', 'sezona'))
# Words naming a release of a film. Only a TRAILING run is one: "Final Destination" is a title.
EDITION_WORDS = frozenset(('extended directors director s cut theatrical remastered unrated uncut special edition '
                           'final ultimate collectors anniversary definitive deluxe prodlouzena verze 3d').split())
_RE_PART = re.compile(r'\b(?:part|pt|cast|diel|dil)\s*(one|two|three|prvni|druha|treti|\d)\b')
_PART_NUMBERS = {'one': '1', 'two': '2', 'three': '3', 'prvni': '1', 'druha': '2', 'treti': '3'}
_RE_GLUED_NUMBER = re.compile(r'(?<=[^\W\d_])(?=\d)')

# A franchise: a name seen with more dissimilar second names than any title has translations.
_MAX_PARTNERS = 8
# A typo is one letter of a word at least this long, in a group this much smaller than its sibling.
_TYPO_WORD = 5
_TYPO_DOMINANCE = 3
_TYPO_FILES = 2
_YEAR_DOMINANCE = 2
# Same upload under two names: shared (episode, file size) pairs.
_MIN_SHARED = 3
_MIN_SHARED_FRACTION = 0.25


def title_words(title):
    """Words of a canonical title as compared: "Part Two" and "Blade2" read "2", a lone
    trailing 1 ("Rocky 1") says nothing."""
    title = _RE_PART.sub(lambda m: _PART_NUMBERS.get(m.group(1), m.group(1)), title)
    words = _RE_GLUED_NUMBER.sub(' ', title).split()
    if len(words) > 2 and words[-2] == 'u' and words[-1] in ('s', 'k'):  # "Shameless U.S."
        words[-2:] = [''.join(words[-2:])]
    if len(words) > 1 and words[-1] in ('1', 'i') and not any(w.isdigit() for w in words[:-1]):
        words.pop()
    return tuple(words)


def numbers_of(words):
    return frozenset(w for w in words if w.isdigit())


def sequels_differ(a, b):
    """"Blade" / "Blade 2" are two films; a missing "3301" is just a shorter name."""
    return a != b and (bool(a and b) or any(int(n) <= 30 for n in a ^ b))


def without_edition(words):
    """`words` without the trailing edition run; unchanged when nothing would be left."""
    end = len(words)
    while end and words[end - 1] in EDITION_WORDS:
        end -= 1
    return words[:end] if end and words[:end] != ('the',) else words


def compact(words):
    return ''.join(words)


def coord_overlap(a, b):
    """(shared, collided) over the (season, episode) coordinates both size maps hold."""
    shared = collided = 0
    for coord in a.keys() & b.keys():
        if a[coord] & b[coord]:
            shared += 1
        else:
            collided += 1
    return shared, collided


def only_collisions(a, b):
    """Several coordinates in common, season 1 among them, and no file: two shows."""
    if len(a) < _MIN_SHARED or len(b) < _MIN_SHARED:
        return False
    shared, collided = coord_overlap(a, b)
    return collided >= _MIN_SHARED and not shared and any(c[0] == 1 for c in a.keys() & b.keys())


class Group:
    """One exact-key group as the decision sees it.

    `parts` are the names of a dual key ("a|b"), `segments` the " - " / bracket parts its
    movie files spell out, `coords` {(season, episode): sizes} of a series.
    """

    def __init__(self, key, name, files, year=None, coords=None, segments=()):
        self.key, self.files, self.year, self.coords = key, files, year, coords or {}
        self.parts = [title_words(p) for p in name.split('|')]
        # "Gladiator (prodlouzena verze)": an edition is no second name
        self.parts = [p for p in self.parts if not set(p) <= EDITION_WORDS] or self.parts
        self.seasons = {c[0] for c in self.coords}
        if len(self.seasons) == 1:  # "Stranger Things 4" holding only season 4
            number = str(next(iter(self.seasons)))
            if number != '1':
                self.parts = [tuple(w for w in p if w != number and w not in _SEASON_WORDS) or p
                              for p in self.parts]
        self.words = tuple(w for p in self.parts for w in p)
        self.numbers = numbers_of(self.words)
        self.country = frozenset(p[-1] for p in self.parts if len(p) > 1 and p[-1] in _COUNTRIES)
        # "Dune - Part Two": a number is no second name
        self.segments = [w for w in map(title_words, segments) if not all(x.isdigit() for x in w)]
        self.edition = coords is None and len(self.parts) == 1 and without_edition(self.words) != self.words

    def rank(self):
        """Survivor order, smaller = better: the plain title with the most content."""
        return (self.edition, -len(self.coords), -self.files, '|' in self.key,
                len(self.key.replace(' ', '')), -self.key.count(' '),
                # tie between word orders of a show: "south park" over "park south"
                _descending(self.key) if self.year is None else self.key)


def _compatible(a, b):
    return (a.country == b.country and not sequels_differ(a.numbers, b.numbers)
            and (a.year is None or b.year is None or abs(a.year - b.year) <= 3))


def _signatures(group):
    """What a group is equal by: letters without spaces, and the sorted words."""
    forms = [group.words]
    if len(group.parts) == 2:
        forms.append(group.parts[1] + group.parts[0])
    if group.edition:
        forms.append(without_edition(group.words))
    if group.segments and len(set(group.segments)) == 1 and group.words == group.segments[0] * 2:
        forms.append(group.segments[0])  # "Gladiator - Gladiator"
    # "Fast and Furious" / "Fast Furious"; "Cicada" lacking its "3301"
    forms.extend([tuple(w for i, w in enumerate(f) if not (w in ('and', 'a') and 0 < i < len(f) - 1))
                  for f in forms])
    forms.extend([tuple(w for w in f if not (w.isdigit() and int(w) > 30)) for f in forms
                  if group.year and sum(not w.isdigit() for w in f) >= 2])
    sigs = {compact(f) for f in forms}
    sigs.update(' '.join(sorted(f)) for f in forms)
    # "Blade 3 Trinity" answers to "Blade Trinity": a subtitle names the sequel without its number
    words = without_edition(group.words) if group.edition else group.words
    inner = [w for i, w in enumerate(words) if not (w.isdigit() and 0 < i < len(words) - 1)]
    numberless = compact(inner) if len(inner) < len(words) else None
    return sigs, numberless


def _same_links(groups, links):
    index, numberless, signed = {}, [], {}
    for key, group in groups.items():
        sigs, short = _signatures(group)
        signed[key] = sigs
        for sig in sigs:
            index.setdefault((group.year, sig), []).append(key)
        if short:
            numberless.append((group, short))
    for group, short in numberless:
        for other in index.get((group.year, short), ()):
            plain = groups[other]
            if not plain.numbers and len(plain.words) >= 2:
                # every other spelling of that subtitle names the same sequel
                for sig in signed[other]:
                    for k in index[group.year, sig]:
                        groups[k].numbers = groups[k].numbers or group.numbers
                links.append((SAME, other, group.key))
    for keys in index.values():
        if len(keys) > 1:
            best = min(keys, key=lambda k: groups[k].rank())
            links.extend((SAME, k, best) for k in keys if k != best)


def _descending(text):
    """Sort key putting the greater string first ("south park" over "park south")."""
    return tuple(-ord(c) for c in text) + (1,)


def _similar(a, b):
    """Spellings of one name ("teorie/teoria velkeho tresku"): at most two letters apart."""
    if abs(len(a) - len(b)) > 2:
        return False
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    return max(len(a), len(b)) - head - tail <= 2


def _partner_allowed(partners):
    """The second names a name may bridge to: all when they are spellings of one, else only a
    dominant one (by files); a name with many unrelated ones is a franchise."""
    best = min(partners, key=lambda p: (-partners[p], p))
    # past a handful they are not compared one by one: only the dominant one can count
    rest = [p for p in partners if p != best and (len(partners) > _MAX_PARTNERS or not _similar(p, best))]
    others = sum(partners[p] for p in rest)
    if rest and not (partners[best] >= 3 and partners[best] >= 3 * others):
        return set()
    return set(partners) - set(rest)


def _two_titles(group, plain):
    """The halves of a plain title that is two titles written together ("Hra na oliheň Squid
    Game" next to both names), else []."""
    words = group.parts[0]
    for i in range(1, len(words)):
        halves = [compact(words[:i]), compact(words[i:])]
        # each of two words or more: "Stranger Things" is not "Stranger" and "Things"
        if (min(i, len(words) - i) >= 2 and halves[0] != halves[1]
                and all((group.year, h) in plain for h in halves)):
            return halves
    return []


def _bridge_links(groups, links):
    """A dual key, a file spelling "A - B" or a title made of two others ties the plain groups
    A and B to it."""
    plain = {}
    for key, group in sorted(groups.items(), key=lambda item: item[1].rank()):
        if len(group.parts) == 1:
            plain.setdefault((group.year, compact(group.words)), key)
    named, partners = {}, {}
    for key, group in groups.items():
        halves = [compact(p) for p in group.parts]
        joined = _two_titles(group, plain) if len(halves) == 1 else []
        halves = joined or halves
        if len(halves) == 1:
            halves = sorted({compact(s) for s in group.segments} - {halves[0]})
            if not halves:
                continue
            for half in halves:  # the file's other words are the partner
                partners.setdefault((group.year, half), {}).setdefault(compact(group.words), group.files)
        else:
            for half in halves:
                for other in halves:
                    if other != half:
                        seen = partners.setdefault((group.year, half), {})
                        seen[other] = seen.get(other, 0) + group.files
        named[key] = halves
    allowed = {name: _partner_allowed(seen) for name, seen in partners.items()}
    # shows whose title starts with a name ("star wars rebels"), by that start
    longer = {}
    for group in groups.values():
        if len(group.parts) == 1 and len(group.coords) >= _MIN_SHARED:
            for i in range(1, len(group.words)):
                start = compact(group.words[:i])
                longer[start] = longer.get(start, 0) + 1
    for key, halves in named.items():
        group = groups[key]
        dual = len(group.parts) > 1
        both = dual or bool(_two_titles(group, plain))
        # "Dune - Prophecy" next to files naming "Dune Prophecy": a title with a dash, not two names
        if dual and (group.year is None or min(map(len, group.parts)) == 1) and any(
                groups[plain[group.year, compact(f)]].files >= group.files
                        for f in (group.words, group.parts[-1] + group.parts[0])
                        if (group.year, compact(f)) in plain):
            continue
        # several files spell both names and each also stands alone: a translation
        attested = dual and group.files > 1 and all((group.year, h) in plain for h in halves)
        related = []
        for half in halves:
            other = plain.get((group.year, half))
            mine = [h for h in halves if h != half] if both else [compact(group.words)]
            if (other and other != key and (attested or all(h in allowed[group.year, half] for h in mine))
                    # a franchise name over other uploads of the same episodes is another show
                    and not (longer.get(half, 0) > 1 and only_collisions(groups[other].coords, group.coords)
                             and not all((group.year, h) in plain for h in halves))):
                related.append(other)
        # "Show - Subtitle" outnumbering "Show" is no abbreviation of it
        if not related or (len(related) == 1 and groups[related[0]].files < group.files):
            continue
        target = plain.get((group.year, halves[0])) if both else related[0]
        if target not in related:
            # a film keeps its plain title; a show keeps the key that states both names
            target = key if group.year is None else related[0]
        links.extend((BRIDGE, k, target) for k in [key] + related if k != target)


def _within(long, short):
    """`long` may be seasons of `short`: every season is one `short` holds, and it does not both
    repeat its episodes and run past the season's last one by more than a stray number ("La sfida"
    S02E01-09 next to a season 2 ending at 07 is another show; "Post Covid" 03-04 after 01-02 is
    not)."""
    last = {}
    for season, episode in short:
        last[season] = max(episode, last.get(season, episode))
    if not {season for season, _ in long} <= set(last):
        return False
    return not coord_overlap(long, short)[1] or sum(episode > last[season] for season, episode in long) <= 1


def _extension_links(groups, links):
    """A title inside a longer one is another work ("Dexter" / "Dexter New Blood") unless the data
    says otherwise: the same upload under both, or only later seasons that the shorter title holds
    too (a season subtitle, see _within)."""
    count = {}
    words = {k: frozenset(g.words) for k, g in groups.items()}
    for members in words.values():
        for word in members:
            count[word] = count.get(word, 0) + 1
    index = {}
    for key, members in words.items():
        index.setdefault(min(members, key=lambda w: (count[w], w), default=''), []).append(key)
    dual = {frozenset(g.words) for g in groups.values() if len(g.parts) == 2}
    for long_key, long_words in words.items():
        long = groups[long_key]
        if len(long.parts) > 1:  # dual keys are the bridge's business
            continue
        shorter = []
        for word in long_words:
            bucket = index.get(word, ())
            if len(bucket) <= _CAP:
                shorter.extend(k for k in bucket if words[k] < long_words)
        for key in sorted(shorter, key=lambda k: (len(words[k]), groups[k].rank())):
            short = groups[key]
            weak = len(short.words) == 1 and len(short.words[0]) < 6
            if (_same_upload(long.coords, short.coords)
                    # "Witcher Zaklinac": also written as two names, and one file in common
                    or (long_words in dual and coord_overlap(long.coords, short.coords)[0])
                    or (not weak and long.seasons and min(long.seasons) >= 2
                        and len(short.coords) >= len(long.coords) and _within(long.coords, short.coords))):
                links.append((EXTENDS, long_key, key))
                break


def _same_upload(a, b):
    """The same file at an episode both hold: one with nothing against it, or several that are no
    fringe of colliding ones."""
    shared, collided = coord_overlap(a, b)
    return bool(shared) and (not collided or (shared > 1 and shared >= _MIN_SHARED_FRACTION * (shared + collided)))


def _variants(word):
    return {word} | {word[:i] + word[i + 1:] for i in range(len(word))}


def _one_edit(a, b):
    """One letter inserted, dropped, replaced, or two neighbours swapped."""
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = sorted((a, b), key=len)
    return len(long) - len(short) == 1 and short in _variants(long)


def _typo_links(groups, links):
    index = {}
    for key, group in groups.items():
        if len(group.parts) != 1:
            continue
        words = group.words
        for i, word in enumerate(words):
            if len(word) >= _TYPO_WORD and word.isalpha() and len(word) <= 30:
                frame = (group.year, words[:i], words[i + 1:])
                for variant in _variants(word):
                    index.setdefault(frame + (variant,), []).append((key, word))
    for bucket in index.values():
        if not 1 < len(bucket) <= _CAP:
            continue
        key, word = min(bucket, key=lambda e: groups[e[0]].rank())
        big = groups[key]
        for other, spelled in bucket:
            small = groups[other]
            if (other != key and small.files <= _TYPO_FILES and big.files >= _TYPO_DOMINANCE * small.files
                    # another first letter makes another word ("Joker" / "Poker"), not a typo
                    and word[0] == spelled[0] and _one_edit(word, spelled)
                    and not only_collisions(big.coords, small.coords)):
                links.append((TYPO, other, key))


def _content_links(groups, links):
    holders = {}
    for key, group in groups.items():
        for coord, sizes in group.coords.items():
            for size in sizes:
                holders.setdefault((coord, size), []).append(key)
    shared = {}
    for keys in holders.values():
        if 1 < len(keys) <= _CAP:
            keys.sort()
            for i, a in enumerate(keys):
                for b in keys[i + 1:]:
                    shared[a, b] = shared.get((a, b), 0) + 1
    for (a, b), n in shared.items():
        if n >= _MIN_SHARED:
            same, collided = coord_overlap(groups[a].coords, groups[b].coords)
            if same >= _MIN_SHARED_FRACTION * (same + collided):
                lo, hi = sorted((a, b), key=lambda k: groups[k].rank(), reverse=True)
                links.append((SAME, lo, hi))


def _year_links(groups, links):
    """One title, years at most 3 apart and one side dwarfing the other: an uploader's year typo."""
    index = {}
    for key, group in groups.items():
        index.setdefault(group.words, []).append(key)
    for keys in index.values():
        keys.sort(key=lambda k: groups[k].rank())
        for key in keys[1:]:
            big, small = groups[keys[0]], groups[key]
            if (abs(big.year - small.year) <= 3 and small.files <= _TYPO_FILES
                    and big.files >= _YEAR_DOMINANCE * small.files):
                links.append((YEAR, key, keys[0]))


def _cluster(groups, links):
    """{absorbed key: surviving key}. Strongest links first; a cluster accepts another only when no
    member pair is forbidden. EXTENDS / TYPO / YEAR pick one target per key (two targets would be
    bridged through it)."""
    rank = {k: g.rank() for k, g in groups.items()}
    parent, members, chosen = {}, {}, set()

    def root(key):
        while key in parent:
            key = parent[key]
        return key

    for strength, lo, hi in sorted(links, key=lambda e: (e[0], rank[e[2]], rank[e[1]])):
        if strength >= EXTENDS:
            if lo in chosen:
                continue
            chosen.add(lo)
        a, b = root(lo), root(hi)
        if a == b:
            continue
        if strength == SAME and rank[a] < rank[b]:
            a, b = b, a
        left, right = members.get(a, {a: groups[a]}), members.get(b, {b: groups[b]})
        # members with equal attributes are interchangeable, so compare the distinct ones
        kinds = [{(g.country, g.numbers, g.year): g for g in side.values()}.values() for side in (left, right)]
        if all(_compatible(x, y) for x in kinds[0] for y in kinds[1]):
            parent[a] = b
            right.update(left)
            members[b] = right
    return {k: root(k) for k in parent}


def series_survivors(groups):
    links = []
    for find in (_same_links, _content_links, _bridge_links, _extension_links, _typo_links):
        find(groups, links)
    return _cluster(groups, links)


def movie_survivors(groups):
    links = []
    for find in (_same_links, _bridge_links, _typo_links, _year_links):
        find(groups, links)
    return _cluster(groups, links)
