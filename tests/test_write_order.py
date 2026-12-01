"""写端点的**顺序无关**用例集（Carter 2026-12-01 23:20 裁定，替代 Armand 否掉的 --only）。

做法：每条用例自带一个临时库与一个 serve 进程，彼此不共享任何状态；
`--shuffle --seed N` 打乱执行顺序。判据是**同一批用例、两种顺序、结果一致**。

与 `test_serve_write.py` 的关系：那边是线性脚本（含跨用例共享的并发场景），
这里只覆盖写端点的**独立可判**部分，用来证明"结果不依赖执行顺序"。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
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
sys.path.insert(0, str(ROOT))

TZ_ENV = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")


def _serve(env):
    db = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db),
                             "--port", "0", "--print-token"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env=env, encoding="utf-8", errors="replace")
    line = ""
    for _ in range(30):
        line = proc.stdout.readline().strip()
        if "serve bind=" in line:
            break
    port = int(re.search(r"serve bind=\S+:(\d+)", line).group(1))
    tok = re.search(r"token=(\S+)", line).group(1)
    return proc, db, port, tok


def _post(port, path, payload, token):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-PWA-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _counts(db):
    con = sqlite3.connect(str(db))
    try:
        return {t: con.execute(f"select count(*) from {t}").fetchone()[0]
                for t in ("tasks", "audit_log", "write_ops", "groups")}
    finally:
        con.close()


# ---- 用例：每条自带库与 serve，返回 (是否通过, 说明) ----------------------------

def case_create_ok(env):
    proc, db, port, tok = _serve(env)
    try:
        code, b = _post(port, "/api/task", {"title": "t", "idempotency_key": "c1"}, tok)
        n = _counts(db)
        return code == 200 and b.get("created") is True and n["tasks"] == 1 and n["audit_log"] == 1, \
            f"code={code} created={b.get('created')} {n}"
    finally:
        proc.terminate()


def case_replay(env):
    proc, db, port, tok = _serve(env)
    try:
        c1, b1 = _post(port, "/api/task", {"title": "t", "idempotency_key": "r1"}, tok)
        c2, b2 = _post(port, "/api/task", {"title": "t", "idempotency_key": "r1"}, tok)
        n = _counts(db)
        return (c1 == 200 and c2 == 200 and b2.get("replayed") is True
                and b2.get("created") is False and n["tasks"] == 1
                and b1["item_id"] == b2["item_id"]), f"{c1}/{c2} {b2} {n}"
    finally:
        proc.terminate()


def case_item_id_conflict(env):
    proc, db, port, tok = _serve(env)
    try:
        _, b1 = _post(port, "/api/task", {"title": "a", "idempotency_key": "i1"}, tok)
        code, b2 = _post(port, "/api/task", {"title": "b", "item_id": b1["item_id"],
                                             "idempotency_key": "i2"}, tok)
        n = _counts(db)
        return code == 409 and b2.get("error") == "item_id_exists" and n["tasks"] == 1, \
            f"code={code} {b2.get('error')} {n}"
    finally:
        proc.terminate()


def case_status_legal(env):
    proc, db, port, tok = _serve(env)
    try:
        _, b = _post(port, "/api/task", {"title": "t", "idempotency_key": "s1"}, tok)
        code, _ = _post(port, f"/api/task/{b['item_id']}/status",
                        {"to": "in_progress", "idempotency_key": "s2"}, tok)
        n = _counts(db)
        return code == 200 and n["audit_log"] == 2, f"code={code} {n}"
    finally:
        proc.terminate()


def case_status_illegal_422(env):
    proc, db, port, tok = _serve(env)
    try:
        _, b = _post(port, "/api/task", {"title": "t", "idempotency_key": "l1"}, tok)
        for i, to in enumerate(("closed", "todo")):
            code, body = _post(port, f"/api/task/{b['item_id']}/status",
                               {"to": to, "idempotency_key": f"l2-{i}"}, tok)
        return code == 422 and body.get("error") == "illegal_transition", f"code={code} {body}"
    finally:
        proc.terminate()


def case_status_same_noop(env):
    proc, db, port, tok = _serve(env)
    try:
        _, b = _post(port, "/api/task", {"title": "t", "idempotency_key": "n1"}, tok)
        _post(port, f"/api/task/{b['item_id']}/status", {"to": "in_progress",
                                                         "idempotency_key": "n2"}, tok)
        before = _counts(db)
        code, body = _post(port, f"/api/task/{b['item_id']}/status",
                           {"to": "in_progress", "idempotency_key": "n3"}, tok)
        after = _counts(db)
        return (code == 200 and body.get("changed") is False
                and before["audit_log"] == after["audit_log"]), f"code={code} {body.get('changed')} {before}->{after}"
    finally:
        proc.terminate()


def case_mute_404(env):
    proc, db, port, tok = _serve(env)
    try:
        code, body = _post(port, "/api/task/pwa:nope/mute", {"muted": 1,
                                                             "idempotency_key": "m1"}, tok)
        return code == 404 and body.get("error") == "task_not_found", f"code={code} {body}"
    finally:
        proc.terminate()


def case_important_ok(env):
    proc, db, port, tok = _serve(env)
    try:
        _, b = _post(port, "/api/task", {"title": "t", "idempotency_key": "p1"}, tok)
        code, _ = _post(port, f"/api/task/{b['item_id']}/important",
                        {"important": 1, "idempotency_key": "p2"}, tok)
        con = sqlite3.connect(str(db))
        v = con.execute("select important from tasks where item_id=?", (b["item_id"],)).fetchone()[0]
        con.close()
        return code == 200 and v == 1, f"code={code} important={v}"
    finally:
        proc.terminate()


def case_group_state_bad(env):
    proc, db, port, tok = _serve(env)
    try:
        code, body = _post(port, "/api/group/qq/g1/state", {"state": "loud",
                                                            "idempotency_key": "g1"}, tok)
        return code == 400 and body.get("error") == "bad_state", f"code={code} {body}"
    finally:
        proc.terminate()


def case_token_missing(env):
    proc, db, port, tok = _serve(env)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/task",
                                     data=json.dumps({"title": "t", "idempotency_key": "x"}).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        n = _counts(db)
        return code == 401 and n["tasks"] == 0, f"code={code} {n}"
    finally:
        proc.terminate()


def case_lock_busy_503(env):
    import wlock
    proc, db, port, tok = _serve(env)
    try:
        holder = wlock.try_acquire(db.with_name("write.lock"))
        code, body = _post(port, "/api/task", {"title": "t", "idempotency_key": "w1"}, tok)
        n = _counts(db)
        if holder:
            holder.release()
        return code == 503 and body.get("error") == "busy" and n["tasks"] == 0, f"code={code} {n}"
    finally:
        proc.terminate()


CASES = {
    "create_ok": case_create_ok,
    "replay": case_replay,
    "item_id_conflict": case_item_id_conflict,
    "status_legal": case_status_legal,
    "status_illegal_422": case_status_illegal_422,
    "status_same_noop": case_status_same_noop,
    "mute_404": case_mute_404,
    "important_ok": case_important_ok,
    "group_state_bad": case_group_state_bad,
    "token_missing": case_token_missing,
    "lock_busy_503": case_lock_busy_503,
}


def run(order, env, verbose=False):
    results = {}
    for name in order:
        ok, detail = CASES[name](env)
        results[name] = ok
        if verbose or not ok:
            print(("ok   " if ok else "FAIL ") + f"{name}: {detail}")
    return results


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--shuffle", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cases", default=None, help="逗号分隔，只跑这些")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)

    names = list(CASES)
    if a.cases:
        names = [n.strip() for n in a.cases.split(",") if n.strip() in CASES]
    normal = run(names, TZ_ENV, a.verbose)

    shuffled_names = list(names)
    used_seed = a.seed
    if a.shuffle:
        shuffled_names = list(names)
        random.Random(a.seed).shuffle(shuffled_names)
        # 打乱必须"真的打乱"：若恰好等于原顺序，这条证据就是空转的真（Armand 23:35）
        if shuffled_names == names:
            for alt in range(a.seed + 1, a.seed + 10):
                cand = list(names)
                random.Random(alt).shuffle(cand)
                if cand != names:
                    shuffled_names, used_seed = cand, alt
                    break
    shuffled = run(shuffled_names, TZ_ENV, a.verbose)

    same = normal == shuffled
    order_changed = shuffled_names != names
    print(f"order_changed={str(order_changed).lower()} shuffled_seed={used_seed} "
          f"first3={shuffled_names[:3]} normal_first3={names[:3]}")
    if a.shuffle and not order_changed:
        # 空转时不许说"一致"（Armand 23:42：一条因为"没做事"而变绿的行，不该长得和"做了事"一样）
        print(f"顺序无关：**未证明**（打乱空转，用例数={len(names)}）："
              f"正序与 seed={used_seed} 打乱顺序结果{'相同' if same else '不同'}")
    else:
        print(f"顺序无关：{len(names)} 条用例，正序与 seed={used_seed} 打乱顺序结果{'一致' if same else '不一致'}")
    if normal != shuffled:
        for k in normal:
            if normal[k] != shuffled.get(k):
                print(f"  diff {k}: 正序={normal[k]} 乱序={shuffled.get(k)}")
    fails = sum(0 if v else 1 for v in normal.values())
    # --shuffle 时如果顺序没变，"结果一致"不算证据
    vacuous = 1 if (a.shuffle and not order_changed) else 0
    if vacuous:
        print("FAIL 打乱后顺序与原顺序相同：这条证据是空转的")
    print(f"FAILS {fails + (0 if same else 1) + vacuous}")
    return fails + (0 if same else 1) + vacuous


if __name__ == "__main__":
    sys.exit(main())
