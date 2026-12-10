"""Run the actual page script with a small DOM and controllable HTTP responses."""
from pathlib import Path
import shutil
import subprocess


def test_pending_receipts_and_case_selection_do_not_resubmit_or_cross_cases():
    node = shutil.which('node')
    assert node, 'Node.js is required to exercise the review page script'
    result = subprocess.run([node, str(Path(__file__).with_name('review_page_checks.js'))],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
