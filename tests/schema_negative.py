"""schema.sql 的负控：每条断言都必须红。Armand 预审的两个 NULL 洞 + cites 非空。
用法: python tests/schema_negative.py   (只读, :memory:)
"""
import sqlite3, pathlib, sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING

DDL = (pathlib.Path(__file__).parent.parent / "schema.sql").read_text(encoding="utf-8")

def fresh():
    db = sqlite3.connect(":memory:")
    db.executescript(DDL)
    return db

def rec(db, sent_at, rowid=7):
    db.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,
                  captured_at,evidence,manifest_sha,imported_at) values
                  ('qq','c1',?,?, 'h','h12','2026-01-01T00:00:12+08:00','observed','m','now')""",
               (sent_at, rowid))

def task(db, item, origin_ref, due, status="todo"):
    db.execute("insert or ignore into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at) values (?,?,?,?,?,?,?,?)",
               (item, "task", "cited", '[{"conv_id":"c1","sent_at":"t","rowid":1,"hash12":"x"}]', "{}", "v1", "now", "now"))
    db.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) values (?,?,?,?,?)",
               (item, "sha", origin_ref, due, status))

def expect_fail(label, fn):
    db = fresh()
    try:
        fn(db); print(f"FAIL  {label}: 没有报错（应当红）"); return 1
    except sqlite3.IntegrityError as e:
        print(f"ok    {label}: {e}"); return 0

def expect_ok(label, fn):
    db = fresh()
    try:
        fn(db); print(f"ok    {label}"); return 0
    except sqlite3.Error as e:
        print(f"FAIL  {label}: 不该报错 {e}"); return 1

def dup_null_ts(db):
    rec(db, None); rec(db, None)

def dup_due(db):
    task(db, "a", "r1", "2026-01-02"); task(db, "b", "r1", "2026-01-02")

def dup_nodue(db):
    task(db, "a", "r1", None); task(db, "b", "r1", None)

def cited_empty(db):
    db.execute("insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at) values ('x','task','cited','[]','{}','v1','n','n')")

def owner_authored_ok(db):
    db.execute("insert into derived(item_id,kind,origin,cites,pinned,authored_by,authored_at,payload,derive_version,created_at,updated_at) values ('y','task','owner_authored','[]',1,'owner','2026-01-01','{}','v1','n','n')")

def completed_then_new(db):
    task(db, "a", "r1", "2026-01-02", "done")
    task(db, "b", "r1", "2026-01-02", "todo")

def bad_platform(db):
    db.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,evidence,manifest_sha,imported_at)
                  values ('synthetic','c1','t',1,'h','h','t','observed','m','n')""")

def bad_coverage(db):
    db.execute("insert into watermarks(platform,conv_id,coverage,manifest_sha,last_scan_at) values ('qq','c1','full','m','n')")

def confirmed_not_owner(db):
    db.execute("insert into person_link(person_a,person_b,cites,state,decided_by,decided_at) values ('a','b','[]','confirmed','jack','n')")

def inv_incomplete(db):
    db.execute("insert into derived(item_id,kind,origin,cites,invalidated,payload,derive_version,created_at,updated_at) values ('x','task','cited','[{\"rowid\":1}]',1,'{}','v1','n','n')")

def inv_dangling_reason(db):
    db.execute("insert into derived(item_id,kind,origin,cites,invalidated,invalidated_reason,payload,derive_version,created_at,updated_at) values ('x','task','cited','[{\"rowid\":1}]',0,'row_gone','{}','v1','n','n')")

def inv_complete_ok(db):
    db.execute("insert into derived(item_id,kind,origin,cites,invalidated,invalidated_at,invalidated_reason,payload,derive_version,created_at,updated_at) values ('x','task','cited','[{\"rowid\":1}]',1,'2026-01-02','row_gone','{}','v1','n','n')")

def bad_disposition(db):
    db.execute("""insert into derived(item_id,kind,origin,cites,invalidated,invalidated_at,invalidated_reason,
                  verify_disposition,payload,derive_version,created_at,updated_at)
                  values ('x','task','cited','[{"rowid":1}]',1,'2026-01-02','row_gone','bogus','{}','v1','n','n')""")

def bad_scope(db):
    db.execute("""insert into watermarks(platform,conv_id,coverage,scope,manifest_sha,last_scan_at)
                  values ('qq','c1','partial','global','m','n')""")

def bad_completeness(db):
    db.execute("""insert into watermarks(platform,conv_id,coverage,platform_completeness,manifest_sha,last_scan_at)
                  values ('qq','c1','partial','complete','m','n')""")

def complete_with_gaps(db):
    db.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                  missing_pages,manifest_sha,last_scan_at)
                  values ('qq','c1','partial','account_visible','complete_in_scope',3,'m','n')""")

if __name__ == "__main__":
    rc = 0
    rc += expect_fail("洞1 sent_at=NULL 重复导入必须被拒", dup_null_ts)
    rc += expect_fail("due 相同活跃任务重复必须被拒", dup_due)
    rc += expect_fail("洞2 due=NULL 活跃任务重复必须被拒", dup_nodue)
    rc += expect_fail("origin=cited 且 cites=[] 必须被拒", cited_empty)
    rc += expect_fail("platform=synthetic 必须被拒", bad_platform)
    rc += expect_fail("coverage=full 必须被拒", bad_coverage)
    rc += expect_fail("scope 非 account_visible 必须被拒", bad_scope)
    rc += expect_fail("platform_completeness 非枚举值必须被拒", bad_completeness)
    rc += expect_ok("platform_completeness=most_plus_incremental 必须放行",
                    lambda db: db.execute("""insert into watermarks(platform,conv_id,coverage,
                        platform_completeness,manifest_sha,last_scan_at)
                        values ('wechat','c9','partial','most_plus_incremental','m','n')"""))
    rc += expect_fail("旧别名 most_incremental 不再被接受（库里只存一种拼法）",
                      lambda db: db.execute("""insert into watermarks(platform,conv_id,coverage,
                        platform_completeness,manifest_sha,last_scan_at)
                        values ('qq','c8','partial','most_incremental','m','n')"""))
    rc += expect_fail("complete_in_scope 且 missing_pages>0 必须被拒（同口径）", complete_with_gaps)
    rc += expect_fail("person_link confirmed 非 owner 必须被拒", confirmed_not_owner)
    rc += expect_fail("verify_disposition 非法值必须被拒", bad_disposition)
    rc += expect_fail("invalidated=1 但缺 at/reason 必须被拒", inv_incomplete)
    rc += expect_fail("invalidated=0 却带 reason 必须被拒", inv_dangling_reason)
    rc += expect_ok("失效三件套齐全 必须放行", inv_complete_ok)
    rc += expect_ok("owner_authored 空 cites + owner 齐备 必须放行", owner_authored_ok)
    rc += expect_ok("done 后可新增同键任务 必须放行", completed_then_new)
    print("FAILS", rc)
    sys.exit(1 if rc else 0)
