"""ask.py 规则版"问一句"：三个快捷问题 + 无依据必须 no_evidence（不编）。"""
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

import ask  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=TZ)


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def db():
    con = sqlite3.connect(":memory:")
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return con


def main():
    rc = 0

    # 空库：三个问题都必须 no_evidence，不许编
    c = db()
    for q in ("today_first", "week_promises", "quiet_groups"):
        r = ask.answer(c, q, NOW)
        rc += ok(f"空库 {q} -> no_evidence（cites={len(r['cites'])}）",
                 r["conclusion"] == "no_evidence" and r["cites"] == [] and r["count"] == 0)

    # 未知问题：明确报错，不给编造结论
    r = ask.answer(c, "what_is_love", NOW)
    rc += ok("未知问题 -> unknown_question（不是空结论）", r.get("error") == "unknown_question")

    # today_first：逾期排前面，最多 3 条
    c = db()
    for iid, title, due in (("t1", "交材料", "2026-11-28"), ("t2", "回邮件", "2026-12-01"),
                            ("t3", "订票", "2026-11-20"), ("t4", "闲聊", "2026-12-20")):
        c.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
                  "authored_at,pinned,created_at,updated_at) "
                  "values (?,'task','owner_authored',?,'t','owner','t',1,'t','t')",
                  (iid, '{"title": "%s"}' % title))
        c.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
                  "values (?, 'sha', 'pwa', ?, 'todo')", (iid, due))
    c.commit()
    r = ask.answer(c, "today_first", NOW)
    titles = [x["title"] for x in r["cites"]]
    rc += ok(f"today_first 按到期升序取前 3（{titles}）",
             titles == ["订票", "交材料", "回邮件"] and r["count"] == 3)
    rc += ok("today_first 不包含未到期任务", "闲聊" not in titles)

    # week_promises：只取 7 天内的 deadline/order，且 cites 带 conv4
    c = db()
    rows = (("1035676391", "2026-11-29T10:00:00+08:00", "deadline", "最晚周五交"),
            ("908370050", "2026-11-30T11:00:00+08:00", "announcement", "名单公布了"),
            ("698055782", "2026-11-20T11:00:00+08:00", "order", "套餐到期"))   # 11 天前，不该进
    for conv, sent, reason, snip in rows:
        key = f"{conv}|{sent}|999"
        c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
                  "group_state,snippet,created_at,aged,backfill) values ('qq',?,?,?,?,1,0,'unset',?,?,0,0)",
                  (conv, key, sent, reason, snip, sent))
    c.commit()
    r = ask.answer(c, "week_promises", NOW)
    got = [x["snippet"] for x in r["cites"]]
    rc += ok(f"week_promises 只取 7 天内 deadline/order（{got}）",
             got == ["最晚周五交"] and r["count"] == 1)
    rc += ok("cites 带 conv4（尾 4 位，不是全 ID）",
             r["cites"][0]["conv4"] == "6391" and "1035676391" not in str(r["cites"][0]))

    # quiet_groups：按命中数降序取前 3
    c = db()
    for conv, n in (("1111", 5), ("2222", 9), ("3333", 2), ("4444", 7)):
        for i in range(n):
            c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
                      "group_state,snippet,created_at,aged,backfill) values ('qq',?,?,?, 'mention',1,0,"
                      "'unset','x',?,0,0)",
                      (conv, f"{conv}|2026-11-29T10:00:0{i%10}+08:00|{i}", "2026-11-29T10:00:00+08:00",
                       "2026-11-29T10:00:00+08:00"))
    c.commit()
    r = ask.answer(c, "quiet_groups", NOW)
    order = [(x["conv4"], x["hits"]) for x in r["cites"]]
    rc += ok(f"quiet_groups 按命中数降序取前 3（{order}）", order == [("2222", 9), ("4444", 7), ("1111", 5)])

    # 回归（Armand 20:24）：600 条窗口外的旧候选 + 1 条窗口内，必须返回那 1 条，不许假 no_evidence
    c = db()
    for i in range(600):
        sent = "2026-11-01T10:00:00+08:00"
        c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
                  "group_state,snippet,created_at,aged,backfill) values "
                  "('qq','9000',?,?,'deadline',1,0,'unset','旧',?,0,0)",
                  (f"9000|{sent}|{i}", sent, sent))
    fresh = "2026-11-30T10:00:00+08:00"
    c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
              "group_state,snippet,created_at,aged,backfill) values "
              "('qq','1001',?,?,'order',1,0,'unset','新鲜',?,0,0)",
              (f"1001|{fresh}|1", fresh, fresh))
    c.commit()
    r = ask.answer(c, "week_promises", NOW)
    rc += ok(f"600 条窗口外 + 1 条窗口内 -> 返回窗口内那条（结论={r['conclusion'][:18]}，count={r['count']}）",
             r["count"] == 1 and r["cites"][0]["snippet"] == "新鲜")

    # 候选卡排序与标签（Carter 21:04）：order > deadline > mention > announcement，同类按时间倒序
    c = db()
    seq = (("announcement", "2026-11-28T10:00:00+08:00"), ("order", "2026-11-01T10:00:00+08:00"),
           ("mention", "2026-11-20T10:00:00+08:00"), ("mention", "2026-11-26T10:00:00+08:00"),
           ("deadline", "2026-11-25T10:00:00+08:00"))
    for i, (reason, sent) in enumerate(seq):
        c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,"
                  "group_state,snippet,created_at,aged,backfill) values "
                  "('qq',?,?,?,?,1,0,'unset','x','t',0,0)", (f"conv{i}", f"conv{i}|{sent}|1", sent, reason))
    c.commit()
    page = ask.candidates_page(c)
    got = [(x["label"], x["sent_at"][5:10]) for x in page["items"]]
    # Carter 21:19：deadline > mention > order > announcement
    rc += ok(f"候选卡按类别排序（{got}）",
             [g[0] for g in got] == ["截止", "点名", "点名", "你的订单", "环境公告"])
    rc += ok("点名类内按时间倒序（11-26 在 11-20 前）", got[1][1] == "11-26" and got[2][1] == "11-20")

    # 标签覆盖率（Armand 21:07）：scan 能写出的每个 reason 都必须有标签，未知 reason 不许猜
    scan_reasons = ("order", "deadline", "mention", "mention_by_service", "mention_broadcast",
                    "announcement")
    missing = [r for r in scan_reasons if ask.label_for(r) is None]
    rc += ok(f"scan 写出的 6 个 reason 都有标签（缺 {missing or '无'}）", missing == [])
    rc += ok("未知 reason -> None（不猜成『环境公告』）", ask.label_for("brand_new_reason") is None)

    # context 端点
    c = db()
    for iid in ("t1", "t2"):
        c.execute("insert into derived(item_id,kind,origin,payload,derive_version,authored_by,"
                  "authored_at,pinned,created_at,updated_at) "
                  "values (?,'task','owner_authored','{}','t','owner','t',1,'t','t')", (iid,))
    c.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
              "values ('t1','sha','pwa','2026-11-30','todo')")
    c.execute("insert into tasks(item_id,intent_sha,origin_ref,due_date,status) "
              "values ('t2','sha','pwa','2026-12-20','todo')")
    c.execute("insert into candidates(platform,conv_id,source_key,sent_at,reason,related,popup,group_state,"
              "snippet,created_at,aged,backfill) values ('qq','1','k','2026-11-29T10:00:00+08:00','mention',"
              "1,0,'unset','x','t',0,0)")
    c.commit()
    ctx = ask.context(c, NOW.date())
    rc += ok(f"context 计数（today_tasks={ctx['today_tasks']}, candidates={ctx['candidates']}）",
             ctx["today_tasks"] == 1 and ctx["candidates"] == 1)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
