({includeDetails = false} = {}) => {
  // Read visible text nodes only: never read form values, cookies or storage.
  const visible = el => !!el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
  const auth = [...document.querySelectorAll('input[type="password"], input[autocomplete="one-time-code"], input[name*="otp" i], input[name*="verification" i]')].some(visible);
  if (auth) return {login: true, tables: [], lines: [], limited: false};
  const text = el => {
    const chunks = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const parent = node.parentElement;
      if (!parent || !visible(parent) || parent.closest('input, textarea, select, button, script, style, [hidden], [aria-hidden="true"]')) continue;
      chunks.push(node.textContent);
    }
    return chunks.join(' ').replace(/\s+/g, ' ').trim().slice(0, 4000);
  };
  const tables = [];
  let limited = false;
  let rowCount = 0;
  const append = (headers, rows) => {
    if (!headers.length || !rows.length) return;
    if (rows.length + rowCount > 500 || tables.length >= 20) limited = true;
    if (tables.length >= 20 || rowCount >= 500) return;
    const selected = rows.slice(0, 500 - rowCount);
    rowCount += selected.length;
    tables.push({headers, rows: selected});
  };
  for (const table of document.querySelectorAll('table')) {
    if (!visible(table)) continue;
    const rows = [...table.querySelectorAll('tr')].filter(r => r.closest('table') === table && visible(r));
    const headerRow = rows.find(r => r.querySelector('th')) || rows.find(r => /header/i.test(r.className)) || rows[0];
    if (!headerRow) continue;
    const cells = r => [...r.children].filter(c => /^(TD|TH)$/.test(c.tagName) && visible(c)).map(text);
    const headers = cells(headerRow);
    append(headers, rows.filter(r => r !== headerRow && !r.querySelector('th')).map(cells));
  }
  for (const grid of document.querySelectorAll('[role="grid"], [role="table"], .ag-root, .dx-datagrid, .k-grid')) {
    if (!visible(grid)) continue;
    const headers = [...grid.querySelectorAll('[role="columnheader"]')].filter(visible).map(text);
    const rows = [...grid.querySelectorAll('[role="row"]')].filter(visible)
      .filter(r => !r.querySelector('[role="columnheader"]'))
      .map(r => [...r.querySelectorAll('[role="gridcell"], [role="cell"]')].filter(visible).map(text));
    append(headers, rows);
  }
  // The observed ResultCase list renders cards, not a table. Only read items
  // actually represented by visible repeated elements. The case password is
  // used solely to reproduce the portal's own read-only detail URL in memory.
  const caseTargets = [];
  if (location.hostname === 'resultcase.adliran.ir' && window.angular) {
    const cards=[...document.querySelectorAll('[ng-repeat*="theAllCaseList.DocumentList"],[data-ng-repeat*="theAllCaseList.DocumentList"]')].filter(visible);
    const rows=[];
    for(const card of cards.slice(0,500)) {
      let scope;try{scope=angular.element(card).scope();}catch{continue;}
      const expression=card.getAttribute('ng-repeat')||card.getAttribute('data-ng-repeat')||'';
      const name=expression.match(/^\s*([A-Za-z_$][\w$]*)\s+in\s+/)?.[1];
      const item=name&&scope?.[name];
      if(!item)continue;
      const number=String(item.CaseNo??'');
      if(!/^\d{6,22}$/.test(number))continue;
      const sub=String(item.SubNo??'');
      const password=String(item.PersonPassword??'');
      let description=text(card);
      if(password)description=description.split(password).join('[حذف مقدار محرمانه]');
      description=description.replace(/(?:کد\s*ملی|شماره\s*ملی|تلفن|موبایل|رمز\s*پرونده)\s*[:：]?\s*\S+/g,'[حذف اطلاعات ورود]');
      const row = description.match(/(?:ردیف\s*پرونده|شماره\s*ردیف)\s*[:：]?\s*([0-9۰-۹٠-٩]+)/u)?.[1] ??
        (/ردیف\s*پرونده/.test(description) ? String(item.RowNumber ?? '') : '');
      const archive = description.match(/شماره\s*بایگانی(?:\s*شعبه)?\s*[:：]?\s*([0-9۰-۹٠-٩/\-]+)/u)?.[1] ?? '';
      rows.push([number,row,sub,archive,String(item.UnitName??''),description]);
      if(password) {
        const url=new URL('/ResultCase/CaseListWithPasswordByCaseNo',location.origin);
        url.searchParams.set('caseNo',number);url.searchParams.set('subNo',sub);url.searchParams.set('casePNo',password);
        caseTargets.push(url.href);
      }
    }
    append(['شماره پرونده','ردیف پرونده','ردیف فرعی','شماره بایگانی','شعبه','اطلاعات فهرست'],rows);
    if(cards.length>500)limited=true;
  }
  if (!includeDetails) return {login: false, tables, lines: [], limited, caseTargets};
  // Details are read only after the user explicitly requests that section.
  // Preserve text blocks without reading any input value or link URL.
  const root = document.querySelector('main, [role="main"], #mainContent, .body-content, #content') || document.body;
  const copy = root.cloneNode(true);
  const originals = [...root.querySelectorAll('*')];
  const clones = [...copy.querySelectorAll('*')];
  originals.forEach((el, i) => {
    if (!visible(el) || el.matches('input, textarea, select, button, script, style, nav, header, footer, [hidden], [aria-hidden="true"]')) clones[i].remove();
  });
  copy.querySelectorAll('p, div, tr, li, dt, dd, h1, h2, h3, section, br').forEach(el => { el.append(document.createTextNode('\n')); });
  const raw = copy.textContent || '';
  if (raw.length > 80000) limited = true;
  const lines = raw.slice(0, 80000).split('\n').map(t => t.replace(/\s+/g, ' ').trim()).filter(Boolean);
  return {login: false, tables, lines, limited, caseTargets};
}
