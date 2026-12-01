"""文档/注释对代码做出的承诺，必须由代码兑现（Carter 12:34、13:34；Armand 13:56 扩了范围）。

三类断言（名字从 test_documented_fields 改过来，因为它不只验字段了）：
  A 字段存在：文档/注释点名的数字，必须能在默认输出里读到
  B 字段位置：只找到嵌套 = 位置错（文档必须写全路径，如 stats.deferred）
  C 码值正确：码表里 2 = 用法错误，输入缺失时必须退 2（不是让 FileNotFoundError 冒成 1）
  D serve 端点：/api/* 的字段存在（"对外暴露最多的面"，Armand 14:06 要求纳入）


仍不覆盖的边界（写清，免得被当成"报告可信"的证明）：
  · D 族只验字段存在，不验条目内容是否与库一致；`/api/*` 无 token 可读是设计（归 C20 判）
  本套只验**键的存在与位置**——
    找不到            = 空头承诺（文档说有、输出没有）
    只找到嵌套        = 位置错（文档必须写全路径，如 stats.deferred）
  **不验值**。下列值错它挡不住，由各自的用例覆盖：
    · deliver_failed 是否包含 config_errors（口径见 notify_daemon 顶部注释）
    · aged_out 与 backfilled_silent 是否互斥
    · sent_at 是否等于"mingle 命令成功返回"的时刻
"""
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
import tempfile

ROOT = pathlib.Path(__file__).parent.parent


def ok(label, cond, tag=""):
    """tag: A=字段存在/位置（通常该改文档）, B=位置（同上）, C=码值（通常该改代码）。"""
    prefix = f"[{tag}] " if tag else ""
    print(("ok   " if cond else "FAIL ") + prefix + label)
    return 0 if cond else 1


def main():
    rc = 0
    d = pathlib.Path(tempfile.mkdtemp())
    db = str(d / "p.db")
    env = dict(os.environ, APP_NOW="2026-12-01T11:10:00+08:00")
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", db],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    con = sqlite3.connect(db)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g1','2026-12-01T10:00:00+08:00',1,'h','h','t','observed','m','n','名单公布了')""")
    con.commit()
    con.close()

    # candidates 输出
    p = subprocess.run([sys.executable, str(ROOT / "app.py"), "candidates", "--db", db],
                       capture_output=True, text=True, env=env, encoding="utf-8")
    out = json.loads(p.stdout.strip().splitlines()[-1])
    need = {"scanned", "related", "popup", "skipped", "backfill", "aged_out",
            "backfilled_silent", "skipped_by_age"}
    rc += ok(f"candidates 输出含文档点名的字段（缺 {sorted(need - set(out))}）", need <= set(out), "A")

    # notify 输出
    p2 = subprocess.run([sys.executable, str(ROOT / "app.py"), "notify", "--db", db],
                        capture_output=True, text=True, env=env, encoding="utf-8")
    out2 = json.loads(p2.stdout.strip().splitlines()[-1])
    need2 = {"dry_run", "items", "stats", "today"}
    rc += ok(f"notify 输出含文档点名的字段（缺 {sorted(need2 - set(out2))}）", need2 <= set(out2), "A")

    # notify_daemon 输出
    p3 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", db, "--once"],
                        capture_output=True, text=True, env=env, encoding="utf-8")
    out3 = json.loads([l for l in p3.stdout.splitlines() if l.startswith("{")][0])
    need3 = {"round", "deliver", "stats", "delivered", "deliver_failed", "gave_up",
             "retry_waiting", "possible_duplicate", "claim_timeout", "config_errors",
             "deliver_failed_other"}
    rc += ok(f"notify_daemon 输出含文档点名的字段（缺 {sorted(need3 - set(out3))}）", need3 <= set(out3), "A")

    # 位置也要对：deferred 在 stats 里（文档必须写 stats.deferred，C19）
    rc += ok("deferred 在 stats 内（文档写 stats.deferred）",
             "deferred" in (out3.get("stats") or {}) and "deferred" not in out3, "B")

    # 码表：用法错误退 2（输入路径不存在），不是让 FileNotFoundError 冒成 1
    empty = pathlib.Path(tempfile.mkdtemp())
    p4 = subprocess.run([sys.executable, str(ROOT / "app.py"), "import", "--db", db,
                         "--from-interface", str(empty)], capture_output=True, text=True,
                        env=env, encoding="utf-8")
    p5 = subprocess.run([sys.executable, str(ROOT / "app.py"), "conflicts", "--db", db,
                         "--from-interface", str(empty)], capture_output=True, text=True,
                        env=env, encoding="utf-8")
    rc += ok(f"import 缺输入 -> 退 2（{p4.returncode}）", p4.returncode == 2, "C")
    rc += ok(f"conflicts 缺输入 -> 退 2（{p5.returncode}）", p5.returncode == 2, "C")

    # D 族（Armand 14:06）：serve 的端点字段也要与文档一致——那是对外暴露最多的面
    import json as _json
    import urllib.request as _url
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", db, "--port", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env=env)
    try:
        port = None
        for _ in range(30):
            line = proc.stdout.readline().strip()
            if "serve bind=" in line:
                port = int(line.split(":")[1].split()[0])
                break
        rc += ok(f"serve 起得来（port={port}）", port is not None, "D")
        if port:
            def get(path):
                with _url.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                    return _json.loads(r.read() or b"{}")

            today = get("/api/today")
            rc += ok("/api/today 含 today/items", {"today", "items"} <= set(today), "D")
            imp = get("/api/important")
            rc += ok("/api/important 含 items", "items" in imp, "D")
            facets = get("/api/facets")
            rc += ok("/api/facets 含 items", "items" in facets, "D")
            if facets.get("items"):
                rc += ok("/api/facets 条目含 item_id/kind/origin/invalidated",
                         {"item_id", "kind", "origin", "invalidated"} <= set(facets["items"][0]), "D")
            groups = get("/api/groups")
            rc += ok("/api/groups 含 items/states/default_for_new_group",
                     {"items", "states", "default_for_new_group"} <= set(groups), "D")
            one = get("/api/group/qq/never-seen/state")
            rc += ok("/api/group/<p>/<c>/state 含 state/stored 且未设置为 unset",
                     one.get("state") == "unset" and "stored" in one, "D")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
