from concurrent.futures import Future
import copy
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from vakilyar.app import create_app
from vakilyar.browser import BrowserProblem
from vakilyar.extract import parse_tables, parse_detail, redact_url_secrets
from vakilyar.progress import Progress
from vakilyar.security import WindowsProtector, official_url, safe_source
from vakilyar.storage import Store


class TestProtector:
    __test__ = False
    def encrypt(self, data):
        return b'test:' + data
    def decrypt(self, data):
        return data.removeprefix(b'test:')


def sample_tables():
    return [{"headers": ["شماره پرونده", "ردیف فرعی", "شعبه", "تاریخ جلسه", "کد ملی", "رمز پرونده"],
             "rows": [["۱۴۰۵۰۰۰۰۰۰۰۰۰۰۰۰۰", "۱", "شعبه نمونه", "۱۴۰۵/۰۹/۲۰", "sensitive-id", "secret"]]}]


def sample_records():
    return parse_tables(sample_tables(), 'cases')[0]


class FakeBrowser:
    def __init__(self):
        self.closed = False
        self.failure = None
        self.last = None

    def submit(self, action, **kwargs):
        self.last = (action, kwargs)
        result = Future()
        if self.failure:
            result.set_exception(self.failure)
        elif action == 'preview':
            result.set_result({"kind": "cases", "records": sample_records(), "captured_at": "2026-12-11T12:00:00+00:00",
                               "stats": {"tables": 1, "skipped_rows": 0}, "limited": False, "coverage": "visible_page_only"})
        else:
            result.set_result({"pages": [], "running": False})
        return result

    def close(self):
        self.closed = True


@pytest.fixture
def local(tmp_path):
    browser = FakeBrowser()
    store = Store(tmp_path/'local.db', TestProtector())
    app = create_app(store=store, browser=browser)
    with TestClient(app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000)) as client:
        html = client.get('/').text
        token = re.search(r'name="local-token" content="([^"]+)"', html).group(1)
        headers = {'X-Local-Token': token, 'Origin': 'http://127.0.0.1:8765'}
        yield client, headers, store, browser
    assert browser.closed


@pytest.mark.parametrize('url', ['https://my.adliran.ir/', 'https://resultcase.adliran.ir/a?casePNo=123456'])
def test_official_urls(url):
    assert official_url(url)


def test_case_workspace_links_records_history_and_independent_notes(local):
    client, headers, store, _ = local
    first = sample_records()[0]
    number = first["source_id"]
    second = {**first, "key": "second", "subcase": "2"}
    unrelated = {**first, "key": "unrelated", "source_id": number + "1"}
    overview = {**first, "key": "overview", "kind": "overview", "subcase": "3"}
    store.save("cases", [first, second, unrelated], "first")
    store.save("overview", [overview], "first")
    persian = number.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    search = {"case_number": f"{persian[:4]} {persian[4:]}"}
    result = client.post("/api/cases/lookup", headers=headers, json=search).json()
    assert result["case_number"] == number
    assert {row["subcase"] for row in result["records"]} == {"1", "2", "3"}
    assert len(result["records"]) == 3
    assert result["history"] == []

    body = {**search, "id": str(uuid4()), "text": "  یادداشت نمونه\nخط دوم  "}
    for _ in range(2):
        response = client.post("/api/cases/notes", headers=headers, json=body)
        assert response.status_code == 201
        assert response.json()["text"] == "یادداشت نمونه\nخط دوم"
    assert client.post("/api/cases/notes", headers=headers, json={**body, "text": "متن دیگر"}).status_code == 409
    assert client.post("/api/cases/notes", headers=headers, json={**body, "text": "  "}).status_code == 422
    assert client.post("/api/cases/lookup", headers=headers, json={"case_number": "123456"}).status_code == 404
    assert client.post("/api/cases/lookup", json=search).status_code == 403

    for index in range(21):
        changed = {**first, "fields": {**first["fields"], "شعبه": f"شعبه {index}"}}
        store.save("cases", [changed], "refresh")
    assert store.save("cases", [changed], "unchanged")["unchanged"] == 1
    result = client.post("/api/cases/lookup", headers=headers, json=search).json()
    assert [note["id"] for note in result["notes"]] == [body["id"]]
    assert result["more_history"] and len(result["history"]) == 20
    assert result["history"][0]["changes"] == [
        {"field": "شعبه", "before": "شعبه 19", "after": "شعبه 20"}
    ]
    older = client.post("/api/cases/lookup", headers=headers,
                        json={**search, "history_offset": 20}).json()
    assert not older["more_history"]
    assert older["history"][0]["changes"][0]["before"] == "شعبه نمونه"
    assert [note["id"] for note in Store(store.path, store.protector).case_workspace(number)["notes"]] == [body["id"]]

    store.clear()
    store.save("cases", [first], "new")
    result = client.post("/api/cases/lookup", headers=headers, json=search).json()
    assert result["notes"] == result["history"] == []


def test_case_workspace_indexes_records_from_an_existing_database(tmp_path):
    store = Store(tmp_path / "legacy.sqlite3", TestProtector())
    record = sample_records()[0]
    store.save("cases", [record], "first")
    store.save("cases", [{**record, "fields": {"شعبه": "شعبه جدید"}}], "second")
    with store.connection() as db:
        db.execute("DROP TABLE case_record_index")
        db.execute("DROP TABLE case_workspace_key")
    upgraded = Store(store.path, store.protector).case_workspace(record["source_id"])
    assert upgraded["records"][0]["fields"] == {"شعبه": "شعبه جدید"}
    assert upgraded["history"][0]["changes"][0]["before"]


def test_structured_workflow_and_latest_case_event(tmp_path):
    source = "140500000000000001"
    url = f"https://resultcase.adliran.ir/ResultCase/Details?caseNo={source}&subNo=2"
    data = {"lines": ["روند پرونده"], "tables": [{
        "headers": ["ردیف", "شماره ابلاغیه", "تاریخ ابلاغ", "شرح روند"],
        "rows": [["۱", "۱۴۰۵۰۰۰۰۰۰۰۰۰۰۱", "۱۴۰۵/۰۹/۰۱", "ثبت وقت"],
                 ["۲", "۱۴۰۵۰۰۰۰۰۰۰۰۰۰۲", "۱۴۰۵/۹/۱۰", "ابلاغ نظریه"]],
    }]}
    record = parse_detail(data, "workflow", url)[0]
    assert record["workflow_events"][1]["notice_id"] == "140500000000002"
    store = Store(tmp_path / "workflow.sqlite3", TestProtector())
    store.save("workflow", [record], "first")
    latest = store.case_workspace(source)["latest_workflow"]
    assert [(event["date"], event["subcase"], event["description"]) for event in latest] == [
        ("1405/09/10", "2", "ابلاغ نظریه")
    ]


@pytest.mark.parametrize("single_line", [False, True])
def test_numbered_workflow_distinguishes_notice_delivery_and_future_hearing(tmp_path, single_line):
    source = "140500000000000001"
    url = f"https://resultcase.adliran.ir/ResultCase/Details?caseNo={source}&subNo=2"
    data = {"lines": [
        "آخرین تغییر ثبت شده برای این پرونده مربوط به تاریخ 1405/09/18 است",
        "رمز وارد شده مربوط به شخص ساختگی می باشد",
        "۱-پرونده مقید به وقت نظارت به تاریخ ۱۴۰۶/۱۱/۱۴ است",
        "۲-ابلاغیه شماره ۱۴۰۵۰۰۰۰۰۰۰۰۰۰۱ مورخ ۱۴۰۵/۰۳/۲۶ در تاریخ ۱۴۰۵/۰۳/۲۷ ابلاغ و به دفتر شعبه اعاده شد",
        "۳-ابلاغیه شماره ۱۴۰۵۰۰۰۰۰۰۰۰۰۰۱ مورخ ۱۴۰۵/۰۳/۲۶ جهت حضور در تاریخ ۱۴۰۶/۰۶/۲۲ صادر شد",
        "۴-ابلاغیه مورخ ۱۴۰۵/۰۶/۲۰ جهت حضور در تاریخ ۱۴۰۶/۰۶/۲۲ صادر شد",
        "۵-در تاریخ ۱۴۰۵/۰۹/۱۸ وقت نظارت تجدید و برای تاریخ ۱۴۰۶/۱۱/۱۴ تعیین شد",
    ]}
    if single_line:
        data["lines"] = [" ".join(data["lines"])]
    record = parse_detail(data, "workflow", url)[0]
    events = record["workflow_events"]
    assert [event["row"] for event in events] == ["1", "2", "3", "4", "5"]
    assert events[1]["notice_id"] == events[2]["notice_id"] == "140500000000001"
    assert events[1]["notice_date"] == "1405/03/26"
    assert events[1]["served_date"] == "1405/03/27"
    assert "event_date" not in events[0] and "event_date" not in events[2]
    assert "notice_id" not in events[3] and events[3]["notice_date"] == "1405/06/20"
    assert "شخص ساختگی" not in record["fields"]["متن قابل مشاهده"]
    store = Store(tmp_path / "workflow.sqlite3", TestProtector())
    store.save("workflow", [record], "first")
    latest = store.case_workspace(source)["latest_workflow"]
    assert [(event["date"], event["row"]) for event in latest] == [("1405/09/18", "5")]


def test_case_workspace_browser_search_history_and_note(local):
    client, _, store, worker = local
    worker.progress = Progress()
    record = sample_records()[0]
    store.save("cases", [record], "first")
    updated = {**record, "fields": {**record["fields"], "شعبه": "شعبه تازه شهرستان نمونه"}}
    store.save("cases", [
        updated,
        {**updated, "key": "other-case-same-branch", "source_id": "140500000000000022"},
        {**record, "key": "different-branch", "source_id": "140500000000000033",
         "fields": {"شعبه": "شعبه دوم شهرستان دیگر"}},
    ], "second")
    notice_number = "140500000000000044"
    store.save("notifications", [{"key": "sample-notice", "kind": "notifications",
                                  "source_id": notice_number, "fields": {}, "subcase": "", "dates": []}], "second")

    def serve(route):
        inbound = route.request
        url = urlsplit(inbound.url)
        path = url.path + (f"?{url.query}" if url.query else "")
        response = client.request(inbound.method, path, content=inbound.post_data_buffer,
                                  headers=inbound.headers)
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers["content-type"])

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.route("http://127.0.0.1:8765/**", serve)
        page.goto("http://127.0.0.1:8765/")
        expect(page.locator("#message")).to_contain_text("برنامه آماده است")
        page.locator("#appointment-province").select_option(label="تهران")
        page.locator("#appointment-city").select_option(label="تهران")
        expect(page.locator("#appointment-status")).to_contain_text("هنوز وارد نشده")
        page.locator("#court-directory-import summary").click()
        csv = "province,city,unit\nتهران,تهران,دادگاه ساختگی اول\nتهران,تهران,دادگاه ساختگی دوم\nتهران,پاکدشت,دادگاه ساختگی پاکدشت\n"
        page.locator("#court-directory-file").set_input_files({
            "name": "synthetic.csv", "mimeType": "text/csv", "buffer": csv.encode()
        })
        page.locator("#court-directory-submit").click()
        expect(page.locator("#court-directory-status")).to_contain_text("۳ واحد جدید")
        expect(page.locator("#appointment-unit option")).to_have_count(3)
        page.locator("#appointment-unit").select_option(label="دادگاه ساختگی اول")
        page.locator("#appointment-submit").click()
        expect(page.locator("#appointment-summary")).to_contain_text("دادگاه ساختگی اول")
        page.locator("#appointment-city").select_option(label="پاکدشت")
        expect(page.locator("#appointment-unit option")).to_have_count(2)
        expect(page.locator("#appointment-unit option").last).to_have_text("دادگاه ساختگی پاکدشت")
        page.locator("#appointment-basis").select_option("case")
        page.locator("#appointment-reference").select_option(record["source_id"])
        page.locator("#appointment-submit").click()
        expect(page.locator("#appointment-summary")).to_have_text(record["source_id"])
        page.locator("#appointment-basis").select_option("notice")
        page.locator("#appointment-reference").select_option(notice_number)
        page.locator("#appointment-submit").click()
        expect(page.locator("#appointment-summary")).to_have_text(notice_number)
        assert page.url == "http://127.0.0.1:8765/"
        page.locator("#case-number").fill(record["source_id"])
        page.locator("#case-search button").click()
        expect(page.locator("#selected-case")).to_have_text(record["source_id"])
        expect(page.locator("#case-subcases")).to_contain_text("ردیف فرعی 1")
        page.locator("#case-history summary").click()
        expect(page.locator("#case-history")).to_contain_text("شعبه نمونه")
        expect(page.locator("#case-history")).to_contain_text("شعبه تازه")
        page.locator("#case-note-text").fill("یادداشت <b>محلی</b>")
        page.locator("#case-note-form button").click()
        expect(page.locator("#case-notes")).to_contain_text("یادداشت <b>محلی</b>")
        page.reload()
        expect(page.locator("#message")).to_contain_text("برنامه آماده است")
        page.locator("#appointment-province").select_option(label="تهران")
        page.locator("#appointment-city").select_option(label="تهران")
        expect(page.locator("#appointment-unit option")).to_have_count(3)
        page.locator("#records").get_by_role("button", name=record["source_id"]).click()
        expect(page.locator("#case-notes")).to_contain_text("یادداشت <b>محلی</b>")
        browser.close()


@pytest.mark.parametrize('url', ['http://my.adliran.ir/', 'https://adliran.ir.evil.example/',
                                 'https://fakeadliran.ir/', 'https://user:pass@my.adliran.ir/',
                                 'file:///C:/private', 'https://adliran.ir:9000/'])
def test_reject_nonofficial_or_insecure_urls(url):
    assert not official_url(url)


def test_never_keep_private_url_parts():
    assert safe_source('https://resultcase.adliran.ir/private-id?casePNo=123456#token') == 'https://resultcase.adliran.ir/'


def test_normalizes_digits_and_omits_secrets():
    records, stats = parse_tables(sample_tables(), 'cases')
    assert len(records) == 1
    assert records[0]['source_id'] == '14050000000000000'
    assert records[0]['subcase'] == '1'
    assert records[0]['dates'][0]['value'] == '1405/09/20'
    assert 'کد ملی' not in records[0]['fields']
    assert 'secret' not in json.dumps(records)


def test_ignores_unlabelled_numbers_and_mismatched_rows():
    records, stats = parse_tables([{'headers': ['عنوان'], 'rows': [['14050000000000000']]},
                                  {'headers': ['شماره پرونده', 'ردیف فرعی'], 'rows': [['14050000000000000']]}], 'cases')
    assert not records
    assert stats['skipped_rows'] == 2


def test_deduplication_and_subcases():
    tables = sample_tables()
    tables[0]['rows'] *= 2
    assert len(parse_tables(tables, 'cases')[0]) == 1
    tables[0]['rows'].append(['۱۴۰۵۰۰۰۰۰۰۰۰۰۰۰۰۰', '۲', 'شعبه نمونه', '', '', ''])
    assert len(parse_tables(tables, 'cases')[0]) == 2


def test_notification_id_distinct_from_case_id():
    records, _ = parse_tables([{'headers': ['شماره پرونده', 'شماره ابلاغیه'],
                               'rows': [['14050000000000000', '140500000000001']]}], 'notifications')
    assert records[0]['source_id'] == '140500000000001'


def test_detail_section_and_private_url_redaction():
    url = 'https://resultcase.adliran.ir/ResultCase/CaseListWithPasswordByCaseNo?caseNo=14050000000000000&subNo=2&casePNo=123456'
    records = parse_detail({'lines': ['خلاصه پرونده', 'شعبه نمونه', 'تاریخ جلسه: ۱۴۰۵/۰۹/۲۰', 'رمز پرونده: 123456', 'متن نمونه 123456']}, 'overview', url)
    records = redact_url_secrets(records, [url])
    assert records[0]['kind'] == 'overview'
    assert records[0]['subcase'] == '2'
    assert '123456' not in json.dumps(records)
    assert 'casePNo' not in json.dumps(records)
    assert records[0]['dates'][0]['status'] == 'needs_review'


def test_detail_needs_case_identity():
    assert not parse_detail({'lines': ['پرونده آزمایشی']}, 'workflow', 'https://resultcase.adliran.ir/')


def test_detail_preserves_long_case_number_from_visible_label():
    records = parse_detail({'lines': ['شماره پرونده: ۱۴۰۵۰۰۰۰۰۰۰۰۰۰۰۰۰۰', 'شعبه نمونه']},
                           'overview', 'https://resultcase.adliran.ir/ResultCase/View')
    assert records[0]['source_id'] == '140500000000000000'


def test_store_repeated_capture_and_change_history(tmp_path):
    store = Store(tmp_path/'local.db', TestProtector())
    records = sample_records()
    assert store.save('cases', records, 'first')['added'] == 1
    assert store.save('cases', records, 'second')['unchanged'] == 1
    changed = copy.deepcopy(records)
    changed[0]['fields']['شعبه'] = 'شعبه اصلاح شده'
    assert store.save('cases', changed, 'third')['changed'] == 1
    assert len(store.records()) == 1
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM history').fetchone()[0] == 1
    # Failed/empty captures never imply deletion.
    store.save('cases', [], 'empty')
    assert len(store.records()) == 1


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI')
def test_dpapi_roundtrip_and_encrypted_database(tmp_path):
    protector = WindowsProtector()
    secret = 'متن محرمانه ساختگی برای آزمایش'.encode()
    encrypted = protector.encrypt(secret)
    assert encrypted != secret
    assert protector.decrypt(encrypted) == secret
    store = Store(tmp_path/'encrypted.db', protector)
    store.save('cases', sample_records(), 'test')
    assert b'14050000000000000' not in (tmp_path/'encrypted.db').read_bytes()
    assert len(store.records()) == 1


def test_store_clear_removes_history_and_records(tmp_path):
    store = Store(tmp_path/'local.db', TestProtector())
    store.save('cases', sample_records(), 'test')
    store.clear()
    assert store.records() == []
    assert store.summary()['runs'] == []


def test_api_preview_then_save_is_idempotent(local):
    client, headers, store, browser = local
    response = client.post('/api/preview', headers=headers, json={'kind': 'cases', 'page_id': '1'})
    assert response.status_code == 200
    assert store.records() == []
    preview_id = response.json()['preview_id']
    saved = client.post('/api/save', headers=headers, json={'preview_id': preview_id})
    assert saved.json()['added'] == 1
    assert client.post('/api/save', headers=headers, json={'preview_id': preview_id}).status_code == 409
    again = client.post('/api/preview', headers=headers, json={'kind': 'cases', 'page_id': '1'}).json()
    assert client.post('/api/save', headers=headers, json={'preview_id': again['preview_id']}).json()['unchanged'] == 1


def test_api_requires_local_token_and_same_origin(local):
    client, headers, *_ = local
    assert client.get('/api/records').status_code == 403
    assert client.get('/api/records', headers={**headers, 'Origin': 'https://evil.example'}).status_code == 403
    assert client.get('/', headers={'Host': 'evil.example:8765'}).status_code == 403
    assert client.post('/api/browser/open', headers={'X-Local-Token': headers['X-Local-Token']}, json={'target': 'cases'}).status_code == 403
    assert client.get('/api/records', headers=headers).status_code == 200


def test_api_never_accepts_credentials_or_arbitrary_urls(local):
    client, headers, *_ = local
    response = client.post('/api/browser/open', headers=headers, json={'target': 'cases', 'password': 'DO-NOT-REFLECT'})
    assert response.status_code == 422
    assert 'DO-NOT-REFLECT' not in response.text
    assert client.post('/api/browser/open', headers=headers, json={'target': 'cases', 'url': 'http://evil.example/'}).status_code == 422


def test_api_browser_error_is_explicit_and_does_not_save(local):
    client, headers, store, browser = local
    browser.failure = BrowserProblem('ابتدا وارد شوید.', 'needs_login')
    response = client.post('/api/preview', headers=headers, json={'kind': 'cases', 'page_id': '1'})
    assert response.status_code == 409
    assert response.json()['code'] == 'needs_login'
    assert not store.records()


def test_api_disconnect_invalidates_pending_preview(local):
    client, headers, *_ = local
    preview_id = client.post('/api/preview', headers=headers, json={'kind': 'cases', 'page_id': '1'}).json()['preview_id']
    assert client.post('/api/browser/disconnect', headers=headers, json={}).status_code == 200
    assert client.post('/api/save', headers=headers, json={'preview_id': preview_id}).status_code == 409


def test_api_discard_removes_preview_without_saving(local):
    client, headers, store, _ = local
    preview_id = client.post('/api/preview', headers=headers, json={'kind': 'cases', 'page_id': '1'}).json()['preview_id']
    assert client.post('/api/preview/discard', headers=headers, json={'preview_id': preview_id}).status_code == 200
    assert client.post('/api/save', headers=headers, json={'preview_id': preview_id}).status_code == 409
    assert not store.records()


def test_api_clear_requires_explicit_confirmation(local):
    client, headers, store, _ = local
    store.save('cases', sample_records(), 'test')
    assert client.post('/api/data/clear', headers=headers, json={}).status_code == 422
    assert store.records()
    assert client.post('/api/data/clear', headers=headers, json={'confirmation': 'حذف داده‌های محلی'}).status_code == 200
    assert store.records() == []


def test_security_headers_and_no_swallowed_token(local):
    client, headers, *_ = local
    response = client.get('/')
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-frame-options'] == 'DENY'
    assert '__LOCAL_TOKEN__' not in response.text
    assert client.get('/api/health').json()['ok']
