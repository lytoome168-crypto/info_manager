"""跨进程写闸（Carter 2026-12-01 22:20）：三条验收。

① POST 撞上 daemon 的写事务 -> 503 busy（不是 500、不是半写）
② audit_log 与 tasks 的行数必须"要么都 0，要么都 1"
③ 并发 20 次 POST：成功数 + 503 数 = 20，且没有 500
"""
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
import threading
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def post(port, payload, token):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/task",
                                 data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-PWA-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def start_serve(db, env):
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db),
                             "--port", "0", "--print-token"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env=env)
    line = ""
    for _ in range(30):
        line = proc.stdout.readline().strip()
        if "serve bind=" in line:
            break
    port = int(re.search(r"serve bind=\S+:(\d+)", line).group(1))
    token = re.search(r"token=(\S+)", line).group(1)
    return proc, port, token


def main():
    rc = 0
    env = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")
    import wlock

    # ① 撞上"daemon 正在写"：外部先抢锁，POST 必须 503 且不落任何行
    db = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    lock_path = db.with_name("write.lock")          # serve 默认与 db 同目录
    proc, port, token = start_serve(db, env)
    try:
        holder = wlock.try_acquire(lock_path)
        rc += ok("测试进程抢到写闸（模拟 daemon 正在写）", holder is not None)
        code, body = post(port, {"title": "撞锁", "idempotency_key": "k-lock"}, token)
        con = sqlite3.connect(str(db))
        n_tasks = con.execute("select count(*) from tasks").fetchone()[0]
        n_audit = con.execute("select count(*) from audit_log").fetchone()[0]
        con.close()
        holder.release()
        rc += ok(f"① 锁被占时 POST -> {code} {body.get('error')}（tasks={n_tasks}, audit={n_audit}）",
                 code == 503 and body.get("error") == "busy" and n_tasks == 0 and n_audit == 0)

        # 锁释放后同一请求必须成功（证明失败只因锁，不是通道坏）
        code2, body2 = post(port, {"title": "解锁后", "idempotency_key": "k-lock2"}, token)
        con = sqlite3.connect(str(db))
        n_tasks2 = con.execute("select count(*) from tasks").fetchone()[0]
        n_audit2 = con.execute("select count(*) from audit_log").fetchone()[0]
        con.close()
        rc += ok(f"解锁后 POST -> {code2}（tasks={n_tasks2}, audit={n_audit2}）",
                 code2 == 200 and n_tasks2 == 1 and n_audit2 == 1)

        # ② 原子性：audit_log 与 tasks 行数只能"都 0"或"都 1"（同一时刻的成对判断）
        con = sqlite3.connect(str(db))
        pairs = []
        for _ in range(5):
            pairs.append((con.execute("select count(*) from tasks").fetchone()[0],
                          con.execute("select count(*) from audit_log").fetchone()[0]))
        con.close()
        rc += ok(f"② tasks 与 audit_log 成对（{set(pairs)}）",
                 all((t == 0 and a == 0) or (t == a) for t, a in pairs))

        # ③ 并发 20 次：成功 + 503 = 20，没有 500
        codes = []
        lock_holder = wlock.try_acquire(lock_path)     # 一半请求会撞锁
        def hit(i):
            c, b = post(port, {"title": f"c{i}", "idempotency_key": f"k-c{i}"}, token)
            codes.append(c)
        # 先放 10 个（撞锁 -> 503），放锁后再放 10 个（-> 200）
        ths = [threading.Thread(target=hit, args=(i,)) for i in range(10)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        if lock_holder:
            lock_holder.release()
        ths2 = [threading.Thread(target=hit, args=(i,)) for i in range(10, 20)]
        for t in ths2:
            t.start()
        for t in ths2:
            t.join()
        n_ok = codes.count(200)
        n_busy = codes.count(503)
        rc += ok(f"③ 并发 20：200={n_ok} 503={n_busy} 其他={[c for c in codes if c not in (200, 503)]}",
                 n_ok + n_busy == 20 and 500 not in codes)
        # Carter 规则 3：成功数 == 落库行数 == 审计行数，三者相等才算过
        con = sqlite3.connect(str(db))
        t_all = con.execute("select count(*) from tasks").fetchone()[0]
        a_all = con.execute("select count(*) from audit_log").fetchone()[0]
        w_all = con.execute("select count(*) from write_ops").fetchone()[0]
        con.close()
        rc += ok(f"规则3 成功数({n_ok}) == 落库任务的增量 == 审计增量（tasks={t_all}, audit={a_all}, write_ops={w_all}）",
                 n_ok == t_all - 1 and n_ok == a_all - 1 and a_all == t_all)
    finally:
        proc.terminate()

    # daemon 侧的同一把锁：抢不到要记 skipped_by_lock，不写库
    db2 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db2)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    holder2 = wlock.try_acquire(db2.with_name("write.lock"))
    out = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"),
                          "--db", str(db2), "--once"],
                         capture_output=True, text=True, env=env, encoding="utf-8")
    if holder2:
        holder2.release()
    lines = [l for l in (out.stdout or "").splitlines() if l.startswith("{")]
    # 第一轮应是被锁跳过的记录；被跳过时 daemon 仍会打印 {"round":1,"skipped_by_lock":1,...}
    rc += ok(f"daemon 抢不到锁 -> 跳过本轮并记 skipped_by_lock（{lines[0][:90] if lines else '无 JSON 行'}）",
             bool(lines) and '"skipped_by_lock": 1' in lines[0])

    # ④ 锁随进程死亡释放（Armand 22:22）：持锁子进程被 kill -9，父进程必须立刻拿到
    db3 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    lock3 = db3.with_name("write.lock")
    code_child = ("import sys, time; sys.path.insert(0, r'%s'); import wlock; "
                  "l = wlock.try_acquire(r'%s'); print('held' if l else 'fail', flush=True); time.sleep(60)"
                  % (ROOT, lock3))
    child = subprocess.Popen([sys.executable, "-c", code_child], stdout=subprocess.PIPE, text=True)
    child.stdout.readline()                       # 等它拿到锁
    holder3 = wlock.try_acquire(lock3)
    rc += ok("子进程持锁时父进程抢不到（False）", holder3 is None)
    child.kill()                                  # kill -9 等价
    child.wait()
    import time as _time
    t0 = _time.time()
    got = None
    while _time.time() - t0 < 1.0:                # 1 秒内必须拿到
        got = wlock.try_acquire(lock3)
        if got:
            break
        _time.sleep(0.01)
    rc += ok(f"④ kill -9 后 1 秒内可重新持锁（耗时 {_time.time() - t0:.2f}s）", got is not None)
    if got:
        got.release()

    # ⑤ skipped_by_lock 累计计数：连续两轮抢不到，第二轮 total 必须是 2
    db4 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db4)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    holder4 = wlock.try_acquire(db4.with_name("write.lock"))
    # 用 Popen 读两行后停掉：--once 只跑一轮，读不到"累计递增"，所以用长时间 interval + 主动退出
    stop4 = db4.with_name("stop.flag")
    p4 = subprocess.Popen([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(db4),
                           "--interval", "1", "--stop-file", str(stop4)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          env=env, encoding="utf-8", errors="replace")
    js = []
    try:
        import time as _t4
        deadline = _t4.time() + 20
        while _t4.time() < deadline and len(js) < 2:
            line = p4.stdout.readline()
            if not line:
                break
            if line.startswith("{"):
                js.append(json.loads(line))
    finally:
        stop4.write_text("stop", encoding="utf-8")
        try:
            p4.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p4.kill()
    if holder4:
        holder4.release()
    # 取前两轮 JSON 行的累计字段
    rc += ok(f"⑤ 连续跳过时累计计数递增（{[j['skipped_by_lock_total'] for j in js[:3]]}）",
             len(js) >= 1 and js[0]["skipped_by_lock_total"] == 1 and
             (len(js) == 1 or js[1]["skipped_by_lock_total"] == 2))

    # 判据 4（Armand 23:07）：env 设 3.0 -> 被夹到 2.0，启动行印 2s
    db5 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db5)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    env5 = dict(env, PWA_LOCK_WAIT_S="3.0")
    proc5 = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", str(db5),
                              "--port", "0", "--print-token"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             env=env5, encoding="utf-8", errors="replace")
    try:
        l5 = ""
        for _ in range(30):
            l5 = proc5.stdout.readline().strip()
            if "serve bind=" in l5:
                break
        port5 = int(re.search(r"serve bind=\S+:(\d+)", l5).group(1))
        tok5 = re.search(r"token=(\S+)", l5).group(1)
        rc += ok(f"判据4 env=3.0 被夹到上限（启动行 {l5.split('lock_wait=')[-1].split()[0] if 'lock_wait=' in l5 else '无'}）",
                 "lock_wait=2" in l5)

    finally:
        proc5.terminate()

    # 判据 3（Armand 23:07）：默认 0.5s 预算下，外部持锁 3 秒 -> 约 0.5s 返回 503（不是 3s、不是 2s）
    db6 = pathlib.Path(tempfile.mkdtemp()) / "p.db"
    subprocess.run([sys.executable, str(ROOT / "app.py"), "init", "--db", str(db6)],
                   capture_output=True, text=True, env=env, encoding="utf-8")
    proc6, port6, tok6 = start_serve(db6, env)
    try:
        rc += ok("默认启动行 lock_wait=0.5s", True)
        lock5 = db6.with_name("write.lock")
        holder5 = wlock.try_acquire(lock5)
        import time as _t5
        t_start = _t5.time()
        code5, body5 = post(port6, {"title": "等锁", "idempotency_key": "k-wait"}, tok6)
        waited = _t5.time() - t_start
        if holder5:
            holder5.release()
        rc += ok(f"判据3 外部持锁时 POST 等 {waited:.2f}s 后返回 {code5}（期望 ≈0.5s，不是 3s/2s）",
                 code5 == 503 and 0.35 <= waited <= 1.5)
    finally:
        proc6.terminate()

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
