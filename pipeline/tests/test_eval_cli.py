import pytest
from eval_cli import cleanup_patterns, output_candidates


def test_cli_cleanup_never_selects_other_runs_or_live_prompt():
    run = '20261205T120000-a1b2c3d4'
    import fnmatch
    for container, prefix, pattern in cleanup_patterns(run):
        assert not fnmatch.fnmatchcase('prompts.yaml', pattern)
        assert not fnmatch.fnmatchcase('_eval/20261205T120001-a1b2c3d4/file.pdf', pattern)
        assert not fnmatch.fnmatchcase('invoice-001.pdf', pattern)
        assert pattern.startswith(prefix)
    with pytest.raises(ValueError):
        cleanup_patterns('*')


def test_cli_reads_both_real_output_conventions():
    run = '20261205T120000-a1b2c3d4'
    assert output_candidates(run, 'x.pdf') == [
        f'_eval/{run}/{run}-x.pdf-output.json', f'{run}-x-output.json']
