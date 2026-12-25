# -*- coding: utf-8 -*-
"""Score the grouping pipeline against hand-made labels (not collected by pytest).

    python3 tests/integration/grouping_eval.py --split tuning|heldout
        [--errors [--force]] [--no-unidecode] [--timing] [--root DIR]

Each recorded response is grouped whole, as the app does it (fetch_and_group_series,
network mocked). --root takes lib/, csfd_scraper.py and tests/conftest.py from another
source tree; responses and labels always come from this script's directory.

Labels (grouping_labels_<split>.tsv) were made from file names alone:
query, ident, work, kind (series|movie|other|ambiguous), season, episode, flags.
They cover a per-query sample: the 36 distinct (name, size) files with the lowest
sha1("name|size"), or the whole response when it has at most 42.

Scoring:
- ambiguous labels are ignored everywhere.
- A labelled file absent from the output takes the placement of a same (name, size)
  file (deliberate duplicate). With none, and no query word in its name (a
  leading [tag] aside), it is "filtered": the relevance filter is meant to drop it,
  so it is counted and left out of every metric. Any other absent file is
  "missing": wrong kind, wrong season/episode, a singleton cluster.
- Identity, per query: files that are series (movie) in the labels or in the output;
  a file that is not one on a side is a singleton on that side. Pairwise and B-cubed.
- season+episode: labelled series files with a known episode. An empty label season
  (the name does not tell; "abs" = absolute numbering) accepts season 1 or none.
"""

import argparse
import copy
import hashlib
import random
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
RESPONSES = HERE / 'api_responses'


def load_pipeline(root, no_unidecode):
    if no_unidecode:
        sys.modules['unidecode'] = None  # makes "import unidecode" raise ImportError
    sys.path.insert(0, str(root))
    import tests.conftest  # noqa: F401  (installs the Kodi mocks lib/ needs)
    import lib.grouping
    for module in (tests.conftest, lib.grouping):
        if root not in Path(module.__file__).resolve().parents:
            raise SystemExit('%s was not loaded from %s' % (module.__name__, root))
    return lib.grouping


def response_path(query):
    return RESPONSES / (hashlib.md5(query.encode()).hexdigest()[:8] + '_' + query.replace(' ', '_')[:20] + '.xml')


def run_query(grouping, query, content):
    # Only one page is recorded; the second call "fails" so paging stops.
    with patch('lib.grouping.api', side_effect=[MagicMock(content=content), None]):
        return grouping.fetch_and_group_series('token', query, 'video', '')


def load_labels(split):
    labels = defaultdict(dict)
    text = (HERE / ('grouping_labels_%s.tsv' % split)).read_text(encoding='utf-8')
    for line in text.split('\n'):
        if line and not line.startswith('#'):
            query, ident, work, kind, season, episode, flags = line.split('\t')
            labels[query][ident] = (work, kind, season, episode, flags)
    return labels


def placements(grouped):
    """[(file dict, kind, group key, season, episode)] for every file in the output."""
    out = []
    for key, data in grouped['series'].items():
        for season, episodes in data['seasons'].items():
            for episode, versions in episodes.items():
                out.extend((f, 'series', key, season, episode) for f in versions)
    for key, data in grouped.get('movies', {}).items():
        out.extend((f, 'movie', key, None, None) for f in data['versions'])
    out.extend((f, 'other', None, None, None) for f in grouped['non_series'])
    return out


def names_query(query, name):
    """True when the file name (leading [tag] aside) contains a query word."""
    name = re.sub(r'^[\(\[][^\)\]]*[\)\]]\s*', '', name)
    folded = ''.join(c for c in unicodedata.normalize('NFKD', name) if not unicodedata.combining(c)).lower()
    return any(w in folded for w in query.split() if len(w) >= 3 and not w.isdigit())


def label_items(query, labels, content, grouped):
    """One dict per non-ambiguous labelled file: truth and prediction side by side."""
    signature = {f.findtext('ident'): (f.findtext('name') or '', f.findtext('size'))
                 for f in ET.fromstring(content).findall('file')}
    by_ident, by_signature = {}, {}
    for placed in placements(grouped) if grouped else []:
        f = placed[0]
        by_ident[f.get('ident')] = placed[1:]
        by_signature.setdefault((f.get('name') or '', f.get('size')), placed[1:])
    items = []
    for ident, (work, kind, season, episode, flags) in labels.items():
        if kind == 'ambiguous':
            continue
        found = by_ident.get(ident) or by_signature.get(signature[ident])
        absent = 'missing' if names_query(query, signature[ident][0]) else 'filtered'
        pred_kind, key, pred_season, pred_episode = found or (absent, None, None, None)
        items.append({'query': query, 'ident': ident, 'name': signature[ident][0], 'work': work,
                      'kind': kind, 'season': season, 'episode': episode, 'flags': flags,
                      'pred_kind': pred_kind, 'key': key,
                      'pred_season': pred_season, 'pred_episode': pred_episode})
    return items


def identity_counts(items, kind):
    """Pairwise and B-cubed raw counts for one query; see the module docstring."""
    universe = [i for i in items if kind in (i['kind'], i['pred_kind'])]
    truth = [i['work'] if i['kind'] == kind else ('single', i['ident']) for i in universe]
    pred = [i['key'] if i['pred_kind'] == kind else ('single', i['ident']) for i in universe]
    truth_size, pred_size, both = Counter(truth), Counter(pred), Counter(zip(truth, pred))

    def pairs(counter):
        return sum(n * (n - 1) // 2 for n in counter.values())

    return Counter(tp=pairs(both), pred=pairs(pred_size), truth=pairs(truth_size), n=len(universe),
                   b3p=sum(both[t, p] / pred_size[p] for t, p in zip(truth, pred)),
                   b3r=sum(both[t, p] / truth_size[t] for t, p in zip(truth, pred)))


def episode_ok(item):
    if item['pred_kind'] != 'series' or str(item['pred_episode']) != item['episode']:
        return False
    if item['season']:
        return str(item['pred_season']) == item['season']
    return item['pred_season'] in (None, 1)


def score(items):
    filtered = sum(i['pred_kind'] == 'filtered' for i in items)
    items = [i for i in items if i['pred_kind'] != 'filtered']
    total = Counter(files=len(items), filtered=filtered,
                    missing=sum(i['pred_kind'] == 'missing' for i in items),
                    kind_ok=sum(i['kind'] == i['pred_kind'] for i in items))
    episodes = [i for i in items if i['kind'] == 'series' and i['episode']]
    total.update(se_n=len(episodes), se_ok=sum(map(episode_ok, episodes)))
    for kind in ('series', 'movie'):
        for name, value in identity_counts(items, kind).items():
            total[kind + '_' + name] += value
    return total


def ratio(a, b):
    return a / b if b else None


def f1(p, r):
    if p is None or r is None:
        return None
    return 2 * p * r / (p + r) if p + r else 0.0


def prf(total, kind, b3):
    if b3:
        p, r = ratio(total[kind + '_b3p'], total[kind + '_n']), ratio(total[kind + '_b3r'], total[kind + '_n'])
    else:
        p = ratio(total[kind + '_tp'], total[kind + '_pred'])
        r = ratio(total[kind + '_tp'], total[kind + '_truth'])
    return p, r, f1(p, r)


def fmt(value):
    return '  -  ' if value is None else '%.3f' % value


def report(split, per_query, total):
    print('split=%s queries=%d scored=%d missing=%d filtered=%d' % (
        split, len(per_query), total['files'], total['missing'], total['filtered']))
    for kind in ('series', 'movie'):
        for label, b3 in (('pairwise', False), ('b-cubed', True)):
            p, r, f = prf(total, kind, b3)
            print('%-6s identity %-8s P=%s R=%s F1=%s' % (kind, label, fmt(p), fmt(r), fmt(f)))
    print('kind accuracy          %s (%d/%d)' % (fmt(ratio(total['kind_ok'], total['files'])),
                                               total['kind_ok'], total['files']))
    print('season+episode exact   %s (%d/%d)' % (fmt(ratio(total['se_ok'], total['se_n'])),
                                               total['se_ok'], total['se_n']))
    print('\n%-22s %5s %4s %4s | %-17s %5s | %-17s %5s | %5s %5s' % (
        'query', 'files', 'miss', 'filt', 'series P/R/F1', 'b3F1', 'movie P/R/F1', 'b3F1', 'kind', 's+e'))
    for query, c in per_query.items():
        cells = [' '.join(map(fmt, prf(c, kind, False))) + ' ' + fmt(prf(c, kind, True)[2])
                 for kind in ('series', 'movie')]
        print('%-22s %5d %4d %4d | %s | %s | %s %s' % (
            query, c['files'], c['missing'], c['filtered'], cells[0], cells[1],
            fmt(ratio(c['kind_ok'], c['files'])), fmt(ratio(c['se_ok'], c['se_n']))))


def print_errors(items):
    queries = defaultdict(list)
    for item in items:
        queries[item['query']].append(item)
    for query, members in queries.items():
        print('\n## ' + query)
        members = [i for i in members if i['pred_kind'] != 'filtered']
        for kind in ('series', 'movie'):
            groups, works = defaultdict(list), defaultdict(list)
            for i in members:
                if i['pred_kind'] == kind:
                    groups[i['key']].append(i)
                if i['kind'] == kind:
                    # a file outside every group of its kind is its own cluster
                    works[i['work']].append(i)
            for key, group in groups.items():
                named = {i['work'] if i['kind'] == kind else '(%s) %s' % (i['kind'], i['work']): i['name']
                         for i in group}
                if len(named) > 1:
                    print('MERGE %s %r' % (kind, key))
                    for work, name in named.items():
                        print('    %s: %s' % (work, name))
            for work, group in works.items():
                clusters = defaultdict(list)
                for i in group:
                    clusters[i['key'] if i['pred_kind'] == kind else '(not a %s group)' % kind].append(i['name'])
                if len(group) > 1 and (len(clusters) > 1 or '(not a %s group)' % kind in clusters):
                    print('SPLIT %s %r' % (kind, work))
                    for key, names in clusters.items():
                        print('    %r x%d: %s' % (key, len(names), names[0]))
        for i in members:
            if i['kind'] != i['pred_kind']:
                print('KIND %s read as %s: %s' % (i['kind'], i['pred_kind'], i['name']))
            elif i['kind'] == 'series' and i['episode'] and not episode_ok(i):
                print('EPISODE s=%s e=%s read as s=%s e=%s: %s' % (
                    i['season'] or '?', i['episode'], i['pred_season'], i['pred_episode'], i['name']))


def synthetic_files(count=5000):
    """Deterministic mix of series episodes and movies, several versions each."""
    rng = random.Random(0)
    words = ('dark', 'river', 'king', 'night', 'house', 'last', 'blue', 'iron', 'city', 'ghost',
             'star', 'wild', 'lost', 'red', 'stone', 'winter', 'train', 'garden', 'silent', 'crown')
    tags = ('1080p', '720p', '2160p', 'CZ dabing', 'WEB-DL', 'BluRay x265', 'CZ tit', 'HDTV')
    shows = ['.'.join(rng.sample(words, 2)).title() for _ in range(120)]
    films = [(' '.join(rng.sample(words, 3)).title(), rng.randint(1970, 2025)) for _ in range(600)]
    files = []
    for n in range(count):
        tag, ext = rng.choice(tags), rng.choice(('mkv', 'avi', 'mp4'))
        if n % 5 < 3:
            name = '%s.S%02dE%02d.%s.%s' % (rng.choice(shows), rng.randint(1, 6), rng.randint(1, 20), tag, ext)
        else:
            title, year = rng.choice(films)
            name = '%s (%d) %s.%s' % (title, year, tag, ext)
        files.append({'ident': 'syn%05d' % n, 'name': name, 'size': str(rng.randint(10 ** 8, 10 ** 10))})
    return files


def best_of_3(run, prepare):
    times = []
    for _ in range(3):
        argument = prepare()
        start = time.perf_counter()
        run(argument)
        times.append(time.perf_counter() - start)
    return min(times)


def timing(grouping):
    path = max(RESPONSES.glob('*.xml'), key=lambda p: (p.read_bytes().count(b'<file>'), p.stat().st_size))
    content = path.read_bytes()
    query = path.stem.split('_', 1)[1].replace('_', ' ')
    seconds = best_of_3(lambda data: run_query(grouping, query, data), lambda: content)
    print('timing recorded  %s files=%d best_of_3=%.3fs' % (path.name, content.count(b'<file>'), seconds))
    files = synthetic_files()
    seconds = best_of_3(lambda data: grouping.group_by_series(data, enable_csfd=False),
                        lambda: copy.deepcopy(files))
    print('timing synthetic files=%d best_of_3=%.3fs' % (len(files), seconds))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--split', choices=('tuning', 'heldout'), required=True)
    parser.add_argument('--errors', action='store_true', help='list wrong merges, splits, misreads')
    parser.add_argument('--force', action='store_true', help='allow --errors on heldout')
    parser.add_argument('--no-unidecode', action='store_true')
    parser.add_argument('--timing', action='store_true')
    parser.add_argument('--root', type=Path, default=HERE.parents[1], help='source tree to score')
    args = parser.parse_args(argv)
    if args.errors and args.split == 'heldout' and not args.force:
        parser.error('--errors on heldout would leak it into tuning; pass --force if you mean it')

    grouping = load_pipeline(args.root.resolve(), args.no_unidecode)
    per_query, items, total = {}, [], Counter()
    for query, labels in load_labels(args.split).items():
        content = response_path(query).read_bytes()
        found = label_items(query, labels, content, run_query(grouping, query, content))
        per_query[query] = score(found)
        for name, value in per_query[query].items():
            total[name] += value
        items.extend(found)
    report(args.split, per_query, total)
    if args.errors:
        print_errors(items)
    if args.timing:
        timing(grouping)
    return 0


if __name__ == '__main__':
    sys.exit(main())
