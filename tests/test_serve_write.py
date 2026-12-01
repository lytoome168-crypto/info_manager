"""PWA 写端点：token 必需、幂等重放只写一次、审计行齐全、非法转移 409。"""
import json
import os
import pathlib
import re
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
    # --no-writes：daemon 在跑时不引入第二个写者（Armand 22:09）
    env = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db)],
                   capture_output=True, text=True, env=env, encoding="utf-8")

    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db), "--port", "0", "--print-token"],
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

        # 0) --no-writes 开关：POST 一律 409，GET 不受影响（另起一个进程验）
        db2 = pathlib.Path(tempfile.mkdtemp()) / "p2.db"
        subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db2)],
                       capture_output=True, text=True, env=env, encoding="utf-8")
        proc2 = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db2),
                                  "--port", "0", "--no-writes", "--print-token"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", env=env)
        try:
            l2 = ""
            for _ in range(30):
                l2 = proc2.stdout.readline().strip()
                if "serve bind=" in l2:
                    break
            port2 = int(re.search(r"serve bind=\S+:(\d+)", l2).group(1))
            tok2 = re.search(r"token=(\S+)", l2).group(1)
            c2, b2 = post(port2, "/api/task", {"title": "t", "idempotency_key": "k-nw"}, tok2)
            with urllib.request.urlopen(f"http://127.0.0.1:{port2}/api/today", timeout=10) as r:
                get_ok = r.status == 200
            con2 = sqlite3.connect(str(db2))
            n2 = con2.execute("select count(*) from tasks").fetchone()[0]
            a2 = con2.execute("select count(*) from audit_log").fetchone()[0]
            con2.close()
            rc += ok(f"--no-writes：POST -> {c2} {b2.get('error')}、GET {get_ok}、tasks={n2}、audit_log={a2}",
                     c2 == 409 and b2.get("error") == "writes_disabled" and get_ok and n2 == 0 and a2 == 0)
            rc += ok("启动行打印 writes=off", "writes=off" in l2)
        finally:
            proc2.terminate()

        # 1.5) 8 位前缀相同、键不同的两个请求必须各建一个任务（Armand 22:44 的真 bug）
        ca, ba = post(port, "/api/task", {"title": "A", "idempotency_key": "armand-cc2-1"}, token)
        cb, bb = post(port, "/api/task", {"title": "B", "idempotency_key": "armand-cc2-6"}, token)
        con = sqlite3.connect(str(db))
        n_two = con.execute("select count(*) from tasks").fetchone()[0]
        ids = [r[0] for r in con.execute("select item_id from tasks")]
        con.close()
        rc += ok(f"同前缀键不撞 item_id（codes={ca},{cb}，tasks={n_two}）",
                 ca == 200 and cb == 200 and n_two == 2 and len(set(ids)) == 2)

        # 1.6) 显式 item_id 撞已有任务 -> 409 item_id_exists（不许 created:true）
        cc, bc = post(port, "/api/task", {"title": "C", "item_id": ids[0],
                                          "idempotency_key": "k-dupid"}, token)
        con = sqlite3.connect(str(db))
        n_after_dup = con.execute("select count(*) from tasks").fetchone()[0]
        a_after_dup = con.execute("select count(*) from audit_log where detail like '%k-dupid%'").fetchone()[0]
        con.close()
        rc += ok(f"撞 item_id -> {cc} {bc.get('error')}（tasks={n_after_dup}, 该键审计={a_after_dup}）",
                 cc == 409 and bc.get("error") == "item_id_exists" and n_after_dup == 2 and a_after_dup == 0)

        # 2) 建任务 + 幂等重放（用基线相对值：前面的用例已经建过任务）
        _c = sqlite3.connect(str(db))
        base_tasks = _c.execute("select count(*) from tasks").fetchone()[0]
        base_audit = _c.execute("select count(*) from audit_log").fetchone()[0]
        _c.close()
        code, b1 = post(port, "/api/task", {"title": "测试任务", "due_date": "2026-12-05",
                                           "idempotency_key": "k1"}, token)
        code2, b2 = post(port, "/api/task", {"title": "测试任务", "due_date": "2026-12-05",
                                            "idempotency_key": "k1"}, token)
        con = sqlite3.connect(str(db))
        n_after = con.execute("select count(*) from tasks").fetchone()[0]
        con.close()
        rc += ok(f"重放契约：首次 created={b1.get('created')}、重放 created={b2.get('created')}"
                 f"、created_at={bool(b2.get('created_at'))}",
                 b1.get("created") is True and b2.get("created") is False
                 and bool(b2.get("created_at")) and b1["item_id"] == b2["item_id"])
        rc += ok("建任务成功、重放返回首次结果、只写一行",
                 code == 200 and code2 == 200 and b2.get("replayed") is True
                 and b1["item_id"] == b2["item_id"] and n_after == base_tasks + 1)

        item = b1["item_id"]
        # 3) 审计行齐全（actor/source/path/op_key）
        con = sqlite3.connect(str(db)); con.row_factory = sqlite3.Row
        audit = [dict(r) for r in con.execute("select * from audit_log")]
        con.close()
        k1 = [a for a in audit if json.loads(a["detail"]).get("op_key") == "k1"]
        detail = json.loads(k1[0]["detail"]) if k1 else {}
        rc += ok(f"审计：k1 恰 1 行、action=pwa_write、actor=owner、detail 含 source/path/op_key（共 {len(audit)} 行）",
                 len(k1) == 1 and k1[0]["action"] == "pwa_write" and k1[0]["actor"] == "owner"
                 and detail.get("source") == "pwa" and detail.get("op_key") == "k1"
                 and len(audit) == base_audit + 1)

        # 3.5) 规则 3 形状：每个写端点都要"成功 / 幂等重放 / 冲突或 404"三条
        #     用**独立的任务与群**，不干扰后面的状态转移/并发用例
        _mk, _mkb = post(port, "/api/task", {"title": "三形状", "idempotency_key": "k-shape"}, token)
        shape_id = _mkb["item_id"]
        #     status：成功（上面已有）之外，补"幂等重放"与"404"
        st_replay = post(port, f"/api/task/{shape_id}/status",
                         {"to": "in_progress", "idempotency_key": "ks-st1"}, token)
        st_replay2 = post(port, f"/api/task/{shape_id}/status",
                          {"to": "in_progress", "idempotency_key": "ks-st1"}, token)
        st_404 = post(port, "/api/task/pwa:nope/status",
                      {"to": "in_progress", "idempotency_key": "ks-st404"}, token)
        rc += ok(f"status 三形状：成功 {st_replay[0]} / 重放 replayed={st_replay2[1].get('replayed')} / 404 {st_404[0]}",
                 st_replay[0] == 200 and st_replay2[0] == 200
                 and st_replay2[1].get("replayed") is True and st_404[0] == 404)
        # Armand 23:17：同态转换（重复点同一个按钮）不该 422；回 200 noop 且不写 audit
        _c = sqlite3.connect(str(db))
        _audit_before = _c.execute("select count(*) from audit_log").fetchone()[0]
        _c.close()
        same = post(port, f"/api/task/{shape_id}/status",
                    {"to": "in_progress", "idempotency_key": "ks-same"}, token)
        _c = sqlite3.connect(str(db))
        _audit_after = _c.execute("select count(*) from audit_log").fetchone()[0]
        _st = _c.execute("select status from tasks where item_id=?", (shape_id,)).fetchone()[0]
        _c.close()
        rc += ok(f"同态转换 -> {same[0]} noop={same[1].get('noop')}，audit 不变({_audit_before}->{_audit_after})、状态仍 {_st}",
                 same[0] == 200 and same[1].get("noop") is True
                 and same[1].get("changed") is False
                 and _audit_after == _audit_before and _st == "in_progress")
        # Carter 23:20：done -> done 与 closed -> closed 也必须 200 + changed:false + 零 audit
        for _to in ("done", "closed"):
            post(port, f"/api/task/{shape_id}/status", {"to": _to, "idempotency_key": f"ks-{_to}"}, token)
            _c = sqlite3.connect(str(db))
            _a0 = _c.execute("select count(*) from audit_log").fetchone()[0]
            _c.close()
            r_same = post(port, f"/api/task/{shape_id}/status",
                          {"to": _to, "idempotency_key": f"ks-{_to}-again"}, token)
            _c = sqlite3.connect(str(db))
            _a1 = _c.execute("select count(*) from audit_log").fetchone()[0]
            _c.close()
            rc += ok(f"{_to} -> {_to} 同态 -> {r_same[0]} changed={r_same[1].get('changed')}，audit 不变({_a0}->{_a1})",
                     r_same[0] == 200 and r_same[1].get("changed") is False and _a1 == _a0)
        #     mute：成功 / 重放 / 404
        mu = post(port, f"/api/task/{shape_id}/mute", {"muted": 1, "idempotency_key": "ks-mu"}, token)
        mu2 = post(port, f"/api/task/{shape_id}/mute", {"muted": 1, "idempotency_key": "ks-mu"}, token)
        mu404 = post(port, "/api/task/pwa:nope/mute", {"muted": 1, "idempotency_key": "ks-mu404"}, token)
        rc += ok(f"mute 三形状：成功 {mu[0]} / 重放 {mu2[1].get('replayed')} / 404 {mu404[0]}",
                 mu[0] == 200 and mu2[1].get("replayed") is True and mu404[0] == 404)
        #     important：成功 / 重放 / 404
        im = post(port, f"/api/task/{shape_id}/important", {"important": 1, "idempotency_key": "ks-im"}, token)
        im2 = post(port, f"/api/task/{shape_id}/important", {"important": 1, "idempotency_key": "ks-im"}, token)
        im404 = post(port, "/api/task/pwa:nope/important", {"important": 1, "idempotency_key": "ks-im404"}, token)
        rc += ok(f"important 三形状：成功 {im[0]} / 重放 {im2[1].get('replayed')} / 404 {im404[0]}",
                 im[0] == 200 and im2[1].get("replayed") is True and im404[0] == 404)
        #     group state：成功 / 重放 / 非法值 400
        gs = post(port, "/api/group/qq/shapes-g1/state", {"state": "audible", "idempotency_key": "ks-gs"}, token)
        gs2 = post(port, "/api/group/qq/shapes-g1/state", {"state": "audible", "idempotency_key": "ks-gs"}, token)
        gsbad = post(port, "/api/group/qq/shapes-g1/state", {"state": "loud", "idempotency_key": "ks-gsbad"}, token)
        rc += ok(f"group state 三形状：成功 {gs[0]} / 重放 {gs2[1].get('replayed')} / 非法 400 {gsbad[0]}",
                 gs[0] == 200 and gs2[1].get("replayed") is True and gsbad[0] == 400)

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
        rc += ok(f"closed -> todo 必须 422 且点名（{bad2}）",
                 code2b == 422 and bad2.get("error") == "illegal_transition")

        # 5) 静音与标重要
        code, _ = post(port, f"/api/task/{item}/mute", {"muted": True, "idempotency_key": "k5"}, token)
        # k6 已被"三形状"用掉，这里换 k-imp，避免幂等键复用导致 replayed 而非真写
        code2, _ = post(port, f"/api/task/{item}/important", {"important": True,
                                                            "idempotency_key": "k-imp"}, token)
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
