from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from vakilyar.extract import parse_tables, parse_detail

SCRIPT = (Path(__file__).parents[1]/'vakilyar/extract_page.js').read_text(encoding='utf-8')


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as driver:
        # Installed Edge is also the first choice in the interactive prototype.
        instance = driver.chromium.launch(channel='msedge', headless=True)
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context()
    page = context.new_page()
    yield page
    context.close()


def test_table_capture_never_reads_inputs_or_hidden_values(page):
    page.set_content('''<table><tr><th>شماره پرونده</th><th>عنوان</th></tr>
      <tr><td>۱۴۰۵۰۰۰۰۰۰۰۰۰۰۰۰۰</td><td>پرونده ساختگی
      <input value="DO-NOT-READ"><span hidden>HIDDEN-SECRET</span></td></tr></table>''')
    result = page.evaluate(SCRIPT, {'includeDetails': False})
    assert result['lines'] == []
    assert 'DO-NOT-READ' not in str(result)
    assert 'HIDDEN-SECRET' not in str(result)
    records, _ = parse_tables(result['tables'], 'cases')
    assert len(records) == 1
    assert records[0]['fields']['عنوان'] == 'پرونده ساختگی'


def test_visible_login_blocks_capture(page):
    page.set_content('<input type="password" value="NOT-TO-BE-READ"><table><tr><th>شماره پرونده</th></tr><tr><td>14050000000000000</td></tr></table>')
    result = page.evaluate(SCRIPT, {'includeDetails': True})
    assert result == {'login': True, 'tables': [], 'lines': [], 'limited': False}


def test_accessible_grid_capture(page):
    page.set_content('''<div role="grid"><div role="row"><span role="columnheader">شماره ابلاغیه</span>
      <span role="columnheader">موضوع</span></div><div role="row"><span role="gridcell">140500000000001</span>
      <span role="gridcell">ابلاغ ساختگی</span></div></div>''')
    result = page.evaluate(SCRIPT, {'includeDetails': False})
    assert len(parse_tables(result['tables'], 'notifications')[0]) == 1


def test_detail_reads_only_selected_visible_content(page):
    page.set_content('''<main><h1>خلاصه پرونده</h1><p>شماره پرونده: 14050000000000000</p>
      <p>شعبه نمونه</p><p>جلسه در تاریخ ۱۴۰۵/۰۹/۲۰</p>
      <input value="DONT-READ-FORM"><section hidden>HIDDEN-DETAIL</section></main>''')
    result = page.evaluate(SCRIPT, {'includeDetails': True})
    records = parse_detail(result, 'overview', 'https://resultcase.adliran.ir/ResultCase/View')
    assert len(records) == 1
    assert records[0]['dates'][0]['value'] == '1405/09/20'
    assert 'DONT-READ-FORM' not in str(result)
    assert 'HIDDEN-DETAIL' not in str(result)


def test_capture_reports_bounded_page_coverage(page):
    rows = ''.join(f'<tr><td>{14050000000000000 + i}</td></tr>' for i in range(505))
    page.set_content('<table><tr><th>شماره پرونده</th></tr>'+rows+'</table>')
    result = page.evaluate(SCRIPT, {'includeDetails': False})
    assert result['limited']
    assert len(result['tables'][0]['rows']) == 500


def test_structure_diagnostic_does_not_capture_case_or_login_data(page):
    page.route('**/*', lambda route: route.fulfill(status=200, body=''))
    page.set_content('''<table><tr><th>شماره پرونده</th><th>PRIVATE-NAME</th></tr><tr><td>PRIVATE-CASE-NUMBER</td><td>PRIVATE-PARTY</td></tr></table>
      <input type="password" value="PRIVATE-PASSWORD"><div ng-repeat="item in viewModel.caseList">PRIVATE-BODY</div>
      <script src="https://resultcase.adliran.ir/Scripts/CaseList.js?token=PRIVATE-TOKEN"></script>''')
    script = (Path(__file__).parents[1]/'vakilyar/inspect_structure.js').read_text(encoding='utf-8')
    result = page.evaluate(script)
    import json
    assert 'PRIVATE-' not in json.dumps(result)
    assert result['tables'][0]['rows'] == 2
    assert result['scripts'] == ['https://resultcase.adliran.ir/Scripts/CaseList.js']


def test_actual_resultcase_cards_extract_visible_data_and_keep_password_internal(page):
    html = '''<main ng-controller="ResultCaseController"><div ng-repeat="item in viewModel.theAllCaseList.DocumentList">
      <p>شماره پرونده 140500000000000001</p><p>شعبه نمونه</p><span>PRIVATE-CASE-PASSWORD</span></div></main>
      <script>const vm={theAllCaseList:{DocumentList:[{CaseNo:'140500000000000001',SubNo:1,UnitName:'شعبه نمونه',PersonPassword:'PRIVATE-CASE-PASSWORD'}]},pageNumber:1,pageSize:10,totalCount:1,theCaseListPageList:[1],loading:false};
      window.angular={element:()=>({scope:()=>({viewModel:vm,item:vm.theAllCaseList.DocumentList[0]})})};</script>'''
    page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html))
    page.goto('https://resultcase.adliran.ir/ResultCase/CaseListForPerson')
    data = page.evaluate(SCRIPT, {'includeDetails': False})
    records, _ = parse_tables(data['tables'], 'cases')
    import json
    assert len(records) == 1 and records[0]['source_id'] == '140500000000000001'
    assert 'PRIVATE-CASE-PASSWORD' not in json.dumps(records)
    assert len(data['caseTargets']) == 1
    assert 'casePNo=PRIVATE-CASE-PASSWORD' in data['caseTargets'][0]
    meta_script = (Path(__file__).parents[1]/'vakilyar/case_meta.js').read_text(encoding='utf-8')
    meta = page.evaluate(meta_script)
    assert meta['data_loaded'] and meta['total'] == 1 and not meta['loading']


def test_real_resultcase_read_actions_wait_for_loaded_section_content(page):
    html = '''<main ng-controller="ResultCaseController">
      <div id="brief" ng-click="actions.getCaseBriefDescription()">خلاصه پرونده</div>
      <div id="flow" ng-click="actions.getCaseFlowDescription()">روند کار پرونده</div>
      <div id="subs" ng-click="actions.getCaseAllSubNOInfo()">ردیف های فرعی</div><p id="content"></p></main>
      <script>const vm={theAllCaseList:{},loading:false,loadingInfo:false,resultCaseTitle:''};
      window.angular={element:()=>({scope:()=>({viewModel:vm})})};
      for(const [id,title] of [['brief','خلاصه پرونده'],['flow','روند کار پرونده'],['subs','تمام موضوعات پرونده']])document.getElementById(id).onclick=()=>{
        vm.loading=true;document.getElementById('content').textContent='LOADING-TEXT';
        setTimeout(()=>{vm.resultCaseTitle=title;document.getElementById('content').textContent=title+' اطلاعات پرونده آماده شد';vm.loading=false;},250);};</script>'''
    page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html))
    page.goto('https://resultcase.adliran.ir/ResultCase/CaseListWithPasswordByCaseNo?caseNo=140500000000000001&subNo=1&casePNo=PRIVATE-SECRET')
    from vakilyar.session import BrowserSession
    from vakilyar.sync import SyncRunner
    from vakilyar.progress import Progress
    session = BrowserSession()
    runner = SyncRunner(session, None, Progress())
    for section in ('overview', 'workflow', 'subcases'):
        assert runner._select_section(page, section)
        result = session.read(page, section)
        assert len(result['records']) == 1
        assert 'اطلاعات پرونده آماده شد' in result['records'][0]['fields']['متن قابل مشاهده']
        assert 'LOADING-TEXT' not in result['records'][0]['fields']['متن قابل مشاهده']


def test_retry_reuses_authenticated_case_page_without_reopening_login(page):
    calls = []
    def serve(route):
        calls.append(route.request.url)
        route.fulfill(status=200, content_type='text/html', body='<body>case list</body>')
    page.route('**/*', serve)
    page.goto('https://resultcase.adliran.ir/ResultCase/CaseListForPerson?page=2')
    from vakilyar.session import BrowserSession
    session = BrowserSession()
    session.context = page.context
    session.browser = page.context.browser
    result = session.open('cases')
    assert result is page and len(page.context.pages) == 1
    assert len(calls) == 2
    assert calls[-1] == 'https://resultcase.adliran.ir/ResultCase/CaseListForPerson'
