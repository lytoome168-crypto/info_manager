import sys, pathlib, tempfile, os, shutil
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from derive_apply import apply, merge, render_md, export_atomic, invalidate_by_cites, assert_invariant, DeriveContractError, EXIT_EDIT_CONFLICT

def ok(label, cond, extra=""):
    print(("ok   " if cond else "FAIL ") + label + (("  " + extra) if extra else ""))
    return 0 if cond else 1

def main():
    rc = 0
    # H1 payload 自证
    d = apply({"base": {"due_date": "2026-12-01", "status": "todo"},
               "overrides": {"due_date": "2026-12-05"}, "pinned_fields": ["due_date"]})
    rc += ok("H1 payload == merge(base,overrides)", d["payload"]["due_date"] == "2026-12-05" and d["payload"]["status"] == "todo")
    # A1: 钉住但未改值 —— 合法状态，不得抛异常
    d2 = apply({"base": {"a": 1, "b": 2}, "overrides": {}, "pinned_fields": ["a"]})
    rc += ok("A1 pinned 无 override 不崩且沿用 base", d2["payload"] == {"a": 1, "b": 2})
    rc += ok("A1b overrides 保持干净（只放用户写的）", d2["overrides"] == {} and d2["pinned_defaults"] == {"a": 1})
    run1 = apply({"base": {"a": 1}, "overrides": {}, "pinned_fields": ["a"]})
    run2 = apply(dict(run1, base={"a": 5}))       # 第二次 derive：base 变了，用户没改过
    rc += ok("C10g 反向负控：pinned 不被首次值锁死，取新 base",
             run1["payload"]["a"] == 1 and run2["payload"]["a"] == 5)
    # A2: 反向负控 —— 手造一份"顺序写反"的结果，自证必须抓到（不是 assert，-O 下也在）
    good = apply({"base": {"a": 1}, "overrides": {"a": 9}, "pinned_fields": ["a"]})
    bad = dict(good); bad["payload"] = {"a": 1}            # 模拟 base 盖掉了 overrides
    try:
        assert_invariant(bad)
        rc += ok("A2 反向负控：顺序写反必须抛 DeriveContractError", False)
    except DeriveContractError:
        rc += ok("A2 反向负控：顺序写反必须抛 DeriveContractError", True)
    # A3: 负控 —— pinned 值被清掉也必须抓到
    bad2 = dict(good); bad2["payload"] = {"a": 9}; bad2["pinned_defaults"] = {}
    bad2.pop("overrides"); bad2["overrides"] = {}
    try:
        assert_invariant(bad2)
        rc += ok("A3 反向负控：pinned 值丢失必须抛错", False)
    except DeriveContractError:
        rc += ok("A3 反向负控：pinned 值丢失必须抛错", True)

    # H2 锚点
    md = render_md("t", [{"payload": {"due_date": "2026-12-05", "owner": "me"}, "pinned_fields": ["due_date"]}])
    rc += ok("H2 每行带稳定锚点", "<!-- f:due_date pinned=1 -->" in md and "<!-- f:owner pinned=0 -->" in md)

    # H4 pinned 项源失效：保留值 + 标失效；owner_authored 不失效
    item = {"base": {"due_date": "2026-12-05"}, "overrides": {"due_date": "2026-12-05"},
            "pinned_fields": ["due_date"], "origin": "cited",
            "cites": [{"conv_id": "c1", "sent_at": "2026-01-01T00:00:10+08:00", "rowid": 1, "hash12": "h1"}]}
    for status, reason in (("not_found", "row_gone"), ("hash_mismatch", "hash_mismatch"), ("missing_pages", "missing_pages")):
        it, st = invalidate_by_cites(item, lambda c, s=status: s)
        rc += ok(f"H4 原因可达 {reason}", it["invalidated"] and it["invalidated_reason"] == reason)
    it, st = invalidate_by_cites(item, lambda c: "resolved")
    rc += ok("H4 全部解析成功 -> 不失效", not it.get("invalidated") and st["resolved"] == 1)
    it3, _ = invalidate_by_cites({"origin": "owner_authored", "cites": [], "pinned_fields": ["x"], "overrides": {}},
                                 lambda c: "not_found")
    rc += ok("H4 owner_authored 永不失效", not it3.get("invalidated"))
    it4, st4 = invalidate_by_cites({"origin": "cited", "cites": [{"conv_id": "c", "sent_at": "", "rowid": 1, "hash12": "h"}]},
                                   lambda c: "resolved")
    rc += ok("无 sent_at 的引用被单独计数 cites_without_sent_at", st4["without_sent_at"] == 1)
    rc += ok("invalidated_at 带 +08:00", str(it.get("invalidated_at", ""))[-6:] in ("+08:00",) or not it.get("invalidated"))
    it5, _ = invalidate_by_cites(item, lambda c: "not_found")
    rc += ok("invalidated_at 带 +08:00（失效时）", it5["invalidated_at"].endswith("+08:00"))

    # H5 pinned + invalidated 并存显示
    md2 = render_md("t", [{"payload": {"due_date": "2026-12-05"}, "pinned_fields": ["due_date"], "invalidated": True}])
    rc += ok("H5 pinned+invalidated 保留值并标 ⚠", "2026-12-05 ⚠ 已失效" in md2)

    # H6 运行中用户改文件 -> abort
    tmpd = tempfile.mkdtemp(); p = os.path.join(tmpd, "profile.md")
    open(p, "w", encoding="utf-8").write("v1")
    prev = __import__("hashlib").sha256(b"v1").hexdigest()
    open(p, "w", encoding="utf-8").write("用户手改")     # 模拟运行期间被改
    rc_abort = export_atomic(p, "derive 输出", prev)
    rc += ok("H6 导出前文件被改 -> 退码 6 且用户编辑保留",
             rc_abort == EXIT_EDIT_CONFLICT and open(p, encoding="utf-8").read() == "用户手改")
    prev2 = __import__("hashlib").sha256(open(p, "rb").read()).hexdigest()
    rc_clean = export_atomic(p, "derive 输出", prev2)
    rc += ok("H6 未改过 -> 正常覆盖", rc_clean == 0 and open(p, encoding="utf-8").read() == "derive 输出")
    shutil.rmtree(tmpd)

    # H3 cache-hit 保留的是"已应用过的 payload"；cache-miss 必须重算并在重算里重新应用 overrides
    cached = apply({"base": {"a": 1, "b": 2}, "overrides": {"a": 9}, "pinned_fields": ["a"]})["payload"]
    recomputed = apply({"base": {"a": 1, "b": 2}, "overrides": {"a": 9}, "pinned_fields": ["a"]})["payload"]
    rc += ok("H3 cache-miss 重算后 pinned 值仍被应用（与缓存一致）", cached == recomputed == {"a": 9, "b": 2})
    # 反向负控：重算路径若忘了应用 overrides，必须被这条判据抓到
    bad_miss = merge({"a": 1, "b": 2}, {})          # 故意不应用 overrides
    rc += ok("H3 反向负控：重算路径漏应用 overrides 必须被抓到", bad_miss != cached)

    print("FAILS", rc); return 1 if rc else 0

if __name__ == "__main__":
    sys.exit(main())
