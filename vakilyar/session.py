from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from .extract import parse_tables, parse_detail, redact_url_secrets
from .security import official_url, safe_source
from .storage import now


TARGETS = {
    "portal": "https://my.adliran.ir/RealPerson/Index",
    "cases": "https://iehraz.adliran.ir/Login/Authenticate?ReturnUrl=https://resultcase.adliran.ir/ResultCase/CaseListForPerson&SystemName=ResultCaseService",
    "notifications": "https://eblagh1.adliran.ir/",
}


class BrowserProblem(RuntimeError):
    def __init__(self, message, code="browser_error"):
        super().__init__(message)
        self.code = code


class BrowserSession:
    def __init__(self, *, headless=True):
        self.headless = headless
        self.driver = self.browser = self.context = None
        self.pages = {}
        self.next_page = 1
        self.extractor = Path(__file__).with_name("extract_page.js").read_text(encoding="utf-8")
        self.inspector = Path(__file__).with_name("inspect_structure.js").read_text(encoding="utf-8")

    def diagnostic(self):
        result = []
        inspector = Path(__file__).with_name("inspect_structure.js").read_text(encoding="utf-8")
        if not self.context or not self.browser or not self.browser.is_connected():
            return result
        for page in self.context.pages[:10]:
            if page.is_closed() or not official_url(page.url):
                continue
            info = {"host": urlsplit(page.url).hostname, "frames": []}
            for frame in page.frames[:10]:
                if not official_url(frame.url):
                    continue
                try:
                    info["frames"].append({"host": urlsplit(frame.url).hostname,
                                           "structure": frame.evaluate(inspector)})
                except Exception:
                    info["frames"].append({"host": urlsplit(frame.url).hostname, "unavailable": True})
            result.append(info)
        return result

    def reset(self):
        for resource, method in ((self.browser, "close"), (self.driver, "stop")):
            try:
                if resource:
                    getattr(resource, method)()
            except Exception:
                pass
        self.browser = self.context = self.driver = None
        self.pages.clear()

    def ensure(self):
        if self.browser and self.browser.is_connected():
            return
        self.reset()
        from playwright.sync_api import sync_playwright
        self.driver = sync_playwright().start()
        for channel in ("msedge", "chrome", None):
            try:
                options = {"headless": self.headless}
                if channel:
                    options["channel"] = channel
                self.browser = self.driver.chromium.launch(**options)
                break
            except Exception:
                continue
        if self.browser is None:
            raise BrowserProblem("مرورگر پیدا نشد؛ Edge یا Chrome نصب کنید.", "browser_missing")
        self.context = self.browser.new_context(accept_downloads=False, locale="fa-IR", timezone_id="Asia/Tehran")
        self.context.set_default_timeout(10000)

    def open(self, target, url=None):
        self.ensure()
        if target == "cases" and url is None:
            for existing in self.context.pages:
                if existing.is_closed() or not official_url(existing.url):
                    continue
                parts = urlsplit(existing.url)
                if parts.hostname == "resultcase.adliran.ir" and parts.path.lower() == "/resultcase/caselistforperson":
                    self.goto(existing, "https://resultcase.adliran.ir/ResultCase/CaseListForPerson")
                    return existing
        page = self.context.new_page()
        try:
            self.goto(page, url or TARGETS[target])
        except Exception:
            page.close()
            raise
        return page

    def goto(self, page, url):
        if not official_url(url):
            raise BrowserProblem("نشانی مقصد رسمی و امن نیست.", "invalid_source")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
        except Exception:
            raise BrowserProblem("سامانهٔ رسمی پاسخ نداد؛ اتصال اینترنت یا VPN را بررسی کنید.", "navigation_failed") from None
        if not official_url(page.url):
            raise BrowserProblem("سامانه به نشانی غیرمجاز منتقل شد؛ دریافت متوقف شد.", "invalid_source")

    def inventory(self):
        if not self.browser or not self.browser.is_connected() or not self.context:
            return []
        for page in self.context.pages:
            if page not in self.pages.values():
                self.pages[str(self.next_page)] = page
                self.next_page += 1
        result = []
        for key, page in list(self.pages.items()):
            if page.is_closed():
                del self.pages[key]
            else:
                result.append({"id": key, "host": urlsplit(page.url).hostname or "",
                               "official": official_url(page.url)})
        return result

    def read(self, page, kind):
        if not official_url(page.url):
            raise BrowserProblem("دریافت فقط از نشانی رسمی HTTPS مجاز است.", "invalid_source")
        if any(word in urlsplit(page.url).path.lower() for word in ("login", "authentication")):
            raise BrowserProblem("ورود به سامانه باید تکمیل شود.", "needs_login")
        # Trusted adapter scripts can be refined while a local session is kept.
        extractor = Path(__file__).with_name("extract_page.js").read_text(encoding="utf-8")
        tables, lines, urls, case_targets = [], [], [page.url], []
        limited = False
        for frame in page.frames:
            if not official_url(frame.url):
                continue
            data = frame.evaluate(extractor, {"includeDetails": kind in {"overview", "workflow", "subcases", "notification_text"}})
            if data["login"]:
                raise BrowserProblem("صفحهٔ ورود یا رمز موقت باز است؛ داده‌ای دریافت نشد.", "needs_login")
            tables.extend(data["tables"])
            lines.extend(data["lines"])
            urls.append(frame.url)
            case_targets.extend(data.get("caseTargets", []))
            limited |= data["limited"]
        if kind in {"overview", "workflow", "subcases"}:
            records = parse_detail({"lines": lines, "tables": tables}, kind, page.url)
            stats = {"tables": len(tables), "skipped_rows": 0}
        else:
            records, stats = parse_tables(tables, kind)
        records = redact_url_secrets(records, urls)
        return {"records": records, "kind": kind, "captured_at": now(), "source": safe_source(page.url),
                "stats": stats, "limited": limited, "coverage": "visible_page_only", "lines": lines,
                "case_targets": case_targets}

    def case_meta(self, page):
        script = Path(__file__).with_name("case_meta.js").read_text(encoding="utf-8")
        return page.evaluate(script)
