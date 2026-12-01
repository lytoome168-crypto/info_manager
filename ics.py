"""ICS 导出（RFC 5545）——`GET /api/ics?range=week`（Carter 2026-12-02 01:43 裁定 2）。

硬约束（照裁定）：
- `UID` 固定 `task_id@profile.local`（同一任务多次导出不会变成多个事件）；
- `DTSTART;TZID=Asia/Shanghai`，不用 UTC（避免他手机时区不同显示错）；
- `VALARM` 提前 30 分钟（`-PT30M`）；
- 行折叠 75 字节（不是 75 字符——中文按 UTF-8 字节算）；
- 换行一律 CRLF；
- 逗号、分号、反斜杠、换行要转义。
- **首版只做"导出文件 + 导入"**：日历 App 订阅不会过 Cloudflare Access 验证码，所以不做订阅地址。
"""
from __future__ import annotations

import datetime
import sqlite3

TZID = "Asia/Shanghai"
TZ = datetime.timezone(datetime.timedelta(hours=8))
MAX_OCTETS = 75
PRODID = "-//vannevar-bash//profile-mvp//ZH"


def escape(text: str) -> str:
    """RFC 5545 3.3.11 TEXT 转义：反斜杠、分号、逗号、换行。"""
    s = (text or "").replace("\\", "\\\\")
    s = s.replace(";", "\\;").replace(",", "\\,")
    s = s.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return s


def fold(line: str) -> str:
    """按 **UTF-8 字节** 折到 75 octets；续行以单个空格开头（不计入首行长度）。"""
    raw = line.encode("utf-8")
    if len(raw) <= MAX_OCTETS:
        return line
    out, cur, cur_len = [], [], 0
    for ch in line:
        b = len(ch.encode("utf-8"))
        limit = MAX_OCTETS if not out else MAX_OCTETS - 1     # 续行要先放一个空格
        if cur_len + b > limit:
            out.append("".join(cur))
            cur, cur_len = [], 0
        cur.append(ch)
        cur_len += b
    if cur:
        out.append("".join(cur))
    return "\r\n ".join(out)


def _utc_stamp(now: datetime.datetime) -> str:
    """DTSTAMP 按 RFC 必须是 UTC；朴素时间按 +08:00 解释（Armand 2026-12-02 01:52）。"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    return now.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _stamp(d: datetime.date, hh: int, mm: int) -> str:
    return f"{d.strftime('%Y%m%d')}T{hh:02d}{mm:02d}00"


def build(rows: list[dict], now: datetime.datetime) -> str:
    """rows: [{item_id, title, due_date, status}]；只有 todo/in_progress 带 due_date 的进日历。"""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    emitted = 0
    for r in rows:
        due = (r.get("due_date") or "").strip()
        if not due:
            continue
        try:
            d = datetime.date.fromisoformat(due)
        except ValueError:
            continue                       # 日期非法就不导出，不猜
        title = r.get("title") or r.get("item_id") or "任务"
        # 到期日按"当天 18:00"放，全天事件在手机上的表现各 App 不同，固定一个明确时刻更可预测
        dtstart = _stamp(d, 18, 0)
        dtend = _stamp(d, 18, 30)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{r['item_id']}@profile.local",
            f"DTSTAMP:{_utc_stamp(now)}",
            f"DTSTART;TZID={TZID}:{dtstart}",
            f"DTEND;TZID={TZID}:{dtend}",
            f"SUMMARY:{escape(title)}",
            f"DESCRIPTION:{escape('截止：' + due)}",
            "STATUS:CONFIRMED",
            "BEGIN:VALARM",
            "TRIGGER:-PT30M",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape('30 分钟后截止：' + title)}",
            "END:VALARM",
            "END:VEVENT",
        ]
        emitted += 1
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in lines) + "\r\n"


def week_range(now: datetime.datetime, days: int = 7) -> tuple[datetime.date, datetime.date]:
    today = now.date()
    return today, today + datetime.timedelta(days=days - 1)


LOOKBACK_DAYS = 30      # 周/月视图只回看 30 天：更早的逾期任务不进日历（Armand 2026-12-02 02:02 取 C）


def from_db(con: sqlite3.Connection, range_: str, now: datetime.datetime) -> str:
    """range_: 'week'（默认）/ 'month' / 'all'。"""
    if range_ not in ("week", "month", "all"):
        # 未知 range 必须报错；原来会"放宽成全部"，等于把错误请求变成更多数据
        raise ValueError(f"bad_range:{range_}")
    days = {"week": 7, "month": 30}.get(range_, 0)
    sql = ("select t.item_id, t.due_date, t.status, "
           "       coalesce(json_extract(d.payload, '$.title'), t.item_id) as title "
           "  from tasks t left join derived d on d.item_id = t.item_id "
           " where t.status in ('todo','in_progress') and t.due_date is not null")
    args: tuple = ()
    if days:
        _start, end = week_range(now, days)
        # 下界：只回看 LOOKBACK_DAYS（含过期未做的短期任务）；更早的不进日历，
        # 否则一个 2020 年的旧任务会永远躺在每次导出里
        floor = (now.astimezone(TZ).date() - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()
        sql += " and t.due_date between ? and ?"
        args = (floor, end.isoformat())
    sql += " order by t.due_date, t.item_id"
    rows = [dict(zip(("item_id", "due_date", "status", "title"), r))
            for r in con.execute(sql, args)]
    return build(rows, now)
