"""C9 第二/三阶段：独立进程 + 投递路径（用桩，不真的发消息）。"""
import datetime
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
TZ = datetime.timezone(datetime.timedelta(hours=8))
sys.path.insert(0, str(ROOT))
import notify_daemon  # noqa: E402

NL = chr(10)

# 桩：把收到的 argv 与 stdin 记一行，然后打印 stub-ok
# 桩：**每次调用写独立文件**（Armand 01:25 的 40 组对照：共享日志在 Windows 上必丢行，
# 追加写与 fsync 都救不了）。断言时数文件个数，不数共享日志。
STUB_LINES = [
    "import json, pathlib, sys, time",
    "d = pathlib.Path(sys.argv[0] + '.calls')",
    "d.mkdir(exist_ok=True)",
    "f = d / (str(time.time_ns()) + '-' + str(__import__('os').getpid()) + '.json')",
    "f.write_text(json.dumps({'args': sys.argv[1:], 'body': sys.stdin.read()}, ensure_ascii=False), encoding='utf-8')",
    "print('stub-ok')",
]


def make_stub() -> tuple[pathlib.Path, pathlib.Path]:
    """返回 (可执行入口 .cmd, 调用日志路径)。"""
    d = pathlib.Path(tempfile.mkdtemp())
    py = d / "stub.py"
    py.write_text(NL.join(STUB_LINES) + NL, encoding="utf-8")
    cmd = d / "stub.cmd"
    cmd.write_text("@echo off" + NL + f'"{sys.executable}" "{py}" %*' + NL, encoding="utf-8")
    return cmd, d / "stub.py.calls"


def make_db(tasks):
    d = pathlib.Path(tempfile.mkdtemp())
    dbp = d / "p.db"
    con = sqlite3.connect(dbp)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    for i, (due, status, muted) in enumerate(tasks, 1):
        iid = f"t{i}"
        con.execute("""insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at)
                       values (?,?,?,?,?,?,?,?)""",
                    (iid, "task", "cited",
                     '[{"conv_id":"c","sent_at":"2026-11-01T09:00:00+08:00","rowid":1,"hash12":"a"}]',
                     "{}", "v1", "n", "n"))
        con.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status,muted) values (?,?,?,?,?,?)",
                    (iid, f"s{i}", f"r{i}", due, status, muted))
    con.commit()
    con.close()
    return dbp


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    env = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")
    stub, calls_log = make_stub()
    dbp = make_db([("2026-12-01", "todo", 0), ("2026-11-20", "todo", 0), ("2026-12-01", "todo", 1)])

    # 1) --deliver 但没 --to -> 只干跑，不投递
    p = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp),
                        "--once", "--deliver", "--mingle", str(stub)],
                       capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    rc += ok("--deliver 无 --to -> 只干跑、不投递",
             p.returncode == 0 and not (calls_log.exists() and any(calls_log.glob("*.json"))))

    # 2) 真投递路径（桩）
    p2 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp),
                         "--once", "--deliver", "--to", "ccrpn", "--mingle", str(stub)],
                        capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    calls = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted(calls_log.glob("*.json"))] if calls_log.exists() else []
    rc += ok("投递形状是 `message send --to <chat>`",
             p2.returncode == 0 and bool(calls) and calls[0]["args"][:3] == ["message", "send", "--to"])
    rc += ok("每个 would_send 一次、静音的不发",
             len(calls) == 2 and all("t3" not in c["body"] for c in calls))

    con = sqlite3.connect(dbp)
    n_sent = con.execute("select count(*) from outbox where sent_at is not null").fetchone()[0]
    con.close()
    rc += ok("投递成功写 sent_at", n_sent == 2)

    # 2b) 记录与发送同源：桩收到的 body 必须与 outbox.body 逐字相同（Armand 10:32 建议进回归）
    con = sqlite3.connect(dbp)
    db_bodies = {r[0] for r in con.execute("select body from outbox where sent_at is not null")}
    con.close()
    stub_bodies = {c["body"] for c in calls}
    rc += ok(f"outbox.body 与实际发送逐字相同（库 {len(db_bodies)} 条 / 桩 {len(stub_bodies)} 条）",
             db_bodies == stub_bodies and len(stub_bodies) == 2)

    # 3) 运行中创建 stop 文件 -> 正常退出 0（临时绝对路径，绝不碰共享 .notify-stop：14:36 事故成因）
    stop = pathlib.Path(tempfile.mkdtemp()) / "notify.stop"
    proc3 = subprocess.Popen([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp),
                              "--interval", "5", "--stop-file", str(stop)], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env=env,
                             encoding="utf-8", errors="replace")
    import time as _t
    _t.sleep(3)
    stop.write_text("", encoding="utf-8")
    out3, _ = proc3.communicate(timeout=60)
    p3 = type("R", (), {"returncode": proc3.returncode, "stdout": out3})()
    rc += ok("stop 文件 -> 进程退出 0", p3.returncode == 0 and "stop file detected" in p3.stdout)

    # 4) 投递失败 -> 不写 sent_at（下一轮还能补）
    dbp2 = make_db([("2026-12-01", "todo", 0)])
    failing = pathlib.Path(tempfile.mkdtemp()) / "fail.cmd"
    failing.write_text("@echo off" + NL + "exit /b 9" + NL, encoding="utf-8")
    p4 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp2),
                         "--once", "--deliver", "--to", "ccrpn", "--mingle", str(failing)],
                        capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    con2 = sqlite3.connect(dbp2)
    unsent = con2.execute("select count(*) from outbox where sent_at is null").fetchone()[0]
    con2.close()
    rc += ok("投递失败不写 sent_at（留给下一轮）", p4.returncode == 0 and unsent >= 1)

    # 5) 重试可观测：失败累计 attempts/last_error/next_retry_at，超限 gave_up（不许无限重试）
    dbp3 = make_db([("2026-12-01", "todo", 0)])
    failing2 = pathlib.Path(tempfile.mkdtemp()) / "fail2.cmd"
    failing2.write_text("@echo off" + NL + "exit /b 7" + NL, encoding="utf-8")
    # 让 next_retry_at 失效，连续三轮模拟"重试到底"
    for _ in range(3):
        subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp3),
                        "--once", "--deliver", "--to", "ccrpn", "--mingle", str(failing2)],
                       capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
        con3 = sqlite3.connect(dbp3)
        con3.execute("update outbox set next_retry_at=NULL")
        con3.commit(); con3.close()
    con3 = sqlite3.connect(dbp3); con3.row_factory = sqlite3.Row
    row = con3.execute("select attempts, last_error, gave_up from outbox").fetchone()
    con3.close()
    rc += ok("失败三轮 -> attempts=3、last_error 有值、gave_up=1",
             row["attempts"] == 3 and row["last_error"] and row["gave_up"] == 1)

    # 6) gave_up 之后不再尝试（报告里 retry_waiting 计入）
    p6 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp3),
                         "--once", "--deliver", "--to", "ccrpn", "--mingle", str(failing2)],
                        capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    out6 = json.loads([l for l in p6.stdout.splitlines() if l.startswith("{")][0])
    # gave_up 之后该事件被视为已处理：不再投递，也不重复计数
    rc += ok("gave_up 后不再投递（deliver_failed=0，事件计入 dedupe_hit）",
             out6["deliver_failed"] == 0 and out6["stats"]["excluded"]["dedupe_hit"] >= 1)

    # 7) --reset-failed：显式复活 gave_up，写审计；默认仍是终态
    con3 = sqlite3.connect(dbp3); con3.row_factory = sqlite3.Row
    before = con3.execute("select attempts, gave_up from outbox").fetchone()
    con3.close()
    rc += ok("默认仍是终态（gave_up=1、attempts=3）", before["gave_up"] == 1 and before["attempts"] == 3)
    pr = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp3),
                         "--reset-failed"], capture_output=True, text=True, env=env,
                        encoding="utf-8", errors="replace")
    con3 = sqlite3.connect(dbp3); con3.row_factory = sqlite3.Row
    after = con3.execute("select attempts, gave_up, last_error from outbox").fetchone()
    audit = con3.execute("select count(*) from audit_log where action='reset_failed'").fetchone()[0]
    con3.close()
    rc += ok("--reset-failed 清 attempts/gave_up 并写审计",
             json.loads(pr.stdout)["reset"] == 1 and after["gave_up"] == 0
             and after["attempts"] == 0 and audit == 1)

    # 8) 并发：两个 daemon 同时跑同一 DB；循环 20 次，每次都必须 2/2（单次绿不算）
    bad_rounds, stray_claims, tracebacks, stub_losses = 0, 0, 0, 0
    for _ in range(20):
        dbp4 = make_db([("2026-12-01", "todo", 0), ("2026-11-20", "todo", 0)])
        stub2, calls2 = make_stub()
        procs = [subprocess.Popen([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp4),
                                   "--once", "--deliver", "--to", "ccrpn", "--mingle", str(stub2)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  env=env, encoding="utf-8", errors="replace") for _ in range(2)]
        outs = [pr.communicate(timeout=120) for pr in procs]
        n_calls = len(list(calls2.glob("*.json"))) if calls2.exists() else 0
        # 桩日志只是旁证：并发写同一个日志文件本身会丢行（我的桩第一版就这样骗过我一次）
        stub_losses += (n_calls != 2)
        tracebacks += sum(1 for o, e in outs if "Traceback" in (o or "") + (e or ""))
        con4 = sqlite3.connect(dbp4)
        stray = con4.execute("select count(*) from outbox where claimed_at is not null and sent_at is null").fetchone()[0]
        sent_db = con4.execute("select count(*) from outbox where sent_at is not null").fetchone()[0]
        con4.close()
        stray_claims += stray
        if sent_db != 2:                       # 库里的真相才算数
            bad_rounds += 1
    rc += ok(f"并发 20 轮全部 2/2（库内计数为准；每进程独立日志文件）", bad_rounds == 0)
    rc += ok("一轮结束后无'占坑未发'的残留行", stray_claims == 0)
    rc += ok("并发路径无 traceback", tracebacks == 0)

    # 9) 陈旧占坑回收：租约过期后可被接管，并计入 possible_duplicate（至少一次语义）
    dbp5 = make_db([("2026-12-01", "todo", 0)])
    stub3, calls3 = make_stub()
    subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp5),
                    "--once", "--deliver", "--to", "ccrpn", "--mingle", str(stub3)],
                   capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    con5 = sqlite3.connect(dbp5)
    con5.execute("update outbox set sent_at=NULL, claimed_at='2026-01-01T00:00:00+08:00'")
    con5.commit(); con5.close()
    p9 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp5),
                         "--once", "--deliver", "--to", "ccrpn", "--mingle", str(stub3)],
                        capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    out9 = json.loads([l for l in p9.stdout.splitlines() if l.startswith("{")][0])
    rc += ok("陈旧占坑可回收，并计入 possible_duplicate（至少一次语义）",
             out9["delivered"] == 1 and out9["possible_duplicate"] == 1
             and out9["claim_timeout"] == 120)

    # 10) 可从任意 cwd 运行（Carter 10:48：daemon 要在别的 agent 目录下跑，不写死路径）
    dbp6 = make_db([("2026-12-01", "todo", 0)])
    other_cwd = pathlib.Path(tempfile.mkdtemp())
    p10 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp6),
                          "--once"], capture_output=True, text=True, env=env,
                         encoding="utf-8", errors="replace", cwd=str(other_cwd))
    rc += ok("从任意工作目录运行（绝对路径）也能跑通", p10.returncode == 0 and '"round"' in p10.stdout)

    # 11) 配置/身份错要能与通道错区分（Armand 12:18）：not_in_agent_session -> config_errors、退 4
    dbp7 = make_db([("2026-12-01", "todo", 0)])
    bad_cfg = pathlib.Path(tempfile.mkdtemp()) / "cfg.cmd"
    bad_cfg.write_text("@echo off" + NL + "echo error: not_in_agent_session" + NL + "exit /b 1" + NL,
                       encoding="utf-8")
    p11 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp7),
                          "--once", "--deliver", "--to", "x", "--mingle", str(bad_cfg)],
                         capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    out11 = [json.loads(l) for l in p11.stdout.splitlines() if l.startswith("{")]
    con7 = sqlite3.connect(dbp7); con7.row_factory = sqlite3.Row
    r7 = con7.execute("select last_error, sent_at from outbox").fetchone()
    con7.close()
    rc += ok(f"配置错计入 deliver_failed 且单列为子集、直接终态（exit={p11.returncode}）",
             p11.returncode == 4 and any(o.get("config_errors", 0) >= 1 for o in out11)
             and any(o.get("deliver_failed", 0) >= 1 for o in out11)
             and all(o.get("deliver_failed_other", 0) == 0 for o in out11)
             and r7["sent_at"] is None and "not_in_agent_session" in (r7["last_error"] or ""))
    con7 = sqlite3.connect(dbp7); con7.row_factory = sqlite3.Row
    gave = con7.execute("select gave_up from outbox").fetchone()[0]
    con7.close()
    rc += ok("配置错直接置 gave_up（等修好后 --reset-failed）", gave == 1)
    rc += ok("输出里能读到 deliver_failed_other（文档与输出一致）",
             any("deliver_failed_other" in o and o["deliver_failed_other"] == 0 for o in out11))

    # 12) --mute-file 参数化：静音只影响自己那份，不碰共享 .notify-mute
    dbp8 = make_db([("2026-12-01", "todo", 0)])
    stub8, calls8 = make_stub()
    mute8 = pathlib.Path(tempfile.mkdtemp()) / "notify.mute"
    mute8.write_text("", encoding="utf-8")
    p12 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp8),
                          "--once", "--deliver", "--to", "x", "--mingle", str(stub8),
                          "--mute-file", str(mute8)], capture_output=True, text=True, env=env,
                         encoding="utf-8", errors="replace")
    n12 = len(list(calls8.glob("*.json"))) if calls8.exists() else 0
    rc += ok(f"--mute-file 生效：静音时 0 次投递（桩 {n12} 次）", n12 == 0)

    # 13) 启动时 stop 标记已存在 -> 明确拒绝启动（75），不与"正常退出 0"混淆
    dbp9 = make_db([("2026-12-01", "todo", 0)])
    stop9 = pathlib.Path(tempfile.mkdtemp()) / "notify.stop"
    stop9.write_text("", encoding="utf-8")
    p13 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp9),
                          "--interval", "1", "--stop-file", str(stop9)], capture_output=True,
                         text=True, env=env, encoding="utf-8", errors="replace", timeout=60)
    rc += ok(f"启动即被 stop 标记挡住 -> exit 75（{p13.returncode}）",
             p13.returncode == 75 and "already stopped by" in p13.stdout)
    rc += ok("首行含 pid / db / stop_file（事故后能指认）",
             "stop_file=" in p13.stdout.splitlines()[0] and "pid=" in p13.stdout.splitlines()[0])

    # 14) heartbeat：写 {round, at, pid}（真实时钟），读者按 2×interval 判 STALE
    dbp10 = make_db([("2026-12-01", "todo", 0)])
    hb = pathlib.Path(tempfile.mkdtemp()) / "hb.json"
    subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp10), "--once",
                    "--heartbeat-file", str(hb)], capture_output=True, text=True, env=env,
                   encoding="utf-8", errors="replace")
    doc = json.loads(hb.read_text(encoding="utf-8"))
    rc += ok(f"心跳文件写 round/at/pid（round={doc.get('round')}）",
             doc.get("round") == 1 and "at" in doc and "pid" in doc)
    chk_ok = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file", str(hb),
                             "--interval", "600"], capture_output=True, text=True,
                            encoding="utf-8")
    rc += ok(f"新鲜心跳 -> ok round=N（{chk_ok.stdout.strip()}）",
             chk_ok.stdout.strip().startswith("ok round=") and "age=" not in chk_ok.stdout)
    # 同一状态内输出必须不变（否则 --check 每两分钟空唤醒一次）
    chk_ok2 = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file", str(hb),
                              "--interval", "600"], capture_output=True, text=True, encoding="utf-8")
    rc += ok("同一状态内输出不变（不带 age）", chk_ok.stdout.strip() == chk_ok2.stdout.strip())
    chk_v = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file", str(hb),
                            "--interval", "600", "--verbose"], capture_output=True, text=True,
                           encoding="utf-8")
    rc += ok(f"--verbose 才给 age（{chk_v.stdout.strip()}）", "age=" in chk_v.stdout)
    # 造陈旧（1 小时前的 at）
    doc["at"] = (datetime.datetime.now(TZ) - datetime.timedelta(hours=1)).isoformat(timespec="seconds")
    hb.write_text(json.dumps(doc), encoding="utf-8")
    chk_stale = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file", str(hb),
                                "--interval", "600"], capture_output=True, text=True,
                               encoding="utf-8")
    rc += ok(f"陈旧心跳 -> STALE round=N 且退 0（{chk_stale.stdout.strip()}）",
             chk_stale.stdout.strip().startswith("STALE round=") and chk_stale.returncode == 0)
    chk_missing = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file",
                                  str(hb.with_name("nope.json")), "--interval", "600"],
                                 capture_output=True, text=True, encoding="utf-8")
    rc += ok("缺失心跳 -> missing 且退 0", chk_missing.stdout.strip() == "missing" and chk_missing.returncode == 0)
    chk_strict = subprocess.run([sys.executable, str(ROOT / "heartbeat_check.py"), "--file", str(hb),
                                 "--interval", "600", "--strict"], capture_output=True, text=True,
                                encoding="utf-8")
    rc += ok(f"--strict 时陈旧退 1（{chk_strict.returncode}）", chk_strict.returncode == 1)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
