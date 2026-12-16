import json
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def test_entire_ui_login_otp_progress_flow_without_an_external_window():
    static = Path(__file__).parents[1]/'vakilyar/static'
    job = {'id': None, 'status': 'idle', 'phase': 'idle', 'service': None, 'message': 'آماده',
           'percent': None, 'processed': 0, 'total': 0, 'pages': 0, 'saved': 0,
           'added': 0, 'changed': 0, 'unchanged': 0, 'captcha_required': False,
           'captcha_version': 0, 'issues': [], 'services': {}, 'coverage_complete': False}
    calls = []
    submitted = []
    completed_polls = 0

    def route(request):
        nonlocal completed_polls
        path = request.request.url.split('8765')[-1]
        calls.append(path)
        if path in ['/', '/app.js', '/app.css']:
            name = {'/': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css'}[path]
            mime = {'/': 'text/html', '/app.js': 'text/javascript', '/app.css': 'text/css'}[path]
            body = (static/name).read_text(encoding='utf-8').replace('__LOCAL_TOKEN__', 'synthetic-token')
            request.fulfill(status=200, content_type=mime+'; charset=utf-8', body=body)
            return
        if path == '/api/state':
            data = {'browser': {'running': False, 'pages': [], 'headless': True},
                    'storage': {'counts': {}, 'runs': []}, 'job': job}
        elif path.startswith('/api/records'):
            data = {'records': []}
        elif path == '/api/appointment/locations':
            data = {'provinces': []}
        elif path == '/api/appointment/references':
            data = {'cases': [], 'notifications': []}
        elif path == '/api/sync/start':
            job.update(id='synthetic', status='awaiting_credentials', service='cases')
            data = job
        elif path == '/api/auth/credentials':
            body = request.request.post_data_json
            submitted.append(body)
            job.update(status='awaiting_otp', message='رمز پیامکی را وارد کنید', captcha_version=1)
            data = {'accepted': True}
        elif path == '/api/auth/otp':
            submitted.append(request.request.post_data_json)
            job.update(status='syncing', percent=50, processed=1, total=2)
            data = {'accepted': True}
        elif path == '/api/job':
            if job['status'] == 'syncing':
                completed_polls += 1
                if completed_polls >= 2:
                    job.update(status='completed', percent=100, processed=2, coverage_complete=True)
            data = job
        else:
            raise AssertionError('Unexpected request path: '+path)
        request.fulfill(status=200, content_type='application/json', body=json.dumps(data))

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel='msedge', headless=True)
        context = browser.new_context()
        context.route('**/*', route)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.goto('http://127.0.0.1:8765/')
        expect(page.locator('#message')).to_contain_text('برنامه آماده است')
        page.locator('#start').click()
        expect(page.locator('#credentials-form')).to_be_visible()
        page.locator('#national-id').fill('0012345678')
        page.locator('#password').fill('SYNTHETIC-PRIVATE-PASSWORD')
        page.locator('#credentials-form button').click()
        expect(page.locator('#otp-form')).to_be_visible()
        expect(page.locator('#password')).to_have_value('')
        page.locator('#otp').fill('123456')
        page.locator('#otp-form button[type="submit"]').click()
        expect(page.locator('#progress')).to_have_attribute('value', '100', timeout=8000)
        expect(page.locator('#progress-percent')).to_have_text('۱۰۰٪')
        expect(page.locator('#otp')).to_have_value('')
        expect(page.locator('#progress-label')).to_contain_text('پایان دریافت')
        assert len(context.pages) == 1
        assert len(submitted) == 2 and submitted[0]['national_id'] == '0012345678'
        assert not errors
        assert all(path.startswith(('/', '?')) for path in calls)
        browser.close()
