from __future__ import annotations

import time
from urllib.parse import urlsplit
from playwright.sync_api import TimeoutError as PlaywrightTimeout, Error as PlaywrightError

from .security import official_url
from .diagnostics import navigation_in_progress


class AuthError(RuntimeError):
    pass


def first_visible(page, selectors):
    for selector in selectors:
        items = page.locator(selector)
        for index in range(min(items.count(), 20)):
            item = items.nth(index)
            if item.is_visible():
                return item
    return None


class AuthAdapter:
    # Observed on the public iehraz login form, 2026-12-11.
    NATIONAL = ("#personNationalCode", "#mobilePersonNationalCode")
    PASSWORD = ("#personUserPassword", "#mobilePersonUserPassword")
    OTP = ("#otpPassowrd", "#mobileOtpPassowrd", 'input[autocomplete="one-time-code"]')
    CAPTCHA = ("#captcha", "#mobileCaptcha")
    IMAGE = ("#captchaImage", "#mobileCaptchaImage")
    ERROR = ('[ng-if*="viewModel.errorMessage"]', '[ng-bind*="viewModel.errorMessage"]', '.alert-danger')

    MODEL = """() => {
      if(!window.angular) return {present:false};
      for(const el of document.querySelectorAll('[ng-controller],[data-ng-controller]')) {
        let scope; try {scope=angular.element(el).scope();} catch(e) {continue;}
        const vm=scope&&scope.viewModel; if(!vm)continue;
        const text=String(vm.successMessage||'').replace(/[يك]/g,c=>c==='ي'?'ی':'ک');
        let notice='unknown';
        if(/نشد|ناموفق|خطا|عدم|محدود/.test(text))notice='failed';
        else if(/قبلا|قبلاً|قبلی|پیش از|معتبر/.test(text))notice='existing';
        else if(/ارسال/.test(text)&&/رمز|پیامک/.test(text))notice='reported_sent';
        return {present:true,step:Number(vm.loginStep),loading:!!vm.loading,
          initializing:!!vm.loadingInfo,mode:Number(vm.otpType),sending:!!vm.isSendingOtpPassword,
          error:!!vm.errorMessage,notice,has_notice:!!text,provider_alert:Number(vm.loginStep)===2&&!!vm.isShowAlert};
      }
      return {present:false};
    }"""

    def __init__(self):
        self._evidence = {}

    def model(self, page):
        # Only booleans, enums and numbers cross this boundary; no input values,
        # national ID, phone number, tokens or upstream messages are returned.
        return page.evaluate(self.MODEL)

    def evidence(self, page):
        info = self.model(page)
        observed = self._evidence.get(page, {})
        return {"form_initialized": bool(info.get("present") and not info.get("initializing")),
                "sms_mode": info.get("mode") == 1,
                "request_observed": observed.get("http_status") is not None,
                "request_http_status": observed.get("http_status"),
                "result": observed.get("result", "unknown"),
                "delivery": info.get("notice", "unknown"),
                "provider_alert": info.get("provider_alert", False)}

    def delivery(self, page):
        evidence = self.evidence(page)
        if not evidence["sms_mode"]:
            return "not_sms", "روش پیامکی در این نشست تأیید نشده است؛ برای ورود پیامکی اتصال را دوباره آماده کنید."
        if evidence["delivery"] == "failed" or evidence["result"] == "rejected":
            return "failed", "سامانه ارسال رمز موقت را تأیید نکرد؛ وضعیت اتصال و امکان ارسال مجدد را بررسی کنید."
        if evidence["delivery"] == "existing":
            return "existing", "سامانه به رمز موقت قبلی یا معتبر اشاره کرده است؛ ارسال پیامک جدید تأیید نشده است."
        if evidence["delivery"] == "reported_sent":
            return "reported_sent", "سامانه ارسال رمز موقت را اعلام کرده است؛ تحویل به گوشی قابل تأیید نیست."
        if evidence["request_observed"] and evidence["result"] == "accepted":
            return "accepted", "درخواست ورود پذیرفته شد؛ ارسال یا تحویل پیامک هنوز قابل تأیید نیست."
        return "unknown", "فرم رمز موقت باز است، اما ارسال پیامک در این اجرا تأیید نشده است."

    def _click_observed(self, page, button, endpoint, progress):
        progress.check()
        info = {"http_status": None, "result": "unknown"}
        try:
            with page.expect_response(lambda response: urlsplit(response.url).path.lower() == endpoint.lower(), timeout=25000) as pending:
                button.click()
            response = pending.value
            info["http_status"] = response.status
            if response.status >= 400:
                info["result"] = "rejected"
            else:
                try:
                    payload = response.json()
                    if isinstance(payload, dict):
                        info["result"] = "accepted" if payload.get("result") else "unknown"
                        if payload.get("error") or payload.get("errorMessage"):
                            info["result"] = "rejected"
                    del payload
                except Exception:
                    pass
        except PlaywrightTimeout:
            # The original click is never repeated, even if the response was lost.
            pass
        self._evidence[page] = info

    def stage(self, page):
        try:
            return self._stage(page)
        except PlaywrightError as exc:
            if navigation_in_progress(exc):
                return "loading"
            raise

    def _stage(self, page):
        if not official_url(page.url):
            raise AuthError("سامانه به نشانی غیرمجاز منتقل شد؛ اتصال متوقف شد.")
        host = urlsplit(page.url).hostname or ""
        path = urlsplit(page.url).path.lower()
        if host == "iehraz.adliran.ir":
            info = self.model(page)
            if not info.get("present") or info.get("initializing") or info.get("loading"):
                return "loading"
            if info.get("step") == 2 and first_visible(page, self.OTP):
                return "otp"
            if info.get("step") == 1 and first_visible(page, self.NATIONAL) and first_visible(page, self.PASSWORD):
                return "credentials"
            return "loading"
        if first_visible(page, self.OTP):
            return "otp"
        if first_visible(page, self.NATIONAL) and first_visible(page, self.PASSWORD):
            return "credentials"
        if host.startswith(("iehraz.", "sso.")) or any(part in path for part in ("/login", "/authenticate")):
            return "loading"
        return "connected"

    def wait_ready(self, page, progress, timeout=18):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            progress.check()
            stage = self.stage(page)
            if stage != "loading":
                return stage
            page.wait_for_timeout(200)
        raise AuthError("فرم ورود کامل بارگذاری نشد؛ اتصال را دوباره آماده کنید.")

    def image(self, page):
        if not first_visible(page, self.CAPTCHA):
            return None
        image = first_visible(page, self.IMAGE)
        if image is None:
            raise AuthError("تصویر امنیتی سامانه بارگذاری نشد؛ آماده‌سازی اتصال را تکرار کنید.")
        return image.screenshot(type="png", timeout=5000)

    def credentials(self, page, national_id, password, captcha, progress):
        if self.stage(page) != "credentials":
            raise AuthError("مرحلهٔ ورود تغییر کرده است؛ اتصال را دوباره آماده کنید.")
        national = first_visible(page, self.NATIONAL)
        secret = first_visible(page, self.PASSWORD)
        code = first_visible(page, self.CAPTCHA)
        if code and not captcha:
            return "credentials", "کد تصویر امنیتی را نیز وارد کنید."
        national.fill(national_id)
        secret.fill(password)
        sms = first_visible(page, ("#radio-box-smsotp", "#custom-radio-sms-mobile"))
        if sms:
            sms.check()
        if self.model(page).get("mode") != 1:
            raise AuthError("روش پیامکی هنوز در سامانه فعال نشده است؛ درخواست رمز ارسال نشد.")
        if code:
            code.fill(captcha)
        button = first_visible(page, ('[ng-click="actions.checkPersonLogin()"]', 'button[type="submit"]'))
        if button is None:
            raise AuthError("دکمهٔ ورود سامانه تغییر کرده است؛ اتصال نیازمند تنظیم است.")
        self._click_observed(page, button, "/Login/CheckPersonLogin", progress)
        return self._after_submit(page, "credentials", progress)

    def otp(self, page, value, captcha, progress):
        field = first_visible(page, self.OTP)
        if field is None:
            raise AuthError("مرحلهٔ رمز موقت فعال نیست؛ اتصال را دوباره آماده کنید.")
        field.fill(value)
        button = first_visible(page, ('[ng-click="actions.checkPersonOtpLogin()"]', 'button[type="submit"]'))
        if button is None:
            raise AuthError("دکمهٔ تأیید رمز موقت پیدا نشد؛ اتصال نیازمند تنظیم است.")
        progress.check()
        button.click()
        return self._after_submit(page, "otp", progress)

    def _after_submit(self, page, previous, progress):
        deadline = time.monotonic() + 25
        page.wait_for_timeout(250)
        while time.monotonic() < deadline:
            progress.check()
            stage = self.stage(page)
            if stage not in (previous, "loading"):
                return stage, None
            try:
                error = first_visible(page, self.ERROR)
                has_error = bool(error and error.inner_text().strip())
            except PlaywrightError as exc:
                if not navigation_in_progress(exc):
                    raise
                has_error = False
            if has_error:
                # Upstream messages can contain personal data; never relay them.
                message = ("رمز موقت پذیرفته نشد یا منقضی شده است؛ دوباره بررسی کنید."
                           if previous == "otp" else "کد ملی، رمز شخصی یا تصویر امنیتی پذیرفته نشد؛ بررسی و دوباره وارد کنید.")
                return previous, message
            page.wait_for_timeout(200)
        return previous, "پاسخ ورود به‌موقع مشخص نشد. پیامک و اطلاعات را بررسی کنید؛ درخواست خودکار تکرار نشد."

    def resend(self, page, progress):
        if self.wait_ready(page, progress) != "otp":
            raise AuthError("مرحلهٔ رمز موقت فعال نیست؛ ارسال مجدد انجام نشد.")
        if self.model(page).get("mode") != 1:
            raise AuthError("ارسال پیامکی در این نشست فعال نیست؛ درخواست ارسال مجدد انجام نشد.")
        button = first_visible(page, ('[ng-click="actions.sendOtpPasswordForPerson()"]',))
        if button is None:
            raise AuthError("دکمهٔ رسمی ارسال مجدد پیدا نشد؛ اتصال را دوباره آماده کنید.")
        if button.get_attribute("disabled") is not None or button.get_attribute("aria-disabled") == "true":
            raise AuthError("سامانه فعلاً ارسال مجدد را مجاز نمی‌داند؛ کمی بعد تلاش کنید.")
        self._click_observed(page, button, "/Login/SendOtpPasswordForPerson", progress)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            progress.check()
            info = self.model(page)
            if not info.get("sending"):
                break
            page.wait_for_timeout(200)
        return self.delivery(page)
