"""事实卡：唯一写入入口 + 时效判定（owner 2026-12-02 01:41 第 2 条；Carter 拆解三段式）。

为什么要有唯一入口：`created_at` 不给 DEFAULT（时间本身是事实），但"必须写"不等于"必须写对"。
三种时间语义（无时区 / Z / +00:00）混进库，`ORDER BY` 的字典序就不再等于时间序——
今晚已经因为"看起来像时间的东西"返工过两次（`candidates.created_at` 是扫描戳、`source_key` 排序排的是群号）。

判据（Armand 2026-12-02 00:43，两条同时成立才接受）：
  ① `datetime.fromisoformat(s)` 不抛异常        —— 挡"日不存在"（2/30、4/31、非闰年 2/29）
  ② `d.isoformat() == s`                        —— 挡"格式漂移"（'Z' 归一成 '+00:00'、毫秒位数变化）
并且只接受 `+08:00`（schema 的 CHECK 同口径）：字符串序 == 时间序。
"""
from __future__ import annotations

import datetime
import hashlib
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))
SUFFIX = "+08:00"


class BadTime(ValueError):
    """时间串不合格（格式对但日期不存在，或时区不是 +08:00，或格式会漂移）。"""


def now_iso(now: datetime.datetime | None = None) -> str:
    """**唯一**时间入口：产出带 +08:00 的 ISO 串。"""
    t = now or datetime.datetime.now(TZ)
    if t.tzinfo is None:
        t = t.replace(tzinfo=TZ)          # 朴素时间按 +08:00 解释，不假设 UTC
    return t.astimezone(TZ).replace(microsecond=0).isoformat(timespec="seconds")


def check_iso(value: str) -> str:
    """校验并返回原串；不合格抛 BadTime。两条判据 + 只认 +08:00。"""
    if not isinstance(value, str) or not value:
        raise BadTime("empty")
    if not value.endswith(SUFFIX):
        raise BadTime(f"not_local_offset:{value}")
    try:
        d = datetime.datetime.fromisoformat(value)
    except ValueError as exc:              # ① 日不存在（2/30、4/31、非闰年 2/29）
        raise BadTime(f"unparsable:{exc}") from exc
    if d.isoformat() != value:             # ② 格式漂移
        raise BadTime(f"format_drift:{d.isoformat()}")
    return value


def fact_id(subject: str, kind: str, text: str) -> str:
    raw = f"{subject}|{kind}|{text}".encode("utf-8")
    return "fact:" + hashlib.sha256(raw).hexdigest()[:16]


def add(con: sqlite3.Connection, *, subject: str, kind: str, text: str, source_kind: str,
        source_ref: str | None = None, confidence: float = 0.5, valid_from: str | None = None,
        valid_until: str | None = None, stale_after: str | None = None,
        now: datetime.datetime | None = None) -> str:
    """写一张事实卡；时间一律经 `check_iso`（不许绕过）。返回 fact_id。"""
    stamp = now_iso(now)
    for name, val in (("valid_from", valid_from), ("valid_until", valid_until),
                      ("stale_after", stale_after)):
        if val is not None:
            check_iso(val)
    fid = fact_id(subject, kind, text)
    con.execute(
        """insert into facts(fact_id, subject, kind, text, source_kind, source_ref, cites,
                             confidence, valid_from, valid_until, stale_after, status,
                             created_at, updated_at)
           values (?,?,?,?,?,?,'[]',?,?,?,?, 'active', ?, ?)
           -- 重复写入**不许擦掉已有字段**（本轮测试抓到的真 bug：第二次 add 不带 valid_until，
           -- 原来会把已有的 valid_until 覆盖成 NULL，于是"过期判定"永远为假）
           on conflict(fact_id) do update set
             confidence=coalesce(excluded.confidence, facts.confidence),
             valid_from=coalesce(excluded.valid_from, facts.valid_from),
             valid_until=coalesce(excluded.valid_until, facts.valid_until),
             stale_after=coalesce(excluded.stale_after, facts.stale_after),
             source_ref=coalesce(excluded.source_ref, facts.source_ref),
             status='active', updated_at=excluded.updated_at""",
        (fid, subject, kind, text, source_kind, source_ref, confidence,
         valid_from, valid_until, stale_after, stamp, stamp))
    con.commit()
    return fid


def is_stale(fact: dict, now: datetime.datetime | None = None) -> bool:
    """过期判定：`valid_until` 或 `stale_after` 已过 -> True。**过期要提示，不许当事实用。**"""
    today = now_iso(now)
    for key in ("valid_until", "stale_after"):
        v = fact.get(key)
        if v and v <= today:
            return True
    return False


def recall(con: sqlite3.Connection, subject: str, kind: str | None = None,
           now: datetime.datetime | None = None, include_stale: bool = False) -> list[dict]:
    """注入用的取卡：默认只给未过期且 active 的。"""
    sql = "select * from facts where subject=? and status='active'"
    args: list = [subject]
    if kind:
        sql += " and kind=?"
        args.append(kind)
    cur = con.execute(sql, args)
    cols = [c[0] for c in cur.description]          # 不依赖调用方是否设过 row_factory
    out = []
    for row in cur.fetchall():
        d = dict(zip(cols, row))
        if not include_stale and is_stale(d, now):
            continue
        out.append(d)
    return out


def record_use(con: sqlite3.Connection, fact_id_: str, used_for: str, query: str | None = None,
               now: datetime.datetime | None = None) -> None:
    """每次用卡判定都留痕（将来训练语料 + 事后核"当时依据什么"）。"""
    cur = con.execute("select * from facts where fact_id=?", (fact_id_,))
    cols = [c[0] for c in cur.description]
    row = cur.fetchone()
    stale = 1 if (row and is_stale(dict(zip(cols, row)), now)) else 0
    con.execute("""insert into fact_uses(fact_id, used_at, used_for, query, was_stale)
                   values (?,?,?,?,?)""", (fact_id_, now_iso(now), used_for, query, stale))
    con.commit()
