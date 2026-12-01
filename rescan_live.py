"""重扫候选表（词表/口径改过之后用）。

为什么需要它：`candidates` 是按当时的词表写下的，改了 `ANNOUNCE` 或 `order` 闸之后，
旧候选是**旧口径的产物**；接口读的却是这张表，所以"代码改对了"不等于"页面变对了"。

安全前提（Carter 2026-12-01 21:0x 的纪律：写 live 前先停 daemon）：
  - 默认 --dry-run：只报"会删多少、预期多少"，不动库；
  - --apply 时必须带 --daemon-stopped，否则拒绝执行（两个写者同库的锁冲突至今未实测）；
  - 执行前把 `candidates/candidate_cursors/service_cache/outbox` 行数打出来，执行后再打一次。
退出码：0 成功 / 2 用法错 / 4 前置条件不满足
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sqlite3
import sys
import time

TZ = datetime.timezone(datetime.timedelta(hours=8))
TABLES = ("candidates", "candidate_cursors", "service_cache", "outbox")


def snapshot(con: sqlite3.Connection) -> dict:
    out = {}
    for t in TABLES:
        out[t] = con.execute(f"select count(*) from {t}").fetchone()[0]
    out["records"] = con.execute("select count(*) from records").fetchone()[0]
    out["popup1"] = con.execute("select count(*) from candidates where popup=1").fetchone()[0]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true")
    ap.add_argument("--daemon-stopped", action="store_true",
                    help="确认 notify_daemon 已停（--apply 时必须显式给出）")
    ap.add_argument("--now", default=None, help="APP_NOW，例如 2026-11-28T23:59:00+08:00")
    a = ap.parse_args(argv)

    if a.apply and not a.daemon_stopped:
        print("error: precondition_failed daemon_stopped", file=sys.stderr)
        print("next: 先停 daemon（Carter 放 stop 标记），再带 --daemon-stopped 重跑", file=sys.stderr)
        return 4

    db = pathlib.Path(a.db).resolve()
    if not db.exists():
        print(f"error: db_not_found {db}", file=sys.stderr)
        return 2

    now = (datetime.datetime.fromisoformat(a.now) if a.now
           else datetime.datetime.now(TZ))
    import candidates
    import migrate

    con = sqlite3.connect(str(db))
    before = snapshot(con)
    print(json.dumps({"mode": "apply" if a.apply else "dry-run", "db": str(db),
                      "now": now.isoformat(timespec="seconds"), "before": before},
                     ensure_ascii=False))
    if not a.apply:
        con.close()
        return 0

    migrate.ensure_schema(con)
    con.execute("begin")
    for t in TABLES:
        con.execute(f"delete from {t}")
    con.commit()
    c0, w0 = time.process_time(), time.time()
    stats = candidates.scan(con, now, limit=200000)
    cpu, wall = time.process_time() - c0, time.time() - w0
    after = snapshot(con)
    print(json.dumps({"scan": stats, "cpu_s": round(cpu, 1), "wall_s": round(wall, 1),
                      "after": after,
                      "identity_1": stats["scanned"] == stats["skipped"] + stats["related"],
                      "identity_2": stats["related"] == stats["popup"] + stats["delta_aged_out"]
                      + stats["delta_backfilled_silent"]}, ensure_ascii=False))
    print(json.dumps({"reasons": dict(con.execute(
        "select reason, count(*) from candidates where related=1 group by reason order by 2 desc"))},
        ensure_ascii=False))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
