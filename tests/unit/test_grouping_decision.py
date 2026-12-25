# -*- coding: utf-8 -*-
"""The pair decision (lib.matching): what merges on evidence and what stays apart."""

import time

import pytest

from lib.grouping import group_by_series


def grouped(names, sizes=None):
    """File names of every group, as a set of frozensets; ungrouped files are left out."""
    result = group_by_series([{'name': n, 'ident': 'id%03d' % i, 'size': str(sizes[i] if sizes else 10_000 + i)}
                              for i, n in enumerate(names)], enable_csfd=False)
    groups = [[v['name'] for eps in s['seasons'].values() for vs in eps.values() for v in vs]
              for s in result['series'].values()]
    groups += [[v['name'] for v in m['versions']] for m in result['movies'].values()]
    return {frozenset(g) for g in groups}


def apart(*names):
    return pytest.param(list(names), id=names[0])


def mkv(*titles):
    return apart(*(t + '.mkv' for t in titles))


STAY_APART = [
    mkv('Star Wars - The Last Jedi 2017', 'Star Wars - Rogue One 2017'),
    mkv('Marvel - Iron Man 2008', 'Marvel - The Incredible Hulk 2008'),
    mkv('Pohadka - O princezne 2018', 'Pohadka - Certi brko 2018'),
    mkv('Saw X 2023', 'Saw 2023'), mkv('Stuck On Me 2003', 'Stuck 2003'), mkv('Ona a On 2020', 'Ona 2020'),
    mkv('Hunter Hunger 2020', 'Hunger 2020'), mkv('Marta Martin 2020', 'Marta 2020'),
    mkv('Rodinny horor 2015', 'Rodinny 2015'), mkv('Total Drama 2015', 'Total 2015'),
    mkv('Teen Drama S01E01', 'Teen S01E02'),
    mkv('Dune 1. dil 1984', 'Dune 1. dil 2000'),
    mkv('Kiss Me by Moonlight 2010', 'Kiss Me 2010'), mkv('One Day by Chance 2010', 'One Day 2010'),
    mkv('Star Trek S01E01', 'Star Trek Discovery S01E02', 'Star Trek Picard S01E03'),
    mkv('Stranger S01E01', 'Things S01E02', 'Stranger Things S01E03'),
    mkv('Dexter S01E01', 'Dexter New Blood S01E02'),
    apart('Barbie S01E01.mkv', 'Barbie - Dreamhouse Adventures S02E01.mkv', 'Barbie - Dreamhouse Adventures S02E02.mkv'), mkv('Narcos S01E01', 'Narcos Mexico S01E02'),
    mkv('9-1-1 S01E01', '9-1-1 Lone Star S01E02'),
    mkv('Station 19 S01E01', 'Station 11 S01E02'), mkv('Office US S01E01', 'Office UK S01E02'),
    mkv('The Office (US) S01E01', 'The Office UK S01E02'),
    mkv('Hunter S01E01', 'Hunters S01E02'), mkv('American Dad S01E01', 'American Dead S01E02'),
    mkv('Doctor Who 1963 S01E01', 'Doctor Who 2005 S01E02'),
    mkv('Pokemon S01E01', 'Pokemon Horizons - 125'), mkv('Attack on Titan S03E08', 'Attack on Titan OVA 08'),
    mkv('Dark Knight 2008', 'Dark Knight Rises 2008'), mkv('Toy Story 1995', 'Toy Story Toons 1995'),
    mkv('Snow White 2012', 'Snow White 2014'), mkv('Rocky V 1990', 'Rocky 1990'),
    mkv('Attack on Titan 2015', 'Attack.on.Titan.2015.Part2'),
    mkv('Dune Part 1 2003', 'Dune Part 2 2003'),
    # another first letter is another word, however lopsided the groups
    mkv('Poker 2019', 'Joker 2019', 'Joker 2019 CZ', 'Joker 2019 HD'),
    mkv('Zeroes S01E05', 'Heroes S01E01', 'Heroes S01E02', 'Heroes S01E03'),
    # repeats the season's episodes and runs past its end: not a season subtitle
    mkv('Squid Game La sfida S02E03', 'Squid Game S02E01', 'Squid Game S02E02', 'Squid Game La sfida S02E01',
        'Squid Game La sfida S02E04'),
]


@pytest.mark.parametrize('names', STAY_APART)
def test_stays_apart(names):
    got = grouped(names)
    assert got == grouped(names[::-1])
    assert not any(names[0] in g and names[1] in g for g in got)


@pytest.mark.parametrize('names,joined', [
    (['Final Destination 2000.mkv', 'Destination 2000.mkv', 'Final Destination.avi'], [0]),
    (['Forces 2003.mkv', 'Special Forces.avi'], []), (['Avengers 2012.mkv', 'Ultimate Avengers.avi'], []),
    (['Cesta 2010.mkv', 'Special Cesta.avi'], []), (['Gladiator 2 2024.mkv', 'Gladiator 1.2.avi'], []),
    (['The.Witcher.S01E01.mkv', 'Witcher 1980.mkv', 'the_witcher.avi'], []),
], ids=['edition-word-in-front', 'special', 'ultimate', 'special-cz', 'other-number', 'name-of-a-show'])
def test_an_undated_file_joins_only_its_own_title(names, joined):
    """The last file is the undated one; `joined` are the files it must share a group with."""
    last = names[-1]
    group = next((g for g in grouped(names) if last in g), {last})
    assert group == {last} | {names[i] for i in joined}


@pytest.mark.parametrize('names', [
    ['Kmotr 2. díl 1974.mkv', 'Kmotr 2. díl 1974 CZ.mkv'],
    ['Squid Game_Hra na oliheň (%d. díl - 2021).mkv' % n for n in (4, 5, 6)],
    ['Matrix 1999 by Dyk.mkv', 'Matrix 1999.mkv'],
    ['Attack on Titan 2015 Part 2.mkv', 'Attack.on.Titan.2015.Part2.mkv'],
    ['18.Barbie a Kouzlo 2010.avi', 'Barbie a Kouzlo 2010.avi'],
    ['Joon-ho Bong - (2019) Parasite.mkv', 'Parasite 2019.mkv'],
    ['South.Park.S01E01.mkv', 'Park.South.S01E02.mkv'],
    ['Film 2010 thriller CZ dabing.mkv', 'Film 2010.mkv'],
    ['Inside Out - V hlave 2015.mkv', 'Inside Out 2015.mkv', 'V hlave 2015.mkv'],
    ['Shameless US S01E01.mkv', 'Shameless.U.S.S01E02.mkv'],
], ids=lambda names: names[0])
def test_merges(names):
    assert grouped(names) == grouped(names[::-1]) == {frozenset(names)}


@pytest.mark.parametrize('name', ['Kmotr 2. díl 1974.mkv', 'Show S01E01.mkv', 'Sanitka 2. díl.mkv', 'Show 1x02.mkv'])
def test_separator_runs_read_like_one_separator(name):
    run = name.replace(' ', ' . _ ', 1)
    assert grouped([run, name]) == {frozenset([run, name])}


def test_long_separator_runs_stay_fast():
    files = [{'name': 'a' + '.' * 250 + str(i) + '.mkv', 'ident': str(i), 'size': '1'} for i in range(3000)]
    start = time.time()
    group_by_series(files)
    assert time.time() - start < 6


def test_dated_part_is_a_film_without_siblings():
    result = group_by_series([{'name': 'Kmotr 2. díl 1974.mkv', 'ident': 'a', 'size': '1'}])
    assert not result['series'] and list(result['movies']) == ['kmotr 2 dil|1974']


@pytest.mark.parametrize('name', ['The Daily Show 15.01.2024.mkv', 'Barbie (19.07.2023) HD.m4v'])
def test_a_broadcast_date_is_neither_film_nor_episode(name):
    result = group_by_series([{'name': name, 'ident': 'a', 'size': '1'}])
    assert not result['series'] and not result['movies']


def test_episode_title_first_shows_the_title_in_any_order():
    names = ['S23E01 - Mexický Joker.mkv', '23x01 Mexický Joker.mkv']
    for order in (names, names[::-1]):
        (show,) = group_by_series([{'name': n, 'ident': n, 'size': '1'} for n in order])['series'].values()
        assert show['display_name'] == 'Mexický Joker'


def test_no_alias_names_a_live_group_or_a_bare_part():
    names = ['Dune - Part 1 2003.mkv', 'Dune - Part 2 2003.mkv', 'Barbie - Fashion Fairytale 2010.mkv',
             'Fashion Fairytale 2010.mkv']
    movies = group_by_series([{'name': n, 'ident': n, 'size': '1'} for n in names])['movies']
    aliases = {a for m in movies.values() for a in m['aliases']}
    assert not aliases & set(movies) and not any(a.startswith('part ') for a in aliases)


@pytest.mark.parametrize('name', ['Love %d 2010.mkv', 'Show %d S01E01.mkv', 'Love Story%d S01E01.mkv'])
def test_thousands_of_groups_stay_fast(name):
    files = [{'name': name % i, 'ident': str(i), 'size': '1000'} for i in range(3000)]
    start = time.time()
    group_by_series(files)
    assert time.time() - start < 10
