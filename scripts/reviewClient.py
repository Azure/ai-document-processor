"""Shared bounded review HTTP client. Credentials remain in environment variables."""
import json
import os
import shutil
import subprocess
import time
from urllib.parse import urlencode, urlsplit
import requests


def verify_cli(tenant, subscription):
    command = [shutil.which('az') or 'az', 'account', 'show',
               '--query', '{tenant:tenantId,id:id}', '--only-show-errors', '-o', 'json']
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError('Azure identity check failed: ' + result.stderr.strip())
    if json.loads(result.stdout) != {'tenant': tenant, 'id': subscription}:
        raise ValueError('CLI identity does not match the explicit tenant/subscription')


class ReviewClient:
    def __init__(self, url, timeout_seconds=300, session=None, key=None, token=None):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('An HTTPS review API URL without credentials, query or fragment is required')
        if not 0 < timeout_seconds <= 3600:
            raise ValueError('Timeout must be between 0 and 3600 seconds')
        self.url = url.rstrip('/')
        self.session = session or requests.Session()
        key = key if key is not None else os.getenv('FUNCTION_KEY')
        token = token if token is not None else os.getenv('REVIEW_ACCESS_TOKEN')
        if bool(key) == bool(token):
            raise ValueError('Set exactly one of FUNCTION_KEY or REVIEW_ACCESS_TOKEN')
        self.headers = {'x-functions-key': key} if key else {'Authorization': 'Bearer ' + token}
        self.deadline = time.monotonic() + timeout_seconds

    def request(self, method, path, body=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Review command deadline elapsed')
        if path.startswith(('/', 'http:','https:')):
            raise ValueError('Only relative API routes are accepted')
        return self.session.request(method, self.url + '/' + path, json=body, headers=self.headers,
                                    timeout=min(30, remaining), allow_redirects=False)

    def get(self, path):
        response = self.request('GET', path)
        if response.status_code != 200:
            raise RuntimeError('Review read returned HTTP ' + str(response.status_code))
        return response.json()

    def wait_for_command(self, identifier, command_id):
        if not command_id:
            raise ValueError('A command ID is required for confirmation')
        while True:
            record = self.get('reviews/' + identifier)
            if any(item.get('command_id') == command_id for item in record.get('history', [])):
                return record
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Command confirmation pending; read the case using the command ID, do not resend')
            time.sleep(min(1, remaining))

    def records(self, status):
        cursor, seen = None, set()
        while True:
            params = {'status': status, 'limit': 100}
            if cursor:
                params['cursor'] = cursor
            page = self.get('reviews?' + urlencode(params))
            yield from page['items']
            cursor = page.get('next_cursor')
            if not cursor:
                break
            if cursor in seen:
                raise RuntimeError('Server repeated a continuation cursor')
            seen.add(cursor)


def open_cases(client):
    records = {}
    for status in ('processing', 'awaiting_review', 'needs_attention'):
        for item in client.records(status):
            records[item['id']] = {key: item.get(key) for key in ('id', 'status', 'document_name', 'updated')}
    return {'count': len(records), 'items': list(records.values())}
