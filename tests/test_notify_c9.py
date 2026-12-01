"""C9a~C9g：事件触发提醒的干跑口径。"""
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

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import notify  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=TZ)      # 今天 = 2026-12-01


def db(tasks):
    c = sqlite3.connect(":memory:")
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    for i, (due, status, muted) in enumerate(tasks, 1):
        iid = f"t{i}"
        c.execute("""insert into derived(item_id,kind,origin,cites,payload,derive_version,created_at,updated_at)
                     values (?,?,?,?,?,?,?,?)""",
                  (iid, "task", "cited", '[{"conv_id":"c","sent_at":"2026-11-01T09:00:00+08:00","rowid":1,"hash12":"a"}]',
                   "{}", "v1", "n", "n"))
        c.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status,muted) values (?,?,?,?,?,?)",
                  (iid, f"s{i}", f"r{i}", due, status, muted))
    c.commit()
    return c


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def rows(c):
    return c.execute("select task_id,event,reason,muted,sent_at from outbox order by task_id").fetchall()


def main():
    rc = 0
    # C9a 无到期 -> 0 行
    c = db([("2026-12-05", "todo", 0)])
    p = notify.apply(c, NOW)
    rc += ok("C9a 无到期 -> outbox 0 行", len(rows(c)) == 0 and p["stats"]["would_send"] == 0)

    # C9d 多条到期各一条、可溯
    c = db([("2026-12-01", "todo", 0), ("2026-11-28", "in_progress", 0), ("2026-12-05", "todo", 0)])
    p = notify.apply(c, NOW)
    r = rows(c)
    rc += ok("C9d 当天到期 + 逾期各 1 条，未到期不发",
             len(r) == 2 and {x[0] for x in r} == {"t1", "t2"}
             and dict((x[0], x[1]) for x in r) == {"t1": "due_today", "t2": "overdue"})

    # C9b 同日重复运行 -> 不重复
    p2 = notify.apply(c, NOW)
    rc += ok("C9b 同日再跑 -> 去重命中、不新增",
             len(rows(c)) == 2 and p2["stats"]["excluded"]["dedupe_hit"] == 2)

    # 改 due 后再跑 -> 新事件（新 due_date）
    c.execute("update tasks set due_date='2026-11-20' where item_id='t1'")
    c.commit()
    p3 = notify.apply(c, NOW)
    rc += ok("改 due 后产生新事件（去重键含 due_date）",
             len(rows(c)) == 3 and p3["stats"]["would_send"] == 1)

    # C9c 静音 -> 落 muted 行、无 would_send
    c2 = db([("2026-12-01", "todo", 1)])
    p4 = notify.apply(c2, NOW)
    r2 = rows(c2)
    rc += ok("C9c 静音 -> 一行 muted，would_send=0",
             len(r2) == 1 and r2[0][2] == "muted" and r2[0][3] == 1 and p4["stats"]["would_send"] == 0)

    # C9f 关闭后停
    c3 = db([("2026-12-01", "done", 0), ("2026-11-01", "closed", 0)])
    p5 = notify.apply(c3, NOW)
    rc += ok("C9f done/closed 一律不发", len(rows(c3)) == 0 and p5["stats"]["excluded"]["closed"] == 2)

    # C9e 字段齐 + sent_at 恒 NULL
    c4 = db([("2026-11-30", "todo", 0)])
    notify.apply(c4, NOW)
    row = c4.execute("select task_id,reason,would_send_at,sent_at,muted,dedupe_key from outbox").fetchone()
    rc += ok("C9e outbox 字段齐、sent_at 为 NULL",
             all(x is not None for x in (row[0], row[1], row[2], row[5])) and row[3] is None and row[4] == 0)

    # C9g 逐任务对账：eligible 必须有一条 would_send 或 muted/dedupe 记录
    c5 = db([("2026-12-01", "todo", 0), ("2026-11-25", "todo", 0)])
    p6 = notify.apply(c5, NOW)
    per_task = {r[0] for r in rows(c5)}
    rc += ok("C9g 逐任务对账（每个 eligible 都有记录）",
             per_task == {"t1", "t2"} and p6["stats"]["eligible"] == 2)

    # 静音行不得占用去重键：解除静音后当天可补发一次（Armand 00:52）
    c6 = db([("2026-12-01", "todo", 1)])
    notify.apply(c6, NOW)
    c6.execute("update tasks set muted=0 where item_id='t1'")
    c6.commit()
    p7 = notify.apply(c6, NOW)
    rc += ok("解除静音后当天补发一次（muted 不占去重键）",
             p7["stats"]["would_send"] == 1
             and c6.execute("select count(*) from outbox where coalesce(muted,0)=0").fetchone()[0] == 1)

    # C9k 静默时段：23:00–08:00 只 deferred，08:00 后补发一次，不重复
    c7 = db([("2026-12-01", "todo", 0)])
    night = datetime.datetime(2026, 12, 1, 23, 30, tzinfo=TZ)
    p8 = notify.apply(c7, night)
    rc += ok("C9k 23:30 -> deferred=1、would_send=0",
             p8["stats"]["deferred"] == 1 and p8["stats"]["would_send"] == 0)
    morning = datetime.datetime(2026, 12, 2, 8, 5, tzinfo=TZ)
    p9 = notify.apply(c7, morning)
    p10 = notify.apply(c7, morning)
    rc += ok("C9k 次日 08:05 补发一次、再跑不重复",
             p9["stats"]["would_send"] == 1 and p10["stats"]["would_send"] == 0)

    # C9l 崩溃重启幂等：sent_at 已写 -> 重启后同事件 0 发
    c8 = db([("2026-12-01", "todo", 0)])
    notify.apply(c8, NOW, dry_run=False)          # 真投递模式的行（裸键）
    c8.execute("update outbox set sent_at='2026-12-01T09:00:00+08:00'")
    c8.commit()
    p11 = notify.apply(c8, NOW, dry_run=False)      # 模拟进程重启后的真投递模式
    rc += ok("C9l 重启后同一事件不重复投递（sent_at 判定）",
             p11["stats"]["would_send"] == 0 and p11["stats"]["excluded"]["dedupe_hit"] == 1)

    # 记录的内容必须与实际发送的内容同源（同一 body 生成函数）
    c9 = db([("2026-12-01", "todo", 0)])
    c9.execute("update derived set payload=? where item_id='t1'",
               ('{"title":"[测试] 标题进入正文"}',))
    c9.commit()
    notify.apply(c9, NOW)
    row = c9.execute("select body from outbox").fetchone()
    rc += ok("outbox.body 用任务标题（记录与实际发送同源）",
             "[测试] 标题进入正文" in (row[0] or ""))

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
