'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="local-token"]').content;
const terminal = new Set(['idle', 'completed', 'partial', 'failed', 'cancelled']);
const labels = {cases: 'پرونده‌ها', notifications: 'فهرست ابلاغیه‌ها', overview: 'خلاصه پرونده', workflow: 'روند کار', subcases: 'ردیف‌های فرعی', notification_text: 'متن ابلاغ', connection: 'اتصال'};
const states = {idle: 'آماده', preparing: 'آماده‌سازی', awaiting_credentials: 'ورود به حساب', awaiting_otp: 'رمز موقت', requesting_otp: 'درخواست ارسال مجدد', verifying: 'بررسی ورود', discovering: 'شناسایی صفحات', syncing: 'دریافت اطلاعات', completed: 'پایان دریافت', partial: 'پایان با محدودیت', failed: 'ناموفق', cancelling: 'در حال توقف', cancelled: 'متوقف‌شده'};
const serviceStates = {pending: 'در انتظار', discovering: 'در حال شناسایی', list_complete: 'فهرست شناسایی‌شده دریافت شد', partial: 'دریافت ناقص', failed: 'ناموفق', cancelled: 'متوقف‌شده'};
const number = value => Number(value || 0).toLocaleString('fa-IR');
const categoryLabels = {current:'جاری',archived:'مختومه',unknown:'نامشخص'};
const coverageStates = {pending:'در انتظار',running:'در حال دریافت',complete:'تطبیق کامل',partial:'ناقص',failed:'ناموفق',cancelled:'متوقف‌شده'};
const timestamp = value => value ? new Date(value).toLocaleString('fa-IR', {timeZone: 'Asia/Tehran'}) : '—';
let lastStatus = null;
let lastJob = null;
let captchaVersion = null;
let captchaUrl = null;
let busy = false;
let recordsOffset = 0;
const recordsLimit = 200;

function message(text, error = false) { $('message').textContent = text; $('message').dataset.error = String(error); }
async function request(path, body, binary = false) {
  const response = await fetch(path, {method: body === undefined ? 'GET' : 'POST',
    headers: {'X-Local-Token': token, ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
    ...(body === undefined ? {} : {body: JSON.stringify(body)}), cache: 'no-store'});
  if (!response.ok) { const error = await response.json(); throw new Error(error.message || 'درخواست انجام نشد.'); }
  if (binary) return response.status === 204 ? null : response.blob();
  return response.json();
}
async function act(fn) {
  if (busy) return;
  busy = true;
  try { await fn(); }
  catch (error) { message(error.message || 'ارتباط با برنامه برقرار نشد.', true); }
  finally { busy = false; }
}
function table(headers, rows) {
  const el = document.createElement('table');
  const header = el.createTHead().insertRow();
  for (const text of headers) { const cell = document.createElement('th'); cell.textContent = text; header.append(cell); }
  for (const values of rows) {
    const row = (el.tBodies[0] || el.createTBody()).insertRow();
    for (const value of values) { const cell = row.insertCell(); if (value instanceof Node) cell.append(value); else cell.textContent = String(value ?? '—'); }
  }
  return el;
}
function recordTable(records) {
  if (!records.length) { $('records').textContent = 'هنوز داده‌ای برای نمایش وجود ندارد.'; return; }
  $('records').replaceChildren(table(['نوع', 'دسته در منبع', 'شماره در منبع', 'ردیف فرعی', 'اطلاعات', 'تاریخ‌های یافت‌شده', 'آخرین دریافت'], records.map(record => {
    const details = document.createElement('details'); const summary = document.createElement('summary'); summary.textContent = 'نمایش اطلاعات'; details.append(summary);
    const list = document.createElement('dl');
    for (const [key, value] of Object.entries(record.fields)) { const dt = document.createElement('dt'); dt.textContent = key; const dd = document.createElement('dd'); dd.textContent = value; list.append(dt, dd); }
    details.append(list);
    return [labels[record.kind],record.kind==='cases'?(record.case_categories||['unknown']).map(key=>categoryLabels[key]).join('، '):'—', record.source_id, record.subcase || '—', details,
      (record.dates || []).map(d => `${d.label}: ${d.value} (بررسی شود)`).join('؛ ') || '—', timestamp(record.last_seen)];
  })));
}
async function loadRecords() {
  const kind = $('filter').value;
  const params = new URLSearchParams({offset:String(recordsOffset),limit:String(recordsLimit)});
  if(kind)params.set('kind',kind);
  if($('category-filter').value)params.set('category',$('category-filter').value);
  const result = await request('/api/records?' + params.toString());
  recordTable(result.records);
  const total=result.total??result.records.length;
  $('records-page').textContent=`نمایش ${number(total?recordsOffset+1:0)} تا ${number(Math.min(recordsOffset+result.records.length,total))} از ${number(total)}`;
  $('records-prev').disabled=recordsOffset===0;
  $('records-next').disabled=recordsOffset+recordsLimit>=total;
}
async function loadSummary() {
  const state = await request('/api/state');
  $('counts').textContent = Object.entries(state.storage.counts).map(([kind, count]) => `${labels[kind] || kind}: ${number(count)}`).join('؛ ') || 'هنوز داده‌ای ذخیره نشده است.';
  $('runs').replaceChildren(table(['بخش', 'زمان دریافت', 'جدید', 'تغییریافته', 'بدون تغییر'], state.storage.runs.map(run => [labels[run.kind], timestamp(run.captured_at), number(run.added), number(run.changed), number(run.unchanged)])));
  const reports=state.storage.sync_reports||[];
  $('sync-reports').replaceChildren(table(['زمان پایان','وضعیت','پوشش دسته‌ها','جدید / تغییریافته / بدون تغییر'],reports.map(report=>[
    timestamp(report.finished_at),states[report.status]||report.status,
    (report.coverage||[]).map(scope=>`${categoryLabels[scope.category]||scope.category}: ${number(scope.received)} از ${scope.source_total===null?'نامشخص':number(scope.source_total)} (${coverageStates[scope.status]||scope.status})`).join('؛ ')||'گزارش دسته‌بندی ندارد',
    `${number(report.added)} / ${number(report.changed)} / ${number(report.unchanged)}`])));
}
async function render(job) {
  const active = !terminal.has(job.status);
  if (active && Object.keys(job.services || {}).length) {
    $('source-cases').checked = Object.hasOwn(job.services, 'cases');
    $('source-notices').checked = Object.hasOwn(job.services, 'notifications');
  }
  $('scope').disabled = active;
  $('case-scope').disabled = active || !$('source-cases').checked;
  $('notice-scope').disabled = active;
  if(active&&job.requested_scope?.case_categories){
    $('case-current').checked=job.requested_scope.case_categories.includes('current');
    $('case-archived').checked=job.requested_scope.case_categories.includes('archived');
    $('case-from').value=job.requested_scope.case_from_date||'1300/01/01';
    $('case-to').value=job.requested_scope.case_to_date||'';
    $('notice-scope').value=job.requested_scope.notice_scope||'viewed_only';
  }
  $('start').disabled = active;
  $('start').textContent = job.status === 'idle' ? 'اتصال و دریافت اطلاعات' : 'شروع به‌روزرسانی جدید';
  $('cancel').disabled = job.status === 'idle' || job.status === 'cancelled' || job.status === 'cancelling';
  $('clear').disabled = active;
  $('credentials-form').hidden = job.status !== 'awaiting_credentials';
  $('otp-form').hidden = job.status !== 'awaiting_otp';
  $('otp-delivery').textContent = job.otp_delivery_message || 'ارسال یا تحویل پیامک هنوز تأیید نشده است.';
  const remaining = job.resend_after_seconds || 0;
  $('resend-otp').disabled = job.status !== 'awaiting_otp' || remaining > 0 || !job.otp_evidence?.sms_mode;
  $('resend-otp').textContent = remaining ? `ارسال مجدد پس از ${number(remaining)} ثانیه` : 'ارسال مجدد رمز موقت';
  $('job-message').textContent = `${states[job.status] || job.status}${job.service ? ` — ${labels[job.service] || job.service}` : ''}: ${job.message}`;
  $('job-counts').textContent = `صفحات دریافت‌شده: ${number(job.pages)}؛ کارهای پردازش‌شده: ${number(job.processed)} از ${number(job.total)}؛ ذخیرهٔ جدید: ${number(job.added)}؛ تغییریافته: ${number(job.changed)}؛ بدون تغییر: ${number(job.unchanged)}.`;
  if (job.percent === null) {
    if (active) $('progress').removeAttribute('value'); else $('progress').value = 0;
    $('progress-label').textContent = active ? `${states[job.status]}؛ تعداد کل هنوز مشخص نیست.` : states[job.status];
  } else {
    $('progress').value = job.percent;
    $('progress-label').textContent = `${number(job.percent)}٪ کارهای شناسایی‌شده بررسی شده — ${states[job.status]}`;
  }
  $('services').replaceChildren(table(['سامانه', 'وضعیت فهرست', 'صفحه', 'رکورد یکتا'], Object.entries(job.services).map(([service, state]) => [labels[service], serviceStates[state.status] || state.status, number(state.pages), number(state.records)])));
  $('coverage').replaceChildren(table(['دسته','از تاریخ','تا تاریخ','تعداد اعلام‌شدهٔ منبع','دریافت‌شده','صفحه','پوشش'],(job.coverage||[]).map(scope=>[
    categoryLabels[scope.category]||scope.category,scope.from_date||'—',scope.to_date||'نامشخص',
    scope.source_total===null?'نامشخص':number(scope.source_total),number(scope.received),number(scope.pages),coverageStates[scope.status]||scope.status])));
  const issues = document.createElement('ul');
  for (const issue of job.issues) { const item = document.createElement('li'); item.textContent = `${labels[issue.service] || issue.service}: ${issue.message}`; issues.append(item); }
  $('issues').replaceChildren(issues);
  if (job.captcha_version !== captchaVersion) {
    captchaVersion = job.captcha_version;
    if (captchaUrl) URL.revokeObjectURL(captchaUrl);
    captchaUrl = null; $('captcha-image').removeAttribute('src');
    $('captcha-block').hidden = !job.captcha_required;
    $('captcha-input').value = '';
    if (job.captcha_required) {
      const blob = await request('/api/auth/captcha', undefined, true);
      if (blob) { captchaUrl = URL.createObjectURL(blob); $('captcha-image').src = captchaUrl; }
    }
  }
  if (lastJob !== job.id || (lastStatus !== job.status && terminal.has(job.status))) { recordsOffset=0;await loadSummary(); await loadRecords(); }
  lastJob = job.id; lastStatus = job.status;
}
async function poll() {
  try { await render(await request('/api/job')); }
  catch (error) { message(error.message || 'ارتباط با برنامه قطع شده است؛ صفحه را تازه کنید.', true); }
  finally { setTimeout(poll, 1000); }
}
$('start').addEventListener('click', () => act(async () => {
  const services = [$('source-cases').checked ? 'cases' : null, $('source-notices').checked ? 'notifications' : null].filter(Boolean);
  if (!services.length) throw new Error('حداقل یک سامانه را انتخاب کنید.');
  const body={services,include_details:$('include-details').checked,include_notice_text:$('include-notice-text').checked,notice_scope:$('notice-scope').value};
  if(services.includes('cases')){
    body.case_categories=[$('case-current').checked?'current':null,$('case-archived').checked?'archived':null].filter(Boolean);
    if(!body.case_categories.length)throw new Error('حداقل یک دستهٔ پرونده را انتخاب کنید.');
    body.case_from_date=$('case-from').value;
    body.case_to_date=$('case-to').value||null;
  }
  const job = await request('/api/sync/start', body);
  message('اتصال در پشت‌صحنه آماده می‌شود؛ مراحل ورود همین‌جا نمایش داده خواهد شد.');
  await render(job);
}));
$('credentials-form').addEventListener('submit', event => {
  event.preventDefault();
  act(async () => {
    try {
      await request('/api/auth/credentials', {national_id: $('national-id').value, password: $('password').value, captcha: $('captcha-input').value});
      message('اطلاعات برای بررسی به نشست رسمی فرستاده شد. منتظر مرحلهٔ رمز موقت باشید.');
      await render(await request('/api/job'));
    } finally { $('password').value = ''; $('captcha-input').value = ''; }
  });
});
$('otp-form').addEventListener('submit', event => {
  event.preventDefault();
  act(async () => {
    try {
      await request('/api/auth/otp', {otp: $('otp').value});
      message('رمز موقت برای تأیید فرستاده شد؛ پس از تأیید، دریافت خودکار ادامه پیدا می‌کند.');
      await render(await request('/api/job'));
    } finally { $('otp').value = ''; }
  });
});
$('resend-otp').addEventListener('click', () => act(async () => {
  await request('/api/auth/resend', {});
  message('درخواست ارسال مجدد ثبت شد؛ نتیجهٔ اعلام‌شدهٔ سامانه همین‌جا نمایش داده می‌شود.');
  await render(await request('/api/job'));
}));
$('cancel').addEventListener('click', () => act(async () => {
  await request('/api/sync/cancel', {}); $('password').value = $('otp').value = '';
  message('درخواست توقف ثبت شد؛ اطلاعاتی که قبلاً ذخیره شده‌اند حفظ می‌شوند.');
}));
$('load').addEventListener('click', () => act(async () => { await loadSummary(); await loadRecords(); message('نمایش داده‌های ذخیره‌شده تازه شد.'); }));
$('filter').addEventListener('change', () => act(async()=>{recordsOffset=0;if($('filter').value!=='cases')$('category-filter').value='';await loadRecords();}));
$('category-filter').addEventListener('change', () => act(async()=>{recordsOffset=0;if($('category-filter').value)$('filter').value='cases';await loadRecords();}));
$('records-prev').addEventListener('click',()=>act(async()=>{recordsOffset=Math.max(0,recordsOffset-recordsLimit);await loadRecords();}));
$('records-next').addEventListener('click',()=>act(async()=>{recordsOffset+=recordsLimit;await loadRecords();}));
$('source-cases').addEventListener('change',()=>{$('case-scope').disabled=!$('source-cases').checked;});
$('clear').addEventListener('click', () => act(async () => {
  if (!window.confirm('همهٔ داده‌های محلی همین برنامه حذف شود؟')) return;
  await request('/api/data/clear', {confirmation: 'حذف داده‌های محلی'});
  await loadSummary(); await loadRecords(); message('داده‌های محلی پاک شدند.');
}));
act(async () => { await loadSummary(); await loadRecords(); message('برنامه آماده است. برای ورود در همین صفحه، اتصال و دریافت را شروع کنید.'); });
poll();
