"""outbox 归属守卫（Carter 2026-12-02 02:35 的设计规则落地）。

规则：**判据按"归属/性质"写，不按"名字"枚举**。
- 投递筛选用 `task_id is null`（谓词）覆盖所有"非任务来源"，新增来源不用改代码；
- 这条守卫检查反面：**任何 task_id 非空的行，必须是任务提醒**（闭合集合，可用枚举 + 反证）。
  否则"有人为了关联给 digest 填上 task_id"会让它从投递路径里消失——静默丢。

实现：用真实写入路径产生四类行（任务提醒 / 候选 / 简报 / 弹窗回退），再检查归属。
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

import digest       # noqa: E402
import notify       # noqa: E402
import toast        # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 2, 8, 5, tzinfo=TZ)
TASK_EVENTS = {"due_today", "overdue", "due_soon", "overdue_1", "overdue_2"}  # 任务提醒的闭合集合


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))

    # 任务提醒（走 notify.apply 的真实写入路径）
    c.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
              "authored_at,pinned,created_at,updated_at) "
              "values ('t1','task','owner_authored','{}','t','owner','t',1,'t','t')")
    c.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
              "values ('t1','s','p',?,'todo')", (NOW.date().isoformat(),))
    c.commit()
    notify.apply(c, NOW, dry_run=False)

    # 候选（真实写入形状）
    c.execute("""insert into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                   due_date, reason, dedupe_key, trigger)
                 values ('qq-dm','候选体',?,NULL,0,NULL,'candidate',NULL,'mention','cand|1','mention')""",
              (NOW.isoformat(),))
    # 简报
    digest.ensure(c, NOW, dry_run=False)
    # 弹窗回退
    d = pathlib.Path(tempfile.mkdtemp())
    fail = d / "ps_fail.cmd"
    fail.write_text("@echo off" + chr(10) + "echo blocked >&2" + chr(10) + "exit /b 1" + chr(10),
                    encoding="utf-8")
    toast.send_with_fallback(c, "标题", "正文", tag="t9", dedupe_key="toast|t9", now=NOW,
                             powershell=str(fail), log_path=d / "t.log")

    rows = [dict(r) for r in c.execute("select dedupe_key, event, task_id from outbox order by id")]
    kinds = {r["event"] for r in rows}
    rc += ok(f"四类行都在（{sorted(kinds)}）", len(rows) >= 4)

    # 反面守卫：task_id 非空的行必须属于任务提醒的闭合集合
    bad = [r for r in rows if r["task_id"] is not None and r["event"] not in TASK_EVENTS]
    rc += ok(f"task_id 非空的行都是任务提醒（越界 {[(r['event'], r['task_id']) for r in bad]}）", not bad)

    # 正面：非任务来源的 task_id 必须为 NULL（否则它会被投递筛选静默跳过）
    non_task = [r for r in rows if r["event"] in ("candidate", "digest", "toast_fallback")]
    rc += ok(f"候选/简报/回退 的 task_id 都是 NULL（{[(r['event'], r['task_id']) for r in non_task]}）",
             all(r["task_id"] is None for r in non_task))

    # 反向证明：把某条 digest 行的 task_id 填上 -> 投递筛选会漏掉它（这就是"静默丢"的机制）
    import notify_daemon
    c.execute("update outbox set task_id='t1' where event='digest'")
    c.commit()
    before = c.execute("select count(*) from outbox where sent_at is null").fetchone()[0]
    stub = d / "mg.cmd"
    stub.write_text("@echo off" + chr(10) + "echo ok" + chr(10), encoding="utf-8")
    notify_daemon._deliver_pending_outbox(c, "ccrpn", str(stub), NOW.isoformat(timespec="seconds"))
    left = [r["event"] for r in c.execute("select event from outbox where sent_at is null")]
    rc += ok(f"填了 task_id 的 digest 行确实被漏掉（剩余未发 {left}）", "digest" in left)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
