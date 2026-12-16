({category,fromDate,toDate}) => {
  if(!['current','archived'].includes(category)||!/^1[34]\d{2}\/\d{2}\/\d{2}$/.test(fromDate)||!/^1[34]\d{2}\/\d{2}\/\d{2}$/.test(toDate))return false;
  if(!window.angular)return false;
  for(const el of document.querySelectorAll('[ng-controller],[data-ng-controller]')){
    let scope;try{scope=angular.element(el).scope();}catch{continue;}
    const vm=scope&&scope.viewModel;if(!vm||!('theAllCaseList' in vm))continue;
    const apply=()=>{vm.liveCase=category==='current';vm.archivedCase=category==='archived';
      vm.fromDate=fromDate;vm.toDate=toDate;vm.caseNo='';vm.pageNumber=1;};
    if(typeof scope.$apply==='function'&&!scope.$$phase)scope.$apply(apply);else apply();
    return vm.liveCase===(category==='current')&&vm.archivedCase===(category==='archived')
      &&vm.fromDate===fromDate&&vm.toDate===toDate&&!vm.caseNo;
  }
  return false;
}
