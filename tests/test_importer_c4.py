"""C4 两分支：有 sent_at / 无 sent_at，都必须"内容变了 -> 冲突表有记录 + 退码 3"。"""
import sqlite3, pathlib, sys, json
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from importer import import_records, exit_code

ROOT = pathlib.Path(__file__).parent.parent

def db():
    c = sqlite3.connect(":memory:"); c.row_factory = sqlite3.Row
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8")); return c

def rec(sent_at, hash12, body, rowid=1):
    return dict(platform="qq", conv_id="c1", sent_at=sent_at, rowid=rowid, sender_id="u1",
                body=body, content_hash=hash12 + "0" * 52, hash12=hash12, captured_at="2026-01-01T00:00:12+08:00",
                evidence="observed", manifest_sha="m")

def derive_item(c, cites):
    c.execute("insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at) values (?,?,?,?,?,?,?,?)",
              ("i1", "profile", "cited", json.dumps(cites), "{}", "v1", "n", "n"))

def case(label, sent_at, expect_conflict):
    c = db(); fails = 0
    ts = sent_at or ""
    derive_item(c, [{"conv_id": "c1", "sent_at": ts, "rowid": 1, "hash12": "h1"}])
    s1 = import_records(c, [rec(sent_at, "h1", "原文")]); s2 = import_records(c, [rec(sent_at, "h2", "改过的正文")])
    conflicts = c.execute("select count(*) from record_conflicts").fetchone()[0]
    inval = c.execute("select invalidated, invalidated_reason from derived where item_id='i1'").fetchone()
    rc = exit_code(s2, False)
    ok = (s1["inserted"] == 1 and s2["conflicts"] == 1 and rc == 3 and conflicts == 1
          and inval["invalidated"] == 1 and inval["invalidated_reason"] == "row_changed")
    print(("ok   " if ok else "FAIL ") + f"{label}: insert={s1['inserted']} conflict={s2['conflicts']} exit={rc} conflicts_rows={conflicts} invalidated={inval['invalidated']}/{inval['invalidated_reason']}")
    return 0 if ok else 1

def idempotent():
    c = db(); fails = 0
    r = rec("2026-01-01T00:00:10+08:00", "h1", "原文")
    s = [import_records(c, [r]) for _ in range(3)]
    n = c.execute("select count(*) from records").fetchone()[0]
    ok = s[0]["inserted"] == 1 and s[1]["noop"] == 1 and s[2]["noop"] == 1 and n == 1
    print(("ok   " if ok else "FAIL ") + f"三次数一致: inserted/noop={[x['inserted'] for x in s]}/{n} rows={n}")
    return 0 if ok else 1

def accept_path():
    c = db()
    import_records(c, [rec("2026-01-01T00:00:10+08:00", "h1", "原文")])
    s = import_records(c, [rec("2026-01-01T00:00:10+08:00", "h2", "改过的正文")], accept_conflicts=True)
    oldbody = c.execute("select old_body, accepted_at from record_conflicts").fetchone()
    ok = s["accepted"] == 1 and oldbody["old_body"] == "原文" and oldbody["accepted_at"] is not None
    print(("ok   " if ok else "FAIL ") + f"--accept-conflicts 保留旧正文: {oldbody['old_body']!r}")
    return 0 if ok else 1

if __name__ == "__main__":
    rc = 0
    rc += case("有 sent_at 的行内容变了", "2026-01-01T00:00:10+08:00", True)
    rc += case("无 sent_at 的行内容变了（Armand 16:59 指出的分支）", None, True)
    rc += idempotent()
    rc += accept_path()
    print("FAILS", rc); sys.exit(1 if rc else 0)
