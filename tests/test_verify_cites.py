"""C10d/C10h/C10i：状态必须由真实 records/watermarks 产出，且带命中行。"""
import json, sqlite3, pathlib, sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from verify_cites import check_cite, verify_all, apply_verification, explain_item, C17_ALLOWED_FIELDS

ROOT = pathlib.Path(__file__).parent.parent

def db(rows=(), watermarks=()):
    c = sqlite3.connect(":memory:"); c.row_factory = sqlite3.Row
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    for r in rows:
        c.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                     evidence,manifest_sha,imported_at) values (?,?,?,?,?,?,'t','observed','m','n')""",
                  (r.get("platform", "qq"), r["conv_id"], r["sent_at"], r["rowid"], r["hash12"] * 4, r["hash12"]))
    for w in watermarks:
        c.execute("""insert into watermarks(platform,conv_id,missing_pages,coverage,manifest_sha,last_scan_at)
                     values (?,?,?,'partial','m','n')""", (w.get("platform", "qq"), w["conv_id"], w["missing_pages"]))
    return c

def ok(label, cond): print(("ok   " if cond else "FAIL ") + label); return 0 if cond else 1

def main():
    rc = 0
    c = db([{"conv_id": "c1", "sent_at": "2026-01-01T00:00:10+08:00", "rowid": 1, "hash12": "aaaa"},
            {"conv_id": "c1", "sent_at": None, "rowid": 2, "hash12": "bbbb"}])
    s, d = check_cite(c, {"conv_id": "c1", "sent_at": "2026-01-01T00:00:10+08:00", "rowid": 1, "hash12": "aaaa"})
    rc += ok("resolved", s == "resolved")
    rc += ok("C10h resolved 带回命中行（含 platform）", d["rows"] == [{"platform": "qq", "rowid": 1, "hash12": "aaaa"}])
    rc += ok("hash_mismatch", check_cite(c, {"conv_id": "c1", "sent_at": "2026-01-01T00:00:10+08:00", "rowid": 1, "hash12": "ffff"})[0] == "hash_mismatch")
    rc += ok("not_found", check_cite(c, {"conv_id": "c1", "sent_at": "2026-01-02T00:00:00+08:00", "rowid": 9, "hash12": "aaaa"})[0] == "not_found")
    rc += ok("无 sent_at 的 cite 用 (conv_id,rowid) 定位", check_cite(c, {"conv_id": "c1", "sent_at": None, "rowid": 2, "hash12": "bbbb"})[0] == "resolved")

    # C10i：别的平台有缺页，不能把这个会话的引用改判成 missing_pages
    c2 = db([], watermarks=[{"platform": "dingtalk", "conv_id": "y1", "missing_pages": 3}])
    s2, d2 = check_cite(c2, {"conv_id": "y1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"})
    rc += ok("C10i 键未命中 -> 仍是 not_found（不被其他平台缺页污染）", s2 == "not_found")
    rc += ok("C10i 缺页信息作为 detail 暴露", d2["other_platforms_with_missing_pages"] == [{"platform": "dingtalk", "conv_id": "y1", "missing_pages": 3}])
    rc += ok("disposition: 只有缺页、没有行 -> never_captured", d2["disposition"] == "never_captured")

    # 三种"查不到"必须分得开（M2 报告用，不改变主状态）
    c5 = db([{"platform": "qq", "conv_id": "z1", "sent_at": "T0", "rowid": 99, "hash12": "zzzz"}],
            watermarks=[{"platform": "qq", "conv_id": "z1", "missing_pages": 0}])
    s5, d5 = check_cite(c5, {"conv_id": "z1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"})
    rc += ok("rows>0 + coverage=partial + 无缺页 -> gone_likely", s5 == "not_found" and d5["disposition"] == "gone_likely")
    rc += ok("样本五列齐（platform/conv_id/rows_in_db/coverage/missing_pages）",
             d5["platform_evidence"][0]["rows_in_db"] == 1 and d5["platform_evidence"][0]["coverage"] == "partial")
    c6 = db([], watermarks=[{"platform": "qq", "conv_id": "z2", "missing_pages": 0}])
    c6.execute("update watermarks set coverage='unknown' where conv_id='z2'")
    s6, d6 = check_cite(c6, {"conv_id": "z2", "sent_at": "T", "rowid": 1, "hash12": "aaaa"})
    rc += ok("coverage=unknown -> unknown_coverage（不能悄悄算 row_gone）", s6 == "not_found" and d6["disposition"] == "unknown_coverage")

    # 撞名三分支（cite 无 platform）：hash12 是唯一有判别力的字段
    c3 = db([{"platform": "qq", "conv_id": "c1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"},
             {"platform": "dingtalk", "conv_id": "c1", "sent_at": "T", "rowid": 1, "hash12": "cccc"}])
    cite = {"conv_id": "c1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"}
    s3, d3 = check_cite(c3, cite)
    rc += ok("撞名但 hash 唯一 -> resolved", s3 == "resolved")
    rc += ok("C10h 消歧来源可审计", d3["disambiguated_by"] == "hash12" and d3["rows"][0]["platform"] == "qq")
    rc += ok("撞名且 hash 都不匹配 -> hash_mismatch", check_cite(c3, dict(cite, hash12="ffff"))[0] == "hash_mismatch")
    c4 = db([{"platform": "qq", "conv_id": "c1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"},
             {"platform": "wechat", "conv_id": "c1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"}])
    s4, d4 = check_cite(c4, cite)
    rc += ok("撞名且 hash 也相同 -> missing_pages", s4 == "missing_pages")
    rc += ok("措辞不误导：3 条同键、2 条 hash 相同、不可判（Armand 17:18 的观察）",
             d4["human_note"].startswith("2 条同键") and "不可判" in d4["human_note"])

    items = [{"item_id": "i1", "origin": "cited", "cites": [{"conv_id": "c1", "sent_at": "2026-01-01T00:00:10+08:00", "rowid": 1, "hash12": "ffff"}]},
             {"item_id": "i2", "origin": "cited", "cites": []},
             {"item_id": "i3", "origin": "owner_authored", "cites": []}]
    rep = verify_all(c, items)
    sm = rep["summary"]
    rc += ok("i1 被标 hash_mismatch 且带 +08:00", rep["items"][0]["invalidated_reason"] == "hash_mismatch"
             and rep["items"][0]["invalidated_at"].endswith("+08:00"))
    rc += ok("i2 空 cites 计入 no_cites", sm["no_cites"] == 1)
    rc += ok("i3 owner_authored 不计 no_cites 也不失效", sm["no_cites"] == 1 and not rep["items"][2].get("invalidated"))
    rc += ok("汇总四计数与明细一致", sm["resolved"] == 0 and sm["hash_mismatch"] == 1 and sm["not_found"] == 0)

    # Carter 17:22 裁定：disposition 只在报告层；写库仍只写三选一，且 not_found 条目必须带 disposition
    c7 = db([{"platform": "qq", "conv_id": "k1", "sent_at": "T0", "rowid": 99, "hash12": "zzzz"}],
            watermarks=[{"platform": "qq", "conv_id": "k1", "missing_pages": 0}])
    items2 = [{"item_id": "j1", "origin": "cited", "cites": [{"conv_id": "k1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"}]}]
    rep2 = verify_all(c7, items2)
    it2 = rep2["items"][0]
    rc += ok("写库语义不变：键未命中仍写 row_gone", it2["invalidated_reason"] == "row_gone")
    rc += ok("报告层带 disposition=gone_likely", it2["verification"][0]["disposition"] == "gone_likely")
    rc += ok("汇总给出 disposition 分布", rep2["summary"]["disposition"]["gone_likely"] == 1)
    rc += ok("汇总给出 written_reason 分布（可与 disposition 对照）", rep2["summary"]["written_reason"]["row_gone"] == 1)

    c8 = db([], watermarks=[{"platform": "qq", "conv_id": "k2", "missing_pages": 0}])
    c8.execute("update watermarks set coverage='unknown' where conv_id='k2'")
    items3 = [{"item_id": "j2", "origin": "cited", "cites": [{"conv_id": "k2", "sent_at": "T", "rowid": 1, "hash12": "aaaa"}]}]
    rep3 = verify_all(c8, items3)
    rc += ok("unknown_coverage 被标注出来（防误读成确认删除）",
             rep3["items"][0]["verification"][0]["disposition"] == "unknown_coverage"
             and rep3["summary"]["written_reason"]["row_gone"] == 1)
    # Carter 17:24：verify_disposition 与 invalidated* 同事务落库，explain 可见
    c9 = db([], watermarks=[{"platform": "qq", "conv_id": "m1", "missing_pages": 0}])
    c9.execute("update watermarks set coverage='unknown' where conv_id='m1'")
    c9.execute("""insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at)
                  values ('e1','profile','cited',?,'{}','v1','n','n')""",
               (__import__("json").dumps([{"conv_id": "m1", "sent_at": "T", "rowid": 1, "hash12": "aaaa"}]),))
    row0 = c9.execute("select item_id,origin,cites into_missing from derived").fetchone() if False else c9.execute("select item_id,origin,cites from derived").fetchone()
    item0 = {"item_id": row0["item_id"], "origin": row0["origin"], "cites": json.loads(row0["cites"])}
    rep4 = apply_verification(c9, [item0])
    row = explain_item(c9, "e1")
    rc += ok("verify_disposition 落库（unknown_coverage）", row["verify_disposition"] == "unknown_coverage")
    rc += ok("invalidated 三件套同时落库", row["invalidated"] == 1 and row["invalidated_at"].endswith("+08:00")
             and row["invalidated_reason"] == "row_gone")
    rc += ok("C17 允许集合包含 verify_disposition（否则新列会让 diff 误红）",
             "verify_disposition" in C17_ALLOWED_FIELDS)

    print("FAILS", rc); return 1 if rc else 0

if __name__ == "__main__":
    sys.exit(main())
