'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="local-token"]').content;
const terminal = new Set(['idle', 'completed', 'partial', 'failed', 'cancelled']);
const labels = {cases: 'پرونده‌ها', notifications: 'فهرست ابلاغیه‌ها', overview: 'خلاصه پرونده', workflow: 'روند کار', subcases: 'ردیف‌های فرعی', notification_text: 'متن ابلاغ', connection: 'اتصال'};
const states = {idle: 'آماده', preparing: 'آماده‌سازی', awaiting_credentials: 'ورود به حساب', awaiting_otp: 'رمز موقت', requesting_otp: 'درخواست ارسال مجدد', verifying: 'بررسی ورود', discovering: 'شناسایی صفحات', syncing: 'دریافت اطلاعات', completed: 'پایان دریافت', partial: 'پایان با محدودیت', failed: 'ناموفق', cancelling: 'در حال توقف', cancelled: 'متوقف‌شده'};
const serviceStates = {pending: 'در انتظار', discovering: 'در حال شناسایی', list_complete: 'فهرست شناسایی‌شده دریافت شد', partial: 'دریافت ناقص', failed: 'ناموفق', cancelled: 'متوقف‌شده'};
const number = value => Number(value || 0).toLocaleString('fa-IR');
const categoryLabels = {current:'جاری',archived:'مختومه',unknown:'نامشخص'};
const noticeLabels = {viewed:'مشاهده‌شده', unviewed:'مشاهده‌نشده', unknown:'نامشخص'};
const coverageStates = {pending:'در انتظار',running:'در حال دریافت',complete:'تطبیق کامل',partial:'ناقص',failed:'ناموفق',cancelled:'متوقف‌شده'};
const timestamp = value => value ? new Date(value).toLocaleString('fa-IR', {timeZone: 'Asia/Tehran'}) : '—';
let lastStatus = null;
let lastJob = null;
let captchaVersion = null;
let captchaUrl = null;
let busy = false;
let recordsOffset = 0;
const recordsLimit = 200;
let activeCase = null;
let pendingNote = null;
let appointmentProvinces = [];
let appointmentNumbers = {cases: [], notifications: []};
let appointmentUnitMessage = '';
let appointmentReferenceError = false;
let appointmentUnitsVersion = 0;
let appointmentReferencesVersion = 0;
const unitOrder = new Intl.Collator('fa', {numeric: true});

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
function fieldList(fields) {
  const list = document.createElement('dl');
  for (const [key, value] of Object.entries(fields)) {
    const dt = document.createElement('dt');
    const dd = document.createElement('dd');
    dt.textContent = key;
    dd.textContent = value;
    list.append(dt, dd);
  }
  return list;
}
function detailsWith(title) {
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = title;
  details.append(summary);
  return details;
}
function caseStatus(id, text, error = false) {
  $(id).textContent = text;
  $(id).dataset.error = String(error);
}
function renderCaseNotes(notes) {
  const items = notes.map(note => {
    const item = document.createElement('article');
    const time = document.createElement('time');
    time.dateTime = note.created_at;
    time.textContent = timestamp(note.created_at);
    const text = document.createElement('p');
    text.dir = 'auto';
    text.textContent = note.text;
    item.append(time, text);
    return item;
  });
  $('case-notes').replaceChildren(...(items.length ? items : ['هنوز یادداشتی ثبت نشده است.']));
}
function renderCase(caseData) {
  $('selected-case').textContent = caseData.case_number;
  const latest = caseData.latest_workflow || [];
  $('case-latest-workflow').replaceChildren(latest.length
    ? table(['تاریخ مبنا', 'ردیف فرعی', 'شماره ابلاغیه', 'شرح روند'],
      latest.map(event => [event.date, event.subcase, event.notice_id, event.description]))
    : 'روندی با تاریخ قابل تشخیص در داده‌های فعلی وجود ندارد.');
  const groups = new Map();
  for (const record of caseData.records) {
    const subcase = record.subcase || '';
    if (!groups.has(subcase)) groups.set(subcase, []);
    groups.get(subcase).push(record);
  }
  const subcases = [...groups.keys()].sort((a, b) => a.localeCompare(b, 'fa', {numeric: true}));
  $('case-subcases').replaceChildren(...subcases.map(subcase => {
    const group = detailsWith(subcase ? `ردیف فرعی ${subcase}` : 'اطلاعات بدون شمارهٔ ردیف فرعی');
    group.open = true;
    for (const record of groups.get(subcase)) {
      const source = detailsWith(`${labels[record.kind]} — دریافت ${timestamp(record.last_seen)}`);
      source.className = 'case-source';
      source.open = record.kind === 'cases';
      source.append(fieldList(record.fields));
      if (record.workflow_events?.length) {
        source.append(table(['ردیف روند', 'شماره ابلاغیه', 'تاریخ ابلاغیه', 'تاریخ ابلاغ ثبت‌شده', 'تاریخ روند', 'شرح روند'],
          record.workflow_events.map(event => [event.row, event.notice_id, event.notice_date, event.served_date, event.event_date, event.description])));
      }
      group.append(source);
    }
    return group;
  }));
  const history = caseData.history.map(event => {
    const subcase = event.subcase ? ` — ردیف ${event.subcase}` : '';
    const entry = detailsWith(`${timestamp(event.replaced_at)} — ${labels[event.kind]}${subcase}`);
    if (event.changes.length) {
      const wrapper = document.createElement('div');
      wrapper.className = 'table-wrap';
      wrapper.append(table(['فیلد', 'پیش از تغییر', 'پس از تغییر'],
        event.changes.map(change => [change.field, change.before, change.after])));
      entry.append(wrapper);
    } else {
      entry.append('نسخهٔ دریافتی به‌روزرسانی شد.');
    }
    return entry;
  });
  $('case-history').replaceChildren(...(history.length ? history : ['هنوز تغییری ثبت نشده است.']));
  $('case-history-prev').disabled = caseData.history_offset === 0;
  $('case-history-next').disabled = !caseData.more_history;
  $('case-history-navigation').hidden = !caseData.history_offset && !caseData.more_history;
  renderCaseNotes(caseData.notes);
  $('case-result').hidden = false;
}
async function lookupCase(caseNumber, offset = 0) {
  caseStatus('case-status', 'در حال خواندن پرونده…');
  try {
    const result = await request('/api/cases/lookup', {case_number: caseNumber, history_offset: offset});
    if (result.case_number !== activeCase?.case_number) {
      $('case-note-text').value = '';
      caseStatus('case-note-status', '');
      pendingNote = null;
    }
    activeCase = result;
    $('case-number').value = result.case_number;
    renderCase(result);
    caseStatus('case-status', '');
  } catch (error) {
    caseStatus('case-status', error.message, true);
  }
}
function caseLink(caseNumber) {
  const button = document.createElement('button');
  button.type = 'button';
  button.dir = 'ltr';
  button.textContent = caseNumber;
  button.addEventListener('click', () => {
    $('case-number').value = caseNumber;
    $('case-number').focus();
    $('case-search').requestSubmit();
  });
  return button;
}
function recordTable(records) {
  if (!records.length) { $('records').textContent = 'هنوز داده‌ای برای نمایش وجود ندارد.'; return; }
  $('records').replaceChildren(table(['نوع', 'دسته یا وضعیت رؤیت', 'شناسه در منبع', 'شماره پرونده', 'ردیف فرعی', 'اطلاعات', 'تاریخ‌های یافت‌شده', 'آخرین دریافت'], records.map(record => {
    const details = detailsWith('نمایش اطلاعات');
    details.append(fieldList(record.fields));
    const isCase = record.kind === 'cases';
    const status = isCase ? (record.case_categories || ['unknown']).map(key => categoryLabels[key]).join('، ')
      : record.kind === 'notifications' ? noticeLabels[record.notice_status || 'unknown'] : '—';
    return [labels[record.kind], status, isCase ? caseLink(record.source_id) : record.source_id,
      record.case_number ? caseLink(record.case_number) : (isCase ? record.source_id : '—'), record.subcase || '—', details,
      (record.dates || []).map(d => `${d.label}: ${d.value} (بررسی شود)`).join('؛ ') || '—', timestamp(record.last_seen)];
  })));
}
async function loadRecords() {
  const kind = $('filter').value;
  const params = new URLSearchParams({offset:String(recordsOffset),limit:String(recordsLimit)});
  if(kind)params.set('kind',kind);
  if($('category-filter').value)params.set('category',$('category-filter').value);
  if($('notice-status-filter').value)params.set('notice_status',$('notice-status-filter').value);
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
function appointmentOptions(field, placeholder, options) {
  const selected = field.value;
  field.replaceChildren(new Option(placeholder, ''), ...options.map(([value, name]) => new Option(name, value)));
  if (options.some(([value]) => value === selected)) field.value = selected;
}
function updateAppointmentControls() {
  const basis = $('appointment-basis').value;
  const byUnit = basis === 'unit';
  const unit = $('appointment-unit');
  const reference = $('appointment-reference');
  const kind = basis === 'notice' ? 'notifications' : 'cases';
  $('appointment-unit-fields').hidden = !byUnit;
  $('appointment-reference-field').hidden = byUnit;
  $('appointment-reference-label').textContent = basis === 'notice' ? 'شماره ابلاغیه' : 'شماره پرونده';
  unit.disabled = !byUnit || unit.length <= 1;
  reference.disabled = byUnit || reference.length <= 1;
  $('appointment-submit').disabled = byUnit ? unit.disabled || !unit.value : reference.disabled || !reference.value;
  $('appointment-status').textContent = byUnit ? appointmentUnitMessage
    : appointmentReferenceError ? 'خواندن شماره‌های ذخیره‌شده انجام نشد.'
    : appointmentNumbers[kind].length ? '' : 'هنوز شماره‌ای برای انتخاب ذخیره نشده است.';
}
function setAppointmentReferences() {
  const basis = $('appointment-basis').value;
  const kind = basis === 'notice' ? 'notifications' : 'cases';
  appointmentOptions($('appointment-reference'), 'شماره را انتخاب کنید',
    appointmentNumbers[kind].map(value => [value, value]));
  updateAppointmentControls();
}
async function loadAppointmentReferences() {
  const version = ++appointmentReferencesVersion;
  try {
    const numbers = await request('/api/appointment/references');
    if (version === appointmentReferencesVersion) {
      appointmentNumbers = numbers;
      appointmentReferenceError = false;
      setAppointmentReferences();
    }
  } catch {
    if (version === appointmentReferencesVersion) {
      appointmentReferenceError = true;
      updateAppointmentControls();
    }
  }
}
async function loadAppointmentLocations() {
  appointmentUnitMessage = 'در حال بارگیری استان‌ها…';
  updateAppointmentControls();
  try {
    const {provinces} = await request('/api/appointment/locations');
    appointmentProvinces = provinces.sort((a, b) => unitOrder.compare(a.name, b.name));
    appointmentOptions($('appointment-province'), 'استان را انتخاب کنید',
      appointmentProvinces.map(province => [province.id, province.name]));
    $('appointment-province').disabled = !provinces.length;
    appointmentUnitMessage = '';
  } catch {
    appointmentUnitMessage = 'فهرست استان‌ها بارگیری نشد. صفحه را تازه کنید.';
  }
  updateAppointmentControls();
}
async function loadAppointmentUnits() {
  const city = $('appointment-city').value;
  const version = ++appointmentUnitsVersion;
  const field = $('appointment-unit');
  const selected = field.value;
  appointmentOptions(field, 'واحد قضایی را انتخاب کنید', []);
  appointmentUnitMessage = city ? 'در حال بارگیری واحدهای شهر…' : '';
  updateAppointmentControls();
  if (!city) return;
  try {
    const {units} = await request(`/api/appointment/units?city=${encodeURIComponent(city)}`);
    if (version !== appointmentUnitsVersion) return;
    appointmentOptions(field, 'واحد قضایی را انتخاب کنید', units.sort(unitOrder.compare).map(name => [name, name]));
    if (units.includes(selected)) field.value = selected;
    appointmentUnitMessage = units.length ? `${number(units.length)} واحد از فهرست واردشده`
      : 'فهرست واحدهای این شهر هنوز وارد نشده است.';
  } catch {
    if (version !== appointmentUnitsVersion) return;
    appointmentUnitMessage = 'خواندن فهرست واحدهای این شهر انجام نشد.';
  }
  updateAppointmentControls();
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
    $('progress-percent').textContent = '—';
    $('progress-label').textContent = active ? `${states[job.status]}؛ تعداد کل هنوز مشخص نیست.` : states[job.status];
  } else {
    $('progress').value = job.percent;
    $('progress-percent').textContent = `${number(job.percent)}٪`;
    $('progress-label').textContent = states[job.status];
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
  if (lastJob !== job.id || (lastStatus !== job.status && terminal.has(job.status))) {
    recordsOffset = 0;
    await loadSummary();
    await loadRecords();
    if (terminal.has(job.status) && Object.keys(job.services).length) void loadAppointmentReferences();
  }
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
$('case-search').addEventListener('submit', event => {
  event.preventDefault();
  act(async () => {
    const value = $('case-number').value;
    if (activeCase && value !== activeCase.case_number && $('case-note-text').value.trim() &&
        !window.confirm('متن یادداشت هنوز ثبت نشده است. پروندهٔ دیگری باز شود؟')) return;
    await lookupCase(value);
  });
});
$('case-history-prev').addEventListener('click', () => act(() =>
  lookupCase(activeCase.case_number, activeCase.history_offset - activeCase.history_page_size)));
$('case-history-next').addEventListener('click', () => act(() =>
  lookupCase(activeCase.case_number, activeCase.history_offset + activeCase.history_page_size)));
$('case-refresh').addEventListener('click', () => act(() => lookupCase(activeCase.case_number)));
$('case-note-form').addEventListener('submit', event => {
  event.preventDefault();
  act(async () => {
    const input = $('case-note-text');
    const text = input.value.trim();
    if (!activeCase || !text) {
      caseStatus('case-note-status', 'متن یادداشت را وارد کنید.', true);
      return;
    }
    if (pendingNote?.text !== text) pendingNote = {id: crypto.randomUUID(), text};
    input.readOnly = true;
    caseStatus('case-note-status', 'در حال ثبت یادداشت…');
    try {
      const note = await request('/api/cases/notes', {...pendingNote, case_number: activeCase.case_number});
      activeCase.notes = [note, ...activeCase.notes.filter(item => item.id !== note.id)];
      renderCaseNotes(activeCase.notes);
      input.value = '';
      pendingNote = null;
      caseStatus('case-note-status', 'یادداشت ثبت شد.');
    } catch (error) {
      caseStatus('case-note-status', error.message, true);
    } finally {
      input.readOnly = false;
    }
  });
});
$('appointment-province').addEventListener('change', () => {
  const province = appointmentProvinces.find(item => item.id === $('appointment-province').value);
  const cities = province?.cities || [];
  const counts = new Map();
  for (const {name} of cities) counts.set(name, (counts.get(name) || 0) + 1);
  appointmentOptions($('appointment-city'), 'شهر را انتخاب کنید',
    [...cities].sort((a, b) => unitOrder.compare(a.name, b.name))
      .map(city => [city.id, counts.get(city.name) > 1 ? `${city.name} — ${city.county}` : city.name]));
  $('appointment-city').disabled = !cities.length;
  $('appointment-summary').textContent = '';
  void loadAppointmentUnits();
});
$('appointment-city').addEventListener('change', () => {
  $('appointment-summary').textContent = '';
  void loadAppointmentUnits();
});
for (const id of ['appointment-unit', 'appointment-reference']) $(id).addEventListener('change', () => {
  $('appointment-summary').textContent = '';
  updateAppointmentControls();
});
$('appointment-basis').addEventListener('change', () => {
  $('appointment-reference').value = '';
  $('appointment-summary').textContent = '';
  setAppointmentReferences();
});
$('appointment-form').addEventListener('submit', event => {
  event.preventDefault();
  const byUnit = $('appointment-basis').value === 'unit';
  const selected = $(byUnit ? 'appointment-unit' : 'appointment-reference');
  if (!selected.value) return;
  const location = byUnit ? ['appointment-province', 'appointment-city'].map(
    id => $(id).selectedOptions[0].textContent) : [];
  $('appointment-summary').textContent = [...location, selected.value].join(' — ');
});
$('court-directory-form').addEventListener('submit', async event => {
  event.preventDefault();
  const file = $('court-directory-file').files[0];
  if (!file || file.size > 2_000_000) {
    $('court-directory-status').textContent = 'یک فایل CSV حداکثر دو مگابایتی انتخاب کنید.';
    return;
  }
  const button = $('court-directory-submit');
  button.disabled = true;
  try {
    const result = await request('/api/appointment/units/import', {csv: await file.text()});
    $('court-directory-status').textContent = `${number(result.added)} واحد جدید اضافه شد.`;
    await loadAppointmentUnits();
  } catch (error) {
    $('court-directory-status').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
$('load').addEventListener('click', () => act(async () => { await loadSummary(); await loadRecords(); await loadAppointmentReferences(); message('نمایش داده‌های ذخیره‌شده تازه شد.'); }));
$('filter').addEventListener('change', () => act(async()=>{recordsOffset=0;if($('filter').value!=='cases')$('category-filter').value='';if($('filter').value!=='notifications')$('notice-status-filter').value='';await loadRecords();}));
$('category-filter').addEventListener('change', () => act(async()=>{recordsOffset=0;if($('category-filter').value){$('filter').value='cases';$('notice-status-filter').value='';}await loadRecords();}));
$('notice-status-filter').addEventListener('change', () => act(async()=>{recordsOffset=0;if($('notice-status-filter').value){$('filter').value='notifications';$('category-filter').value='';}await loadRecords();}));
$('records-prev').addEventListener('click',()=>act(async()=>{recordsOffset=Math.max(0,recordsOffset-recordsLimit);await loadRecords();}));
$('records-next').addEventListener('click',()=>act(async()=>{recordsOffset+=recordsLimit;await loadRecords();}));
$('source-cases').addEventListener('change',()=>{$('case-scope').disabled=!$('source-cases').checked;});
$('clear').addEventListener('click', () => act(async () => {
  if (!window.confirm('همهٔ داده‌های محلی و یادداشت‌ها حذف شوند؟')) return;
  await request('/api/data/clear', {confirmation: 'حذف داده‌های محلی'});
  $('appointment-summary').textContent = '';
  await loadAppointmentReferences();
  activeCase = pendingNote = null;
  $('case-result').hidden = true;
  $('case-number').value = $('case-note-text').value = '';
  for (const id of ['selected-case', 'case-subcases', 'case-history', 'case-notes', 'case-latest-workflow']) $(id).replaceChildren();
  caseStatus('case-status', '');
  caseStatus('case-note-status', '');
  await loadSummary(); await loadRecords(); message('داده‌های محلی پاک شدند.');
}));
act(async () => { await loadSummary(); await loadRecords(); message('برنامه آماده است. برای ورود در همین صفحه، اتصال و دریافت را شروع کنید.'); });
void loadAppointmentLocations();
void loadAppointmentReferences();
poll();
