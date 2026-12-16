from __future__ import annotations

import asyncio
from contextlib import suppress
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hmac
from pathlib import Path
import secrets
from typing import Literal

from fastapi import FastAPI, Request, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, UUID4, field_validator, model_validator

from .browser import BrowserProblem, BrowserWorker
from .court_directory import PROVINCES, parse_units
from .security import ProtectionError, WindowsProtector, official_url
from .storage import Store
from .extract import identifier, normalize
from .progress import Progress, OperationConflict
import re
from .scope import jalali_date

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).with_name("static")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenRequest(StrictModel):
    target: Literal["portal", "cases", "notifications"]
    url: str | None = Field(default=None, max_length=4096)


class CaptureRequest(StrictModel):
    kind: Literal["cases", "notifications", "overview", "workflow", "subcases"]
    page_id: str = Field(min_length=1, max_length=10, pattern=r"^\d+$")


class SaveRequest(StrictModel):
    preview_id: str = Field(min_length=20, max_length=100)


class ClearRequest(StrictModel):
    confirmation: Literal["حذف داده‌های محلی"]


class DirectoryImport(StrictModel):
    csv: str = Field(min_length=1, max_length=2_000_000)


class CaseRequest(StrictModel):
    case_number: str = Field(max_length=64)

    @field_validator("case_number")
    @classmethod
    def valid_case_number(cls, value):
        case_number = identifier(value)
        if case_number is None:
            raise ValueError("Invalid case number")
        return case_number


class CaseLookupRequest(CaseRequest):
    history_offset: int = Field(default=0, ge=0)


class CaseNoteRequest(CaseRequest):
    id: UUID4
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class SyncRequest(StrictModel):
    services: list[Literal["cases", "notifications"]] = Field(default_factory=lambda: ["cases", "notifications"], min_length=1, max_length=2)
    include_details: bool = True
    include_notice_text: bool = False
    max_pages: int = Field(default=100, ge=1, le=100)
    max_cases: int = Field(default=300, ge=1, le=300)
    case_categories: list[Literal['current','archived']] = Field(default_factory=lambda:['current','archived'],min_length=1,max_length=2)
    case_from_date: str = '1300/01/01'
    case_to_date: str | None = None
    notice_scope: Literal['viewed_only','all_lists'] = 'viewed_only'

    @field_validator('case_from_date','case_to_date',mode='before')
    @classmethod
    def valid_date(cls,value):
        return None if value is None or value=='' else jalali_date(value)

    @field_validator('case_categories')
    @classmethod
    def unique_categories(cls,value):
        return list(dict.fromkeys(value))

    @model_validator(mode='after')
    def date_order(self):
        if self.case_to_date and self.case_from_date>self.case_to_date:
            raise ValueError('invalid date order')
        return self

    @field_validator("services")
    @classmethod
    def unique_services(cls, value):
        return list(dict.fromkeys(value))


class CredentialsRequest(StrictModel):
    national_id: str = Field(min_length=10, max_length=20)
    password: SecretStr = Field(min_length=1, max_length=256)
    captcha: str = Field(default="", max_length=16)

    @field_validator("national_id", mode="before")
    @classmethod
    def national_digits(cls, value):
        value = normalize(value).replace(" ", "")
        if not re.fullmatch(r"\d{10}", value):
            raise ValueError("invalid national id")
        return value


class OtpRequest(StrictModel):
    otp: SecretStr
    captcha: str = Field(default="", max_length=16)

    @field_validator("otp", mode="before")
    @classmethod
    def otp_digits(cls, value):
        value = normalize(value).replace(" ", "")
        if not re.fullmatch(r"\d{4,12}", value):
            raise ValueError("invalid temporary password")
        return value


def create_app(*, store=None, browser=None, port: int = 8765) -> FastAPI:
    token = secrets.token_urlsafe(32)
    previews = {}
    operation_lock = asyncio.Lock()

    async def expire_previews():
        while True:
            await asyncio.sleep(30)
            cutoff = datetime.now(timezone.utc)
            for key, value in list(previews.items()):
                if value["expires"] < cutoff:
                    del previews[key]

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = store if store is not None else Store(ROOT / "private-data" / "local.sqlite3", WindowsProtector())
        app.state.browser = browser if browser is not None else BrowserWorker(headless=True, store=app.state.store)
        expiry_task = asyncio.create_task(expire_previews())
        try:
            yield
        finally:
            expiry_task.cancel()
            with suppress(asyncio.CancelledError):
                await expiry_task
            await asyncio.to_thread(app.state.browser.close)
            previews.clear()

    app = FastAPI(title="وکیل‌یار محلی", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origins = {f"http://{host}" for host in hosts}
        peer = request.client.host if request.client else ""
        if peer not in {"127.0.0.1", "::1"} or request.headers.get("host", "").lower() not in hosts:
            return JSONResponse({"message": "دسترسی فقط از همین دستگاه مجاز است."}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin not in origins:
            return JSONResponse({"message": "مبدأ درخواست مجاز نیست."}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"message": "درخواست میان‌سایتی مجاز نیست."}, status_code=403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/health":
            if not hmac.compare_digest(request.headers.get("x-local-token", ""), token):
                return JSONResponse({"message": "صفحهٔ برنامه را تازه کنید."}, status_code=403)
        if request.method not in {"GET", "HEAD"}:
            if origin not in origins or request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"message": "درخواست محلی JSON لازم است."}, status_code=403)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        })
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"message": "مقادیر درخواست معتبر نیستند."}, status_code=422)

    @app.exception_handler(ProtectionError)
    async def protection_error(request, exc):
        return JSONResponse({"message": str(exc)}, status_code=503)

    @app.exception_handler(BrowserProblem)
    async def browser_problem(request, exc):
        return JSONResponse({"message": str(exc), "code": exc.code}, status_code=409)

    @app.exception_handler(OperationConflict)
    async def operation_conflict(request, exc):
        return JSONResponse({"message": str(exc)}, status_code=409)

    def progress():
        state = getattr(app.state.browser, "progress", None)
        if state is None:
            raise OperationConflict("پردازشگر خودکار در این محیط فعال نیست.")
        return state

    async def command(action, **kwargs):
        try:
            return await asyncio.wait_for(asyncio.wrap_future(app.state.browser.submit(action, **kwargs)), timeout=40)
        except TimeoutError:
            raise BrowserProblem("پاسخ مرورگر طول کشید؛ پنجره را بررسی کنید و وضعیت را تازه کنید.", "timeout") from None

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8").replace("__LOCAL_TOKEN__", token))

    @app.get("/app.js")
    async def javascript():
        return Response((STATIC / "app.js").read_text(encoding="utf-8"), media_type="text/javascript")

    @app.get("/app.css")
    async def stylesheet():
        return Response((STATIC / "app.css").read_text(encoding="utf-8"), media_type="text/css")

    @app.get("/api/health")
    async def health():
        return {"ok": True, "mode": "local_personal_prototype"}

    @app.get("/api/state")
    async def state():
        snapshot = getattr(app.state.browser, "snapshot", None)
        return {"browser": snapshot() if snapshot else await command("status"),
                "storage": app.state.store.summary(),
                "job": progress().snapshot() if hasattr(app.state.browser, "progress") else None}

    @app.get("/api/job")
    async def job():
        return progress().snapshot()

    @app.post("/api/sync/start", status_code=202)
    async def start_sync(body: SyncRequest):
        async with operation_lock:
            state = progress().begin(body.model_dump())
            app.state.browser.background("auto.start", options=body.model_dump())
            return state

    @app.post("/api/auth/credentials", status_code=202)
    async def credentials(body: CredentialsRequest):
        async with operation_lock:
            progress().reserve_submission("credentials")
            app.state.browser.background("auto.credentials", national_id=body.national_id,
                                         password=body.password.get_secret_value(), captcha=body.captcha)
        return {"accepted": True}

    @app.post("/api/auth/otp", status_code=202)
    async def otp(body: OtpRequest):
        async with operation_lock:
            progress().reserve_submission("otp")
            app.state.browser.background("auto.otp", otp=body.otp.get_secret_value(), captcha=body.captcha)
        return {"accepted": True}

    @app.get("/api/auth/captcha")
    async def captcha():
        state = progress()
        with state.lock:
            image = state.image
        if not image:
            return Response(status_code=204)
        return Response(image, media_type="image/png")

    @app.get("/api/auth/diagnostic")
    async def auth_diagnostic():
        return await command("auth.diagnostic")

    @app.get("/api/browser/diagnostic")
    async def browser_diagnostic():
        return await command("browser.diagnostic")

    @app.post("/api/auth/resend", status_code=202)
    async def resend_otp(body: StrictModel):
        async with operation_lock:
            progress().reserve_resend()
            app.state.browser.background("auto.resend")
        return {"accepted": True}

    @app.post("/api/sync/cancel", status_code=202)
    async def cancel_sync(body: StrictModel):
        async with operation_lock:
            already_cancelling = progress().snapshot()["status"] == "cancelling"
            state = progress().request_cancel()
            if not already_cancelling:
                app.state.browser.background("auto.cancel")
            return state

    @app.post("/api/browser/open")
    async def open_browser(body: OpenRequest):
        if body.url is not None and not official_url(body.url):
            return JSONResponse({"message": "فقط نشانی HTTPS رسمی عدل ایران مجاز است."}, status_code=422)
        return await command("open", target=body.target, url=body.url)

    @app.post("/api/browser/disconnect")
    async def disconnect(body: StrictModel):
        previews.clear()
        if hasattr(app.state.browser, "progress"):
            async with operation_lock:
                already_cancelling = progress().snapshot()["status"] == "cancelling"
                progress().request_cancel()
                if not already_cancelling:
                    app.state.browser.background("auto.cancel")
                return {"accepted": True}
        return await command("disconnect")

    @app.post("/api/preview")
    async def preview(body: CaptureRequest):
        cutoff = datetime.now(timezone.utc)
        for key, value in list(previews.items()):
            if value["expires"] < cutoff:
                del previews[key]
        if len(previews) >= 10:
            del previews[next(iter(previews))]
        result = await command("preview", kind=body.kind, page_id=body.page_id)
        preview_id = secrets.token_urlsafe(24)
        previews[preview_id] = {"expires": cutoff + timedelta(minutes=10), "result": result}
        return dict(result, preview_id=preview_id)

    @app.post("/api/save")
    async def save(body: SaveRequest):
        pending = previews.get(body.preview_id)
        if pending is None or pending["expires"] < datetime.now(timezone.utc):
            previews.pop(body.preview_id, None)
            return JSONResponse({"message": "پیش‌نمایش منقضی شده است؛ دوباره دریافت کنید."}, status_code=409)
        result = pending["result"]
        counts = app.state.store.save(result["kind"], result["records"], result["captured_at"])
        del previews[body.preview_id]
        return counts

    @app.post("/api/preview/discard")
    async def discard(body: SaveRequest):
        previews.pop(body.preview_id, None)
        return {"discarded": True}

    @app.get("/api/records")
    async def records(kind: Literal["cases", "notifications", "overview", "workflow", "subcases", "notification_text"] | None = None,
                      category: Literal['current','archived','unknown'] | None=None,
                      notice_status: Literal["viewed", "unviewed", "unknown"] | None = None,
                      offset: int=Query(default=0,ge=0),limit: int=Query(default=200,ge=1,le=500)):
        if notice_status and kind is None:
            kind = "notifications"
        return app.state.store.record_page(kind,category,notice_status=notice_status,offset=offset,limit=limit)

    @app.get("/api/appointment/locations")
    def appointment_locations():
        return {"provinces": PROVINCES}

    @app.get("/api/appointment/references")
    def appointment_references():
        return app.state.store.appointment_references()

    @app.get("/api/appointment/units")
    def appointment_units(city: str = Query(pattern=r"^[0-9]{4}$")):
        return {"units": app.state.store.judicial_units(city)}

    @app.post("/api/appointment/units/import")
    def import_appointment_units(body: DirectoryImport):
        try:
            units = parse_units(body.csv)
        except ValueError as exc:
            return JSONResponse({"message": str(exc)}, status_code=422)
        count = app.state.store.import_judicial_units(units)
        return {"added": count}

    @app.post("/api/cases/lookup")
    def lookup_case(body: CaseLookupRequest):
        case = app.state.store.case_workspace(body.case_number, history_offset=body.history_offset)
        if case is None:
            return JSONResponse({"message": "پرونده‌ای با این شماره در داده‌های محلی پیدا نشد."}, status_code=404)
        return case

    @app.post("/api/cases/notes", status_code=201)
    def add_case_note(body: CaseNoteRequest):
        try:
            note = app.state.store.add_case_note(body.case_number, str(body.id), body.text)
        except ValueError:
            return JSONResponse({"message": "شناسهٔ این یادداشت قبلاً استفاده شده است."}, status_code=409)
        if note is None:
            return JSONResponse({"message": "پرونده در داده‌های محلی پیدا نشد."}, status_code=404)
        return note

    @app.post("/api/data/clear")
    async def clear(body: ClearRequest):
        async with operation_lock:
            if hasattr(app.state.browser, "progress") and progress().snapshot()["status"] not in Progress.TERMINAL:
                raise OperationConflict("ابتدا عملیات دریافت را لغو کنید و منتظر توقف آن بمانید.")
            await command("disconnect")
            previews.clear()
            app.state.store.clear()
            return {"cleared": True}

    return app
