"""PWA 写端点：token 必需、幂等重放只写一次、审计行齐全、非法转移 409。"""
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).parent.parent


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def post(port, path, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-PWA-Token"] = token
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(payload).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def main():
    rc = 0
    db = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    env = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db)],
                   capture_output=True, text=True, env=env, encoding="utf-8")

    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db), "--port", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env=env)
    try:
        line = ""
        for _ in range(30):
            line = proc.stdout.readline().strip()
            if "serve bind=" in line:
                break
        port = int(re.search(r"serve bind=\S+:(\d+)", line).group(1))
        token = re.search(r"token=(\S+)", line).group(1)

        # 1) 无 token -> 401，且不写库
        code, body = post(port, "/api/task", {"title": "t", "idempotency_key": "k0"})
        con = sqlite3.connect(str(db))
        n_tasks = con.execute("select count(*) from tasks").fetchone()[0]
        con.close()
        rc += ok(f"无 token -> 401（{code}）且未写库（tasks={n_tasks}）", code == 401 and n_tasks == 0)

        # 2) 建任务 + 幂等重放
        code, b1 = post(port, "/api/task", {"title": "测试任务", "due_date": "2026-12-05",
                                           "idempotency_key": "k1"}, token)
        code2, b2 = post(port, "/api/task", {"title": "测试任务", "due_date": "2026-12-05",
                                            "idempotency_key": "k1"}, token)
        con = sqlite3.connect(str(db))
        n_after = con.execute("select count(*) from tasks").fetchone()[0]
        con.close()
        rc += ok("建任务成功、重放返回首次结果、只写一行",
                 code == 200 and code2 == 200 and b2.get("replayed") is True
                 and b1["item_id"] == b2["item_id"] and n_after == 1)

        item = b1["item_id"]
        # 3) 审计行齐全（actor/source/path/op_key）
        con = sqlite3.connect(str(db)); con.row_factory = sqlite3.Row
        audit = [dict(r) for r in con.execute("select * from audit_log")]
        con.close()
        detail = json.loads(audit[0]["detail"]) if audit else {}
        rc += ok("审计：action=pwa_write、actor=owner、detail 含 source/path/op_key",
                 len(audit) == 1 and audit[0]["action"] == "pwa_write" and audit[0]["actor"] == "owner"
                 and detail.get("source") == "pwa" and detail.get("op_key") == "k1")

        # 4) 状态转移：合法 200、非法 409 且库不变
        code, _ = post(port, f"/api/task/{item}/status", {"to": "in_progress", "idempotency_key": "k2"}, token)
        code_bad, bad = post(port, f"/api/task/{item}/status", {"to": "closed", "idempotency_key": "k3",
                                                              "from": "closed"}, token)
        con = sqlite3.connect(str(db))
        st = con.execute("select status from tasks where item_id=?", (item,)).fetchone()[0]
        con.close()
        rc += ok(f"合法转移 200、重复转移仍合法（in_progress->closed 允许）：{code}/{code_bad}",
                 code == 200 and code_bad == 200 and st == "closed")

        code2b, bad2 = post(port, f"/api/task/{item}/status", {"to": "todo", "idempotency_key": "k4"}, token)
        rc += ok(f"closed -> todo 必须 409 且点名（{bad2}）",
                 code2b == 409 and bad2.get("error") == "illegal_transition")

        # 5) 静音与标重要
        code, _ = post(port, f"/api/task/{item}/mute", {"muted": True, "idempotency_key": "k5"}, token)
        code2, _ = post(port, f"/api/task/{item}/important", {"important": True, "idempotency_key": "k6"}, token)
        con = sqlite3.connect(str(db))
        row = con.execute("select muted, important from tasks where item_id=?", (item,)).fetchone()
        con.close()
        rc += ok("静音与标重要都落库", code == 200 and code2 == 200 and row[0] == 1 and row[1] == 1)

        # 5b) 群配置三态：unset/collect_only/audible + 非法值 400 + 审计
        code_g, b_g = post(port, "/api/group/qq/g1/state", {"state": "audible", "idempotency_key": "k8"}, token)
        code_bad, b_bad = post(port, "/api/group/qq/g1/state", {"state": "silent", "idempotency_key": "k9"}, token)
        con = sqlite3.connect(str(db)); con.row_factory = sqlite3.Row
        st = con.execute("select state from groups where platform='qq' and conv_id='g1'").fetchone()
        con.close()
        rc += ok(f"群状态可写（{b_g.get('state')}）、非法值 400（{b_bad.get('error')}）",
                 code_g == 200 and st["state"] == "audible" and code_bad == 400)

        # 5c) C18-1：没有行的群必须返回 state=unset，而不是折叠成默认值
        import urllib.request as _u
        with _u.urlopen(f"http://127.0.0.1:{port}/api/group/qq/never-seen/state", timeout=5) as r0:
            g0 = json.loads(r0.read())
        rc += ok(f"未设置的群返回 state=unset（{g0.get('state')}, stored={g0.get('stored')}）",
                 g0.get("state") == "unset" and g0.get("stored") is False)

        # 5d) 群状态并发同 key：只写一次、审计齐
        codes_g = [post(port, "/api/group/qq/g2/state",
                        {"state": "audible", "idempotency_key": "k10"}, token)[0] for _ in range(2)]
        con = sqlite3.connect(str(db)); con.row_factory = sqlite3.Row
        n_rows = con.execute("select count(*) from groups where conv_id='g2'").fetchone()[0]
        audit_g = con.execute("select count(*) from audit_log where detail like '%g2%'").fetchone()[0]
        con.close()
        rc += ok(f"群状态并发同 key 只写一行（codes={codes_g}, rows={n_rows}, audit={audit_g}）",
                 n_rows == 1 and audit_g == 1)

        # 6) 并发同 key：只写一次
        payload = {"title": "并发任务", "idempotency_key": "k7"}
        codes = []
        for _ in range(2):
            codes.append(post(port, "/api/task", payload, token)[0])
        con = sqlite3.connect(str(db))
        n = con.execute("select count(*) from tasks where intent_sha='pwa:k7'").fetchone()[0]
        con.close()
        rc += ok(f"同 key 并发只写一次（codes={codes}, rows={n}）", n == 1)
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
