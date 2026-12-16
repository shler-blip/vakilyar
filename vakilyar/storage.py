from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sqlite3

from .extract import identifier, notice_case_number
from .scope import jalali_date


CASE_KINDS = ("cases", "overview", "workflow", "subcases")
HISTORY_PAGE_SIZE = 20


def latest_workflow(records):
    dated = []
    for record in records:
        for event in record.get("workflow_events", []):
            try:
                source_date = event.get("event_date") or event.get("notice_date") or ""
                date = jalali_date(source_date.replace(".", "/"))
            except ValueError:
                continue
            dated.append({"date": date, "subcase": record["subcase"], **event})
    latest = max((event["date"] for event in dated), default=None)
    return [event for event in dated if event["date"] == latest]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path, protector):
        self.path = path
        self.protector = protector
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    key TEXT PRIMARY KEY, kind TEXT NOT NULL, payload BLOB NOT NULL,
                    digest TEXT NOT NULL, created_at TEXT NOT NULL, last_seen TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY, record_key TEXT NOT NULL,
                    payload BLOB NOT NULL, replaced_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, captured_at TEXT NOT NULL,
                    saved_at TEXT NOT NULL, total INTEGER NOT NULL, added INTEGER NOT NULL,
                    changed INTEGER NOT NULL, unchanged INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_reports (
                    id TEXT PRIMARY KEY, finished_at TEXT NOT NULL,
                    status TEXT NOT NULL, payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_workspace_key (
                    id INTEGER PRIMARY KEY CHECK (id = 1), payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_record_index (
                    record_key TEXT PRIMARY KEY, case_ref BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS case_record_lookup ON case_record_index(case_ref);
                CREATE INDEX IF NOT EXISTS history_record_lookup ON history(record_key, id);
                CREATE TABLE IF NOT EXISTS case_notes (
                    id TEXT PRIMARY KEY, case_ref BLOB NOT NULL,
                    payload BLOB NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS case_note_lookup ON case_notes(case_ref);
                CREATE TABLE IF NOT EXISTS court_directory (
                    city_code TEXT NOT NULL, unit TEXT NOT NULL,
                    PRIMARY KEY (city_code, unit)
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            key = db.execute("SELECT payload FROM case_workspace_key WHERE id=1").fetchone()
            if key:
                self.case_key = self.protector.decrypt(key["payload"])
            else:
                self.case_key = secrets.token_bytes(32)
                db.execute("INSERT INTO case_workspace_key VALUES (1, ?)",
                           (self.protector.encrypt(self.case_key),))
                for row in db.execute(
                    "SELECT payload FROM records WHERE kind IN (?, ?, ?, ?)", CASE_KINDS
                ):
                    self._index_case_record(db, self._decode(row["payload"]))

    def _decode(self, payload):
        return json.loads(self.protector.decrypt(payload))

    def _case_ref(self, case_number):
        return hmac.digest(self.case_key, case_number.encode(), "sha256")

    def _index_case_record(self, db, record):
        case_number = identifier(record.get("source_id", ""))
        if case_number:
            db.execute("INSERT OR REPLACE INTO case_record_index VALUES (?, ?)",
                       (record["key"], self._case_ref(case_number)))
        else:
            db.execute("DELETE FROM case_record_index WHERE record_key=?", (record["key"],))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, kind: str, records: list[dict], captured_at: str) -> dict:
        counts = {"total": len(records), "added": 0, "changed": 0, "unchanged": 0}
        stamp = now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for record in records:
                raw = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
                digest = hashlib.sha256(raw).hexdigest()
                old = db.execute("SELECT * FROM records WHERE key=?", (record["key"],)).fetchone()
                if old and old["digest"] == digest:
                    db.execute("UPDATE records SET last_seen=? WHERE key=?", (stamp, record["key"]))
                    counts["unchanged"] += 1
                    continue
                payload = self.protector.encrypt(raw)
                if old:
                    db.execute("INSERT INTO history(record_key,payload,replaced_at) VALUES (?,?,?)",
                               (record["key"], old["payload"], stamp))
                    db.execute("UPDATE records SET payload=?,digest=?,last_seen=?,updated_at=? WHERE key=?",
                               (payload, digest, stamp, stamp, record["key"]))
                    counts["changed"] += 1
                else:
                    db.execute("INSERT INTO records VALUES (?,?,?,?,?,?,?)",
                               (record["key"], kind, payload, digest, stamp, stamp, stamp))
                    counts["added"] += 1
                if kind in CASE_KINDS:
                    self._index_case_record(db, record)
            db.execute("INSERT INTO runs(kind,captured_at,saved_at,total,added,changed,unchanged) VALUES (?,?,?,?,?,?,?)",
                       (kind, captured_at, stamp, counts["total"], counts["added"], counts["changed"], counts["unchanged"]))
        return counts

    def case_workspace(self, case_number, *, history_offset=0):
        case_ref = self._case_ref(case_number)
        with self.connection() as db:
            db.execute("BEGIN")
            rows = db.execute("""
                SELECT r.payload, r.last_seen FROM case_record_index i
                JOIN records r ON r.key = i.record_key
                WHERE i.case_ref = ? ORDER BY r.kind, r.key
            """, (case_ref,)).fetchall()
            if not rows:
                return None
            versions = db.execute("""
                SELECT h.payload, h.replaced_at, COALESCE((
                    SELECT next.payload FROM history next
                    WHERE next.record_key = h.record_key AND next.id > h.id
                    ORDER BY next.id LIMIT 1
                ), r.payload) AS next_payload
                FROM case_record_index i
                JOIN records r ON r.key = i.record_key
                JOIN history h ON h.record_key = i.record_key
                WHERE i.case_ref = ? ORDER BY h.id DESC LIMIT ? OFFSET ?
            """, (case_ref, HISTORY_PAGE_SIZE + 1, history_offset)).fetchall()
            notes = db.execute("""
                SELECT id, payload, created_at FROM case_notes
                WHERE case_ref = ? ORDER BY created_at DESC, rowid DESC
            """, (case_ref,)).fetchall()

        history = []
        for version in versions[:HISTORY_PAGE_SIZE]:
            before = self._decode(version["payload"])
            after = self._decode(version["next_payload"])
            old_fields, new_fields = before["fields"], after["fields"]
            changes = [
                {"field": field, "before": old_fields.get(field), "after": new_fields.get(field)}
                for field in sorted(old_fields.keys() | new_fields.keys())
                if old_fields.get(field) != new_fields.get(field)
            ]
            history.append({"kind": before["kind"], "subcase": before["subcase"],
                            "replaced_at": version["replaced_at"], "changes": changes})
        records = [dict(self._decode(row["payload"]), last_seen=row["last_seen"]) for row in rows]
        return {"case_number": case_number, "records": records, "history": history,
                "history_offset": history_offset, "history_page_size": HISTORY_PAGE_SIZE,
                "more_history": len(versions) > HISTORY_PAGE_SIZE,
                "latest_workflow": latest_workflow(records),
                "notes": [self._note(row) for row in notes]}

    def _note(self, row):
        return {"id": row["id"], "text": self.protector.decrypt(row["payload"]).decode(),
                "created_at": row["created_at"]}

    def add_case_note(self, case_number, note_id, text):
        case_ref = self._case_ref(case_number)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM case_record_index WHERE case_ref=?", (case_ref,)).fetchone():
                return None
            db.execute("""
                INSERT INTO case_notes VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
            """, (note_id, case_ref, self.protector.encrypt(text.encode()), now()))
            row = db.execute("SELECT * FROM case_notes WHERE id=?", (note_id,)).fetchone()
            if row["case_ref"] != case_ref:
                raise ValueError("Note ID already used")
            note = self._note(row)
            if note["text"] != text:
                raise ValueError("Note ID already used")
            return note

    def records(self, kind: str | None = None) -> list[dict]:
        query = "SELECT payload,last_seen,updated_at FROM records"
        args = ()
        if kind:
            query += " WHERE kind=?"
            args = (kind,)
        query += " ORDER BY last_seen DESC, key LIMIT 500"
        with self.connection() as db:
            rows = db.execute(query, args).fetchall()
        return [dict(json.loads(self.protector.decrypt(row["payload"])),
                     last_seen=row["last_seen"], updated_at=row["updated_at"]) for row in rows]

    def summary(self) -> dict:
        with self.connection() as db:
            counts = {row["kind"]: row["n"] for row in db.execute("SELECT kind,count(*) n FROM records GROUP BY kind")}
            runs = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20")]
            reports = [json.loads(self.protector.decrypt(row['payload'])) for row in db.execute('SELECT payload FROM sync_reports ORDER BY finished_at DESC LIMIT 10')]
        return {"counts": counts, "runs": runs, 'sync_reports': reports}

    def save_sync_report(self, state):
        if not state.get('id'):
            return
        keys=('id','status','message','started_at','finished_at','requested_scope','coverage','pages','processed','total','saved','added','changed','unchanged','issues','coverage_complete')
        report={key:state.get(key) for key in keys}
        payload=self.protector.encrypt(json.dumps(report,ensure_ascii=False,sort_keys=True).encode())
        with self.connection() as db:
            db.execute('INSERT OR REPLACE INTO sync_reports VALUES (?,?,?,?)',
                       (state['id'],state.get('finished_at') or now(),state['status'],payload))

    def record_page(self, kind=None, category=None, *, notice_status=None, offset=0, limit=200):
        query='SELECT payload,last_seen,updated_at FROM records'
        args=()
        if kind:
            query+=' WHERE kind=?'
            args=(kind,)
        query+=' ORDER BY last_seen DESC,key'
        with self.connection() as db:
            if category or notice_status:
                rows=db.execute(query,args).fetchall()
                records=[self._page_record(row) for row in rows]
                if category:
                    records=[row for row in records if category in (row.get('case_categories') or ['unknown'])]
                if notice_status:
                    records=[row for row in records if row["kind"] == "notifications"
                             and notice_status == row.get("notice_status", "unknown")]
                return {'records':records[offset:offset+limit],'total':len(records),'offset':offset,'limit':limit}
            total=db.execute('SELECT count(*) FROM records'+(' WHERE kind=?' if kind else ''),args).fetchone()[0]
            rows=db.execute(query+' LIMIT ? OFFSET ?',args+(limit,offset)).fetchall()
        records=[self._page_record(row) for row in rows]
        return {'records':records,'total':total,'offset':offset,'limit':limit}

    def _page_record(self, row):
        record = self._decode(row["payload"])
        if record["kind"] == "notifications" and "case_number" not in record:
            record["case_number"] = notice_case_number(record["fields"])
        return dict(record, last_seen=row["last_seen"], updated_at=row["updated_at"])

    def appointment_references(self):
        numbers = {"cases": set(), "notifications": set()}
        with self.connection() as db:
            for row in db.execute("SELECT kind, payload FROM records WHERE kind IN ('cases', 'notifications')"):
                number = identifier(self._decode(row["payload"]).get("source_id", ""))
                if number:
                    numbers[row["kind"]].add(number)
        return {kind: sorted(values) for kind, values in numbers.items()}

    def judicial_units(self, city_code):
        with self.connection() as db:
            return [row["unit"] for row in db.execute(
                "SELECT unit FROM court_directory WHERE city_code=? ORDER BY unit", (city_code,)
            )]

    def import_judicial_units(self, units):
        with self.connection() as db:
            return db.executemany("INSERT OR IGNORE INTO court_directory VALUES (?, ?)", units).rowcount

    def clear(self):
        with self.connection() as db:
            db.execute("PRAGMA secure_delete=ON")
            for table in ("records", "history", "runs", "sync_reports", "case_record_index", "case_notes"):
                db.execute(f"DELETE FROM {table}")
        with self.connection() as db:
            db.execute("VACUUM")
