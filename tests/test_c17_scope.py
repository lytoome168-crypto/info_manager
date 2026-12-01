"""C17 精确口径：resolved 项零写入；失效项只动允许键；复活是显式命令且有审计。"""
import json, sqlite3, pathlib, sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from verify_cites import apply_verification, verify_all, revive_item, resurrection_candidates

ROOT = pathlib.Path(__file__).parent.parent
T = "2026-01-01T00:00:10+08:00"

def db():
    c = sqlite3.connect(":memory:"); c.row_factory = sqlite3.Row
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    c.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                 evidence,manifest_sha,imported_at) values ('qq','c1',?,1,'aaaa','aaaa','t','observed','m','n')""", (T,))
    return c

def item(iid, cites):
    c = db()
    c.execute("""insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at)
                 values (?,?,?,?,?,?,?,?)""", (iid, "profile", "cited", json.dumps(cites), "{}", "v1", "T0", "T0"))
    return c

def snapshot(c, iid):
    return dict(c.execute("select * from derived where item_id=?", (iid,)).fetchone())

def ok(label, cond): print(("ok   " if cond else "FAIL ") + label); return 0 if cond else 1

def main():
    rc = 0
    # 1) resolved 项：整行零变化（含 updated_at）
    c = item("i1", [{"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"}])
    before = snapshot(c, "i1")
    row = dict(before); row["cites"] = json.loads(row["cites"])
    apply_verification(c, [row])
    after = snapshot(c, "i1")
    rc += ok("resolved 项整行逐字节不变（updated_at 也没刷）", before == after)

    # 2) 失效项：只动允许集合
    c2 = item("i2", [{"conv_id": "c1", "sent_at": "2026-02-02T00:00:00+08:00", "rowid": 9, "hash12": "ffff"}])
    before2 = snapshot(c2, "i2")
    row2 = dict(before2); row2["cites"] = json.loads(row2["cites"])
    apply_verification(c2, [row2])
    after2 = snapshot(c2, "i2")
    changed = {k for k in before2 if before2[k] != after2[k]}
    allowed = {"invalidated", "invalidated_at", "invalidated_reason", "verify_disposition", "updated_at"}
    rc += ok(f"失效项只动允许集合（实际 {sorted(changed)}）", changed <= allowed and "invalidated" in changed)

    # 3) 复活：终态 + 显式命令 + 审计
    c3 = item("i3", [{"conv_id": "c1", "sent_at": "2026-03-03T00:00:00+08:00", "rowid": 9, "hash12": "ffff"}])
    row3 = dict(snapshot(c3, "i3")); row3["cites"] = json.loads(row3["cites"])
    apply_verification(c3, [row3])
    rc += ok("失效后不会被 verify 自动复活", snapshot(c3, "i3")["invalidated"] == 1)
    # 源行回来（补抓），再 verify：仍保持失效，但被列为 resurrection_candidate
    c3.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at) values ('qq','c1','2026-03-03T00:00:00+08:00',9,'ffff','ffff','t','observed','m','n')""")
    cur = dict(snapshot(c3, "i3")); cur["cites"] = json.loads(cur["cites"])
    rep = verify_all(c3, [cur])
    cands = resurrection_candidates(c3, [cur])
    rc += ok("源回来后仍标失效（终态）且进 resurrection_candidates.full",
             snapshot(c3, "i3")["invalidated"] == 1 and cands["full"] == ["i3"] and cands["partial"] == [])

    # 部分恢复 -> 只进 partial_resolved，不给 revive 入口（Carter 17:28）
    c4 = db()
    c4.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at) values ('qq','c2','2026-05-05T00:00:00+08:00',2,'gggg','gggg','t','observed','m','n')""")
    cites4 = [{"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"},
              {"conv_id": "c2", "sent_at": "2026-06-06T00:00:00+08:00", "rowid": 3, "hash12": "ffff"}]
    c4.execute("""insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at)
                  values ('i4','profile','cited',?,'{}','v1','T0','T0')""", (json.dumps(cites4),))
    c4.execute("update derived set invalidated=1, invalidated_at='T1', invalidated_reason='row_gone' where item_id='i4'")
    cur4 = dict(snapshot(c4, "i4")); cur4["cites"] = json.loads(cur4["cites"])
    c4b = resurrection_candidates(c4, [cur4])
    rc += ok("部分恢复 -> 进 partial_resolved、不进 full",
             c4b["full"] == [] and c4b["partial"] == ["i4"])

    # row_changed 不得进 resurrection_candidates（Carter 18:30）
    c5 = db()
    c5.execute("""insert into derived(item_id,kind,origin,cites,invalidated,invalidated_at,invalidated_reason,
                  payload,derive_version,created_at,updated_at)
                  values ('i5','profile','cited',?,1,'T1','row_changed','{}','v1','T0','T0')""",
               (json.dumps([{"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"}]),))
    c5b = resurrection_candidates(c5, ["i5"])
    rc += ok("row_changed -> 只进 pending_conflict，不进 full/partial",
             c5b["full"] == [] and c5b["partial"] == [] and c5b["pending_conflict"] == ["i5"])
    n = revive_item(c3, "i3", "owner", "源行补抓回来，显式恢复")["cleared"]
    row_after = snapshot(c3, "i3")
    audit = c3.execute("select actor, action, item_id from audit_log where item_id='i3'").fetchone()
    rc += ok("显式 revive 清空四列", n == 1 and row_after["invalidated"] == 0
             and row_after["invalidated_reason"] is None and row_after["verify_disposition"] is None)
    rc += ok("revive 留审计（谁/何时/哪一项）", audit["actor"] == "owner" and audit["action"] == "revive")

    # C17c：存在未处理冲突时 revive 必须拒绝
    from derive_apply import ReviveBlocked
    c6 = db()
    c6.execute("""insert into record_conflicts(platform,conv_id,sent_at,rowid,old_hash12,new_hash12,
                  old_body,detected_at,accepted_at) values ('qq','c1',?,1,'aaaa','ffff','old','T',NULL)""", (T,))
    c6.execute("""insert into derived(item_id,kind,origin,cites,invalidated,invalidated_at,invalidated_reason,
                  payload,derive_version,created_at,updated_at)
                  values ('i6','profile','cited',?,1,'T1','row_changed','{}','v1','T0','T0')""",
               (json.dumps([{"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"}]),))
    try:
        revive_item(c6, "i6", "owner", "试图恢复")
        rc += ok("C17c 未处理冲突时 revive 必须拒绝", False)
    except ReviveBlocked:
        rc += ok("C17c 未处理冲突时 revive 必须拒绝", True)
    rc += ok("C17c 拒绝后 invalidated 仍为 1",
             c6.execute("select invalidated from derived where item_id='i6'").fetchone()[0] == 1)

    # C17d：调用方不设 row_factory 也不能崩（位置索引，不改调用方的连接行为）
    c7 = sqlite3.connect(":memory:")          # 故意不设 Row
    c7.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    c7.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at) values ('qq','c1',?,1,'aaaa','aaaa','t','observed','m','n')""", (T,))
    c7.execute("""insert into derived(item_id,kind,origin,cites,invalidated,invalidated_at,invalidated_reason,
                  payload,derive_version,created_at,updated_at)
                  values ('i7','profile','cited',?,1,'T1','row_gone','{}','v1','T0','T0')""",
               (json.dumps([{"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"}]),))
    try:
        from verify_cites import check_cite as cc
        st = cc(c7, {"conv_id": "c1", "sent_at": T, "rowid": 1, "hash12": "aaaa"})[0]
        got = revive_item(c7, "i7", "owner", "no row_factory")
        rc += ok("C17d 无 row_factory 连接下 check_cite/revive 正常", st == "resolved" and got["cleared"] == 1)
    except TypeError as e:
        rc += ok(f"C17d 无 row_factory 连接下不崩（实际 {e}）", False)

    print("FAILS", rc); return 1 if rc else 0

if __name__ == "__main__":
    sys.exit(main())
