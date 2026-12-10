"""Deterministic, field-level comparisons. This module makes no service calls."""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import re
import unicodedata

from dateutil.parser import parse as parse_date


MISSING = object()


def field_rule(path, config):
    fields = config.get('fields', {})
    generic = re.sub(r'\[[^\]]+\]', '[]', path)
    return fields.get(path, fields.get(generic, fields.get(path.rsplit('.', 1)[-1], {})))


def flatten(value, config=None, path=''):
    config = config or {}
    rule = field_rule(path, config)
    if rule.get('match') in ('set', 'ignore'):
        return {path: value}
    if isinstance(value, dict) and value:
        return {p: v for key, item in value.items()
                for p, v in flatten(item, config, f'{path}.{key}' if path else key).items()}
    if isinstance(value, list) and value:
        key = config.get('key')
        result = {}
        for index, item in enumerate(value):
            label = str(index)
            if key and isinstance(item, dict) and key in item:
                label = f'{key}={json.dumps(item[key], ensure_ascii=False)}'
            prefix = f'{path}[{label}]'
            if any(p == prefix or p.startswith(prefix + '.') for p in result):
                raise ValueError(f'Duplicate list key at {prefix}')
            result.update(flatten(item, config, prefix))
        return result
    return {path or '$': value}


def number(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('Not a number')
    parsed = Decimal(str(value).strip().replace(',', '').replace('$', '').replace('€', '').replace('£', ''))
    if not parsed.is_finite():
        raise ValueError('Number must be finite')
    return parsed


def normalized_text(value):
    return ' '.join(''.join(' ' if unicodedata.category(c).startswith('P') else c
                           for c in str(value).casefold()).split())


def matches(expected, actual, rule, default='exact'):
    if actual is MISSING:
        return False
    mode = rule.get('match', default)
    try:
        if mode == 'exact':
            if isinstance(expected, str) and isinstance(actual, str):
                return expected.strip() == actual.strip()
            return type(expected) is type(actual) and expected == actual
        if mode == 'text':
            return normalized_text(expected) == normalized_text(actual)
        if mode == 'number':
            return abs(number(expected) - number(actual)) <= Decimal(str(rule.get('tolerance', 0)))
        if mode == 'date':
            def calendar_day(value):
                if isinstance(value, datetime):
                    return value.date()
                if isinstance(value, date):
                    return value
                return parse_date(str(value)).date()
            return calendar_day(expected) == calendar_day(actual)
        if mode == 'contains':
            return str(expected) in str(actual)
        if mode == 'set':
            return isinstance(expected, list) and isinstance(actual, list) and {
                json.dumps(v, sort_keys=True) for v in expected
            } == {json.dumps(v, sort_keys=True) for v in actual}
        if mode == 'ignore':
            return True
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        return False
    raise ValueError(f'Unknown match type: {mode}')


def compare(expected, actual, config=None):
    config = config or {}
    wanted = flatten(expected, config)
    observed = {} if actual is MISSING else flatten(actual, config)
    fields = []
    for path, value in wanted.items():
        rule = field_rule(path, config)
        if rule.get('match', config.get('default_match', 'exact')) == 'ignore':
            continue
        found = observed.get(path, MISSING)
        fields.append({'field': path, 'expected': value,
                       'actual': None if found is MISSING else found,
                       'missing': found is MISSING,
                       'right': matches(value, found, rule, config.get('default_match', 'exact'))})
    return {'fields': fields, 'extra_fields': sorted(set(observed) - set(wanted)),
            'right': sum(f['right'] for f in fields), 'total': len(fields)}


def score_documents(expected, actual, config=None):
    config = config or {}
    documents = {name: compare(output, actual.get(name, MISSING), config) for name, output in expected.items()}
    totals = defaultdict(lambda: {'right': 0, 'total': 0})
    for result in documents.values():
        for field in result['fields']:
            path = re.sub(r'\[[^\]]+\]', '[]', field['field'])
            totals[path]['total'] += 1
            totals[path]['right'] += int(field['right'])
    for values in totals.values():
        values['score'] = values['right'] / values['total']
    right = sum(d['right'] for d in documents.values())
    total = sum(d['total'] for d in documents.values())
    score = right / total if total else 0
    passed = bool(total) and score >= config.get('pass_mark', .9)
    for path, values in totals.items():
        passed = passed and values['score'] >= field_rule(path, config).get('min', 0)
    return {'right': right, 'total': total, 'score': score, 'passed': passed,
            'per_field': dict(totals), 'documents': documents}


def corrections(original, corrected):
    before, after = flatten(original), flatten(corrected)
    return [{'field': path, 'original': before.get(path), 'corrected': after.get(path),
             'removed': path not in after, 'added': path not in before}
            for path in sorted(set(before) | set(after))
            if path not in before or path not in after or before[path] != after[path]]
