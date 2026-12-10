import pytest

from pipelineUtils.field_diff import MISSING, compare, corrections, score_documents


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


def test_corrections_include_added_and_removed_fields():
    assert corrections({'total': 12, 'old': 1}, {'total': 13, 'new': 2}) == [
        {'field': 'new', 'original': None, 'corrected': 2, 'removed': False, 'added': True},
        {'field': 'old', 'original': 1, 'corrected': None, 'removed': True, 'added': False},
        {'field': 'total', 'original': 12, 'corrected': 13, 'removed': False, 'added': False},
    ]
