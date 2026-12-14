"""The committed golden files are exactly what the repository's generators produce."""
import json
from pathlib import Path

import fitz
import pytest

import makeChallengeInvoices
import makeHardInvoices
import makeSampleInvoices


GOLDEN = Path(__file__).resolve().parents[2] / 'data' / 'golden'


def same_files(fresh, committed, pattern):
    names = sorted(p.name for p in fresh.glob(pattern))
    assert names == sorted(p.name for p in committed.glob(pattern))
    return [name for name in names if (fresh / name).read_bytes() != (committed / name).read_bytes()]


def test_challenge_files_match_the_generator(tmp_path):
    makeChallengeInvoices.create(tmp_path)
    assert same_files(tmp_path, GOLDEN / 'challenge', '*') == []
    assert makeChallengeInvoices.check(GOLDEN / 'challenge') == []


def test_core_files_match_their_generators(tmp_path):
    for index in range(1, 26):
        makeSampleInvoices.make_invoice(tmp_path, index)
    makeHardInvoices.create(tmp_path)
    assert same_files(tmp_path, GOLDEN, '*.pdf') == []
    assert same_files(tmp_path, GOLDEN, '*.json') == []


def test_challenge_generator_refuses_to_replace_frozen_files(tmp_path):
    makeChallengeInvoices.create(tmp_path)
    with pytest.raises(FileExistsError):
        makeChallengeInvoices.create(tmp_path)


def test_every_challenge_case_is_described_and_answered():
    folder = GOLDEN / 'challenge'
    cases = json.loads((folder / 'cases.json').read_text(encoding='utf-8'))
    assert [case['document'] for case in cases] == sorted(p.name for p in folder.glob('*.pdf'))
    assert 20 <= len(cases) <= 30
    for case in cases:
        assert case['reason'] and case['wrong_answer'] and case['focus']
        answer = json.loads((folder / case['document']).with_suffix('.expected.json').read_text(encoding='utf-8'))
        assert tuple(answer) == makeChallengeInvoices.FIELDS
        assert answer['marker'].startswith('ZEBRA-CH-')
        document = fitz.open(folder / case['document'])
        assert not any(document.metadata[key] for key in ('author', 'creator', 'producer', 'title', 'subject'))
        if case['kind'].startswith('scan'):
            assert not ''.join(page.get_text() for page in document).strip()
        else:
            assert answer['marker'] in ''.join(page.get_text() for page in document)
    assert sum(p.stat().st_size for p in folder.iterdir()) < 400_000

