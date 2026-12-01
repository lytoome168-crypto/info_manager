"""跨层形状与一致性：信封 platform_completeness 是字符串（v1.5）也能被导入；
平台级 complete_in_scope 在任一会话缺页时必须降级（Carter 20:20 规则）。"""
import json
import pathlib
import sqlite3
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import app  # noqa: E402


def fresh():
    con = sqlite3.connect(":memory:")
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.commit()
    return con


def write_index(tmp: pathlib.Path, envelope: dict, convs: list[dict]) -> pathlib.Path:
    tmp.mkdir(exist_ok=True)
    (tmp / "conv_index.json").write_text(
        json.dumps(dict(envelope, convs=convs), ensure_ascii=False), encoding="utf-8", newline="\n")
    return tmp


def rows(con):
    return {(r[0], r[1]): (r[2], r[3]) for r in
            con.execute("select platform, conv_id, platform_completeness, missing_pages from watermarks")}


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    import tempfile
    rc = 0
    env = {"ok": True, "iface": "conv_index", "platform": "qq", "fixture": True,
           "served_at": "2026-11-30T09:00:00+08:00", "evidence": "observed",
           "coverage": "partial", "scope": "account_visible",
           "gaps": {"name_unknown": 0, "sender_unknown": 0, "sent_time_unknown": 0,
                    "missing_pages": 0, "degraded_reason": None},
           "manifest_sha": "0" * 64}

    # A) 字符串形状 + 无缺页 -> 原样写入
    d = pathlib.Path(tempfile.mkdtemp())
    write_index(d, dict(env, platform_completeness="complete_in_scope"),
                [{"conv_id": "c1", "rows": 2, "first_sent_at": None, "last_sent_at": None, "missing_pages": 0}])
    con = fresh(); app._write_watermarks_from_index(con, d)
    rc += ok("字符串形状可导入（v1.5）", rows(con)[("qq", "c1")][0] == "complete_in_scope")

    # B) 字符串形状 + 某会话缺页 -> 不得静默降级，必须报错（R13）
    d2 = pathlib.Path(tempfile.mkdtemp())
    write_index(d2, dict(env, platform_completeness="complete_in_scope"),
                [{"conv_id": "c1", "rows": 2, "first_sent_at": None, "last_sent_at": None, "missing_pages": 0},
                 {"conv_id": "c2", "rows": 2, "first_sent_at": None, "last_sent_at": None, "missing_pages": 3}])
    con2 = fresh()
    try:
        app._write_watermarks_from_index(con2, d2)
        app._assert_platform_consistency(con2)
        rc += ok("声明 complete 但某会话缺页 -> 必须报错（不静默降级）", False)
    except SystemExit as e:
        rc += ok("声明 complete 但某会话缺页 -> 必须报错且信息可读",
                 "声明与数据矛盾" in str(e) and "缺 3 页" in str(e))

    # C) 字典形状（历史夹具）仍被接受
    d3 = pathlib.Path(tempfile.mkdtemp())
    write_index(d3, dict(env, platform_completeness={"qq": "most_incremental"}),
                [{"conv_id": "c3", "rows": 1, "first_sent_at": None, "last_sent_at": None, "missing_pages": 1}])
    con3 = fresh(); app._write_watermarks_from_index(con3, d3)
    rc += ok("字典形状 + 历史别名 -> 收敛为规范值", rows(con3)[("qq", "c3")][0] == "most_plus_incremental")

    # D) R13 库侧断言：信封说完整、另一行缺页 -> 必须报错
    con4 = fresh()
    con4.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                    envelope_platform_completeness,missing_pages,manifest_sha,last_scan_at)
                    values ('qq','a','partial','account_visible','most_plus_incremental',
                            'complete_in_scope',0,'m','n')""")
    con4.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                    envelope_platform_completeness,missing_pages,manifest_sha,last_scan_at)
                    values ('qq','b','partial','account_visible','most_plus_incremental',
                            'complete_in_scope',3,'m','n')""")
    try:
        app._assert_platform_consistency(con4)
        rc += ok("R13 信封声明 complete 而平台内有缺页必须报错", False)
    except SystemExit:
        rc += ok("R13 信封声明 complete 而平台内有缺页必须报错", True)

    # E) R13 双向：全部行缺页 0 却没声明 complete -> 也必须报错
    con5 = fresh()
    con5.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                    envelope_platform_completeness,missing_pages,manifest_sha,last_scan_at)
                    values ('dingtalk','x','partial','account_visible','most_plus_incremental',
                            'most_plus_incremental',0,'m','n')""")
    try:
        app._assert_platform_consistency(con5)
        rc += ok("R13 双向：全零却未声明 complete 必须报错", False)
    except SystemExit:
        rc += ok("R13 双向：全零却未声明 complete 必须报错", True)

    # F) 形状非法 -> 必须抛错退非 0，不许写 NULL 静默降级
    d6 = pathlib.Path(tempfile.mkdtemp())
    write_index(d6, dict(env, platform_completeness=123),
                [{"conv_id": "c6", "rows": 1, "first_sent_at": None, "last_sent_at": None, "missing_pages": 0}])
    try:
        app._write_watermarks_from_index(fresh(), d6)
        rc += ok("形状非法（123）必须报错而不是写 NULL", False)
    except SystemExit:
        rc += ok("形状非法（123）必须报错而不是写 NULL", True)

    # G) R13 用信封快照作分母：行上值被改也不影响判据分母
    con7 = fresh()
    con7.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                    envelope_platform_completeness,missing_pages,manifest_sha,last_scan_at)
                    values ('qq','a','partial','account_visible','most_plus_incremental',
                            'complete_in_scope',3,'m','n')""")
    try:
        app._assert_platform_consistency(con7)
        rc += ok("R13 分母是信封快照（快照说 complete 而缺页 -> 报错）", False)
    except SystemExit:
        rc += ok("R13 分母是信封快照（快照说 complete 而缺页 -> 报错）", True)

    # H) declared IS NULL -> 跳过但必须可见（skipped_platforms 计数）
    con8 = fresh()
    con8.execute("""insert into watermarks(platform,conv_id,coverage,scope,platform_completeness,
                    missing_pages,manifest_sha,last_scan_at)
                    values ('qq','z','partial','account_visible',NULL,0,'m','n')""")
    st = app._assert_platform_consistency(con8)
    rc += ok("R13 无声明的平台跳过但可见（计数+平台名）",
             st["skipped_platforms"] == 1 and st["skipped"] == ["qq"] and st["checked_platforms"] == 0)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
