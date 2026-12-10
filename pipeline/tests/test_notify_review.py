from types import SimpleNamespace
import pytest
import requests
from activities.notifyReview import deliver


def test_https_receiver_and_no_redirects():
    captured = {}
    config = SimpleNamespace(get_value=lambda *args: 'https://example.invalid/catch?code=private')
    def post(url, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=202)
    assert deliver({'notification_id': 'id', 'case_id': 'case'}, config, post)['sent']
    assert captured['allow_redirects'] is False and captured['timeout'] == 15
    assert captured['json']['links']['case'].endswith('/api/reviews/case')


def test_transport_error_does_not_expose_secret():
    config = SimpleNamespace(get_value=lambda *args: 'https://example.invalid/catch?code=private')
    def post(*args, **kwargs):
        raise requests.ConnectionError('https://example.invalid/catch?code=private')
    with pytest.raises(RuntimeError) as error:
        deliver({'notification_id': 'id', 'case_id': 'case'}, config, post)
    assert 'private' not in str(error.value)
