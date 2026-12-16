from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from threading import Event, RLock
import secrets
import time
import math


class OperationConflict(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


class Progress:
    """Public job state never contains national ID, password, OTP or source URLs."""

    TERMINAL = {"idle", "completed", "partial", "failed", "cancelled"}

    def __init__(self):
        self.lock = RLock()
        self.cancelled = Event()
        self.image = None
        self.last_submission = 0.0
        self.last_stage = None
        self.resend_deadline = 0.0
        self.data = self._initial()

    def _initial(self):
        return {"id": None, "status": "idle", "phase": "idle", "service": None,
                "message": "برای شروع، اتصال را آماده کنید.", "percent": None,
                "processed": 0, "total": 0, "pages": 0, "saved": 0,
                "added": 0, "changed": 0, "unchanged": 0,
                "captcha_required": False, "captcha_version": 0,
                "issues": [], "services": {}, "coverage_complete": False,
                "otp_delivery": "unknown", "otp_delivery_message": "",
                "otp_evidence": {}, "resend_after_seconds": 0, "last_error": None,
                "coverage": [], "requested_scope": {}, "started_at": None, "finished_at": None}

    def begin(self, options):
        with self.lock:
            if self.data["status"] not in self.TERMINAL:
                raise OperationConflict("عملیات دیگری فعال است؛ آن را ادامه دهید یا لغو کنید.")
            self.cancelled.clear()
            self.image = None
            self.last_submission = 0.0
            self.last_stage = None
            self.resend_deadline = 0.0
            self.data = self._initial()
            self.data.update(id=secrets.token_urlsafe(16), status="preparing", phase="authentication",
                             started_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                             requested_scope={key:deepcopy(options[key]) for key in ('case_categories','case_from_date','case_to_date','notice_scope') if key in options},
                             message="در حال آماده‌سازی اتصال امن در پشت‌صحنه…",
                             services={name: {"status": "pending", "pages": 0, "records": 0}
                                       for name in options["services"]})
            return self.snapshot()

    def coverage(self, scope_id, **values):
        with self.lock:
            item = next((row for row in self.data['coverage'] if row['id'] == scope_id), None)
            if item is None:
                item = {'id': scope_id, 'status': 'pending', 'source_total': None, 'received': 0, 'pages': 0}
                self.data['coverage'].append(item)
            item.update(values)

    def snapshot(self):
        with self.lock:
            result = deepcopy(self.data)
            result["resend_after_seconds"] = max(0, math.ceil(self.resend_deadline - time.monotonic()))
            return result

    def note_otp_request(self):
        with self.lock:
            self.resend_deadline = time.monotonic() + 60

    def otp_info(self, delivery, message, evidence):
        self.update(otp_delivery=delivery, otp_delivery_message=message, otp_evidence=evidence)

    def reserve_resend(self):
        with self.lock:
            if self.data["status"] != "awaiting_otp":
                raise OperationConflict("مرحلهٔ رمز موقت فعال نیست.")
            if not self.data["otp_evidence"].get("sms_mode"):
                raise OperationConflict("روش پیامکی در این نشست تأیید نشده است؛ اتصال را دوباره آماده کنید.")
            remaining = max(0, math.ceil(self.resend_deadline - time.monotonic()))
            if remaining:
                raise OperationConflict(f"برای ارسال مجدد {remaining} ثانیه صبر کنید.")
            self.resend_deadline = time.monotonic() + 60
            self.data.update(status="requesting_otp", message="در حال درخواست ارسال مجدد از سامانهٔ رسمی…")

    def update(self, **values):
        with self.lock:
            self.data.update(values)

    def service(self, name, **values):
        with self.lock:
            self.data["services"].setdefault(name, {}).update(values)

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def issue(self, service, message):
        with self.lock:
            if len(self.data["issues"]) < 100:
                self.data["issues"].append({"service": service, "message": message})

    def add_saved(self, counts):
        with self.lock:
            self.data["saved"] += counts["total"]
            for key in ("added", "changed", "unchanged"):
                self.data[key] += counts[key]

    def units(self, processed, total):
        self.update(processed=processed, total=total,
                    percent=min(99, int(100 * processed / total)) if total else None)

    def challenge(self, stage, *, service, image=None, message=None):
        with self.lock:
            self.image = image
            self.data.update(status=f"awaiting_{stage}", phase="authentication", service=service,
                             captcha_required=bool(image), captcha_version=self.data["captcha_version"] + 1,
                             message=message or ("اگر رمز موقت دریافت کرده‌اید، آن را در همین صفحه وارد کنید." if stage == "otp"
                                                 else "کد ملی و رمز شخصی را در همین صفحه وارد کنید."))

    def reserve_submission(self, stage):
        with self.lock:
            if self.data["status"] != f"awaiting_{stage}":
                raise OperationConflict("این مرحله فعال نیست؛ وضعیت اتصال را تازه کنید.")
            if self.last_stage == stage and time.monotonic() - self.last_submission < 2:
                raise OperationConflict("چند لحظه صبر کنید و سپس دوباره تلاش کنید.")
            self.last_submission = time.monotonic()
            self.last_stage = stage
            self.data.update(status="verifying", message="در حال بررسی اطلاعات با سامانهٔ رسمی…")
            self.image = None

    def request_cancel(self):
        with self.lock:
            self.cancelled.set()
            self.image = None
            self.data.update(status="cancelling", message="در حال توقف عملیات و بستن نشست…")
            return self.snapshot()

    def finish(self, status=None):
        with self.lock:
            self.image = None
            self.data["captcha_required"] = False
            status = status or ("partial" if self.data["issues"] else "completed")
            self.data["status"] = status
            self.data["coverage_complete"] = status == "completed"
            self.data["phase"] = "finished"
            self.data['finished_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
            for service in self.data["services"].values():
                if service.get("status") in {"pending", "discovering"}:
                    service["status"] = "cancelled" if status == "cancelled" else "failed" if status == "failed" else "partial"
            for scope in self.data['coverage']:
                if scope.get('status') in {'pending','running'}:
                    scope['status']='cancelled' if status=='cancelled' else 'failed' if status=='failed' else 'partial'
            self.data["message"] = {
                "completed": "دریافت محدودهٔ شناسایی‌شده تمام شد.",
                "partial": "پردازش پایان یافت؛ بخشی از اطلاعات دریافت نشد. گزارش محدودیت‌ها را ببینید.",
                "failed": "اتصال یا دریافت انجام نشد؛ گزارش را بررسی و دوباره تلاش کنید.",
                "cancelled": "عملیات متوقف و نشست پشت‌صحنه بسته شد.",
            }[status]
            if status == "completed":
                self.data["percent"] = 100
