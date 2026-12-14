"""Bash hook wrappers must run where only python3 is installed."""
import os
from pathlib import Path
import shutil
import subprocess
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts'
WRAPPERS = ['checkIngestion.sh', 'postprovision.sh', 'postDeploy.sh', 'checkOpenReviews.sh', 'setupReviewAuth.sh']


@pytest.mark.parametrize('wrapper', WRAPPERS)
def test_wrapper_prefers_python3_when_python_is_absent(wrapper, tmp_path):
    bash, dirname = shutil.which('bash'), shutil.which('dirname')
    if not bash or not dirname or os.name == 'nt':
        pytest.skip('requires a POSIX bash')
    fake = tmp_path / 'python3'
    fake.write_text('#!/bin/sh\necho "python3 ran $1"\n', encoding='utf-8')
    fake.chmod(0o755)
    env = {'PATH': f'{tmp_path}{os.pathsep}{Path(dirname).parent}{os.pathsep}{Path(bash).parent}'}
    if shutil.which('python', path=env['PATH']):
        pytest.skip('python is on the system path')
    result = subprocess.run([bash, str(SCRIPTS / wrapper), 'preprovision'], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith('python3 ran ') and result.stdout.strip().endswith('.py')


@pytest.mark.parametrize('wrapper', WRAPPERS)
def test_wrapper_does_not_default_to_bare_python(wrapper):
    text = (SCRIPTS / wrapper).read_text(encoding='utf-8')
    assert '${PYTHON:-python}' not in text
    assert 'command -v python3 || command -v python' in text
