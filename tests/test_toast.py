"""弹窗通道：三条硬约束（Armand 2026-12-02 01:44 + 设计文档）。

1 失败不许静默丢：必须同时有 `toast_failed reason=…` 日志 与 outbox 里一条 QQ 私聊回退行
2 23:00–08:00 不弹，且不产生回退行（deferred 走简报，不是"失败"）
3 Scenario 一律 Default；命令行里不许出现 Alarm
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

import toast  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOON = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=TZ)
NIGHT = datetime.datetime(2026, 12, 2, 23, 59, tzinfo=TZ)


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def db():
    c = sqlite3.connect(":memory:")
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return c


def stub(dirpath: pathlib.Path, *, succeed: bool) -> pathlib.Path:
    """假 powershell：成功时打印 toast-ok；失败时 exit 1 并打 stderr。"""
    p = dirpath / ("ps_ok.cmd" if succeed else "ps_fail.cmd")
    if succeed:
        p.write_text("@echo off" + chr(10) + "echo toast-ok" + chr(10), encoding="utf-8")
    else:
        p.write_text("@echo off" + chr(10) + "echo Focus assist blocked >&2" + chr(10)
                     + "exit /b 1" + chr(10), encoding="utf-8")
    return p


def main():
    rc = 0
    d = pathlib.Path(tempfile.mkdtemp())
    log = d / "toast.log"

    # 1) 成功：日志 toast_ok、不产生回退行
    c = db()
    r = toast.send_with_fallback(c, "今天 18:00 截止：提交材料", "来自「项目协作」· 11-28",
                                 tag="t1", dedupe_key="toast|t1", now=NOON,
                                 powershell=str(stub(d, succeed=True)), log_path=log)
    n = c.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"成功路径：sent={r['sent']}、outbox={n}", r["sent"] is True and n == 0)
    rc += ok("成功路径日志有 toast_ok", "toast_ok" in log.read_text(encoding="utf-8"))

    # 2) 失败：日志 toast_failed + outbox 一条 QQ 私聊同文本
    log2 = d / "toast2.log"
    c2 = db()
    r2 = toast.send_with_fallback(c2, "已逾期 2 天：提交材料", "来自「项目协作」· 11-28",
                                  tag="t2", dedupe_key="toast|t2", now=NOON,
                                  powershell=str(stub(d, succeed=False)), log_path=log2)
    rows = c2.execute("select to_channel, body from outbox").fetchall()
    logs = log2.read_text(encoding="utf-8")
    rc += ok(f"失败路径：sent={r2['sent']}、fallback_enqueued={r2['fallback_enqueued']}",
             r2["sent"] is False and r2["fallback_enqueued"] is True)
    rc += ok(f"日志有 toast_failed reason=…（{logs.splitlines()[0][:40]}…）",
             "toast_failed reason=" in logs)
    rc += ok(f"outbox 一条 QQ 私聊同文本（{rows}）",
             len(rows) == 1 and rows[0][0] == "qq-dm"
             and "已逾期 2 天" in rows[0][1] and "提交材料" in rows[0][1])

    # 3) 失败重放：同 dedupe_key 不写第二条
    toast.send_with_fallback(c2, "已逾期 2 天：提交材料", "来自「项目协作」· 11-28",
                             tag="t2", dedupe_key="toast|t2", now=NOON,
                             powershell=str(stub(d, succeed=False)), log_path=log2)
    n3 = c2.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"同键重复失败不新增回退行（{n3}）", n3 == 1)

    # 4) 静默段：不弹、不写回退行、日志记 deferred
    log3 = d / "toast3.log"
    c3 = db()
    called = d / "should_not_run.cmd"
    called.write_text("@echo off" + chr(10) + "echo CALLED > called.txt" + chr(10), encoding="utf-8")
    r4 = toast.send_with_fallback(c3, "标题", "正文", tag="t4", dedupe_key="toast|t4", now=NIGHT,
                                  powershell=str(called), log_path=log3)
    n4 = c3.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"23:59 不弹（deferred={r4['deferred']}）、不写回退行（outbox={n4}）",
             r4["deferred"] is True and n4 == 0)
    rc += ok("静默段日志是 toast_deferred", "toast_deferred" in log3.read_text(encoding="utf-8"))
    rc += ok("静默段根本没调用 powershell", not (d / "called.txt").exists())

    # 5) Scenario 必须是 Default，且命令行里没有 Alarm
    xml = toast.xml_payload("标题", "正文", ["完成", "1 小时后", "打开"])
    rc += ok(f"XML scenario=Default（{xml[:40]}…）", 'scenario="Default"' in xml and "Alarm" not in xml)
    rc += ok("三个按钮都进了 actions", xml.count("<action ") == 3)
    with_quiet = toast.xml_payload("t", "b", None, sound=True)
    rc += ok("带声时给的是 Notification.Default 音，不是 Alarm",
             "ms-winsoundevent:Notification.Default" in with_quiet)

    # 6) 静默段边界：08:00 整不静默、07:59 静默
    eight = datetime.datetime(2026, 12, 2, 8, 0, tzinfo=TZ)
    before = datetime.datetime(2026, 12, 2, 7, 59, tzinfo=TZ)
    rc += ok("08:00 不算静默、07:59 算",
             toast.in_quiet_hours(eight) is False and toast.in_quiet_hours(before) is True)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
