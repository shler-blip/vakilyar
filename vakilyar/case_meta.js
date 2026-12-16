() => {
  if(!document.body) return {ready:false,present:false,loading:true};
  if(!window.angular) return {ready:document.readyState==='complete',present:false,loading:false};
  for(const el of document.querySelectorAll('[ng-controller],[data-ng-controller]')) {
    let scope;try{scope=angular.element(el).scope();}catch{continue;}
    const vm=scope&&scope.viewModel;
    if(!vm || !('theAllCaseList' in vm))continue;
    const title=String(vm.resultCaseTitle||'');
    const section=/خلاصه/.test(title)?'overview':/روند\s*(?:کار|کاری)|گردش/.test(title)?'workflow':/موضوعات|فرعی/.test(title)?'subcases':null;
    // The list controller starts its date request before setting a loading
    // flag. Its callback also resets the filters and starts a default query.
    // Wait for that initialization on list pages before applying our scope.
    const initializingDates=/\/ResultCase\/CaseListForPerson\/?$/i.test(location.pathname)
      &&Object.hasOwn(vm,'dateTime')&&!/^1[34]\d{2}[/-]\d{1,2}[/-]\d{1,2}$/.test(String(vm.dateTime||''));
    return {ready:true,present:true,initializing_dates:initializingDates,
      loading:!!(initializingDates||vm.loading||vm.loadingInfo||vm.loadingBrief||vm.loadingFlow),error:!!vm.errorMessage,
      empty:!!vm.isEmptyBox,data_loaded:Array.isArray(vm.theAllCaseList?.DocumentList),
      page:Number(vm.pageNumber)||1,page_size:Number(vm.pageSize)||10,total:vm.isEmptyBox?0:Number(vm.totalCount)||0,
      page_count:Array.isArray(vm.theCaseListPageList)?vm.theCaseListPageList.length:0,section,
      today:String(vm.dateTime||vm.toDate||''),from_date:String(vm.fromDate||''),to_date:String(vm.toDate||''),
      live:!!vm.liveCase,archived:!!vm.archivedCase,has_case_filter:!!vm.caseNo};
  }
  return {ready:document.readyState==='complete',present:false,loading:false};
}
