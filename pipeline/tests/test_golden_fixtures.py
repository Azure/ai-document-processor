"""The committed golden files are exactly what the repository's generators produce."""
import json
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest
import yaml

import evalGolden
import makeChallengeInvoices
from makeChallengeInvoices import content
import makeHardInvoices
import makeSampleInvoices


GOLDEN = Path(__file__).resolve().parents[2] / 'data' / 'golden'
CONFIG = yaml.safe_load((GOLDEN / 'eval.yaml').read_text(encoding='utf-8'))['eval']


def same_files(fresh, committed, pattern):
    names = sorted(p.name for p in fresh.glob(pattern))
    assert names == sorted(p.name for p in committed.glob(pattern))
    return [name for name in names if content(fresh / name) != content(committed / name)]


def test_challenge_files_match_the_generator():
    assert makeChallengeInvoices.check(GOLDEN / 'challenge') == []


def test_core_files_match_their_generators(tmp_path):
    for index in range(1, 26):
        makeSampleInvoices.make_invoice(tmp_path, index)
    makeHardInvoices.create(tmp_path)
    assert same_files(tmp_path, GOLDEN, '*.pdf') == []
    assert same_files(tmp_path, GOLDEN, '*.json') == []


def test_challenge_generator_refuses_to_replace_frozen_files(tmp_path):
    (tmp_path / 'ch-01-prev-balance.expected.json').write_text('{}')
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


def test_tiers_load_with_unique_names_and_inventories():
    assert evalGolden.select_tiers(CONFIG) == ['core', 'challenge']
    assert evalGolden.select_tiers(CONFIG, 'challenge, core') == ['core', 'challenge']
    assert evalGolden.select_tiers(CONFIG, 'core') == ['core']
    for wrong in ('hard', ',', 'core,unknown'):
        with pytest.raises(ValueError, match='Unknown evaluation tiers'):
            evalGolden.select_tiers(CONFIG, wrong)
    golden, skipped = evalGolden.golden_documents(GOLDEN, CONFIG, ['core', 'challenge'])
    assert skipped == [] and len(golden['core']) == 37 and len(golden['challenge']) == 29
    described = evalGolden.describe_golden(GOLDEN, CONFIG, ['core', 'challenge'])
    assert 'eval.yaml' in described['golden_sha256'] and 'challenge/cases.json' in described['golden_sha256']
    assert len(described['hard_cases']) == 12 and len(described['tier_cases']['challenge']) == 29
    only_core = evalGolden.describe_golden(GOLDEN, CONFIG, ['core'])
    assert not any(name.startswith('challenge/') for name in only_core['golden_sha256'])


def test_report_names_the_tier_and_field_that_regressed(capsys):
    golden = {'core': {'a.pdf': (None, {'total': 1})}, 'challenge': {'b.pdf': (None, {'total': 2, 'currency': 'EUR'})}}
    config = {'pass_mark': .9, 'fields': {'total': {'match': 'number'}},
              'tiers': {'challenge': {'folder': 'challenge', 'pass_mark': .4, 'fields': {'currency': {'min': .9}}}}}
    scores = evalGolden.score_golden(golden, {'a.pdf': {'total': 1}, 'b.pdf': {'total': 2, 'currency': '€'}}, config)
    evalGolden.print_scores(scores)
    out = capsys.readouterr().out
    assert '[core] 1/1 (1.0000), pass mark 0.90: passed' in out
    assert '[challenge] b.pdf: wrong fields: currency' in out
    assert '[challenge] currency: 0/1 (0.0000, min 0.90)' in out
    assert 'Overall: 0.6667; core 1.0000 passed; challenge 0.5000 FAILED; passed=False' in out
    assert 'Regressed: challenge: currency 0.0000 below minimum 0.90' in out
    earlier = {'per_field': {'total': {'right': 1, 'total': 1, 'score': 1.0}}}
    comparison = evalGolden.compare_reports(scores, earlier)
    assert list(comparison['tier_comparison']) == ['core']
    assert comparison['comparison']['currency']['extra_wrong'] == 1


def test_deploy_hook_passes_the_selected_tiers(monkeypatch):
    import deployHooks
    seen = []
    monkeypatch.setattr(evalGolden, 'run_eval', lambda args: seen.append(args) or 0)
    values = {'AZURE_TENANT_ID': 't', 'AZURE_SUBSCRIPTION_ID': 's', 'AZURE_STORAGE_ACCOUNT': 'a', 'EVAL_ON_DEPLOY': 'true'}
    command = SimpleNamespace(deadline=float('inf'))
    for tiers, expected in (('core', 'core'), ('', None)):
        monkeypatch.delenv('EVAL_TIERS', raising=False)
        assert deployHooks.evaluate_deployment(command, {**values, 'EVAL_TIERS': tiers}, 'group', 'app') == 0
        assert seen[-1].tiers == expected
