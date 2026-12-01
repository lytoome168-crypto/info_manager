"""ICS 导出：RFC 5545 的六条硬约束（Carter 2026-12-02 01:43）。

判据都是"能被机器判"的：
1 UID 固定 `task_id@profile.local`（同一任务重复导出不产生重复事件）
2 `DTSTART;TZID=Asia/Shanghai`（不用 UTC，避免时区显示错）
3 `VALARM TRIGGER:-PT30M`
4 每行 ≤ 75 **字节**（中文按 UTF-8 算），续行以单个空格开头
5 换行一律 CRLF；首行 BEGIN:VCALENDAR、末行 END:VCALENDAR
6 逗号/分号/反斜杠/换行转义；非法日期不导出（不猜）
"""
import datetime
import os
import pathlib
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import ics  # noqa: E402

NOW = datetime.datetime(2026, 12, 2, 9, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))


def os_startswith(lines, prefix):
    return bool(lines) and lines[0].startswith(prefix)


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    rows = [
        {"item_id": "pwa:abc123", "title": "提交材料", "due_date": "2026-12-03"},
        {"item_id": "pwa:def456", "title": "报名, 缴费; 确认\\复核", "due_date": "2026-12-05"},
        {"item_id": "pwa:ghi789", "title": "无到期日", "due_date": None},
        {"item_id": "pwa:jkl012", "title": "非法日期", "due_date": "2026-13-45"},
        {"item_id": "pwa:长" * 40, "title": "标题很长" * 30, "due_date": "2026-12-06"},
    ]
    text = ics.build(rows, NOW)

    rc += ok("首行 BEGIN:VCALENDAR、末行 END:VCALENDAR",
             text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n"))
    rc += ok("只用 CRLF（没有孤立 \\n）", "\n" not in text.replace("\r\n", ""))
    rc += ok("UID 固定 task_id@profile.local", "UID:pwa:abc123@profile.local" in text)
    rc += ok("DTSTART 带 TZID=Asia/Shanghai",
             "DTSTART;TZID=Asia/Shanghai:20261203T180000" in text)
    rc += ok("VALARM 提前 30 分钟", text.count("TRIGGER:-PT30M") == 3)   # 三条合法事件

    # 只有 3 条事件：无 due_date、非法日期被跳过
    rc += ok("无到期日与非法日期都不导出", text.count("BEGIN:VEVENT") == 3)

    # 转义：逗号 ; 反斜杠 ; 分号
    rc += ok("逗号/分号/反斜杠被转义",
             "SUMMARY:报名\\, 缴费\\; 确认\\\\复核" in text)

    # 行折叠：每个物理行 ≤ 75 字节，续行以空格开头
    phys = text.split("\r\n")
    too_long = [l for l in phys if len(l.encode("utf-8")) > 75]
    rc += ok(f"每行 ≤ 75 字节（超长 {len(too_long)} 行）", not too_long)
    folded = [l for l in phys if l.startswith(" ")]
    rc += ok(f"存在续行且续行以单个空格开头（{len(folded)} 行）", len(folded) > 0)

    # 同一任务导两次，UID 相同（日历不会产生重复事件）
    t2 = ics.build(rows[:1], NOW)
    uid1 = [l for l in text.split("\r\n") if l.startswith("UID:pwa:abc123")][0]
    uid2 = [l for l in t2.split("\r\n") if l.startswith("UID:pwa:abc123")][0]
    rc += ok("同一任务两次导出 UID 相同", uid1 == uid2)

    # DTSTAMP 必须是 UTC（Armand 2026-12-02 01:52）：09:00+08:00 -> 01:00Z
    ts = [l for l in text.split("\r\n") if l.startswith("DTSTAMP:")]
    rc += ok(f"DTSTAMP 用 UTC（{ts[0] if ts else '无'}）", os_startswith(ts, "DTSTAMP:20261202T010000Z"))
    naive = ics.build([rows[0]], datetime.datetime(2026, 12, 2, 9, 0))
    ts2 = [l for l in naive.split("\r\n") if l.startswith("DTSTAMP:")]
    rc += ok(f"朴素时间按 +08:00 解释（{ts2[0] if ts2 else '无'}）",
             os_startswith(ts2, "DTSTAMP:20261202T010000Z"))

    # 未知 range 必须报错（不能放宽成全部）
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    try:
        ics.from_db(con, "garbage", NOW)
        bad = None
    except ValueError as e:
        bad = str(e)
    rc += ok(f"未知 range 抛 ValueError（{bad}）", bad is not None and bad.startswith("bad_range"))
    ok_week = ics.from_db(con, "week", NOW)
    rc += ok("合法 range=week 不抛错", ok_week.startswith("BEGIN:VCALENDAR"))
    con.close()

    # 周视图下界：2020 年的旧任务不进、10 天前的过期任务进（Armand 2026-12-02 02:02 取 C）
    import sqlite3 as _sq
    c2 = _sq.connect(":memory:")
    c2.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    for iid, due in (("old2020", "2020-01-01"), ("recent_overdue", "2026-11-22"),
                     ("soon", "2026-12-05"), ("far", "2027-06-01")):
        c2.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
                   "authored_at,pinned,created_at,updated_at) "
                   "values (?,'task','owner_authored','{}','t','owner','t',1,'t','t')", (iid,))
        c2.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
                   "values (?,'s','p',?,'todo')", (iid, due))
    c2.commit()
    # 边界：**正好 30 天包含**（Armand 2026-12-02 02:16 的 29/30/31 三点）。
    # 注意：只放 29 与 31 两天，<= 与 < 两种实现都绿 —— 必须放"正好 30 天"这一点。
    c2.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
               "authored_at,pinned,created_at,updated_at) "
               "values ('exact30','task','owner_authored','{}','t','owner','t',1,'t','t')")
    c2.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
               "values ('exact30','s','p','2026-11-02','todo')")     # 今天(12-02) 减 30 天
    c2.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
               "authored_at,pinned,created_at,updated_at) "
               "values ('d31','task','owner_authored','{}','t','owner','t',1,'t','t')")
    c2.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
               "values ('d31','s','p','2026-11-01','todo')")         # 31 天前
    c2.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
               "authored_at,pinned,created_at,updated_at) "
               "values ('d8','task','owner_authored','{}','t','owner','t',1,'t','t')")
    c2.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
               "values ('d8','s','p','2026-12-10','todo')")          # 上界外一天
    c2.commit()
    body = ics.from_db(c2, "week", NOW)
    rc += ok("正好 30 天（2026-11-02）在窗口内 -> 导出", "UID:exact30@" in body)
    rc += ok("31 天前（2026-11-01）不在 -> 不导出", "UID:d31@" not in body)
    rc += ok("上界外一天（2026-12-10）不导出", "UID:d8@" not in body)

    # X-Window 与实际过滤同源（Carter 2026-12-02 02:20 / Armand 02:22）
    f_w, e_w = ics.window("week", NOW)
    rc += ok(f"week 窗口 = 今天-30..今天+7（{f_w}..{e_w}）",
             f_w == "2026-11-02" and e_w == "2026-12-09")
    f_m, e_m = ics.window("month", NOW)
    rc += ok(f"month 窗口 = 今天-30..今天+30（{f_m}..{e_m}）",
             f_m == "2026-11-02" and e_m == "2026-12-32"[:10] or e_m == "2027-01-01")
    rc += ok("all 无窗口（头不写）", ics.window("all", NOW) == ("", ""))
    due_dates = [l.split(":")[1][:8] for l in body.split("\r\n") if l.startswith("DTSTART;")]
    inside = all(f_w.replace("-", "") <= d[:8] <= e_w.replace("-", "") for d in due_dates)
    rc += ok(f"导出集合全部落在声明窗口内（{due_dates}）", inside)
    rc += ok("week 不含 2020 年的旧任务", "UID:old2020@" not in body)
    rc += ok("week 含 10 天前的过期任务", "UID:recent_overdue@" in body)
    rc += ok("week 含本周即将到期", "UID:soon@" in body)
    rc += ok("week 不含 7 天之外", "UID:far@" not in body)
    allbody = ics.from_db(c2, "all", NOW)
    # 现在夹具共 7 条（old2020/recent_overdue/soon/far/exact30/d31/d8），all 应全含
    rc += ok(f"all 含全部 7 条（无上下界，实际 {allbody.count('BEGIN:VEVENT')}）",
             allbody.count("BEGIN:VEVENT") == 7)
    c2.close()

    # 空库：合法但无事件（不是报错、不是空串）
    empty = ics.build([], NOW)
    rc += ok("无任务时仍是合法 VCALENDAR（0 事件）",
             empty.startswith("BEGIN:VCALENDAR") and empty.count("BEGIN:VEVENT") == 0)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
