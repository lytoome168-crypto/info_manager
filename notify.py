"""C9 事件触发提醒（干跑）：只写 outbox 的 would_send 行，不发送、不碰 QQ。

口径（设计 v1.0，Carter 2026-12-01 00:42）：
  eligible(task) = status ∈ {todo,in_progress} and muted=0
                   and due_date is not null and due_date <= 今天(Asia/Shanghai, 取自 APP_NOW)
  事件 event     = 'overdue'（due_date < 今天）| 'due_today'（due_date == 今天）
  去重键         = (task_id, due_date, event)；同一事件只产生一行
  关闭后停       = done/closed 一律不 eligible；已通知过的事件也不再重复
  静音           = muted=1 落一行 reason='muted'（muted=1），不产生 would_send
  报告           = scanned / eligible / would_send / excluded{not_due,muted,dedupe_hit,closed}

outbox 里 `sent_at` 恒为 NULL（干跑），`would_send_at` 为本次运行时间。
"""
from __future__ import annotations

import datetime
import json
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))
CHANNEL = "qq-dm"
QUIET_START, QUIET_END = 23, 8      # 默认静默时段（本地时区），可被 Carter/owner 改


def today_local(now: datetime.datetime) -> datetime.date:
    return now.astimezone(TZ).date()


def in_quiet_hours(now: datetime.datetime) -> bool:
    h = now.astimezone(TZ).hour
    return h >= QUIET_START or h < QUIET_END


def event_of(task: dict, today: datetime.date) -> str | None:
    due = task.get("due_date")
    if not due:
        return None
    due_d = datetime.date.fromisoformat(due)
    if due_d < today:
        return "overdue"
    if due_d == today:
        return "due_today"
    return None


def message_body(con: sqlite3.Connection, item_id: str, due_date: str | None, event: str) -> str:
    """提醒正文的**唯一**生成处：outbox 记录与实际发送共用，避免"记录的内容≠发出去的内容"。

    优先用任务标题（人读得懂），没有标题才退 item id。
    """
    title = None
    try:
        row = con.execute("select payload from derived where item_id=?", (item_id,)).fetchone()
        if row:
            payload = json.loads((row[0] if not isinstance(row, dict) else row["payload"]) or "{}")
            title = (payload or {}).get("title")
    except (sqlite3.Error, ValueError):
        title = None
    return f"提醒：{title or item_id} 到期 {due_date}（{event}）"


def plan(con: sqlite3.Connection, now: datetime.datetime, key_suffix: str = "") -> dict:
    """算出本轮该发什么；不写库。"""
    today = today_local(now)
    rows = con.execute(
        "select item_id, status, due_date, coalesce(muted,0) from tasks order by item_id").fetchall()
    stats = {"scanned": len(rows), "eligible": 0, "would_send": 0, "deferred": 0,
             "excluded": {"not_due": 0, "muted": 0, "dedupe_hit": 0, "closed": 0}}
    items = []
    for item_id, status, due_date, muted in rows:
        if status in ("done", "closed"):
            stats["excluded"]["closed"] += 1
            continue
        ev = event_of({"due_date": due_date}, today)
        if ev is None:
            stats["excluded"]["not_due"] += 1
            continue
        stats["eligible"] += 1
        key = f"{item_id}|{due_date}|{ev}"
        # 真投递模式：只有"已发出"或"已放弃"才算处理过；未发出的行要留给重试
        if key_suffix == "":
            seen = con.execute(
                "select 1 from outbox where dedupe_key=? and coalesce(muted,0)=0 "
                "and (sent_at is not null or gave_up=1)", (key,)).fetchone()
        else:
            seen = con.execute("select 1 from outbox where dedupe_key=? and coalesce(muted,0)=0",
                               (key + key_suffix,)).fetchone()
        if seen:
            stats["excluded"]["dedupe_hit"] += 1
            continue
        if muted:
            # 静音是临时状态：它不能永久吃掉这一次提醒（Armand 00:52）。
            # 用独立键 `key|muted`，解除静音后当天仍可补发一次。
            stats["excluded"]["muted"] += 1
            items.append({"task_id": item_id, "due_date": due_date, "event": ev,
                          "reason": "muted", "muted": 1, "dedupe_key": key + "|muted" + key_suffix})
            continue
        if in_quiet_hours(now):
            # 静默时段：记 deferred（不占裸键），08:00 后可补发一次
            stats["deferred"] += 1
            items.append({"task_id": item_id, "due_date": due_date, "event": ev,
                          "reason": "deferred", "muted": 0, "deferred": 1,
                          "dedupe_key": key + "|deferred" + key_suffix})
            continue
        stats["would_send"] += 1
        items.append({"task_id": item_id, "due_date": due_date, "event": ev,
                      "reason": ev, "muted": 0, "dedupe_key": key + key_suffix})
    return {"stats": stats, "items": items, "today": today.isoformat()}


def apply(con: sqlite3.Connection, now: datetime.datetime, dry_run: bool = True) -> dict:
    """把计划写进 outbox。

    dry_run=True：键加 `|dry` 后缀 —— 干跑行只与干跑行去重，**不阻塞真投递**
    （否则先干跑一遍，同一天就永远发不出去）。
    dry_run=False：用裸键，与投递记录共享去重；本函数仍不发送。
    """
    p = plan(con, now, key_suffix="|dry" if dry_run else "")
    stamp = now.astimezone(TZ).isoformat(timespec="seconds")
    try:
        for it in p["items"]:
            body = message_body(con, it["task_id"], it["due_date"], it["event"])
            con.execute("""insert or ignore into outbox(to_channel, body, would_send_at, sent_at, muted,
                           task_id, event, due_date, reason, dedupe_key, deferred)
                           values (?,?,?,NULL,?,?,?,?,?,?,?)""",
                        (CHANNEL, body, stamp, it["muted"], it["task_id"], it["event"],
                         it["due_date"], it["reason"], it["dedupe_key"], it.get("deferred", 0)))
        con.commit()
    except Exception:
        con.rollback()
        raise
    p["dry_run"] = dry_run
    return p
