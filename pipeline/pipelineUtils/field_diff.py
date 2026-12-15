"""Deterministic, field-level comparisons. This module makes no service calls."""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import unicodedata

from dateutil.parser import parse as parse_date


MISSING = object()


def _canonical(value):
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Cosmos DB keeps numbers as doubles; 1 and 1.0 must give one fingerprint.
        return float(value)
    return value


def content_fingerprint(proposed_output):
    """Short ID of the content a review case offers for approval.

    The argument is the record's proposed_output: None while the case offers the
    model output, which never changes for a case, else the correction on offer.
    The review API and the gate both compute it from that field.
    """
    canonical = json.dumps(_canonical(proposed_output), sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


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
    if expected is None and mode != 'ignore':
        # An expected null means the document does not contain the value: only null
        # or a blank string is right, and any invented value is wrong.
        return actual is None or (isinstance(actual, str) and not actual.strip())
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
    pass_mark = config.get('pass_mark', .9)
    failures = [] if total else ['no expected fields']
    if total and score < pass_mark:
        failures.append(f'score {score:.4f} below pass mark {pass_mark:.2f}')
    for path, values in totals.items():
        minimum = field_rule(path, config).get('min', 0)
        if minimum:
            values['min'] = minimum
        if values['score'] < minimum:
            failures.append(f'{path} {values["score"]:.4f} below minimum {minimum:.2f}')
    return {'right': right, 'total': total, 'score': score, 'passed': not failures, 'pass_mark': pass_mark,
            'failures': failures, 'per_field': dict(totals), 'documents': documents}


def tier_config(config, tier):
    """The core tier uses the top-level rules; another tier inherits them and overrides its own."""
    if tier == 'core':
        return config
    spec = config.get('tiers', {})[tier]
    fields = {path: dict(rule) for path, rule in config.get('fields', {}).items()}
    for path, rule in spec.get('fields', {}).items():
        fields[path] = {**fields.get(path, {}), **rule}
    return {**config, 'pass_mark': spec.get('pass_mark', config.get('pass_mark', .9)), 'fields': fields}


def score_tiers(expected, actual, config=None):
    """Score {tier: {document: answer}} with each tier's thresholds; every tier must pass.

    The top-level score, per_field and documents cover all scored documents and are
    informational; pass or fail comes only from the tiers.
    """
    config = config or {}
    everything = {}
    for documents in expected.values():
        repeated = sorted(set(everything) & set(documents))
        if repeated:
            raise ValueError('Documents appear in more than one tier: ' + ', '.join(repeated))
        everything.update(documents)
    tiers = {name: score_documents(documents, actual, tier_config(config, name)) for name, documents in expected.items()}
    combined = score_documents(everything, actual, config)
    for name, result in tiers.items():
        for document in result['documents']:
            combined['documents'][document]['tier'] = name
    combined['tiers'] = {name: {key: value for key, value in result.items() if key != 'documents'}
                         for name, result in tiers.items()}
    combined['failures'] = [f'{name}: {failure}' for name, result in tiers.items() for failure in result['failures']]
    combined['passed'] = bool(tiers) and not combined['failures']
    del combined['pass_mark']
    return combined


def corrections(original, corrected):
    before, after = flatten(original), flatten(corrected)
    return [{'field': path, 'original': before.get(path), 'corrected': after.get(path),
             'removed': path not in after, 'added': path not in before}
            for path in sorted(set(before) | set(after))
            if path not in before or path not in after or before[path] != after[path]]
