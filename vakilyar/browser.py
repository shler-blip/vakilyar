from __future__ import annotations

from concurrent.futures import Future
from queue import Queue, Empty, Full
from threading import Lock, Thread

from .auth import AuthError
from .progress import Cancelled, Progress
from .session import BrowserSession, BrowserProblem, TARGETS
from .diagnostics import safe_error


class BrowserWorker:
    """One background browser thread; polling never waits for that thread."""

    def __init__(self, *, headless=True, store=None):
        self.headless = headless
        self.store = store
        self.progress = Progress()
        self.queue = Queue(maxsize=8)
        self.info_lock = Lock()
        self.info = {"pages": [], "running": False, "headless": headless}
        self.thread = Thread(target=self._run, name="vakilyar-browser", daemon=True)
        self.thread.start()

    def snapshot(self):
        with self.info_lock:
            return {**self.info, "pages": [dict(page) for page in self.info["pages"]]}

    def submit(self, action, **kwargs):
        future = Future()
        try:
            self.queue.put_nowait((action, kwargs, future))
        except Full:
            kwargs.clear()
            future.set_exception(BrowserProblem("پردازشگر مشغول است؛ کمی بعد تلاش کنید.", "busy"))
        return future

    def background(self, action, **kwargs):
        future = self.submit(action, **kwargs)
        def consume(result):
            try:
                result.result()
            except Exception:
                if self.progress.snapshot()["status"] not in Progress.TERMINAL:
                    self.progress.issue("connection", "عملیات پشت‌صحنه انجام نشد؛ اتصال را دوباره آماده کنید.")
                    self.progress.finish("failed")
        future.add_done_callback(consume)

    def _run(self):
        from .sync import SyncRunner
        session = BrowserSession(headless=self.headless)
        runner = SyncRunner(session, self.store, self.progress)
        persisted_id = None
        while True:
            try:
                action, args, future = self.queue.get(timeout=0.25)
            except Empty:
                continue
            if not future.set_running_or_notify_cancel():
                args.clear()
                continue
            try:
                if action == "shutdown":
                    self.progress.cancelled.set()
                    session.reset()
                    future.set_result({"closed": True})
                    return
                if action == "disconnect":
                    session.reset()
                    self.progress.finish("cancelled")
                    result = {"pages": [], "running": False}
                elif action == "open":
                    session.open(args["target"], args.get("url"))
                    result = {"pages": session.inventory(), "running": True}
                elif action == "status":
                    result = {"pages": session.inventory(), "running": bool(session.browser and session.browser.is_connected())}
                elif action == "preview":
                    session.inventory()
                    page = session.pages.get(args["page_id"])
                    if page is None or page.is_closed():
                        raise BrowserProblem("زبانهٔ انتخاب‌شده بسته شده است.", "page_missing")
                    result = session.read(page, args["kind"])
                    result.pop("lines", None)
                    result.pop("case_targets", None)
                    if not result["records"]:
                        raise BrowserProblem("ردیف قابل تشخیص پیدا نشد؛ ساختار این بخش نیازمند تنظیم اتصال است.", "no_records")
                elif action == "auto.start":
                    runner.start(args["options"])
                    result = {}
                elif action == "auto.credentials":
                    runner.credentials(args.pop("national_id"), args.pop("password"), args.pop("captcha", ""))
                    result = {}
                elif action == "auto.otp":
                    runner.otp(args.pop("otp"), args.pop("captcha", ""))
                    result = {}
                elif action == "auto.resend":
                    runner.resend()
                    result = {}
                elif action == "auth.diagnostic":
                    result = runner.diagnostic()
                elif action == "browser.diagnostic":
                    result = {"last_error": self.progress.snapshot().get("last_error"),
                              "pages": session.diagnostic()}
                elif action == "auto.cancel":
                    session.reset()
                    runner.clear()
                    self.progress.finish("cancelled")
                    result = {}
                else:
                    raise BrowserProblem("عملیات ناشناخته است.")
                future.set_result(result)
            except Cancelled:
                session.reset()
                runner.clear()
                self.progress.finish("cancelled")
                future.set_result({"cancelled": True})
            except (AuthError, BrowserProblem) as exc:
                if action.startswith("auto."):
                    self.progress.issue("connection", str(exc))
                    self.progress.finish("partial" if self.progress.snapshot()["saved"] else "failed")
                    runner.clear()
                    session.reset()
                future.set_exception(BrowserProblem(str(exc), getattr(exc, "code", "browser_error")))
            except Exception as exc:
                if action.startswith("auto."):
                    self.progress.update(last_error=safe_error(exc, action))
                    self.progress.issue("connection", "ساختار سامانه تغییر کرده یا ارتباط قطع شده است؛ دریافت کامل تأیید نشد.")
                    self.progress.finish("partial" if self.progress.snapshot()["saved"] else "failed")
                    runner.clear()
                    # Retain the isolated, local session for read-only diagnostics.
                    # Cancel/disconnect still closes it. Never log a page snapshot.
                future.set_exception(BrowserProblem("عملیات پشت‌صحنه انجام نشد؛ اتصال را بررسی کنید."))
            finally:
                args.clear()
                state=self.progress.snapshot()
                if self.store is not None and action.startswith('auto.') and state.get('id') and state['status'] in Progress.TERMINAL and state['id']!=persisted_id:
                    try:
                        self.store.save_sync_report(state)
                        persisted_id=state['id']
                    except Exception as exc:
                        self.progress.update(last_error=safe_error(exc,'save_sync_report'))
                        self.progress.issue('storage','گزارش نهایی دریافت ذخیره نشد؛ داده‌های ذخیره‌شدهٔ پرونده حفظ شده‌اند.')
                with self.info_lock:
                    self.info = {"pages": session.inventory(),
                                 "running": bool(session.browser and session.browser.is_connected()),
                                 "headless": self.headless}

    def close(self):
        self.progress.cancelled.set()
        if self.thread.is_alive():
            try:
                self.submit("shutdown").result(timeout=30)
            except Exception:
                pass
            self.thread.join(timeout=1)
