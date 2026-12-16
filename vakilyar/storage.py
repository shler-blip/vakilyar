from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3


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
            """)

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
            db.execute("INSERT INTO runs(kind,captured_at,saved_at,total,added,changed,unchanged) VALUES (?,?,?,?,?,?,?)",
                       (kind, captured_at, stamp, counts["total"], counts["added"], counts["changed"], counts["unchanged"]))
        return counts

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

    def record_page(self, kind=None, category=None, *, offset=0, limit=200):
        query='SELECT payload,last_seen,updated_at FROM records'
        args=()
        if kind:
            query+=' WHERE kind=?'
            args=(kind,)
        query+=' ORDER BY last_seen DESC,key'
        with self.connection() as db:
            if category:
                rows=db.execute(query,args).fetchall()
                records=[dict(json.loads(self.protector.decrypt(row['payload'])),last_seen=row['last_seen'],updated_at=row['updated_at']) for row in rows]
                records=[row for row in records if category in (row.get('case_categories') or ['unknown'])]
                return {'records':records[offset:offset+limit],'total':len(records),'offset':offset,'limit':limit}
            total=db.execute('SELECT count(*) FROM records'+(' WHERE kind=?' if kind else ''),args).fetchone()[0]
            rows=db.execute(query+' LIMIT ? OFFSET ?',args+(limit,offset)).fetchall()
        records=[dict(json.loads(self.protector.decrypt(row['payload'])),last_seen=row['last_seen'],updated_at=row['updated_at']) for row in rows]
        return {'records':records,'total':total,'offset':offset,'limit':limit}

    def clear(self):
        with self.connection() as db:
            db.execute("PRAGMA secure_delete=ON")
            for table in ("records", "history", "runs", 'sync_reports'):
                db.execute(f"DELETE FROM {table}")
        with self.connection() as db:
            db.execute("VACUUM")
