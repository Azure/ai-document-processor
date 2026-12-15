import pytest
from pipelineUtils.review_rules import evaluate


@pytest.mark.parametrize('op,value,expected', [
    ('>', '1,200.50', 1000), ('>=', 1000, 1000), ('<', 5, 10), ('<=', 10, 10),
    ('==', 'Contoso', 'Contoso'), ('!=', 'Contoso', 'Fabrikam'),
    ('in', 'Contoso', ['Contoso', 'Fabrikam']), ('not_in', 'Other', ['Contoso']),
    ('contains', 'invoice pending', 'pending'), ('missing', None, None)])
def test_each_operator_matches(op, value, expected):
    result = evaluate({'field': value}, {'when_any': [{'field': 'field', 'op': op, 'value': expected}]})
    assert result['needs_review']
    assert result['reasons'][0]['reason'] == 'rule'


@pytest.mark.parametrize('op,value,expected', [
    ('>', 5, 10), ('>=', 5, 10), ('<', 10, 5), ('<=', 10, 5), ('==', 'a', 'b'),
    ('!=', 'a', 'a'), ('in', 'a', ['b']), ('not_in', 'a', ['a']),
    ('contains', ['a'], 'b'), ('missing', 'present', None)])
def test_each_operator_can_decline(op, value, expected):
    assert not evaluate({'x': value}, {'when_any': [{'field': 'x', 'op': op, 'value': expected}]})['needs_review']


def test_nested_fields_and_any_list_item():
    rules = {'when_any': [{'field': 'invoice.total', 'op': '>', 'value': 1000, 'approver_role': 'Review.Finance'}]}
    result = evaluate([{'invoice': {'total': 2}}, {'invoice': {'total': 1200}}], rules)
    assert result['needs_review']
    assert result['reasons'][0]['approver_role'] == 'Review.Finance'
    assert result['reasons'][0]['value'] == 1200


@pytest.mark.parametrize('value', ['not a number', None, True, 'NaN', 'Infinity'])
def test_bad_numbers_require_a_person(value):
    result = evaluate({'total': value}, {'when_any': [{'field': 'total', 'op': '>', 'value': 1000}]})
    assert result['needs_review']
    assert result['reasons'][0]['reason'] == 'unreadable_rule_value'


def test_missing_fields_are_not_auto_released():
    assert evaluate({}, {'when_any': [{'field': 'total', 'op': '>', 'value': 1000}]})['needs_review']
    assert evaluate({}, {'when_any': [{'field': 'purchase_order', 'op': 'missing'}]})['needs_review']


@pytest.mark.parametrize('value', ['not json', '{', 'NaN', 'null', '42', '[1,2]'])
def test_invalid_output_requires_review_even_in_never_mode(value):
    assert evaluate(value, {'mode': 'never'})['reasons'][0]['reason'] == 'invalid_json'


@pytest.mark.parametrize('rules', [None, {'when_any': None}, {'mode': 'unknown'}, {'when_any': [{'field': 'x', 'op': 'execute'}]}])
def test_invalid_rules_fail_toward_a_person(rules):
    assert evaluate({'x': 1}, rules)['needs_review']


def test_modes_and_unmatched_rules():
    assert evaluate({'total': 1}, {'mode': 'always'})['needs_review']
    assert not evaluate({'total': 1}, {'mode': 'never'})['needs_review']
    assert not evaluate({'total': 1}, {'when_any': [{'field': 'total', 'op': '>', 'value': 1000}]})['needs_review']
def test_audit_sample_extremes_and_replay_stability():
    from pipelineUtils.review_rules import evaluate, sampled
    output = {'total': 5}
    assert evaluate(output, {'mode': 'rules', 'when_any': [], 'sample_percent': 100}, 'case')['reasons'] == [{'reason': 'audit_sample'}]
    assert evaluate(output, {'mode': 'rules', 'when_any': [], 'sample_percent': 0}, 'case')['reasons'] == []
    choices = [sampled(str(i), 10) for i in range(100)]
    assert any(choices) and not all(choices)
    assert choices == [sampled(str(i), 10) for i in range(100)]
    assert evaluate(output, {'sample_percent': 'invalid'})['reasons'] == [{'reason': 'invalid_audit_sample'}]
