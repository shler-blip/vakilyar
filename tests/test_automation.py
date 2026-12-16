from concurrent.futures import Future
import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from vakilyar.app import create_app
from vakilyar.auth import AuthAdapter
from vakilyar.progress import Progress, OperationConflict, Cancelled
from vakilyar.session import BrowserSession
from vakilyar.storage import Store
from vakilyar.sync import SyncRunner, case_identity
from tests.test_core import TestProtector


OPTIONS = {'services': ['cases', 'notifications'], 'include_details': True,
           'include_notice_text': False, 'max_pages': 100, 'max_cases': 300}


def test_progress_is_truthful_and_never_leaks_credentials():
    progress = Progress()
    progress.begin(OPTIONS)
    assert progress.snapshot()['percent'] is None
    progress.units(2, 10)
    assert progress.snapshot()['percent'] == 20
    progress.issue('cases', 'test limitation')
    progress.finish()
    assert progress.snapshot()['status'] == 'partial'
    assert progress.snapshot()['percent'] == 20
    assert not progress.snapshot()['coverage_complete']
    assert not any(key in progress.snapshot() for key in ('password', 'otp', 'national_id'))


def test_progress_rejects_overlapping_starts_and_duplicate_submit():
    progress = Progress()
    progress.begin(OPTIONS)
    with pytest.raises(OperationConflict):
        progress.begin(OPTIONS)
    progress.challenge('credentials', service='cases')
    progress.reserve_submission('credentials')
    with pytest.raises(OperationConflict):
        progress.reserve_submission('credentials')
    progress.challenge('otp', service='cases')
    progress.reserve_submission('otp')  # A different stage may be submitted immediately.
    progress.request_cancel()
    with pytest.raises(Cancelled):
        progress.check()


def test_case_target_identity_ignores_case_password():
    url = 'https://resultcase.adliran.ir/ResultCase/CaseListWithPasswordByCaseNo?caseNo=140500000000000001&subNo=1&casePNo=987654'
    assert case_identity(url) == ('140500000000000001', '1')
    assert case_identity(url.replace('resultcase.adliran.ir', 'evil.example')) is None


class FakeAutoBrowser:
    def __init__(self):
        self.progress = Progress()
        self.calls = []

    def background(self, action, **kwargs):
        self.calls.append((action, kwargs))

    def snapshot(self):
        return {'running': True, 'pages': [], 'headless': True}

    def close(self):
        pass


@pytest.fixture
def auto_api(tmp_path):
    browser = FakeAutoBrowser()
    store = Store(tmp_path/'test.db', TestProtector())
    app = create_app(store=store, browser=browser)
    with TestClient(app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000)) as client:
        token = re.search(r'name="local-token" content="([^"]+)"', client.get('/').text).group(1)
        headers = {'X-Local-Token': token, 'Origin': 'http://127.0.0.1:8765'}
        yield client, headers, browser


def test_async_api_accepts_login_and_otp_only_in_the_right_stage(auto_api):
    client, headers, browser = auto_api
    assert client.post('/api/sync/start', headers=headers, json=OPTIONS).status_code == 202
    assert client.post('/api/sync/start', headers=headers, json=OPTIONS).status_code == 409
    body = {'national_id': '۰۰۱۲۳۴۵۶۷۸', 'password': 'PRIVATE-TEST-PASSWORD'}
    assert client.post('/api/auth/credentials', headers=headers, json=body).status_code == 409
    browser.progress.challenge('credentials', service='cases')
    response = client.post('/api/auth/credentials', headers=headers, json=body)
    assert response.status_code == 202
    assert browser.calls[-1][1]['national_id'] == '0012345678'
    assert 'PRIVATE-TEST-PASSWORD' not in response.text
    browser.progress.challenge('otp', service='cases')
    assert client.post('/api/auth/otp', headers=headers, json={'otp': '۱۲۳۴۵۶'}).status_code == 202
    state = client.get('/api/job', headers=headers).text
    assert 'PRIVATE-TEST-PASSWORD' not in state and '0012345678' not in state and '123456' not in state


def test_captcha_requires_token_and_returns_no_cache(auto_api):
    client, headers, browser = auto_api
    browser.progress.challenge('credentials', service='cases', image=b'fake-png')
    assert client.get('/api/auth/captcha').status_code == 403
    response = client.get('/api/auth/captcha', headers=headers)
    assert response.content == b'fake-png'
    assert response.headers['cache-control'] == 'no-store'
    assert client.post('/api/sync/cancel', headers=headers, json={}).status_code == 202
    assert client.get('/api/auth/captcha', headers=headers).status_code == 204


def test_bad_credentials_request_never_reflects_submitted_values(auto_api):
    client, headers, _ = auto_api
    response = client.post('/api/auth/credentials', headers=headers, json={'national_id': 'INVALID-PRIVATE', 'password': 'PRIVATE'})
    assert response.status_code == 422
    assert 'INVALID-PRIVATE' not in response.text and 'PRIVATE' not in response.text


def test_cancel_blocks_new_start_until_worker_finishes_and_is_idempotent(auto_api):
    client, headers, browser = auto_api
    client.post('/api/sync/start', headers=headers, json=OPTIONS)
    browser.progress.finish('completed')
    assert client.post('/api/sync/cancel', headers=headers, json={}).status_code == 202
    assert client.post('/api/sync/cancel', headers=headers, json={}).status_code == 202
    assert sum(action == 'auto.cancel' for action, _ in browser.calls) == 1
    assert client.post('/api/sync/start', headers=headers, json=OPTIONS).status_code == 409
    browser.progress.finish('cancelled')
    assert client.post('/api/sync/start', headers=headers, json=OPTIONS).status_code == 202


@pytest.fixture(scope='module')
def edge():
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel='msedge', headless=True)
        yield browser
        browser.close()


@pytest.fixture
def connected(edge, tmp_path):
    context = edge.new_context()
    session = BrowserSession()
    session.browser = edge
    session.context = context
    observed = {'notice_views': 0, 'list_pages': set(), 'detail_pages': set(), 'sms_requests': 0}

    def route(request):
        url = urlsplit(request.request.url)
        query = parse_qs(url.query)
        if url.path in {'/Login/CheckPersonLogin', '/Login/SendOtpPasswordForPerson'}:
            observed['sms_requests'] += 1
            request.fulfill(status=200, content_type='application/json', body=json.dumps({'result': 'رمز موقت ارسال شد', 'token': 'synthetic-token'}))
            return
        if url.hostname == 'iehraz.adliran.ir':
            html = '''<input id="personNationalCode"><input id="personUserPassword" type="password">
              <input id="radio-box-smsotp" type="radio"><button ng-click="actions.checkPersonLogin()" id="login">مرحله بعد</button>
              <script>document.getElementById('login').onclick=async()=>{const r=await fetch('/Login/CheckPersonLogin',{method:'POST'});const data=await r.json();authVm.loginStep=2;authVm.successMessage=data.result;
              document.body.innerHTML=`<input id="otpPassowrd" type="password"><button ng-click="actions.checkPersonOtpLogin()" id="verify">ورود</button><span ng-click="actions.sendOtpPasswordForPerson()" id="resend">ارسال مجدد</span><div id="error"></div>`;
              document.getElementById('resend').onclick=async()=>{authVm.isSendingOtpPassword=true;const r=await fetch('/Login/SendOtpPasswordForPerson',{method:'POST'});const data=await r.json();authVm.successMessage=data.result;authVm.isSendingOtpPassword=false;};
              document.getElementById('verify').onclick=()=>{if(document.getElementById('otpPassowrd').value==='123456')location.href='https://resultcase.adliran.ir/ResultCase/CaseListForPerson';
              else document.getElementById('error').innerHTML='<div class="alert-danger">PRIVATE-UPSTREAM-ERROR</div>';};};</script>'''
            html += '''<script>document.body.setAttribute('ng-controller','Synthetic');
              window.authVm={loginStep:1,loadingInfo:false,loading:false,otpType:1,successMessage:''};
              window.angular={element:()=>({scope:()=>({viewModel:authVm})})};</script>'''
        elif url.hostname == 'resultcase.adliran.ir' and 'CaseListForPerson' in url.path:
            page = int(query.get('page', ['1'])[0])
            observed['list_pages'].add(page)
            case = f'14050000000000000{page}'
            nextlink = '<a rel="next" href="?page=2">بعدی</a>' if page == 1 else ''
            html = f'''<main><table><tr><th>شماره پرونده</th><th>ردیف فرعی</th><th>عملیات</th></tr><tr><td>{case}</td><td>1</td>
              <td><a href="https://resultcase.adliran.ir/ResultCase/CaseListWithPasswordByCaseNo?caseNo={case}&subNo=1&casePNo=987654">مشاهده پرونده</a></td></tr></table>{nextlink}</main>'''
        elif url.hostname == 'resultcase.adliran.ir':
            case = query['caseNo'][0]
            subcase = query.get('subNo', ['1'])[0]
            observed['detail_pages'].add((case, subcase))
            extra = f'<a href="?caseNo={case}&subNo=2&casePNo=987654">ردیف فرعی 2</a>' if case.endswith('1') and subcase == '1' else ''
            html = f'''<button role="tab" aria-selected="true" id="overview">خلاصه پرونده</button>
              <button role="tab" id="workflow">روند کار پرونده</button><button role="tab" id="subcases">ردیف های فرعی</button>
              <main><h2 id="title">خلاصه پرونده</h2><p>شماره پرونده: {case}</p><p id="text">شعبه نمونه؛ جلسه ۱۴۰۵/۰۹/۲۰</p><div id="extra"></div></main>
              <script>for(const id of ['overview','workflow','subcases'])document.getElementById(id).onclick=()=>{{for(const b of document.querySelectorAll('[role=tab]'))b.setAttribute('aria-selected',String(b.id===id)); document.getElementById('title').textContent=document.getElementById(id).textContent; document.getElementById('text').textContent='پرونده بخش '+id;document.getElementById('extra').innerHTML=id==='subcases'?{json.dumps(extra)}:'';}};</script>'''
        elif 'ViewNotice' in url.path:
            observed['notice_views'] += 1
            html = '<main><h1>ابلاغیه ساختگی</h1><p>موضوع اخطاریه دادگاه؛ جلسه ۱۴۰۵/۰۹/۲۰</p></main>'
        else:
            html = '''<button id="new">ابلاغیه های جدید</button><button id="old">ابلاغیه های مشاهده شده</button><main id="list"></main>
              <script>for(const id of ['new','old'])document.getElementById(id).onclick=()=>{const n=id==='new'?'140500000000001':'140500000000002';document.getElementById('list').innerHTML='<table><tr><th>شماره پرونده</th><th>شماره ابلاغیه</th><th>عملیات</th></tr><tr><td>140500000000000001</td><td>'+n+'</td><td><a href="https://eblagh1.adliran.ir/ViewNotice?id='+n+'">مشاهده ابلاغیه</a></td></tr></table>';};</script>'''
        request.fulfill(status=200, content_type='text/html; charset=utf-8', body=html)

    context.route('**/*', route)
    store = Store(tmp_path/'synthetic.db', TestProtector())
    progress = Progress()
    runner = SyncRunner(session, store, progress)
    yield session, runner, progress, store, observed
    context.close()


def login(runner, progress, options):
    progress.begin(options)
    runner.start(options)
    assert progress.snapshot()['status'] == 'awaiting_credentials'
    progress.reserve_submission('credentials')
    runner.credentials('0012345678', 'SYNTHETIC-PASSWORD', '')
    assert progress.snapshot()['status'] == 'awaiting_otp'
    progress.reserve_submission('otp')
    runner.otp('123456', '')


def test_full_background_flow_with_pagination_tabs_and_subcases(connected):
    session, runner, progress, store, observed = connected
    login(runner, progress, dict(OPTIONS))
    state = progress.snapshot()
    assert state['status'] == 'completed', state['issues']
    assert state['percent'] == 100
    assert state['processed'] == state['total'] == 11
    assert observed['list_pages'] == {1, 2}
    assert len(observed['detail_pages']) == 3
    assert len(store.records('cases')) == 2
    assert len(store.records('overview')) == 3
    assert len(store.records('workflow')) == 3
    assert len(store.records('subcases')) == 3
    assert len(store.records('notifications')) == 2
    assert observed['notice_views'] == 0  # No read receipt without explicit opt-in.
    assert '987654' not in json.dumps(store.records())


def test_notice_text_is_opt_in_and_bound_to_notification_id(connected):
    _, runner, progress, store, observed = connected
    options = {**OPTIONS, 'include_details': False, 'include_notice_text': True}
    login(runner, progress, options)
    assert progress.snapshot()['status'] == 'completed', progress.snapshot()['issues']
    assert observed['notice_views'] == 2
    assert {r['source_id'] for r in store.records('notification_text')} == {'140500000000001', '140500000000002'}
    assert progress.snapshot()['processed'] == progress.snapshot()['total'] == 4


def test_wrong_otp_keeps_challenge_without_reflecting_upstream_error(connected):
    _, runner, progress, store, _ = connected
    progress.begin(OPTIONS)
    runner.start(OPTIONS)
    runner.credentials('0012345678', 'SYNTHETIC-PASSWORD', '')
    runner.otp('000000', '')
    assert progress.snapshot()['status'] == 'awaiting_otp'
    assert 'PRIVATE-UPSTREAM-ERROR' not in json.dumps(progress.snapshot())
    assert not store.records()


def test_cancellation_prevents_any_followup_request_or_write(connected):
    _, runner, progress, store, observed = connected
    progress.begin(OPTIONS)
    runner.start(OPTIONS)
    progress.request_cancel()
    with pytest.raises(Cancelled):
        runner.credentials('0012345678', 'SYNTHETIC-PASSWORD', '')
    assert not store.records() and not observed['list_pages']


def test_page_limit_is_partial_and_preserves_saved_data(connected):
    _, runner, progress, store, _ = connected
    options = {**OPTIONS, 'max_pages': 1, 'include_details': False, 'services': ['cases']}
    login(runner, progress, options)
    assert progress.snapshot()['status'] == 'partial'
    assert len(store.records('cases')) == 1
    assert not progress.snapshot()['coverage_complete']


def test_second_sync_updates_without_duplicate_records(connected):
    _, runner, progress, store, _ = connected
    options = {**OPTIONS, 'include_details': False}
    login(runner, progress, options)
    initial = len(store.records())
    login(runner, progress, options)
    assert progress.snapshot()['status'] == 'completed'
    assert len(store.records()) == initial == 4
    assert progress.snapshot()['added'] == 0
    assert progress.snapshot()['unchanged'] == 4


def test_captcha_is_shown_without_sending_credentials_or_reading_form_values(edge):
    context = edge.new_context()
    html = '''<input id="personNationalCode"><input id="personUserPassword" type="password">
      <img id="captchaImage" width="120" height="40" src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j4hoAAAAASUVORK5CYII=">
      <input id="captcha"><button ng-click="actions.checkPersonLogin()">مرحله بعد</button>
      <script>document.body.setAttribute('ng-controller','Synthetic');window.authVm={loginStep:1,loadingInfo:false,loading:false,otpType:1};window.angular={element:()=>({scope:()=>({viewModel:authVm})})};</script>'''
    context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page = context.new_page()
    page.goto('https://iehraz.adliran.ir/Login/Authenticate')
    adapter = AuthAdapter()
    assert adapter.image(page).startswith(b'\x89PNG')
    stage, message = adapter.credentials(page, '0012345678', 'PRIVATE-SYNTHETIC', '', Progress())
    assert stage == 'credentials' and message
    assert page.locator('#personNationalCode').input_value() == ''
    assert page.locator('#personUserPassword').input_value() == ''
    context.close()


def test_waits_for_login_configuration_and_ignores_uncompiled_otp_form(edge):
    context = edge.new_context()
    html = '''<input id="personNationalCode"><input id="personUserPassword" type="password"><input id="otpPassowrd" type="password">
      <script>document.body.setAttribute('ng-controller','Synthetic');window.authVm={loginStep:1,loadingInfo:true,loading:false,otpType:0};window.angular={element:()=>({scope:()=>({viewModel:authVm})})};</script>'''
    context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page = context.new_page()
    page.goto('https://iehraz.adliran.ir/Login/Authenticate')
    adapter = AuthAdapter()
    assert adapter.stage(page) == 'loading'
    page.evaluate('() => {authVm.loadingInfo=false;authVm.otpType=1;}')
    assert adapter.stage(page) == 'credentials'  # Visible OTP alone is insufficient.
    assert adapter.delivery(page)[0] == 'unknown'
    page.evaluate('() => {authVm.loginStep=2;authVm.isShowAlert=true;authVm.successMessage="رمز موقت قبلی معتبر است";}')
    assert adapter.stage(page) == 'otp'
    assert adapter.delivery(page)[0] == 'existing'
    assert adapter.evidence(page)['provider_alert'] is True
    context.close()


def test_resend_is_explicit_observed_and_rate_limited(connected):
    _, runner, progress, store, observed = connected
    progress.begin(OPTIONS)
    runner.start(OPTIONS)
    runner.credentials('0012345678', 'SYNTHETIC-PASSWORD', '')
    assert observed['sms_requests'] == 1
    assert progress.snapshot()['otp_delivery'] == 'reported_sent'
    assert progress.snapshot()['otp_evidence']['request_http_status'] == 200
    with pytest.raises(OperationConflict):
        progress.reserve_resend()
    assert observed['sms_requests'] == 1
    progress.resend_deadline = 0
    progress.reserve_resend()
    runner.resend()
    assert observed['sms_requests'] == 2
    assert progress.snapshot()['status'] == 'awaiting_otp'
    assert progress.snapshot()['resend_after_seconds'] > 0
    assert not store.records()


def test_resend_api_requires_active_sms_stage_and_enforces_interval(auto_api):
    client, headers, browser = auto_api
    assert client.post('/api/auth/resend', headers=headers, json={}).status_code == 409
    browser.progress.challenge('otp', service='cases')
    browser.progress.otp_info('unknown', 'test', {'sms_mode': True})
    browser.progress.note_otp_request()
    assert client.post('/api/auth/resend', headers=headers, json={}).status_code == 409
    browser.progress.resend_deadline = 0
    assert client.post('/api/auth/resend', headers=headers, json={}).status_code == 202
    assert browser.calls[-1][0] == 'auto.resend'
    assert client.post('/api/auth/resend', headers=headers, json={}).status_code == 409


def test_resultcase_card_list_real_action_pagination_and_detail_targets(connected):
    session, runner, progress, store, observed = connected
    def cards(route):
        query = parse_qs(urlsplit(route.request.url).query)
        page_no = int(query.get('page', ['1'])[0])
        number = f'14050000000000000{page_no}'
        observed['list_pages'].add(page_no)
        item = {'CaseNo': number, 'SubNo': 1, 'UnitName': 'شعبه نمونه', 'PersonPassword': '987654'}
        vm = {'theAllCaseList': {'DocumentList': [item]}, 'pageNumber': page_no, 'pageSize': 1,
              'totalCount': 2, 'theCaseListPageList': [1, 2], 'loading': False, 'loadingInfo': False}
        next_html = '<button ng-click="actions.getNextPage(viewModel.pageSize,viewModel.pageNumber,1)" onclick="location.href=\'?page=2\'">بعدی</button>' if page_no == 1 else ''
        html = f'''<main ng-controller="ResultCaseController"><div ng-repeat="item in viewModel.theAllCaseList.DocumentList"><span>شماره پرونده {number}</span><span>شعبه نمونه</span></div>{next_html}</main>
          <script>const vm={json.dumps(vm)};window.angular={{element:()=>({{scope:()=>({{viewModel:vm,item:vm.theAllCaseList.DocumentList[0]}})}})}};</script>'''
        route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html)
    session.context.route(re.compile(r'^https://resultcase\.adliran\.ir/ResultCase/CaseListForPerson(?:\?|$)'), cards)
    options = {**OPTIONS, 'services': ['cases']}
    login(runner, progress, options)
    assert progress.snapshot()['status'] == 'completed', progress.snapshot()['issues']
    assert observed['list_pages'] == {1, 2}
    assert len(store.records('cases')) == 2
    assert len(store.records('overview')) == 3
    assert '987654' not in json.dumps(store.records())
