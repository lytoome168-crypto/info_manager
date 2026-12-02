"""改到期日端点 POST /api/task/<id>/due（Carter 2026-12-02 09:53 的口径）。

判据（与 status 同构）：
  有 key + 合法日期 -> 200 changed=true，写库，落 audit（from/to）
  同值改         -> 200 changed=false，不写库、不记审计
  due=null       -> 200 changed=true（清空）
  非法格式/不存在日期 -> 422 bad_due
  缺 key         -> 400 idempotency_key_required
  任务不存在     -> 404 task_not_found
  同 key 重放    -> 200 replayed=true created=false
"""
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")

ROOT = pathlib.Path(__file__).parent.parent


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    env = dict(os.environ, APP_NOW="2026-12-02T09:00:00+08:00")
    db = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db)],
                   capture_output=True, env=env)
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db),
                             "--port", "0", "--print-token"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                            encoding="utf-8", errors="replace")
    try:
        line = ""
        for _ in range(30):
            line = proc.stdout.readline().strip()
            if "serve bind=" in line:
                break
        port = int(re.search(r"serve bind=\S+:(\d+)", line).group(1))
        tok = re.search(r"token=(\S+)", line).group(1)

        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                         data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "X-PWA-Token": tok})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read() or b"{}")

        _st, b1 = post("/api/task", {"title": "due", "due_date": "2026-12-05", "idempotency_key": "d1"})
        item = b1["item_id"]

        st, b = post(f"/api/task/{item}/due", {"due": "2026-12-09", "idempotency_key": "d2"})
        rc += ok(f"改期 200 changed=true（{st} {b.get('from')}->{b.get('to')}）",
                 st == 200 and b.get("changed") is True and b.get("to") == "2026-12-09")

        st, b = post(f"/api/task/{item}/due", {"due": "2026-12-09", "idempotency_key": "d3"})
        rc += ok(f"同值 200 changed=false（{st} {b.get('changed')}）",
                 st == 200 and b.get("changed") is False)

        st, b = post(f"/api/task/{item}/due", {"due": None, "idempotency_key": "d4"})
        rc += ok(f"清空 200 changed=true（{st} to={b.get('to')}）",
                 st == 200 and b.get("changed") is True and b.get("to") is None)

        for bad in ("2026/12/09", "2026-02-30", "12-09", "2026-12-09T10:00:00"):
            st, b = post(f"/api/task/{item}/due", {"due": bad, "idempotency_key": f"d-bad-{bad}"})
            rc += ok(f"非法 {bad} -> 422 bad_due（{st} {b.get('error')}）",
                     st == 422 and b.get("error") == "bad_due")

        st, b = post(f"/api/task/{item}/due", {"due": "2026-12-10"})
        rc += ok(f"缺 key -> 400（{st} {b.get('error')}）",
                 st == 400 and b.get("error") == "idempotency_key_required")

        st, b = post("/api/task/pwa:nope/due", {"due": "2026-12-10", "idempotency_key": "d7"})
        rc += ok(f"任务不存在 -> 404（{st} {b.get('error')}）",
                 st == 404 and b.get("error") == "task_not_found")

        st, b = post(f"/api/task/{item}/due", {"due": "2026-12-09", "idempotency_key": "d2"})
        # Armad 10:11：`created` 在 /due 上是空词（没有东西被创建）-> 重放里不再带它
        rc += ok(f"重放 d2 -> 200 replayed=true 且**不带 created**（{st} keys={sorted(b)}）",
                 st == 200 and b.get("replayed") is True and "created" not in b)

        con = sqlite3.connect(str(db))
        due_now = con.execute("select due_date from tasks where item_id=?", (item,)).fetchone()[0]
        audits = [json.loads(r[0]) for r in con.execute(
            "select detail from audit_log where item_id=? and action='pwa_write'", (item,))]
        due_audits = [a for a in audits if a.get("path", "").endswith("/due")]
        con.close()
        rc += ok(f"库里 due_date 已清空（{due_now}）", due_now is None)
        rc += ok(f"改期落审计 2 条（12-09 与 null；同值那次不记）：{len(due_audits)}",
                 len(due_audits) == 2 and any(a.get("to") == "2026-12-09" for a in due_audits))
    finally:
        proc.terminate()

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
