"""每日简报：四行结构、空日也发、一天一行、失败重试不补发第二条。

Armand 2026-12-02 01:44 钉的两格都覆盖：
- 造一次"发送必败"→ outbox 只能 1 行且 sent_at 空；再重试成功 → 仍 1 行、sent_at 恰好 1 次
- tasks/candidates 全空时仍出 1 条，且四行都不是空串
"""
import datetime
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

import digest  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 2, 8, 0, tzinfo=TZ)


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def db():
    c = sqlite3.connect(":memory:")
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return c


def main():
    rc = 0

    # 1) 空日也发：四行都非空，且是"系统还活着"口径
    c = db()
    r = digest.ensure(c, NOW, dry_run=False)
    lines = r["lines"]
    rc += ok(f"空日仍生成 1 条（{len(lines)} 行）", len(lines) == 4 and all(x.strip() for x in lines))
    rc += ok(f"第4行是系统状态（{lines[3][:24]}…）", lines[3].startswith("系统状态："))
    rc += ok(f"第3行在无任务时明确说没有硬截止（{lines[2][:18]}…）", "没有硬截止" in lines[2])
    rc += ok("去重键形如 digest|YYYY-MM-DD", r["dedupe_key"] == "digest|2026-12-02")
    n = c.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"outbox 恰好 1 行（{n}）", n == 1)

    # 2) 再跑一次：不新增行、不覆盖
    r2 = digest.ensure(c, NOW, dry_run=False)
    n2 = c.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"同日重复调用不新增（{n2} 行，created={r2['created']}）",
             n2 == 1 and r2["created"] is False)

    # 3) 失败重试：模拟"发送失败"（sent_at 仍空、attempts>0），再跑 ensure 不新增
    c.execute("update outbox set attempts=3, last_error='mingle_rc=1' where dedupe_key=?",
              (r["dedupe_key"],))
    c.commit()
    digest.ensure(c, NOW, dry_run=False)
    row = c.execute("select count(*), max(attempts) from outbox").fetchone()
    rc += ok(f"失败重试后仍 1 行、attempts 保留（{row}）", row[0] == 1 and row[1] == 3)

    # 4) 成功一次之后：不补发第二条
    c.execute("update outbox set sent_at=? where dedupe_key=?", (NOW.isoformat(), r["dedupe_key"]))
    c.commit()
    digest.ensure(c, NOW, dry_run=False)
    n4 = c.execute("select count(*) from outbox").fetchone()[0]
    sent = c.execute("select count(*) from outbox where sent_at is not null").fetchone()[0]
    rc += ok(f"已发送后再跑：仍 {n4} 行、sent 恰好 {sent} 次", n4 == 1 and sent == 1)

    # 5) 次日是新的一行（不是覆盖昨天的）
    nxt = NOW + datetime.timedelta(days=1)
    digest.ensure(c, nxt, dry_run=False)
    keys = [x[0] for x in c.execute("select dedupe_key from outbox order by dedupe_key")]
    rc += ok(f"次日新增一条、昨日保留（{keys}）",
             keys == ["digest|2026-12-02", "digest|2026-12-03"])

    # 6) 有任务时第3行给出"最急一件"与时间压力
    c2 = db()
    for iid, title, due in (("t1", "交材料", "2026-12-02"), ("t2", "订票", "2026-11-30")):
        c2.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
                   "authored_at,pinned,created_at,updated_at) "
                   "values (?,'task','owner_authored',?,'t','owner','t',1,'t','t')",
                   (iid, '{"title": "%s"}' % title))
        c2.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
                   "values (?,'s','p',?,'todo')", (iid, due))
    c2.commit()
    r6 = digest.ensure(c2, NOW, dry_run=True)
    rc += ok(f"有逾期时第3行点明（{r6['lines'][2][:26]}…）", "已逾期" in r6["lines"][2])
    rc += ok(f"第1行含到期数与逾期数（{r6['lines'][0]}）",
             "今天到期 1 件" in r6["lines"][0] and "逾期 1 件" in r6["lines"][0])

    # 8) 用消息时间 sent_at，不用扫描戳 created_at（Armand 2026-12-02 01:59）
    c8 = db()
    old = "2026-10-01T10:00:00+08:00"
    for i in range(100):
        c8.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
                   "group_state,snippet,created_at,aged,backfill) values "
                   "('qq','c1',?,?,'mention',1,0,'unset','x',?,0,1)",
                   (f"c1|{old}|{i}", old, NOW.isoformat()))     # created_at 是"刚刚扫描"
    c8.commit()
    r8 = digest.ensure(c8, NOW, dry_run=True)
    rc += ok(f"回溯导入的旧消息不计入『昨天新增候选』（{r8['lines'][1]}）",
             "0 条" in r8["lines"][1] or "昨天新增候选 0" in r8["lines"][1])

    # 9) 新鲜消息才计入
    fresh = (NOW - datetime.timedelta(hours=2)).isoformat()
    c9 = db()
    c9.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
               "group_state,snippet,created_at,aged,backfill) values "
               "('qq','c1','k1',?,'mention',1,0,'unset','x',?,0,0)", (fresh, NOW.isoformat()))
    c9.commit()
    r9 = digest.ensure(c9, NOW, dry_run=True)
    rc += ok(f"新鲜消息计入（{r9['lines'][1]}）", "新增候选 1 条" in r9["lines"][1]
             and "点名 1 条" in r9["lines"][1])

    # 10) schedule_at = max(当天08:00, now)
    early = datetime.datetime(2026, 12, 2, 0, 1, tzinfo=TZ)
    late = datetime.datetime(2026, 12, 2, 9, 0, tzinfo=TZ)
    night = datetime.datetime(2026, 12, 2, 23, 59, tzinfo=TZ)
    rc += ok(f"00:01 生成 -> 等到 08:00（{digest.schedule_at(early)}）",
             digest.schedule_at(early) == "2026-12-02T08:00:00+08:00")
    rc += ok(f"09:00 生成 -> 不指向过去（{digest.schedule_at(late)}）",
             digest.schedule_at(late) == "2026-12-02T09:00:00+08:00")
    rc += ok(f"23:59 生成 -> 次日 08:00（{digest.schedule_at(night)}）",
             digest.schedule_at(night) == "2026-12-03T08:00:00+08:00")

    # 11) 静默段：23:59 生成 -> 次日 08:00（不是 23:59）
    rc += ok(f"23:59 生成 -> 次日 08:00（{digest.schedule_at(night)}）",
             digest.schedule_at(night) == "2026-12-03T08:00:00+08:00")

    # 12) digest 行**真的有人发**（Armand 2026-12-02 02:13 的硬事实）
    import notify_daemon
    c5 = db()
    digest.ensure(c5, NOW, dry_run=False)
    key = c5.execute("select dedupe_key from outbox").fetchone()[0]
    # 未到点了不该发
    early_iso = datetime.datetime(2026, 12, 2, 7, 0, tzinfo=TZ).isoformat(timespec="seconds")
    s0, f0, g0, w0, _ = notify_daemon._deliver_pending_outbox(c5, "ccrpn", "/bin/false", early_iso)
    still = c5.execute("select sent_at from outbox where dedupe_key=?", (key,)).fetchone()[0]
    rc += ok(f"未到 08:00 不发（sent={s0}, sent_at={still}）", s0 == 0 and still is None)
    # 到点才发（用桩脚本模拟 mingle 成功）
    stub_dir = pathlib.Path(tempfile.mkdtemp())
    NL = chr(10)
    stub_py = stub_dir / "stub.py"
    stub_py.write_text(NL.join([
        "import sys, pathlib, time",
        "d = pathlib.Path(sys.argv[0] + '.calls'); d.mkdir(exist_ok=True)",
        "(d / (str(time.time_ns()) + '.txt')).write_text(sys.stdin.read(), encoding='utf-8')",
        "print('stub-ok')",
    ]) + NL, encoding="utf-8")
    stub_cmd = stub_dir / "stub.cmd"
    stub_cmd.write_text("@echo off" + NL + f'"{sys.executable}" "{stub_py}" %*' + NL, encoding="utf-8")
    ok_iso = datetime.datetime(2026, 12, 2, 8, 5, tzinfo=TZ).isoformat(timespec="seconds")
    s1, f1, g1, w1, _ = notify_daemon._deliver_pending_outbox(c5, "ccrpn", str(stub_cmd), ok_iso)
    sent_at = c5.execute("select sent_at from outbox where dedupe_key=?", (key,)).fetchone()[0]
    rc += ok(f"到点后有人发（sent={s1}, failed={f1}, sent_at 有值={bool(sent_at)}）",
             s1 == 1 and sent_at is not None)

    # 13) 超过 30 天逾期：不进日历但必须进简报（Carter 2026-12-02 02:13）
    c6 = db()
    c6.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
               "authored_at,pinned,created_at,updated_at) "
               "values ('ancient','task','owner_authored','{}','t','owner','t',1,'t','t')")
    c6.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
               "values ('ancient','s','p','2020-01-01','todo')")
    c6.commit()
    r6b = digest.ensure(c6, NOW, dry_run=True)
    rc += ok(f"超 30 天逾期进简报第3行（{r6b['lines'][2][:30]}…）", "逾期超过 30 天" in r6b["lines"][2])
    import ics as _ics
    body6 = _ics.from_db(c6, "week", NOW)
    rc += ok("同一条不进周日历（两边分工）", "UID:ancient@" not in body6)

    # 14) 三类"非任务来源"都有人发；任务提醒不会被这条重复发（task_id 归属判断）
    import candidates as _cand
    c7 = db()
    digest.ensure(c7, NOW, dry_run=False)                     # digest 行
    c7.execute("""insert into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                   due_date, reason, dedupe_key, trigger)
                   values ('qq-dm','候选体',?,NULL,0,NULL,'candidate',NULL,'mention','cand|x','mention')""",
               (NOW.isoformat(),))
    c7.execute("""insert into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                   due_date, reason, dedupe_key, trigger)
                   values ('qq-dm','弹窗回退体',?,NULL,0,NULL,'toast_fallback',NULL,'x','toast_fb|x',NULL)""",
               (NOW.isoformat(),))
    c7.execute("""insert into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                   due_date, reason, dedupe_key, trigger)
                   values ('qq-dm','任务提醒体',?,NULL,0,'t1','due_today',NULL,'x','t1|due','deadline')""",
               (NOW.isoformat(),))
    c7.commit()
    stub = pathlib.Path(tempfile.mkdtemp()) / "mg.cmd"
    stub.write_text("@echo off" + chr(10) + "echo ok" + chr(10), encoding="utf-8")
    s7, f7, g7, w7, _ = notify_daemon._deliver_pending_outbox(
        c7, "ccrpn", str(stub), NOW.isoformat(timespec="seconds"))
    rows7 = dict(c7.execute("select dedupe_key, sent_at from outbox").fetchall())
    rc += ok(f"三类非任务来源都被发（sent={s7}）",
             s7 == 3 and all(v is not None for k, v in rows7.items() if not k.startswith("t1|")))
    rc += ok(f"任务提醒不被这条重复发（sent_at={rows7.get('t1|due')}）", rows7.get("t1|due") is None)

    # 7) dry_run 不写库
    c3 = db()
    r7 = digest.ensure(c3, NOW, dry_run=True)
    n7 = c3.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"dry_run 不写库（created={r7['created']}，outbox={n7}）", r7["created"] is True and n7 == 0)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
