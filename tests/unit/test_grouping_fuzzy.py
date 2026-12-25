# -*- coding: utf-8 -*-
"""Noisy-name reading: folding, release junk, fuzzy movie linking, set-level episode evidence."""

import random
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from lib.grouping import fetch_and_group_series, group_by_series
from lib.keys import identity_set, normalize_movie_key
from lib.parsing import clean_series_name, core_title, fold_text, parse_episode_info

RESPONSES = Path(__file__).parents[1] / 'integration' / 'api_responses'


def files(names):
    return [{'name': n, 'ident': 'id%03d' % i, 'size': str(10_000 + i)} for i, n in enumerate(names)]


def movies(names):
    return {k: len(v['versions']) for k, v in group_by_series(files(names))['movies'].items()}


def series(names):
    return {k: sorted((s, e) for s, eps in v['seasons'].items() for e in eps)
            for k, v in group_by_series(files(names))['series'].items()}


@pytest.mark.parametrize('raw,folded', [
    ('Peaky \u2013 Blinders', 'Peaky - Blinders'),
    ('Grey\u2019s Anatomy', "Grey's Anatomy"),
    ('Game\ua789 La sfida', 'Game: La sfida'),
    ('\u7535\u952f\u4eba Chainsaw Man', '    Chainsaw Man'),
    ('\u041b\u0435\u0441', '\u041b\u0435\u0441'),
])
def test_folding_needs_no_unidecode(raw, folded):
    assert fold_text(raw) == folded


@pytest.mark.parametrize('raw,title', [
    ('Squid Game 2021 HD CZ tit', 'Squid Game 2021'),
    ('Joker.Folie.a.Deux.WEB-DL.CZ.5.1', 'Joker.Folie.a.Deux'),
    ('Tenet (John David Washington,Robert Pattinson,Elizabeth Debicki-', 'Tenet'),
    ('Pulp Fiction  by Dyk', 'Pulp Fiction'),
    ('En route', 'En route'),
    ('Stand by Me', 'Stand by Me'),
])
def test_core_title_cuts_release_junk(raw, title):
    assert core_title(raw) == title


@pytest.mark.parametrize('name,expected', [
    ('Bleach_260.mp4', ('bleach', 1, 260)),
    ('Bleach 008 - 17.\u010dervna, vzpom\u00ednka.mp4', ('bleach', 1, 8)),
    ('Squid Game (5. d\u00edl - 2021).mkv', ('squid game', 1, 5)),
    ('Dark Matter 1-09 (2015).mkv', ('dark matter', 1, 9)),
    ('06x08 Bidding on the boys.avi', ('bidding on boys', 6, 8)),
])
def test_episode_spellings(name, expected):
    info = parse_episode_info(name)
    assert (info['series_name'], info['season'], info['episode']) == expected


@pytest.mark.parametrize('name', ['One-Piece-Movie-07-CZ.mkv', 'One Piece movie - 06.avi',
                                  'Gladiator II.CZ.WebRip.1080p.10b.mkv'])
def test_film_numbers_and_bit_depth_are_not_episodes(name):
    assert parse_episode_info(name) is None


def test_number_with_more_title_after_it_needs_a_sibling():
    lone = 'Barbie a 12 tancicich princezen.mp4'
    assert series([lone]) == {}
    assert len(series(['Demon Hunter 12 the last stand.mkv', 'Demon Hunter 13.mkv'])) == 1


def test_bare_long_number_needs_an_existing_series():
    assert series(['Naruto176.mkv']) == {}
    assert series(['Naruto 001.mkv', 'Naruto 002.mkv', 'Naruto176.mkv']) == {'naruto': [(1, 1), (1, 2), (1, 176)]}


@pytest.mark.parametrize('names,expected', [
    (['Pulp Fiction (1994).mkv', 'Pulp Fiction.mkv', 'Pulp Fiction - by Dyk.avi'], {'pulp fiction|1994': 3}),
    (['Parasite 2019.mkv', 'Parasite.2019.720p.mkv', 'Parazit - Parasite (2019).mkv'], {'parasite|2019': 3}),
    (['Dune 2021.mkv', 'Dune.Part.One.2021.mkv'], {'dune|2021': 2}),
    (['Blade Trinity 2004.mkv', 'Blade 3 Trinity (2004).avi'], {'blade trinity|2004': 2}),
    (['2024 - Joker Folie a Deux CZ.mkv'], {'joker folie a deux|2024': 1}),
])
def test_one_film_under_several_names(names, expected):
    assert movies(names) == expected


@pytest.mark.parametrize('names', [
    ['Blade 2002.mkv', 'Blade 2 2002.mkv'],
    ['Barbie 2023.mkv', 'Barbie - Princezna a zpevacka.avi'],
    ['Dune 1984.mkv', 'Dune 2021.mkv', 'Dune.mkv'],
])
def test_uncertain_titles_stay_apart(names):
    assert all(size == 1 for size in movies(names).values())


@pytest.mark.parametrize('names', [
    ['Matrix - Reloaded (2003).mkv', 'Matrix - Revolutions (2003).mkv'],
    ['Barbie - Princezna (2015).mkv', 'Barbie - Psi (2015).mkv'],
    ['Duna - Part 1 (2000).mkv', 'Duna - Part 2 (2000).mkv'],
    ['Simpsonovi - To jsme my (2010).mkv', 'Simpsonovi.avi'],
])
def test_a_shared_franchise_name_links_no_films(names):
    assert all(size == 1 for size in movies(names).values()) and len(movies(names)) >= 1


def test_dash_title_is_not_two_names_next_to_the_joined_spelling():
    names = ['Dune.S01E01.mkv', 'Dune - Prophecy - S01E02.mkv',
             'Dune.Prophecy.S01E03.mkv', 'Dune.Prophecy.S01E04.mkv']
    assert series(names) == {'dune': [(1, 1)], 'dune prophecy': [(1, 2), (1, 3), (1, 4)]}


def test_key_with_release_junk_stays_an_alias():
    name = 'Tenet (John David Washington,Robert Pattinson,Elizabeth Debicki-2020 Drama) cz.avi'
    (key, movie), = group_by_series(files([name]))['movies'].items()
    old = 'tenet (john david washington robert pattinson elizabeth debicki|2020'
    assert key == 'tenet|2020' and old in identity_set(key, movie['aliases'], normalize_movie_key)


def observed(grouped):
    return ({k: sorted(v['aliases']) for k, v in grouped['series'].items()},
            {(k, s, e, tuple(f['ident'] for f in fs)) for k, v in grouped['series'].items()
             for s, eps in v['seasons'].items() for e, fs in eps.items()},
            {(k, tuple(f['ident'] for f in v['versions']), v['display_name'], tuple(v['aliases']))
             for k, v in grouped['movies'].items()},
            sorted(f['ident'] for f in grouped['non_series']))


@pytest.mark.parametrize('query', ['barbie', 'blade', 'dune', 'one piece', 'the office', 'star wars'])
def test_recorded_response_groups_the_same_in_any_order(query):
    path, = RESPONSES.glob('*_%s.xml' % query.replace(' ', '_'))
    with patch('lib.grouping.api', side_effect=[MagicMock(content=path.read_bytes()), None]):
        grouped = fetch_and_group_series('token', query, 'video', '')
    listing = [f for v in grouped['series'].values() for s in v['seasons'].values() for fs in s.values() for f in fs]
    listing += [f for v in grouped['movies'].values() for f in v['versions']] + grouped['non_series']
    keep = ('ident', 'name', 'size')
    results = []
    for seed in (1, 2):
        shuffled = [{k: f[k] for k in keep if k in f} for f in listing]
        random.Random(seed).shuffle(shuffled)
        results.append(observed(group_by_series(shuffled)))
    assert results[0] == results[1]
