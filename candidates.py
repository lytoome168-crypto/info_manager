"""候选集：从群消息里挑出"与他直接相关"的条目（R2′），并决定是否弹。

R2′（owner 2026-12-01 11:00）：**相关性高于静默** —— 直接点名、他购买的服务/订单、
名单/结果公布、带截止日的事，即使群设为安静也要弹。

只存触发片段（snippet）与原因（reason），不复制整条正文；去重键 `conv_id|sent_at|rowid`。
"""
from __future__ import annotations

import datetime
import re
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))

# 触发来源（Carter 11:00：通知正文必须能解释"为什么弹"）
# 主体条件（Armand 11:06）：只命中词不算相关——"我的会员到期了"是别人的事。
# 除 announcement 外，必须出现 owner 的称呼/@，或消息 addressee 指向 owner。
OWNER_TERMS = ("@我", "@owner", "@老板", "老板你", "你那个", "你的")
MENTION = re.compile(r"@\s*(我|owner|老板)|叫我|找你|问你")
ORDER = re.compile(r"订单|套餐|续费|到期|退款|发货")
DEADLINE = re.compile(r"截止|deadline|DDL|最晚|之前提交")
ANNOUNCE = re.compile(r"名单|结果|公布|录取|分组|排班")


def _has_owner_subject(body: str, addressee: str | None, owner_terms) -> bool:
    terms = tuple(owner_terms or OWNER_TERMS)
    if any(t in body for t in terms):
        return True
    return bool(addressee and addressee not in ("none", "", None))


def classify(body: str, addressee: str | None = None, owner_terms=None
             ) -> tuple[bool, str | None, str | None]:
    """返回 (related, reason, snippet)。

    规则（Carter 11:05 四条信号 + Armand 11:06 的主体条件）：
      mention      正文点名 owner
      order        订单/套餐/到期… **且**主体是 owner（点名或 addressee 指向 owner）
      deadline     截止/DDL…      与 announcement 同宽（owner 原话四类并列），
                   但排除"别人的第一人称"（我的/我这边 … 且没点名 owner）
      announcement 名单/结果/公布  —— 无条件（Carter 的端到端样本要求）
    """
    if not body:
        return False, None, None
    subject = _has_owner_subject(body, addressee, owner_terms)
    for reason, pat in (("mention", MENTION), ("order", ORDER),
                        ("deadline", DEADLINE), ("announcement", ANNOUNCE)):
        m = pat.search(body)
        if not m:
            continue
        if reason == "order" and not subject:
            continue                      # 订单/套餐类必须主体是 owner（负控 A/B）
        if reason == "deadline" and not subject:
            # 与 announcement 同宽，但"我的 ddl 是明天"这种别人的第一人称不算
            if re.search(r"我的|我这边|我这", body):
                continue
        start = max(0, m.start() - 12)
        end = min(len(body), m.end() + 12)
        return True, reason, body[start:end]
    return False, None, None


FRESH_HOURS = 24          # 新鲜度窗口默认 24 小时（可被 CAND_FRESH_HOURS 覆盖）


def _advance(con, platform, conv_id, sent_at, rowid, backfill, stamp) -> None:
    """推进水位：**只前进不后退**。

    每条处理过的记录都要推进（包括不相关/被跳过的），但必须比较当前水位——
    否则扫到"水位之前"的旧记录时会把 cursor 拉回去，下一轮又把新记录当旧记录重扫
    （Armand 11:32 的反向 bug：同一批数据三轮 scanned=9/8/9）。
    """
    cur = con.execute("select last_sent_at, last_rowid from candidate_cursors "
                      "where platform=? and conv_id=?", (platform, conv_id)).fetchone()
    if cur and cur[0] is not None:
        key_new = (sent_at or "", rowid or 0)
        key_old = (cur[0], cur[1] or 0)
        if key_new <= key_old:
            return                        # 不后退
    con.execute("""insert into candidate_cursors(platform, conv_id, last_sent_at, last_rowid,
                   backfilled, updated_at) values (?,?,?,?,?,?)
                   on conflict(platform,conv_id) do update set
                     last_sent_at=excluded.last_sent_at, last_rowid=excluded.last_rowid,
                     backfilled=excluded.backfilled, updated_at=excluded.updated_at""",
                (platform, conv_id, sent_at, rowid, 1 if backfill else 0, stamp))


def scan(con: sqlite3.Connection, now: datetime.datetime, *, limit: int = 500,
         fresh_hours: int | None = None) -> dict:
    """扫未处理过的记录，写入 candidates（幂等）。"""
    import groups

    import os

    hours = fresh_hours if fresh_hours is not None else int(os.environ.get("CAND_FRESH_HOURS", FRESH_HOURS))
    fresh_cut = (now - datetime.timedelta(hours=hours)).astimezone(TZ).isoformat(timespec="seconds")
    stamp = now.astimezone(TZ).isoformat(timespec="seconds")
    rows = con.execute(
        "select platform, conv_id, sent_at, rowid, body from records "
        "where body is not null order by sent_at, rowid limit ?", (limit,)).fetchall()
    stats = {"scanned": 0, "related": 0, "popup": 0, "skipped": 0,
             "skipped_by_age": 0, "backfill": 0}
    # backfill 按"群"判定一次：本轮扫描开始时该群有没有水位（不是逐条判定）
    first_scan_convs = {(p_, c_) for (p_, c_) in con.execute(
        "select platform, conv_id from records where body is not null").fetchall()
        if con.execute("select 1 from candidate_cursors where platform=? and conv_id=?",
                       (p_, c_)).fetchone() is None}
    for platform, conv_id, sent_at, rowid, body in rows:
        cur = con.execute("select last_sent_at, last_rowid from candidate_cursors "
                          "where platform=? and conv_id=?", (platform, conv_id)).fetchone()
        # 是否已在水位之前（只影响"算不算新扫描"，**不影响能否弹**，Carter 11:34）
        passed = bool(cur and cur[0] is not None and
                      ((sent_at or "") < cur[0] or
                       ((sent_at or "") == cur[0] and (rowid or 0) <= (cur[1] or 0))))
        backfill = (platform, conv_id) in first_scan_convs   # 首次扫这个群（逐群判定一次）

        related, reason, snippet = classify(body, addressee=None)
        stale = bool(sent_at) and sent_at < fresh_cut
        key = f"{conv_id}|{sent_at}|{rowid}"

        if not passed:
            stats["scanned"] += 1
            if backfill:
                stats["backfill"] += 1
        if not related:
            if not passed:
                stats["skipped"] += 1
            _advance(con, platform, conv_id, sent_at, rowid, backfill, stamp)
            continue

        d = groups.decide(con, platform, conv_id, related)
        if not passed:
            stats["related"] += 1
        # 能不能弹只看两件事：相关 + 在新鲜度窗口内；与水位无关（Carter 11:34 新口径）
        popup = bool(d["popup"]) and not stale and not backfill
        if stale and not passed:
            # 只在"本轮实际处理"时计数；passed 的记录每轮都会走到这里，累加会让稳态看起来对、原因是错的
            stats["skipped_by_age"] += 1
        con.execute("""insert or ignore into candidates(platform, conv_id, source_key, reason,
                       related, popup, group_state, snippet, created_at, aged, backfill)
                       values (?,?,?,?,1,?,?,?,?,?,?)""",
                    (platform, conv_id, key, reason, 1 if popup else 0,
                     d["state"], snippet, stamp,
                     # 写入时就互斥（Armand 11:50）：回溯产物不计 aged，读的时候不必再记得互斥
                     1 if (stale and not backfill) else 0,
                     1 if backfill else 0))
        # 一致性：以**库里那条候选**的 popup 为准（backfill 写入的行 popup=0，不能被后来的轮次补发）
        stored = con.execute("select popup from candidates where source_key=?", (key,)).fetchone()
        if stored and stored[0]:
            body_txt = popup_body(platform, conv_id, reason, snippet or "", sent_at)
            cur_out = con.execute("""insert or ignore into outbox(to_channel, body, would_send_at, sent_at,
                           muted, task_id, event, due_date, reason, dedupe_key, trigger)
                           values ('qq-dm', ?, ?, NULL, 0, NULL, 'candidate', NULL, ?, ?, ?)""",
                                  (body_txt, stamp, reason, f"cand:{key}", reason))
            if cur_out.rowcount:                     # 只数"新进 outbox"的，重复扫描不虚增
                stats["popup"] += 1
        _advance(con, platform, conv_id, sent_at, rowid, backfill, stamp)
    con.commit()
    # 两个计数从表推，天然不随重扫变化（Carter 11:48）
    # 写入时已互斥（aged 与 backfill 不会同时为 1），查询直接数
    stats["aged_out"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and aged=1").fetchone()[0]
    stats["backfilled_silent"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and backfill=1").fetchone()[0]
    # 兼容旧报告：skipped_by_age 作为 aged_out 的别名
    stats["skipped_by_age"] = stats["aged_out"]
    return stats


def popup_body(platform: str, conv_id: str, reason: str, snippet: str,
               sent_at: str | None = None) -> str:
    """通知正文必须带触发来源（Carter 11:00），否则"为什么弹"不可解释。"""
    why = {"mention": "点名你", "order": "你的订单/服务", "deadline": "有截止日",
           "announcement": "名单/结果公布"}.get(reason, reason)
    when = ""
    if sent_at:
        try:
            when = f"（{datetime.date.fromisoformat(sent_at[:10]).strftime('%m-%d')} 发布）"
        except ValueError:
            when = ""
    return f"[群消息] {conv_id}{when} 触发原因：{why}｜片段：{snippet}"
