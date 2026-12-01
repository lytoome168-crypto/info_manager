"""C5′：命中不调模型（model_calls_delta=0）；注入钩子能让这条判据红；旧 runs 行不被改写。"""
import argparse
import contextlib
import io
import os
import pathlib
import sqlite3
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
import tempfile

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import app  # noqa: E402

ENV_NOW = "2026-12-01T09:00:00+08:00"


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a)


def main():
    rc = 0
    os.environ["APP_NOW"] = ENV_NOW
    d = pathlib.Path(tempfile.mkdtemp())
    db = str(d / "p.db")
    fx = str(d / "fx")
    quiet(app.main, ["init", "--db", db])
    quiet(app.main, ["fixtures", "--seed", "1", "--out", fx])
    quiet(app.main, ["import", "--db", db, "--from-interface", fx])

    con = sqlite3.connect(db)
    quiet(app.main, ["derive", "--db", db, "--rules"])
    con = sqlite3.connect(db)
    r1 = con.execute("select cache_hit, model_called, model_calls_delta from runs").fetchone()
    rc += ok("首次 miss：delta=0（rules 路径不调模型）", r1[2] == 0 and r1[1] == 0)

    quiet(app.main, ["derive", "--db", db, "--rules"])
    con = sqlite3.connect(db)
    r2 = con.execute("select cache_hit, model_called, model_calls_delta from runs").fetchone()
    rc += ok("命中：cache_hit 增加、model_calls_delta 仍 0", r2[0] == 1 and r2[2] == 0)

    # 负控：注入"命中路径调了一次模型" -> delta 变 1，判据必须能红
    os.environ["APP_MODEL_STUB"] = "called"
    try:
        quiet(app.main, ["derive", "--db", db, "--rules"])
    finally:
        os.environ.pop("APP_MODEL_STUB", None)
    con = sqlite3.connect(db)
    r3 = con.execute("select model_called, model_calls_delta from runs").fetchone()
    rc += ok("负控：命中路径被注入模型调用 -> delta=1（判据能红）", r3[1] == 1)

    # 旧 runs 行不被删除或改写（换模型后要能查"当时用了哪个模型"）
    con.execute("""insert into runs(fingerprint,contract_version,prompt_sha,input_sha,derive_version,
                   started_at,model_id,quant_or_null) values ('old','v1.4','rules','x','rules-1','t','rules',NULL)"""
                ) if False else None
    before = con.execute("select fingerprint, model_called, cache_hit from runs order by fingerprint").fetchall()
    con.close()
    os.environ["APP_NOW"] = "2026-12-02T09:00:00+08:00"      # 跨日 -> 新 fingerprint
    quiet(app.main, ["derive", "--db", db, "--rules"])
    os.environ["APP_NOW"] = ENV_NOW
    con = sqlite3.connect(db)
    after = con.execute("select fingerprint, model_called, cache_hit from runs order by fingerprint").fetchall()
    con.close()
    kept = all(row in after for row in before)
    rc += ok(f"跨日新增 run 后旧行仍在且未被改写（{len(before)} -> {len(after)}）",
             kept and len(after) == len(before) + 1)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
