import pytest

from pipelineUtils.field_diff import MISSING, compare, corrections, score_documents, score_tiers, tier_config


@pytest.mark.parametrize('mode,expected,actual,options', [
    ('exact', ' abc ', 'abc', {}),
    ('text', 'ACME, INC.', 'acme inc', {}),
    ('number', 1250, '$1,250.00', {'tolerance': .01}),
    ('date', '2026-12-01', 'December 1, 2026', {}),
    ('contains', 'abc', 'x abc y', {}),
    ('set', ['a', 'b'], ['b', 'a'], {}),
])
def test_match_modes(mode, expected, actual, options):
    config = {'fields': {'v': {'match': mode, **options}}}
    assert compare({'v': expected}, {'v': actual}, config)['right'] == 1
    assert compare({'v': expected}, {}, config)['right'] == 0


@pytest.mark.parametrize('mode,expected,actual', [
    ('exact', 1, True), ('text', 'abc', 'abd'), ('number', 1, 2),
    ('number', 1, 'NaN'), ('date', '2026-01-01', '2026-01-02'),
    ('date', '2026-01-01', 'invalid'), ('contains', 'abc', 'xyz'),
    ('set', ['a', 'b'], ['a']),
])
def test_wrong_values_fail(mode, expected, actual):
    assert compare({'v': expected}, {'v': actual}, {'fields': {'v': {'match': mode}}})['right'] == 0


def test_missing_extra_and_ignored_fields():
    result = compare({'a': 1, 'notes': 'ignore'}, {'extra': 2}, {'fields': {'notes': {'match': 'ignore'}}})
    assert result['total'] == 1
    assert result['fields'][0]['missing']
    assert result['extra_fields'] == ['extra']


def test_keyed_list_is_aligned():
    expected = [{'id': 'a', 'v': 1}, {'id': 'b', 'v': 2}]
    assert compare(expected, expected[::-1], {'key': 'id'})['right'] == 4
    assert compare(expected, expected[::-1])['right'] == 0


def test_duplicate_keys_are_rejected():
    with pytest.raises(ValueError, match='Duplicate'):
        compare([{'id': 1}, {'id': 1}], [], {'key': 'id'})


def test_no_output_counts_every_expected_field_wrong():
    assert compare({'a': 1, 'nested': {'b': 2}}, MISSING)['total'] == 2
    report = score_documents({'one': {'a': 1}, 'two': {'a': 2}}, {'one': {'a': 1}})
    assert report['score'] == .5
    assert report['passed'] is False


def test_field_minimum_and_empty_set_cannot_pass():
    assert not score_documents({}, {})['passed']
    config = {'pass_mark': .4, 'fields': {'a': {'min': .9}}}
    assert not score_documents({'x': {'a': 1, 'b': 1}}, {'x': {'a': 2, 'b': 1}}, config)['passed']


@pytest.mark.parametrize('mode', ['exact', 'text', 'number', 'date', 'contains'])
def test_expected_null_accepts_only_absent_values(mode):
    config = {'fields': {'v': {'match': mode}}}
    for absent in (None, '', '  '):
        assert compare({'v': None}, {'v': absent}, config)['right'] == 1
    for invented in ('PO-1', 0, '2026-01-01', 'None'):
        assert compare({'v': None}, {'v': invented}, config)['right'] == 0
    assert compare({'v': None}, {}, config)['right'] == 0


def test_failures_name_the_threshold_that_was_missed():
    config = {'pass_mark': .9, 'fields': {'a': {'min': .9}}}
    report = score_documents({'x': {'a': 1, 'b': 1}, 'y': {'a': 1, 'b': 1}}, {'x': {'a': 2, 'b': 1}, 'y': {'a': 1, 'b': 1}}, config)
    assert report['failures'] == ['score 0.7500 below pass mark 0.90', 'a 0.5000 below minimum 0.90']
    assert report['per_field']['a']['min'] == .9 and 'min' not in report['per_field']['b']
    assert score_documents({'x': {'a': 1}}, {'x': {'a': 1}}, config)['failures'] == []


def test_tiers_inherit_rules_and_each_must_pass():
    config = {'pass_mark': .9, 'fields': {'total': {'match': 'number', 'tolerance': .01, 'min': .95}},
              'tiers': {'challenge': {'folder': 'challenge', 'pass_mark': .5, 'fields': {'total': {'min': .5}}}}}
    assert tier_config(config, 'challenge')['fields']['total'] == {'match': 'number', 'tolerance': .01, 'min': .5}
    assert tier_config(config, 'core') is config
    expected = {'core': {'a.pdf': {'total': 1, 'po': None}},
                'challenge': {'b.pdf': {'total': 2, 'po': 'P'}, 'c.pdf': {'total': 3, 'po': None}}}
    actual = {'a.pdf': {'total': '1.00', 'po': None}, 'b.pdf': {'total': 2.004, 'po': 'P'}, 'c.pdf': {'total': 4, 'po': 'X'}}
    report = score_tiers(expected, actual, config)
    assert report['tiers']['core']['passed'] and report['tiers']['challenge']['score'] == .5
    assert report['passed'] is True
    assert report['documents']['c.pdf']['tier'] == 'challenge' and 'documents' not in report['tiers']['core']
    assert (report['right'], report['total']) == (4, 6)
    stricter = {**config, 'tiers': {'challenge': {'folder': 'challenge', 'pass_mark': .6}}}
    report = score_tiers(expected, actual, stricter)
    assert report['passed'] is False and report['tiers']['core']['passed']
    assert report['failures'] == ['challenge: score 0.5000 below pass mark 0.60', 'challenge: total 0.5000 below minimum 0.95']


def test_a_document_cannot_be_scored_in_two_tiers():
    with pytest.raises(ValueError, match='more than one tier'):
        score_tiers({'core': {'a.pdf': {'v': 1}}, 'challenge': {'a.pdf': {'v': 1}}}, {}, {'tiers': {'challenge': {}}})


def test_corrections_include_added_and_removed_fields():
    assert corrections({'total': 12, 'old': 1}, {'total': 13, 'new': 2}) == [
        {'field': 'new', 'original': None, 'corrected': 2, 'removed': False, 'added': True},
        {'field': 'old', 'original': 1, 'corrected': None, 'removed': True, 'added': False},
        {'field': 'total', 'original': 12, 'corrected': 13, 'removed': False, 'added': False},
    ]
