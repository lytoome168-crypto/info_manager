"""单事务：声明矛盾时 import 必须整体回滚（records 与 watermarks 都不新增）。"""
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

ENV = {"ok": True, "iface": "conv_index", "platform": "qq", "fixture": True,
       "served_at": "2026-11-30T09:00:00+08:00", "evidence": "observed", "coverage": "partial",
       "scope": "account_visible", "manifest_sha": "0" * 64,
       "gaps": {"name_unknown": 0, "sender_unknown": 0, "sent_time_unknown": 0,
                "missing_pages": 0, "degraded_reason": None}}


def build(dirpath: pathlib.Path, declared: str, missing: list[int]) -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    rec = {"platform": "qq", "conv_id": "c1", "sent_at": "2026-11-30T09:00:00+08:00", "rowid": 1,
           "sender_id": "u1", "sender_unknown": False, "body": "x", "content_types": ["text"],
           "addressee": "none", "content_hash": "a" * 64, "hash12": "a" * 12,
           "captured_at": "2026-11-30T09:00:00+08:00", "source_ref": "s", "evidence": "observed",
           "fixture": True, "manifest_sha": "0" * 64}
    (dirpath / "records.ndjson").write_text(json.dumps(rec) + "\n", encoding="utf-8", newline="\n")
    convs = [{"conv_id": f"c{i+1}", "rows": 1, "first_sent_at": None, "last_sent_at": None,
              "missing_pages": m} for i, m in enumerate(missing)]
    (dirpath / "conv_index.json").write_text(
        json.dumps(dict(ENV, platform_completeness=declared, convs=convs)), encoding="utf-8", newline="\n")


def counts(con):
    return (con.execute("select count(*) from records").fetchone()[0],
            con.execute("select count(*) from watermarks").fetchone()[0])


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    import argparse
    import tempfile
    rc = 0
    # 失败路径：声明 complete 但第二会话缺 3 页 -> 整体回滚
    bad = pathlib.Path(tempfile.mkdtemp()) / "fx"
    build(bad, "complete_in_scope", [0, 3])
    dbp = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    app.main(["init", "--db", str(dbp)])
    try:
        app.main(["import", "--db", str(dbp), "--from-interface", str(bad)])
        rc += ok("声明矛盾时 import 必须退非 0", False)
    except SystemExit:
        rc += ok("声明矛盾时 import 必须退非 0", True)
    con = sqlite3.connect(str(dbp))
    n_rec, n_wm = counts(con)
    rc += ok(f"失败后整体回滚（records={n_rec}, watermarks={n_wm}）", n_rec == 0 and n_wm == 0)

    # 正常路径：同样数据但声明诚实 -> 两张表都写
    good = pathlib.Path(tempfile.mkdtemp()) / "fx"
    build(good, "most_plus_incremental", [0, 3])
    dbp2 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    app.main(["init", "--db", str(dbp2)])
    app.main(["import", "--db", str(dbp2), "--from-interface", str(good)])
    con2 = sqlite3.connect(str(dbp2))
    n_rec2, n_wm2 = counts(con2)
    rc += ok(f"正常路径两张表都写（records={n_rec2}, watermarks={n_wm2}）", n_rec2 == 1 and n_wm2 == 2)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
