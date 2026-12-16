from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import re
import time
from urllib.parse import parse_qs, urlsplit, urlencode, urlunsplit
from playwright.sync_api import Error as PlaywrightError

from .auth import AuthAdapter, AuthError, first_visible
from .extract import normalize, identifier, notice_status, parse_tables, redact_url_secrets
from .session import BrowserProblem
from .security import official_url
from .storage import now
from .diagnostics import navigation_in_progress
from .scope import jalali_date, CATEGORY_LABELS


@dataclass
class Challenge:
    page: object
    service: str
    stage: str


def case_identity(url):
    if not official_url(url) or urlsplit(url).hostname != "resultcase.adliran.ir":
        return None
    query = {k.lower(): v for k, v in parse_qs(urlsplit(url).query).items()}
    number = identifier(query.get("caseno", [""])[0])
    if number and "/resultcase/" in urlsplit(url).path.lower():
        return number, normalize(query.get("subno", [""])[0])
    return None


def body_fingerprint(page):
    # Only the digest is retained; never log or persist the page body.
    return page.evaluate("""() => {
      let h=2166136261; const text=document.body.innerText;
      for(let i=0;i<text.length;i++) h=Math.imul(h^text.charCodeAt(i),16777619);
      return h>>>0;
    }""")


class SyncRunner:
    def __init__(self, session, store, progress, auth=None):
        self.session, self.store, self.progress = session, store, progress
        self.auth = auth or AuthAdapter()
        self.clear()

    def clear(self):
        self.workflow = None
        self.pending = None
        self.targets = {}
        self.notice_targets = {}
        self.notice_records = {}
        self.options = {}
        self.pages_seen = 0
        self.active_case_scope = None
        self.scope_keys = set()
        self.scope_total = None
        self.scope_total_changed = False
        self.case_memberships = {}
        if hasattr(self.auth, "_evidence"):
            self.auth._evidence.clear()

    def start(self, options):
        self.clear()
        self.options = options
        self.workflow = self._workflow()
        self.resume()

    def resume(self):
        self.progress.check()
        try:
            challenge = next(self.workflow)
        except StopIteration:
            data = self.progress.snapshot()
            all_failed = all(v.get("status") == "failed" for v in data["services"].values())
            self.progress.finish("failed" if all_failed else None)
            self.clear()
            return
        self.pending = challenge
        self._show_challenge(challenge)

    def _show_challenge(self, challenge, message=None):
        image = self.auth.image(challenge.page)
        if challenge.stage == "otp":
            delivery, notice = self.auth.delivery(challenge.page)
            self.progress.otp_info(delivery, notice, self.auth.evidence(challenge.page))
            message = message or notice
        self.progress.challenge(challenge.stage, service=challenge.service, image=image, message=message)

    def credentials(self, national_id, password, captcha):
        self.progress.check()
        if self.pending is None:
            raise AuthError("نشست ورود آماده نیست؛ اتصال را دوباره آماده کنید.")
        current = self.auth.wait_ready(self.pending.page, self.progress)
        if current != "credentials":
            del national_id, password, captcha
            self.pending.stage = current
            if current == "connected":
                self.pending = None
                self.resume()
            else:
                self._show_challenge(self.pending)
            return
        stage, message = self.auth.credentials(self.pending.page, national_id, password, captcha, self.progress)
        del national_id, password, captcha
        if stage == "otp":
            self.progress.note_otp_request()
        # Our runner does not retain credentials. The official form keeps the
        # password in its own in-memory model until OTP verification completes.
        if stage == "connected":
            self.pending = None
            self.resume()
        else:
            self.pending.stage = stage
            self._show_challenge(self.pending, message)

    def otp(self, value, captcha):
        self.progress.check()
        if self.pending is None:
            raise AuthError("نشست رمز موقت آماده نیست؛ اتصال را دوباره آماده کنید.")
        stage, message = self.auth.otp(self.pending.page, value, captcha, self.progress)
        del value, captcha
        if stage == "connected":
            self.pending = None
            self.resume()
        else:
            self.pending.stage = stage
            self._show_challenge(self.pending, message)

    def resend(self):
        self.progress.check()
        if self.pending is None:
            raise AuthError("نشست ورود فعال نیست؛ ارسال مجدد انجام نشد.")
        try:
            _, notice = self.auth.resend(self.pending.page, self.progress)
        except AuthError as exc:
            notice = str(exc)
        self.pending.stage = "otp"
        self._show_challenge(self.pending, notice)

    def diagnostic(self):
        if self.pending is None:
            return {"active_auth": False}
        return {"active_auth": True, "stage": self.auth.stage(self.pending.page),
                **self.auth.evidence(self.pending.page)}

    def _ensure_auth(self, page, service):
        stage = self.auth.wait_ready(page, self.progress)
        while stage != "connected":
            yield Challenge(page, service, stage)
            self.progress.check()
            stage = self.auth.wait_ready(page, self.progress)

    def _save(self, result):
        self.progress.check()
        if result["records"]:
            if result['kind']=='cases' and self.active_case_scope:
                category=self.active_case_scope['category']
                enriched=[]
                for record in result['records']:
                    categories=self.case_memberships.setdefault(record['key'],set())
                    categories.add(category)
                    self.scope_keys.add(record['key'])
                    enriched.append({**record,'case_categories':sorted(categories),
                                     'fields':{**record['fields'],'دسته در فهرست عدل ایران':'، '.join(CATEGORY_LABELS[key] for key in sorted(categories))}})
                result['records']=enriched
                self.progress.coverage(self.active_case_scope['id'],received=len(self.scope_keys))
            self.progress.add_saved(self.store.save(result["kind"], result["records"], result["captured_at"]))

    def _workflow(self):
        for service in self.options["services"]:
            self.progress.check()
            self.progress.update(status="discovering", phase="discovery", service=service, percent=None,
                                 message="در حال اتصال و شناسایی صفحات قابل دریافت…")
            self.progress.service(service, status="discovering")
            try:
                page = self.session.open(service)
                yield from self._ensure_auth(page, service)
                yield from self._discover(page, service)
                if self.progress.snapshot()["services"][service].get("status") == "list_complete":
                    page.close()
            except (AuthError, BrowserProblem):
                self.progress.issue(service, "دریافت این سامانه انجام نشد؛ اتصال یا ساختار صفحه نیازمند بررسی است.")
                self.progress.service(service, status="failed")

        # The denominator becomes known after list discovery. It can grow if a
        # subcase list exposes additional subcases; counts always remain visible.
        completed = len(self.options["services"])
        self.progress.units(completed, self._total_units())
        done_cases = set()
        while self.options.get("include_details", True):
            remaining = [key for key in self.targets if key not in done_cases]
            if not remaining:
                break
            if len(done_cases) >= self.options.get("max_cases", 300):
                self.progress.issue("cases", "سقف محافظتی تعداد پرونده‌ها رسید؛ جزئیات باقی‌مانده دریافت نشد.")
                break
            key = remaining[0]
            target = self.targets[key]
            done_cases.add(key)
            self.progress.update(status="syncing", phase="details", service="cases",
                                 message="در حال دریافت خودکار خلاصه، روند کار و ردیف‌های فرعی…")
            self.progress.units(completed, self._total_units())
            try:
                detail = self.session.open("cases", target)
                yield from self._ensure_auth(detail, "cases")
                if not self._wait_case_view(detail):
                    raise BrowserProblem("نمای پرونده کامل بارگذاری نشد.", "case_view_timeout")
                for section in ("subcases", "overview", "workflow"):
                    self.progress.check()
                    try:
                        if not self._select_section(detail, section):
                            self.progress.issue("cases", "یکی از بخش‌های جزئیات قابل شناسایی نبود؛ دریافت آن بخش تأیید نشد.")
                            continue
                        yield from self._ensure_auth(detail, "cases")
                        result = self.session.read(detail, section)
                        if not result["records"]:
                            self.progress.issue("cases", "شماره یا محتوای یکی از بخش‌های پرونده تشخیص داده نشد.")
                            continue
                        self._save(result)
                        if result["limited"]:
                            self.progress.issue("cases", "محتوای یک بخش از سقف استخراج بیشتر بود؛ گزارش آن بخش ناقص است.")
                        if section == "subcases":
                            self._collect_targets(detail, "cases")
                            self._subcase_targets(detail.url, result)
                    except (BrowserProblem, PlaywrightError):
                        self.progress.issue("cases", "دریافت یکی از بخش‌های پرونده ناموفق بود.")
                    finally:
                        completed += 1
                        self.progress.units(completed, self._total_units())
                detail.close()
            except (AuthError, BrowserProblem, PlaywrightError):
                self.progress.issue("cases", "صفحهٔ جزئیات یک پرونده قابل دریافت نبود.")
                # All three requested sections for this case were attempted.
                completed = len(self.options["services"]) + len(done_cases) * 3
                self.progress.units(completed, self._total_units())

        if self.options.get("include_details", True) and "cases" in self.options["services"]:
            case_count = self.progress.snapshot()["services"]["cases"].get("records", 0)
            if case_count and not self.targets:
                self.progress.issue("cases", "فهرست ذخیره شد اما لینک جزئیات تشخیص داده نشد؛ تنظیم اتصال لازم است.")
        if self.options.get("include_notice_text"):
            yield from self._notice_contents(completed)
        self.progress.check()

    def _total_units(self):
        return (len(self.options["services"]) +
                (len(self.targets) * 3 if self.options.get("include_details", True) else 0) +
                len(self.notice_targets))

    def _read_ready(self, page, service):
        deadline = time.monotonic() + 30
        while True:
            self.progress.check()
            try:
                meta = self.session.case_meta(page) if service == "cases" else {"ready": True}
                if meta.get("error"):
                    raise BrowserProblem("سامانه خطای خواندن فهرست را اعلام کرد؛ دادهٔ خالی ثبت نشد.", "upstream_list_error")
                if not meta.get("ready") or meta.get("loading"):
                    if time.monotonic() >= deadline:
                        raise BrowserProblem("بارگذاری فهرست پرونده طول کشید.", "case_list_timeout")
                    page.wait_for_timeout(200)
                    continue
                result = self.session.read(page, service)
                if self.active_case_scope and meta.get('present') and meta.get('data_loaded'):
                    total=meta.get('total',0)
                    if self.scope_total is not None and self.scope_total!=total:
                        self.scope_total_changed=True
                        self.progress.issue('cases','تعداد فهرست منبع هنگام دریافت تغییر کرد؛ تطبیق کامل نیازمند بررسی دوباره است.')
                    self.scope_total=total
                    self.progress.coverage(self.active_case_scope['id'],source_total=total)
            except PlaywrightError as exc:
                if not navigation_in_progress(exc) or time.monotonic() >= deadline:
                    raise
                page.wait_for_timeout(200)
                continue
            if service == "cases":
                for url in result.get("case_targets", []):
                    key = case_identity(url)
                    if key and len(self.targets) < self.options.get("max_cases", 300) + 1:
                        self.targets.setdefault(key, url)
                links = self._collect_targets(page, service)
                if not result["records"] and links:
                    rows = []
                    for url in links:
                        number, subcase = case_identity(url)
                        rows.append([number, subcase])
                    result["records"], _ = parse_tables([{"headers": ["شماره پرونده", "ردیف فرعی"], "rows": rows}], "cases")
            else:
                self._collect_targets(page, service, source_ids=[record["source_id"] for record in result["records"]])
            if result["records"] or self._explicit_empty(page):
                return result
            if time.monotonic() >= deadline:
                return result
            page.wait_for_timeout(250)

    def _explicit_empty(self, page):
        if urlsplit(page.url).hostname == "resultcase.adliran.ir":
            meta = self.session.case_meta(page)
            if meta.get("present") and not meta.get("loading") and meta.get("empty"):
                return True
        text = normalize(page.evaluate("() => document.body?.innerText || ''"))
        return bool(re.search(r"(?:موردی|رکوردی|پرونده ای|ابلاغیه ای|اطلاعاتی).{0,35}(?:یافت نشد|وجود ندارد|موجود نیست)|ابلاغیه جدیدی ندارید", text))

    def _list_controls(self, page, service):
        if service != "notifications":
            return []
        entries = page.locator("a, button, [role=tab]")
        labels = []
        for index in range(min(entries.count(), 250)):
            item = entries.nth(index)
            if not item.is_visible():
                continue
            label = normalize(item.inner_text())
            title = re.sub(r"\s*\(\d{1,4}\)$", "", label)
            if (re.match(r"^(?:(?:فهرست|همه)\s+)?ابلاغ", title)
                    and (notice_status(title) != "unknown" or re.search(r"سابق|همه", title))
                    and not re.search(r"حذف|ارسال|پرداخت|ثبت|انصراف|\d", title)
                    and len(label) < 100 and not item.evaluate("node => !!node.closest('tr,[role=row]')")):
                if label not in labels:
                    labels.append(label)
        return labels[:10]

    def _click_label(self, page, label):
        entries = page.locator("a, button, [role=tab]")
        for index in range(min(entries.count(), 250)):
            item = entries.nth(index)
            if item.is_visible() and normalize(item.inner_text()) == label:
                item.click()
                return True
        return False

    def _discover(self, page, service):
        if service=='cases' and 'case_categories' in self.options:
            yield from self._discover_case_scopes(page)
            return
        yield from self._discover_default(page,service)

    def _configure_case_query(self,page,category):
        deadline=time.monotonic()+30
        meta={}
        while time.monotonic()<deadline:
            self.progress.check()
            try:
                meta=self.session.case_meta(page)
                if meta.get('present') and not meta.get('loading'):
                    break
            except PlaywrightError as exc:
                if not navigation_in_progress(exc):
                    raise
            page.wait_for_timeout(200)
        else:
            raise BrowserProblem('فیلترهای فهرست پرونده آماده نشد؛ دریافت کامل تأیید نشد.','case_filters_unavailable')
        try:
            start=jalali_date(self.options.get('case_from_date','1300/01/01'))
            end=jalali_date(self.options.get('case_to_date') or meta.get('today'))
        except ValueError:
            raise BrowserProblem('تاریخ جستجوی سامانه قابل تشخیص نیست؛ بازهٔ پایان را مشخص کنید.','case_date_unavailable') from None
        if start>end:
            raise BrowserProblem('شروع بازه پس از پایان است.','case_date_order')
        script=Path(__file__).with_name('configure_case_scope.js').read_text(encoding='utf-8')
        if not page.evaluate(script,{'category':category,'fromDate':start,'toDate':end}):
            raise BrowserProblem('اعمال دسته و بازهٔ جستجو تأیید نشد.','case_filters_unverified')
        if self.active_case_scope:
            self.progress.coverage(self.active_case_scope['id'],from_date=start,to_date=end)
        button=first_visible(page,('[ng-click*="actions.getCaseListForPerson("]','[data-ng-click*="actions.getCaseListForPerson("]'))
        if button is None:
            raise BrowserProblem('دکمهٔ رسمی جستجوی پرونده پیدا نشد.','case_search_unavailable')
        self.progress.check()
        try:
            with page.expect_response(lambda response:urlsplit(response.url).path.lower()=='/resultcase/getcaselistforperson',timeout=30000) as pending:
                button.click()
            if pending.value.status>=400:
                raise BrowserProblem('سامانه جستجوی این دسته را نپذیرفت؛ دادهٔ قبلی جایگزین نشد.','case_query_rejected')
        except PlaywrightError as exc:
            raise BrowserProblem('پاسخ جستجوی این دسته تأیید نشد؛ درخواست خودکار تکرار نشد.','case_query_timeout') from None
        return start,end

    def _discover_case_scopes(self,page):
        total_pages=0
        all_keys=set()
        states=[]
        for category in self.options['case_categories']:
            self.progress.check()
            scope_id=f'cases:{category}'
            self.active_case_scope={'id':scope_id,'category':category}
            self.scope_keys=set()
            self.scope_total=None
            self.scope_total_changed=False
            status='failed'
            self.progress.coverage(scope_id,category=category,status='running',
                                   from_date=self.options.get('case_from_date'),to_date=self.options.get('case_to_date'))
            self.progress.update(status='discovering',phase='discovery',service='cases',percent=None,
                                 message=f'در حال جستجو و تطبیق فهرست پرونده‌های {CATEGORY_LABELS[category]}…')
            try:
                yield from self._ensure_auth(page,'cases')
                start,end=self._configure_case_query(page,category)
                self.progress.coverage(scope_id,from_date=start,to_date=end)
                yield from self._discover_default(page,'cases')
                service=self.progress.snapshot()['services']['cases']
                pages=service.get('pages',0)
                status='complete' if service.get('status')=='list_complete' else 'partial'
                if self.scope_total_changed:
                    status='partial'
                if self.scope_total is None or len(self.scope_keys)!=self.scope_total:
                    status='partial'
                    self.progress.issue('cases',f'تعداد دریافت‌شدهٔ دستهٔ {CATEGORY_LABELS[category]} با تعداد اعلام‌شدهٔ منبع تطبیق کامل ندارد.')
                self.progress.coverage(scope_id,status=status,source_total=self.scope_total,received=len(self.scope_keys),pages=pages)
                total_pages+=pages
            except (AuthError,BrowserProblem,PlaywrightError):
                status='failed'
                self.progress.coverage(scope_id,status=status,received=len(self.scope_keys))
                self.progress.issue('cases',f'جستجوی پرونده‌های {CATEGORY_LABELS[category]} کامل نشد؛ دسته‌های دیگر مستقل بررسی می‌شوند.')
            finally:
                all_keys.update(self.scope_keys)
                states.append(status)
                self.active_case_scope=None
        final='list_complete' if all(state=='complete' for state in states) else 'partial' if all_keys or 'complete' in states else 'failed'
        self.progress.service('cases',status=final,pages=total_pages,records=len(all_keys))

    def _discover_default(self, page, service):
        entry = page.url  # In-memory only; never persisted or included in status.
        views = self._list_controls(page, service)
        if service=='notifications' and self.options.get('notice_scope')=='viewed_only':
            views=[view for view in views if notice_status(view) == 'viewed']
            if not views:
                self.progress.issue(service,'فهرست ابلاغ‌های مشاهده‌شده قابل تشخیص نبود؛ ابلاغ تازه‌ای باز نشد.')
                self.progress.service(service,status='failed')
                return
        verify_both = service == "notifications" and self.options.get("notice_scope") == "all_lists"
        if verify_both:
            explicit = [view for view in views if notice_status(view) != "unknown"]
            if {notice_status(view) for view in explicit} == {"viewed", "unviewed"}:
                views = explicit
        views = views or [None]
        seen_keys = set()
        confirmed_statuses = set()
        page_count = 0
        complete = True
        for view in views:
            self.progress.check()
            if view:
                self.session.goto(page, entry)
                yield from self._ensure_auth(page, service)
                if not self._click_label(page, view):
                    self.progress.issue(service, "یکی از فهرست‌های ابلاغیه قابل بازکردن نبود.")
                    complete = False
                    continue
            fingerprints = set()
            for index in range(self.options.get("max_pages", 100)):
                yield from self._ensure_auth(page, service)
                self.progress.update(status="discovering", phase="discovery", service=service, percent=None,
                                     message="در حال شناسایی و ذخیرهٔ صفحات؛ تعداد کل هنوز مشخص نیست…")
                try:
                    result = self._read_ready(page, service)
                except BrowserProblem as exc:
                    if exc.code != "needs_login":
                        raise
                    yield from self._ensure_auth(page, service)
                    result = self._read_ready(page, service)
                signature = hashlib.sha256(json.dumps(result["records"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if signature in fingerprints:
                    self.progress.issue(service, "صفحه‌بندی به دادهٔ تکراری رسید؛ دریافت ادامه متوقف شد.")
                    complete = False
                    break
                fingerprints.add(signature)
                if not result["records"] and not self._explicit_empty(page):
                    self.progress.issue(service, "فهرست خالی تأیید نشد و ردیفی تشخیص داده نشد؛ تنظیم ساختار صفحه لازم است.")
                    complete = False
                    break
                if service == "notifications":
                    status = notice_status(view or "")
                    if status != "unknown":
                        confirmed_statuses.add(status)
                    for record in result["records"]:
                        if record["notice_status"] == "unknown":
                            record["notice_status"] = status
                        known = record["notice_status"]
                        if known != "unknown":
                            confirmed_statuses.add(known)
                        previous = self.notice_records.get(record["source_id"])
                        if previous and known == "unknown":
                            record["notice_status"] = previous["notice_status"]
                        self.notice_records[record["source_id"]] = record
                self._save(result)
                seen_keys.update(record["key"] for record in result["records"])
                page_count += 1
                self.pages_seen += 1
                self.progress.update(pages=self.pages_seen)
                self.progress.service(service, pages=page_count, records=len(seen_keys), status="discovering")
                if result["limited"]:
                    self.progress.issue(service, "سقف استخراج صفحه رسید؛ پوشش آن صفحه ناقص است.")
                    complete = False
                next_control, unknown = self._next_control(page)
                if unknown:
                    self.progress.issue(service, "ساختار صفحه‌بندی قابل تشخیص نبود؛ دریافت کامل تأیید نشد.")
                    complete = False
                if next_control is None:
                    break
                if index + 1 >= self.options.get("max_pages", 100):
                    self.progress.issue(service, "سقف محافظتی تعداد صفحات رسید؛ ادامهٔ فهرست دریافت نشد.")
                    complete = False
                    break
                previous = body_fingerprint(page)
                self.progress.check()
                next_control.click()
                if not self._wait_change(page, previous):
                    self.progress.issue(service, "صفحهٔ بعد تغییر نکرد؛ دریافت ادامه متوقف شد.")
                    complete = False
                    break
        if verify_both and confirmed_statuses != {"viewed", "unviewed"}:
            self.progress.issue(service, "پوشش هر دو فهرست مشاهده‌شده و مشاهده‌نشده تأیید نشد.")
            complete = False
        self.progress.service(service, status="list_complete" if complete else "partial", pages=page_count, records=len(seen_keys))

    def _next_control(self, page):
        if urlsplit(page.url).hostname == "resultcase.adliran.ir":
            meta = self.session.case_meta(page)
            if meta.get("present") and meta.get("data_loaded"):
                if meta.get("page", 1) * meta.get("page_size", 10) >= meta.get("total", 0):
                    return None, False
                next_item = first_visible(page, ('[ng-click*="actions.getNextPage("]', '[data-ng-click*="actions.getNextPage("]'))
                if next_item:
                    return next_item, False
        control = first_visible(page, (
            'a[rel="next"]', '.pagination [aria-label="Next"]', '.pagination [aria-label="بعدی"]',
            '.pagination .next a', '.pagination .pagination-next a', '.pagination .next button',
            '.dataTables_paginate .next', '.k-pager-next', '.dx-next-button',
            '.ag-paging-button[aria-label="Next Page"]',
        ))
        if control:
            disabled = control.evaluate("e => !!e.closest('.disabled,[disabled],[aria-disabled=\"true\"]')")
            return (None if disabled else control), False
        current = first_visible(page, ('.pagination li.active', '.pagination [aria-current="page"]'))
        if current:
            following = current.locator('xpath=following-sibling::li[1]//*[self::a or self::button]')
            if following.count() and following.first.is_visible():
                item = following.first
                if not item.evaluate("e => !!e.closest('.disabled,[disabled],[aria-disabled=\"true\"]')"):
                    return item, False
            return None, False
        pagers = page.locator('.pagination,.dataTables_paginate,.k-pager,.dx-pager,.ag-paging-panel')
        return None, any(pagers.nth(i).is_visible() for i in range(pagers.count()))

    def _wait_change(self, page, previous, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.progress.check()
            page.wait_for_timeout(200)
            if body_fingerprint(page) != previous:
                return True
        return False

    def _collect_targets(self, page, service, source_ids=()):
        links = page.locator('a[href]').evaluate_all("""nodes => nodes.filter(e=>e.getClientRects().length)
          .slice(0,2000).map(e=>({url:e.href,label:(e.innerText||'').trim(),row:(e.closest('tr,[role=row]')?.innerText||'')}))""")
        found = []
        for link in links:
            url = link["url"]
            if not official_url(url):
                continue
            if service == "cases":
                key = case_identity(url)
                if key:
                    if len(self.targets) < self.options.get("max_cases", 300) + 1:
                        self.targets.setdefault(key, url)
                    found.append(url)
            elif self.options.get("include_notice_text"):
                host = urlsplit(url).hostname or ""
                label = normalize(link["label"])
                if host.startswith("eblagh") and re.search(r"(?:مشاهده|نمایش|دریافت).{0,8}ابلاغ", label):
                    if re.search(r"delete|remove|send|pay|logout|register", urlsplit(url).path, re.I):
                        continue
                    numbers = re.findall(r"(?<!\d)\d{6,22}(?!\d)", normalize(link["row"]))
                    matches = set(numbers).intersection(source_ids)
                    if len(matches) == 1:
                        self.notice_targets.setdefault(matches.pop(), url)
        return found

    def _select_section(self, page, section):
        method = {"overview": "getCaseBriefDescription()", "workflow": "getCaseFlowDescription()", "subcases": "getCaseAllSubNOInfo()"}[section]
        actual = first_visible(page, (f'[ng-click="actions.{method}"]', f'[data-ng-click="actions.{method}"]'))
        if actual:
            self.progress.check()
            actual.click()
            return self._wait_case_view(page, section)
        pattern = {"overview": r"خلاصه\s*(?:وضعیت\s*)?پرونده|خلاصه پرونده",
                   "workflow": r"روند\s*(?:کار|کاری)\s*پرونده|گردش\s*(?:کار|پرونده)",
                   "subcases": r"ردیف\s*های?\s*فرعی|ردیف فرعی"}[section]
        controls = page.locator('a, button, [role=tab], input[type=button]')
        for index in range(min(controls.count(), 300)):
            item = controls.nth(index)
            if not item.is_visible():
                continue
            label = normalize(item.inner_text() if item.evaluate('e=>e.tagName') != 'INPUT' else item.get_attribute('value') or '')
            if len(label) > 100 or not re.search(pattern, label):
                continue
            previous = body_fingerprint(page)
            selected = item.evaluate("e => e.getAttribute('aria-selected')==='true' || !!e.closest('.active,.selected')")
            if not selected:
                self.progress.check()
                item.click()
                changed = self._wait_change(page, previous)
                selected = item.evaluate("e => e.getAttribute('aria-selected')==='true' || !!e.closest('.active,.selected')")
                if not changed and not selected:
                    return False
            return True
        if section == "overview":
            headings = page.locator('h1,h2,h3,h4,[role=heading]')
            return any(re.search(pattern, normalize(headings.nth(i).inner_text())) for i in range(headings.count()) if headings.nth(i).is_visible())
        return False

    def _wait_case_view(self, page, section=None):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            self.progress.check()
            try:
                meta = self.session.case_meta(page)
                if meta.get("present"):
                    if meta.get("error"):
                        return False
                    if not meta.get("loading") and (section is None or meta.get("section") == section):
                        return True
                elif meta.get("ready"):
                    controls = page.locator('button,[role=tab],a')
                    if controls.count():
                        return True
            except PlaywrightError as exc:
                if not navigation_in_progress(exc):
                    raise
            page.wait_for_timeout(200)
        return False

    def _subcase_targets(self, url, result):
        identity = case_identity(url)
        if not identity:
            return
        body = "\n".join(str(value) for record in result["records"] for value in record["fields"].values())
        for subcase in set(re.findall(r"ردیف\s*فرعی\s*[:：]?\s*(\d{1,4})", normalize(body))):
            parts = urlsplit(url)
            query = parse_qs(parts.query)
            query["subNo"] = [subcase]
            target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ""))
            key = (identity[0], subcase)
            if len(self.targets) < self.options.get("max_cases", 300) + 1:
                self.targets.setdefault(key, target)

    def _notice_contents(self, completed):
        missing = len(self.notice_records.keys() - self.notice_targets.keys())
        if missing:
            self.progress.issue("notifications", f"لینک متن {missing} ابلاغ شناسایی نشد؛ اطلاعات فهرست آن‌ها حفظ شد.")
        if not self.notice_targets:
            return
        for source_id, target in self.notice_targets.items():
            self.progress.check()
            self.progress.update(status="syncing", phase="notice_text", service="notifications",
                                 message="در حال دریافت محتوای ابلاغ با انتخاب شما؛ ممکن است رؤیت ثبت شود…")
            try:
                page = self.session.open("notifications", target)
                yield from self._ensure_auth(page, "notifications")
                # Text capture uses only visible nodes, never form values.
                data = page.evaluate(self.session.extractor, {"includeDetails": True})
                if data["login"]:
                    raise BrowserProblem("نیاز به ورود مجدد است.")
                lines = [normalize(line) for line in data["lines"] if normalize(line)]
                text = "\n".join(line for line in lines if not re.search(r"رمز|کد ملی|شماره ملی|تلفن", line))
                if not text or not re.search(r"ابلاغ|دادگاه|دادنامه|اخطاریه|احضاریه", text):
                    self.progress.issue("notifications", "متن یا فایل یکی از ابلاغ‌ها قابل استخراج نبود؛ دریافت آن تأیید نشد.")
                    continue
                record = {"key": hashlib.sha256(f"notification_text:{source_id}".encode()).hexdigest(),
                          "kind": "notification_text", "source_id": source_id, "subcase": "",
                          "case_number": self.notice_records.get(source_id, {}).get("case_number"),
                          "fields": {"متن ابلاغ": text[:80000]}, "dates": []}
                records = redact_url_secrets([record], [page.url])
                self._save({"kind": "notification_text", "records": records, "captured_at": now()})
                if data["limited"]:
                    self.progress.issue("notifications", "متن یک ابلاغ از سقف استخراج بیشتر بود.")
                page.close()
            except (AuthError, BrowserProblem, PlaywrightError):
                self.progress.issue("notifications", "محتوای یکی از ابلاغ‌ها دریافت نشد؛ ممکن است قالب فایل نیازمند پشتیبانی باشد.")
            finally:
                completed += 1
                self.progress.units(completed, self._total_units())
