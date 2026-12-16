() => {
  const visible = e => !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const normal = text => String(text||'').replace(/[يى]/g,'ی').replace(/ك/g,'ک').replace(/\u200c/g,' ').replace(/\s+/g,' ').trim();
  const known = ['شماره پرونده','کلاسه پرونده','ردیف فرعی','شماره ابلاغیه','شناسه ابلاغیه','تاریخ','شعبه','موضوع','وضعیت','مرجع','خواهان','خوانده','بایگانی','جستجو','بازیابی','اطلاع رسانی','خلاصه پرونده','روند کار','روند کاری','ردیف های فرعی','ابلاغیه های جدید','ابلاغیه های مشاهده شده'];
  const label = text => {
    text=normal(text); return known.filter(item=>text.includes(item));
  };
  const tables=[...document.querySelectorAll('table,[role=grid],[role=table]')].filter(visible).slice(0,20).map(table=>{
    const heads=[...table.querySelectorAll('th,[role=columnheader]')].filter(visible);
    const rows=[...table.querySelectorAll('tr,[role=row]')].filter(visible);
    return {rows:rows.length,headers:heads.map(e=>label(e.innerText)),
      cell_counts:rows.slice(0,3).map(row=>row.querySelectorAll('td,th,[role=cell],[role=gridcell]').length)};
  });
  const repeats=[...document.querySelectorAll('[ng-repeat],[data-ng-repeat]')].filter(visible).slice(0,20).map(e=>{
    const expr=e.getAttribute('ng-repeat')||e.getAttribute('data-ng-repeat')||'';
    const match=expr.match(/^\s*([A-Za-z_$][\w$]*)\s+in\s+([A-Za-z_$][\w.$]*)/);
    return {tag:e.tagName,model:match?`${match[1]} in ${match[2]}`:'unknown',child_count:e.children.length};
  });
  const controls=[...document.querySelectorAll('a,button,[role=tab]')].filter(visible).slice(0,300)
    .map(e=>({tag:e.tagName,labels:label(e.innerText)})).filter(e=>e.labels.length);
  const scripts=[...document.scripts].filter(e=>e.src).flatMap(e=>{
    try {const u=new URL(e.src);return u.protocol==='https:'&&(u.hostname==='adliran.ir'||u.hostname.endsWith('.adliran.ir'))
      &&/^\/(?:Scripts|Bundles|cassette\.axd\/(?:asset|scriptbundle)|Content|assets|js)\//i.test(u.pathname)
      &&/^[A-Za-z0-9_./-]+$/.test(u.pathname)
      &&(/\.js$/i.test(u.pathname)||/^\/cassette\.axd\/(?:asset|scriptbundle)\//i.test(u.pathname))?[u.origin+u.pathname]:[];}catch{return [];}
  }).slice(0,30);
  let caseModel=null;
  if(window.angular)for(const el of document.querySelectorAll('[ng-controller],[data-ng-controller]')){
    let scope;try{scope=angular.element(el).scope();}catch{continue;}
    const vm=scope&&scope.viewModel;if(!vm||!('theAllCaseList' in vm))continue;
    const docs=vm.theAllCaseList?.DocumentList;
    caseModel={loading:!!(vm.loading||vm.loadingInfo),data_loaded:Array.isArray(docs),
      document_count:Array.isArray(docs)?docs.length:0,total:vm.isEmptyBox?0:Number(vm.totalCount)||0,
      page:Number(vm.pageNumber)||1,page_size:Number(vm.pageSize)||10,
      has_error:!!vm.errorMessage,case_info_chars:String(vm.caseInfo||'').length,
      flow_item_count:Array.isArray(vm.caseFlowDescriptionInfo)?vm.caseFlowDescriptionInfo.length:0,
      section:/خلاصه/.test(String(vm.resultCaseTitle||''))?'overview':/روند\s*(?:کار|کاری)|گردش/.test(String(vm.resultCaseTitle||''))?'workflow':/موضوعات|فرعی/.test(String(vm.resultCaseTitle||''))?'subcases':null,
      filters:{live:!!vm.liveCase,archived:!!vm.archivedCase,
        from_date:/^1[34]\d{2}[/-]\d{1,2}[/-]\d{1,2}$/.test(String(vm.fromDate||''))?String(vm.fromDate):null,
        to_date:/^1[34]\d{2}[/-]\d{1,2}[/-]\d{1,2}$/.test(String(vm.toDate||''))?String(vm.toDate):null,
        has_case_filter:!!vm.caseNo},
      known_fields:Array.isArray(docs)&&docs.length?Object.keys(docs[0]).filter(key=>['CaseNo','SubNo','PersonPassword','UnitName','RowNumber','Subject','Status','RegisterDate'].includes(key)):[]};
    break;
  }
  const filterControls=[...document.querySelectorAll('input[ng-model],select[ng-model],input[data-ng-model],select[data-ng-model]')].flatMap(e=>{
    const model=e.getAttribute('ng-model')||e.getAttribute('data-ng-model')||'';
    return /^viewModel\.(?:liveCase|archivedCase|fromDate|toDate|caseNo)$/.test(model)?[{model,type:e.type,visible:visible(e)}]:[];
  });
  return {ready:document.readyState,body_present:!!document.body,tables,repeats,controls,scripts,
    case_model:caseModel,filter_controls:filterControls,
    password_visible:[...document.querySelectorAll('input[type=password]')].some(visible),
    frame_count:document.querySelectorAll('iframe').length,
    input_types:[...document.querySelectorAll('input')].filter(visible).map(e=>e.type).slice(0,30)};
}
