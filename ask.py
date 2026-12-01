"""规则版"问一句"（Carter 2026-12-01 20:12）。

不用模型：三个快捷问题各自一条查询，**无依据必须返回 `no_evidence`，不许编**。
返回结构固定：`{q, conclusion, cites: [{conv4, sent_at, snippet}], count}`。
`conv4` 是 conv_id 尾 4 位（与房间/报告一致：正文与完整 ID 不外泄）。
"""
from __future__ import annotations

import datetime
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))

QUESTIONS = {
    "today_first": "今天先做什么",
    "week_promises": "这周我答应了什么",
    "quiet_groups": "哪个群该安静了",
}

MAX_CITES = 3




# Carter 21:19 更正 21:04 的排序：deadline > mention > order > announcement。
# 依据是抽样：deadline 27 条抽 10 条约 6 条有用（学校/考核/比赛截止），
# order 4 条人工判 0 条真（全是商家套话），该把 0/4 放到 6/10 后面。
CATEGORY_RANK = {"deadline": 0, "mention": 1, "mention_by_service": 1, "mention_broadcast": 1,
                 "order": 2, "announcement": 3}
CATEGORY_LABEL = {"order": "你的订单", "deadline": "截止", "mention": "点名",
                  "mention_by_service": "点名", "mention_broadcast": "点名",
                  "announcement": "环境公告"}


def label_for(reason: str) -> str | None:
    """标签只从 reason 推（Armand 21:07）：不认识的 reason **不猜**，返回 None 交给前端显示原因。"""
    return CATEGORY_LABEL.get(reason)


def candidates_page(con: sqlite3.Connection, limit: int = 20) -> dict:
    """`GET /api/candidates`：按类别排序 + 类别标签（Carter 21:04 第三条）。"""
    rows = con.execute(
        "select conv_id, sent_at, reason, popup, snippet, source_key from candidates "
        " where related=1").fetchall()
    # 排序键（Armand 21:07）：rank asc, sent_at desc, source_key asc
    # 两段稳定排序实现：先按 source_key 升序（同 rank 同秒时的第三键），
    # 再按 sent_at 倒序，最后按 rank 升序（Python 的 sort 是稳定的）。
    rows.sort(key=lambda r: str(r[5]))
    rows.sort(key=lambda r: (r[1] is None, r[1] or ""), reverse=True)
    rows.sort(key=lambda r: CATEGORY_RANK.get(r[2], 9))
    rows.sort(key=lambda r: (CATEGORY_RANK.get(r[2], 9), r[1] is None))
    # 第二段稳定排序：同一类内按 sent_at 倒序
    items = [{"conv4": _tail4(r[0]), "sent_at": r[1], "reason": r[2], "label": label_for(r[2]),
              "popup": r[3], "snippet": r[4]} for r in rows[:limit]]
    return {"items": items, "order": ["deadline", "mention", "order", "announcement"],
            "labels": CATEGORY_LABEL, "total": len(rows)}


def _tail4(conv_id: str) -> str:
    s = str(conv_id or "")
    return s[-4:] if len(s) >= 4 else s


def _no_evidence(q: str) -> dict:
    return {"q": q, "conclusion": "no_evidence", "cites": [], "count": 0}


def context(con: sqlite3.Connection, today: datetime.date) -> dict:
    """`GET /api/ask/context`：今天要做的任务数、候选数。"""
    d = today.isoformat()
    tasks = con.execute(
        "select count(*) from tasks where status in ('todo','in_progress') "
        "  and due_date is not null and due_date <= ?", (d,)).fetchone()[0]
    cands = con.execute("select count(*) from candidates where related=1").fetchone()[0]
    return {"today": d, "today_tasks": tasks, "candidates": cands}


def answer(con: sqlite3.Connection, q: str, now: datetime.datetime) -> dict:
    if q not in QUESTIONS:
        return {"error": "unknown_question", "questions": QUESTIONS}
    today = now.astimezone(TZ).date()

    if q == "today_first":
        # 标题只在 derived.payload 里（tasks 表没有 title 列），用 json_extract 取，取不到就不编
        rows = con.execute(
            "select t.item_id, t.status, t.due_date, "
            "       json_extract(d.payload, '$.title') as title "
            "  from tasks t left join derived d on d.item_id = t.item_id "
            " where t.status in ('todo','in_progress') and t.due_date is not null and t.due_date <= ? "
            " order by t.due_date asc, t.item_id asc limit ?", (today.isoformat(), MAX_CITES)).fetchall()
        if not rows:
            return _no_evidence(q)
        # 没有标题时只报 item_id，**不替它编一个说法**
        parts = [(r[3] or r[0]) + f"（{r[2]} 到期）" for r in rows]
        return {"q": q, "conclusion": "先做：" + "；".join(parts), "count": len(rows),
                "cites": [{"task_id": r[0], "due_date": r[2], "title": r[3]} for r in rows]}

    if q == "week_promises":
        # 按**消息时间**算这周，不是按扫描时间：candidates.created_at 是扫描戳，
        # 首次回溯会把三个月前的消息标成"刚刚创建"（我 20:2x 在真语料上踩过）。
        since = (now - datetime.timedelta(days=7)).astimezone(TZ).isoformat(timespec="seconds")
        # 按 sent_at **列**排序/过滤（Armand 20:24：按 source_key 排等于按 conv_id 排，
        # 会把窗口内的消息挡在 limit 之外，输出假无依据）
        rows = con.execute(
            "select conv_id, sent_at, snippet, reason from candidates "
            " where related=1 and reason in ('deadline','order') "
            "   and sent_at is not null and sent_at >= ? "
            " order by sent_at desc, conv_id asc limit ?", (since, MAX_CITES)).fetchall()
        if not rows:
            return _no_evidence(q)
        cites = [{"conv4": _tail4(r[0]), "sent_at": r[1], "snippet": r[2], "reason": r[3]}
                 for r in rows]
        return {"q": q, "conclusion": f"最近 7 天有 {len(rows)} 件带截止/订单性质的事", "count": len(rows),
                "cites": cites}

    # quiet_groups：按候选命中数降序取前 3
    rows = con.execute(
        "select conv_id, count(*) as hits, max(created_at) as last_at from candidates "
        " where related=1 group by conv_id order by hits desc, conv_id asc limit ?",
        (MAX_CITES,)).fetchall()
    if not rows:
        return _no_evidence(q)
    cites = [{"conv4": _tail4(r[0]), "hits": r[1], "last_at": r[2]} for r in rows]
    top = cites[0]
    return {"q": q, "conclusion": f"群 …{top['conv4']} 命中最多（{top['hits']} 条）", "count": len(cites),
            "cites": cites}
