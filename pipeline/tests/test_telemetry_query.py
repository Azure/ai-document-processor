from pathlib import Path
import re

import pytest


@pytest.mark.parametrize('category,message,unexpected_payload', [
    ('Host.Triggers.DurableTask', 'Input: (Redacted 447 characters). State: Started.', False),
    ('Host.Triggers.DurableTask', 'Output: (Redacted 189 characters). State: Completed.', False),
    ('Host.Triggers.DurableTask', 'Output: {"synthetic": true}. State: Completed.', True),
    ('Host.Triggers.DurableTask', 'Input: (Redacted 12 characters). State: Started. Output: synthetic', True),
    ('Host.Triggers.DurableTask', 'Output: (Redacted 12 characters) synthetic. State: Completed.', True),
    ('Host.Triggers.DurableTask', 'Output: (Redacted unknown characters). State: Completed.', True),
    ('Function.callAoai.User', 'Output: (Redacted 12 characters). State: Completed.', True),
])
def test_payload_query_ignores_only_exact_framework_redaction(category, message, unexpected_payload):
    guide = (Path(__file__).resolve().parents[2] / 'docs/TelemetryMonitoringInfo.md').read_text()
    pattern = re.search(r'replace_regex\(message, @"([^"]+)", "State:"\)', guide).group(1)
    # Exercise the documented regex with synthetic records, not Azure log writes.
    payload_message = re.sub(pattern, 'State:', message) if category == 'Host.Triggers.DurableTask' else message
    assert bool(re.search(r'input:|output:', payload_message, re.IGNORECASE)) == unexpected_payload
