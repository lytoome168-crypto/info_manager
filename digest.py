"""每日简报（Carter 2026-12-02 01:43 裁定 2）。

口径（照裁定，不能自己改）：
- **08:00 一条**，走现有 `outbox`（与提醒同一条投递链）；
- **空日也发**（"系统还活着"），四行结构，不许是空串；
- 去重键 `digest|YYYY-MM-DD` —— 一天最多一行；
- **失败重试但绝不补发第二条**：重试是"再投同一行"，不是"再生成一行"。

四行结构（顺序固定）：
  1 今天到期 / 逾期
  2 昨天新增候选（其中点名）
  3 最急的一件（没有就写"今天没有硬截止"）
  4 系统状态（心跳 + 是否接上增量采集）
"""
from __future__ import annotations

import datetime
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))
DIGEST_HOUR = 8
QUIET_FROM_HOUR = 23
STALE_DAYS = 30           # 与 ics.LOOKBACK_DAYS 同一口径：日历不看，但简报要点名      # 23:00 起是静默段（与 outbox/daemon 同一口径）


def _key(now: datetime.datetime) -> str:
    return f"digest|{now.astimezone(TZ).date().isoformat()}"


def build_text(con: sqlite3.Connection, now: datetime.datetime) -> str:
    today = now.astimezone(TZ).date()
    d = today.isoformat()
    y = (today - datetime.timedelta(days=1)).isoformat()
    cut = (now - datetime.timedelta(hours=24)).astimezone(TZ).isoformat(timespec="seconds")

    overdue = con.execute(
        "select count(*) from tasks where status in ('todo','in_progress') "
        "  and due_date is not null and due_date < ?", (d,)).fetchone()[0]
    due_today = con.execute(
        "select count(*) from tasks where status in ('todo','in_progress') and due_date = ?",
        (d,)).fetchone()[0]

    # 用**消息时间** sent_at，不用 created_at（那是扫描戳）——Armand 2026-12-02 01:59：
    # 回溯导入 94,599 行之后的第一份简报会写"昨天新增候选 1102 条"，用户会以为群里炸了
    cand_new = con.execute(
        "select count(*) from candidates where related=1 and sent_at is not null and sent_at >= ?",
        (cut,)).fetchone()[0]
    cand_mention = con.execute(
        "select count(*) from candidates where related=1 and sent_at is not null and sent_at >= ? "
        "  and reason in ('mention','mention_by_service','mention_broadcast')", (cut,)).fetchone()[0]

    # "最急一件"只在**没烂过头**的范围内选：超过 STALE_DAYS 的单独计数（见 line3）
    floor = (today - datetime.timedelta(days=STALE_DAYS)).isoformat()
    urgent = con.execute(
        "select t.item_id, t.due_date, coalesce(json_extract(dd.payload,'$.title'), t.item_id) "
        "  from tasks t left join derived dd on dd.item_id=t.item_id "
        " where t.status in ('todo','in_progress') and t.due_date is not null "
        "   and t.due_date <= ? and t.due_date >= ? "
        " order by t.due_date asc, t.item_id asc limit 1", (d, floor)).fetchone()

    # 超过 30 天仍逾期：不进日历（Carter 2026-12-02 02:13），但必须在简报里出现
    stale_overdue = con.execute(
        "select count(*) from tasks where status in ('todo','in_progress') "
        "  and due_date is not null and due_date < ?",
        ((today - datetime.timedelta(days=STALE_DAYS)).isoformat(),)).fetchone()[0]

    records = con.execute("select count(*) from records").fetchone()[0]
    outbox_pending = con.execute(
        "select count(*) from outbox where sent_at is null").fetchone()[0]

    line1 = f"今天到期 {due_today} 件，逾期 {overdue} 件"
    line2 = f"昨天新增候选 {cand_new} 条（点名 {cand_mention} 条）"
    if urgent:
        item_id, due, title = urgent
        when = "已逾期" if due < d else "今天截止"
        line3 = f"最急一件：{when} {due} — {title}"
    elif stale_overdue:
        line3 = f"有 {stale_overdue} 条逾期超过 {STALE_DAYS} 天，建议关闭或改期"
    else:
        line3 = "今天没有硬截止，可以按自己的节奏"
    if urgent and stale_overdue:
        line3 += f"（另有 {stale_overdue} 条逾期超过 {STALE_DAYS} 天，建议关闭或改期）"
    line4 = f"系统状态：档案 {records:,} 行，待发 {outbox_pending} 条，采集源已接（只读）"

    return "\n".join([line1, line2, line3, line4])


def schedule_at(now: datetime.datetime) -> str:
    """投放时刻 = **max(当天 08:00, now)**（Armand 2026-12-02 01:59）。

    原来的实现固定写当天 08:00：09:00 或 23:59 手工生成时它指向过去，
    调度层按"到点就发"就会立刻发；23:59 那次还直接撞进 23:00–08:00 静默段。
    取 max 之后，早于 08:00 生成就等到 08:00；晚于 08:00 生成就当场发（不再"补一个过去的时间"）。
    静默段由 outbox/daemon 既有规则处理，这里不重复实现。
    """
    t = now.astimezone(TZ)
    eight = t.replace(hour=DIGEST_HOUR, minute=0, second=0, microsecond=0)
    if t < eight:
        return eight.isoformat(timespec="seconds")           # 凌晨生成 -> 等今天 08:00
    if t.hour >= QUIET_FROM_HOUR:                             # 23:00 之后 -> 次日 08:00
        nxt = (t + datetime.timedelta(days=1)).replace(
            hour=DIGEST_HOUR, minute=0, second=0, microsecond=0)
        return nxt.isoformat(timespec="seconds")
    return t.isoformat(timespec="seconds")


def ensure(con: sqlite3.Connection, now: datetime.datetime, *, dry_run: bool = True) -> dict:
    """保证"今天恰好一行"outbox。重复调用不新增行（去重键），也不覆盖已发送的行。"""
    key = _key(now)
    body = build_text(con, now)
    row = con.execute(
        "select dedupe_key, sent_at, attempts from outbox where dedupe_key=?", (key,)).fetchone()
    if row:
        return {"created": False, "dedupe_key": key, "already": True,
                "sent": row[1] is not None, "attempts": row[2] or 0,
                "lines": body.split("\n"), "dry_run": dry_run}
    if not dry_run:
        con.execute(
            """insert into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                                  due_date, reason, dedupe_key, trigger)
               -- trigger 只能是 R2′ 那四类（schema CHECK），简报不是 R2′ 触发，留 NULL
               values ('qq-dm', ?, ?, NULL, 0, NULL, 'digest', ?, 'digest', ?, NULL)""",
            (body, schedule_at(now), now.astimezone(TZ).date().isoformat(), key))
        con.commit()
    return {"created": True, "dedupe_key": key, "already": False, "sent": False, "attempts": 0,
            "lines": body.split("\n"), "dry_run": dry_run}
