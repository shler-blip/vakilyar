import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from tests.test_automation import connected, edge, login, OPTIONS
from tests.test_core import TestProtector, sample_records
from vakilyar.app import SyncRequest
from vakilyar.progress import Progress
from vakilyar.storage import Store


@pytest.fixture
def coverage_portal(connected):
    session, runner, progress, store, observed = connected
    queries=[]
    config={'archived_empty':False,'archived_error':False,'initial_unloaded':False,'changing_total':False,'delayed_dates':False}
    def item(index):
        return {'CaseNo':f'1405000000000000{index:02}','SubNo':1,'UnitName':'شعبه ساختگی','PersonPassword':'987654'}
    def route(request):
        path=urlsplit(request.request.url).path
        if path.endswith('/GetCaseListForPerson'):
            query=request.request.post_data_json
            queries.append(query)
            category=query['category']
            if category=='archived' and config['archived_error']:
                request.fulfill(status=500,content_type='application/json',body='{"error":true}')
                return
            items=[item(1),item(2)] if category=='current' else [] if config['archived_empty'] else [item(1),item(3)]
            start=query['page']-1
            total=3 if config['changing_total'] and query['page']==1 else len(items)
            request.fulfill(status=200,content_type='application/json',body=json.dumps({'items':items[start:start+1],'total':total,'empty':not items}))
            return
        vm={'theAllCaseList':{'DocumentList':[item(1)]},'pageNumber':1,'pageSize':1,'totalCount':2,
            'theCaseListPageList':[1,2],'loading':False,'loadingInfo':False,'liveCase':True,'archivedCase':False,
            'fromDate':'1404/09/20','toDate':'1405/09/20','dateTime':'1405/09/20','caseNo':'STALE-CASE-FILTER'}
        if config['initial_unloaded']:
            vm['theAllCaseList']={}
        if config['delayed_dates']:
            vm.update(dateTime='',fromDate='',toDate='')
        html='''<main ng-controller="ResultCaseController"><button id="search" ng-click="actions.getCaseListForPerson(viewModel.pageSize,1)">جستجو</button><div id="cards"></div><div id="pager"></div></main>
          <script>const vm=VM_DATA;
          window.angular={element:el=>({scope:()=>({viewModel:vm,item:vm.theAllCaseList.DocumentList?.[Number(el.dataset.i)||0],$apply:fn=>fn()})})};
          function render(){document.getElementById('cards').innerHTML=(vm.theAllCaseList.DocumentList||[]).map((item,i)=>`<div ng-repeat="item in viewModel.theAllCaseList.DocumentList" data-i="${i}">شماره پرونده ${item.CaseNo} شعبه ساختگی</div>`).join('');
          document.getElementById('pager').innerHTML=vm.pageNumber<vm.totalCount?'<button id="next" ng-click="actions.getNextPage(viewModel.pageSize,viewModel.pageNumber,1)">بعدی</button>':'';
          const next=document.getElementById('next');if(next)next.onclick=()=>query(vm.pageNumber+1);}
          async function query(page){vm.loading=true;vm.errorMessage='';const response=await fetch('/ResultCase/GetCaseListForPerson',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({category:vm.archivedCase?'archived':'current',from:vm.fromDate,to:vm.toDate,caseNo:vm.caseNo,page})});
          if(!response.ok){vm.loading=false;vm.errorMessage='خطای ساختگی';return;}
          const data=await response.json();vm.theAllCaseList.DocumentList=data.items;vm.pageNumber=page;vm.isEmptyBox=data.empty;
          if(!data.empty)vm.totalCount=data.total; // The real portal can retain a stale total on an empty reply.
          vm.loading=false;render();}
          document.getElementById('search').onclick=()=>query(1);render();
          DELAYED_INIT</script>'''.replace('VM_DATA',json.dumps(vm))
        html=html.replace('DELAYED_INIT',"setTimeout(()=>{vm.dateTime='1405/09/20';vm.toDate='1405/09/20';vm.fromDate='1404/09/20';query(1);},300);" if config['delayed_dates'] else '')
        request.fulfill(status=200,content_type='text/html; charset=utf-8',body=html)
    session.context.route(re.compile(r'^https://resultcase\.adliran\.ir/ResultCase/(?:CaseListForPerson|GetCaseListForPerson)(?:\?|$)'),route)
    options={**OPTIONS,'services':['cases'],'include_details':False,'case_categories':['current','archived'],
             'case_from_date':'1300/01/01','case_to_date':None}
    return runner,progress,store,queries,config,options


def test_both_categories_full_range_all_pages_and_overlapping_ids(coverage_portal):
    runner,progress,store,queries,_,options=coverage_portal
    login(runner,progress,options)
    state=progress.snapshot()
    assert state['status']=='completed',state['issues']
    assert [(q['category'],q['page']) for q in queries]==[('current',1),('current',2),('archived',1),('archived',2)]
    assert all(q['from']=='1300/01/01' and q['to']=='1405/09/20' and q['caseNo']=='' for q in queries)
    assert all(row['source_total']==row['received']==2 and row['status']=='complete' for row in state['coverage'])
    records=store.records('cases')
    assert len(records)==3
    assert any(row['case_categories']==['archived','current'] for row in records)
    assert '987654' not in json.dumps(records)


def test_archived_only_does_not_import_current_category(coverage_portal):
    runner,progress,store,queries,_,options=coverage_portal
    login(runner,progress,{**options,'case_categories':['archived']})
    assert progress.snapshot()['status']=='completed'
    assert all(query['category']=='archived' for query in queries)
    assert len(store.records('cases'))==2
    assert all(row['case_categories']==['archived'] for row in store.records('cases'))


def test_filter_form_can_search_before_initial_list_has_loaded(coverage_portal):
    runner,progress,store,queries,config,options=coverage_portal
    config['initial_unloaded']=True
    login(runner,progress,options)
    assert progress.snapshot()['status']=='completed'
    assert len(queries)==4 and len(store.records('cases'))==3


@pytest.mark.parametrize('explicit_end',[False,True])
def test_waits_for_delayed_provider_dates_before_searching_first_scope(coverage_portal,explicit_end):
    runner,progress,store,queries,config,options=coverage_portal
    config['delayed_dates']=True
    if explicit_end:
        options={**options,'case_to_date':'1405/09/20'}
    login(runner,progress,options)
    state=progress.snapshot()
    assert state['status']=='completed',state['issues']
    assert queries[0]['from']=='1404/09/20'  # The portal's own initial query.
    assert [(q['category'],q['page']) for q in queries[1:]]==[('current',1),('current',2),('archived',1),('archived',2)]
    assert all(q['from']=='1300/01/01' and q['to']=='1405/09/20' for q in queries[1:])
    assert len(store.records('cases'))==3


def test_detail_page_does_not_wait_for_list_date_initialization(edge):
    context=edge.new_context()
    context.route('**/*',lambda route:route.fulfill(content_type='text/html',body='''<main ng-controller="ResultCaseController"></main>
      <script>window.angular={element:()=>({scope:()=>({viewModel:{theAllCaseList:{},dateTime:'',loading:false}})})};</script>'''))
    page=context.new_page()
    page.goto('https://resultcase.adliran.ir/ResultCase/CaseListWithPasswordByCaseNo')
    script=(Path(__file__).parents[1]/'vakilyar/case_meta.js').read_text(encoding='utf-8')
    meta=page.evaluate(script)
    assert meta['present'] and not meta['initializing_dates'] and not meta['loading']
    context.close()


def test_changing_provider_total_is_not_claimed_as_complete_coverage(coverage_portal):
    runner,progress,_,_,config,options=coverage_portal
    config['changing_total']=True
    login(runner,progress,options)
    state=progress.snapshot()
    assert state['status']=='partial'
    assert all(row['received']==row['source_total']==2 and row['status']=='partial' for row in state['coverage'])


def test_page_cap_is_incomplete_against_provider_count(coverage_portal):
    runner,progress,store,_,_,options=coverage_portal
    login(runner,progress,{**options,'max_pages':1})
    state=progress.snapshot()
    assert state['status']=='partial' and not state['coverage_complete']
    assert all(row['received']==1 and row['source_total']==2 and row['status']=='partial' for row in state['coverage'])
    assert store.records('cases')


def test_empty_archived_reply_does_not_reuse_current_total(coverage_portal):
    runner,progress,store,_,config,options=coverage_portal
    config['archived_empty']=True
    login(runner,progress,options)
    state=progress.snapshot()
    assert state['status']=='completed',state['issues']
    archived=next(row for row in state['coverage'] if row['category']=='archived')
    assert archived['received']==archived['source_total']==0 and archived['status']=='complete'
    assert len(store.records('cases'))==2


def test_failed_archived_query_preserves_current_and_is_not_empty_success(coverage_portal):
    runner,progress,store,_,config,options=coverage_portal
    config['archived_error']=True
    login(runner,progress,options)
    state=progress.snapshot()
    assert state['status']=='partial'
    assert next(row for row in state['coverage'] if row['category']=='archived')['status']=='failed'
    assert len(store.records('cases'))==2


def test_viewed_only_notice_scope_excludes_unseen_even_when_reading_text(connected):
    _,runner,progress,store,observed=connected
    login(runner,progress,{**OPTIONS,'include_details':False,'include_notice_text':True,'notice_scope':'viewed_only'})
    assert progress.snapshot()['status']=='completed',progress.snapshot()['issues']
    assert observed['notice_views']==1
    assert {record['source_id'] for record in store.records('notifications')}=={'140500000000002'}
    assert {record['source_id'] for record in store.records('notification_text')}=={'140500000000002'}


def test_both_notice_lists_keep_read_status_and_case_number_without_opening_text(connected):
    _, runner, progress, store, observed = connected
    login(runner, progress, {**OPTIONS, "include_details": False,
                            "include_notice_text": False, "notice_scope": "all_lists"})
    assert observed["notice_views"] == 0
    assert progress.snapshot()["percent"] == 100
    for status in ("viewed", "unviewed"):
        page = store.record_page("notifications", notice_status=status)
        assert page["total"] == 1
        assert page["records"][0]["case_number"] == "140500000000000001"
    assert not store.records("notification_text")


def test_scope_validation_defaults_and_persian_dates():
    request=SyncRequest(case_from_date='۱۳۸۰/۱/۱',case_to_date='۱۴۰۵/۹/۲۰')
    assert request.case_categories==['current','archived'] and request.notice_scope=='viewed_only'
    assert request.case_from_date=='1380/01/01' and request.case_to_date=='1405/09/20'
    with pytest.raises(ValidationError):
        SyncRequest(case_from_date='1405/01/01',case_to_date='1404/01/01')
    with pytest.raises(ValidationError):
        SyncRequest(case_to_date='1400/12/30')
    assert SyncRequest(case_to_date='1403/12/30').case_to_date=='1403/12/30'


def test_report_persistence_excludes_credentials_and_clear_removes_history(tmp_path):
    store=Store(tmp_path/'local.db',TestProtector())
    state=Progress();state.begin({'services':['cases']})
    state.coverage('cases:archived',category='archived',status='complete',source_total=0,received=0)
    state.finish();report=state.snapshot();report['password']='PRIVATE-SECRET'
    store.save_sync_report(report)
    saved=store.summary()['sync_reports']
    assert len(saved)==1 and 'PRIVATE-SECRET' not in json.dumps(saved)
    store.clear();assert store.summary()['sync_reports']==[]


def test_category_filter_and_pagination_do_not_hide_older_records(tmp_path):
    store=Store(tmp_path/'local.db',TestProtector())
    record=sample_records()[0]
    rows=[{**record,'key':f'key-{i}','case_categories':[category]} for i,category in enumerate(['current','archived','current'])]
    store.save('cases',rows,'test')
    page=store.record_page('cases',offset=1,limit=1)
    assert page['total']==3 and len(page['records'])==1
    archived=store.record_page('cases','archived',limit=1)
    assert archived['total']==1 and archived['records'][0]['case_categories']==['archived']
