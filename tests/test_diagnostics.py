import json

import pytest
from playwright.sync_api import Error as PlaywrightError

import vakilyar.auth as auth_module
import vakilyar.browser as browser_module
import vakilyar.sync as sync_module
from vakilyar.auth import AuthAdapter
from vakilyar.browser import BrowserWorker
from vakilyar.diagnostics import safe_error
from vakilyar.progress import Progress
from vakilyar.session import BrowserProblem


class TransitionPage:
    def __init__(self):
        self.waits = []
    def wait_for_timeout(self, value):
        self.waits.append(value)


@pytest.mark.parametrize('method', ['wait_ready', 'after_submit'])
def test_auth_retries_destroyed_context_during_otp_redirect(monkeypatch, method):
    adapter = AuthAdapter()
    page = TransitionPage()
    calls = []
    def stage(page):
        calls.append(True)
        if len(calls) == 1:
            raise PlaywrightError('Execution context was destroyed, most likely because of a navigation')
        return 'connected'
    monkeypatch.setattr(adapter, '_stage', stage)
    monkeypatch.setattr(auth_module, 'first_visible', lambda *args: None)
    if method == 'wait_ready':
        assert adapter.wait_ready(page, Progress()) == 'connected'
    else:
        assert adapter._after_submit(page, 'otp', Progress()) == ('connected', None)
    assert len(calls) == 2


def test_error_diagnostic_never_contains_exception_message_or_local_values():
    try:
        raise PlaywrightError('Execution context was destroyed: https://resultcase.adliran.ir/?casePNo=PRIVATE-SECRET')
    except Exception as exc:
        result = safe_error(exc, 'auto.otp')
    assert result['code'] == 'navigation_in_progress'
    assert 'PRIVATE-SECRET' not in json.dumps(result)
    assert 'casePNo' not in json.dumps(result)


def test_failed_worker_retains_browser_for_read_only_diagnosis(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.closed = False
            self.browser = self
        def is_connected(self):
            return not self.closed
        def inventory(self):
            return [] if self.closed else [{'id': '1', 'host': 'resultcase.adliran.ir', 'official': True}]
        def reset(self):
            self.closed = True
        def diagnostic(self):
            return [{'host': 'resultcase.adliran.ir', 'frames': []}]
    class FakeRunner:
        def __init__(self, *args):
            pass
        def start(self, options):
            raise RuntimeError('PRIVATE-USER-DATA')
        def clear(self):
            pass
    session = FakeSession()
    monkeypatch.setattr(browser_module, 'BrowserSession', lambda **kwargs: session)
    monkeypatch.setattr(sync_module, 'SyncRunner', FakeRunner)
    worker = BrowserWorker()
    try:
        worker.progress.begin({'services': ['cases']})
        with pytest.raises(BrowserProblem):
            worker.submit('auto.start', options={}).result(timeout=3)
        report = worker.submit('browser.diagnostic').result(timeout=3)
        assert not session.closed
        assert report['pages'][0]['host'] == 'resultcase.adliran.ir'
        assert 'PRIVATE-USER-DATA' not in json.dumps(report)
        assert worker.progress.snapshot()['status'] == 'failed'
    finally:
        worker.close()
    assert session.closed
