"""增量采集：把"源目录里新出现的行"接进 live 库（Carter 2026-12-01 23:45 第 1 条）。

三条纪律：
- **只读源**：源目录里的 jsonl 一律不写、不改、不删；
- **默认干跑**：只报"若此刻有新消息，会进几条候选、会弹几条"，不动库；
- **写库前抢写闸**：与 daemon / serve 共用 `<db 目录>/write.lock`，抢不到就不写（不是排队）。

判据（Carter 早先钉的五条，本脚本输出覆盖前四条；第五条要真投递时才有观测）：
  ① 真增量（新行数 > 0 才有意义，不是"看起来在跑"）
  ② popup 用真实时钟算新鲜度
  ③ 每条候选能回查 records 的 (conv_id, sent_at, rowid)（`--apply` 时校验）
  ④ outbox 行数 == popup 行数（干跑里只报"会写几条"）
退出码：0 成功 / 2 用法错 / 4 抢不到写闸
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import sqlite3
import sys

TZ = datetime.timezone(datetime.timedelta(hours=8))


def iter_source(src: pathlib.Path, exclude: set[str]):
    for p in sorted(src.glob("group_*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            conv = str(d.get("group") or p.stem.replace("group_", ""))
            if conv in exclude or not d.get("group_name"):
                continue
            body = (d.get("body") or "").strip()
            if not body or not d.get("sent_at"):
                continue
            yield p.name, conv, d, body


def existing_keys(db: sqlite3.Connection) -> set[tuple]:
    return {(c, s, r) for c, s, r in
            db.execute("select conv_id, sent_at, rowid from records")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--declare-exclusion", action="append", default=[],
                    metavar="CONV_ID[:REASON]",
                    help="把某个群写进库内排除清单（之后所有增量都跳过它）")
    ap.add_argument("--include-excluded", action="store_true",
                    help="显式要求连排除清单里的群也导入（默认跳过并计数）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true")
    ap.add_argument("--now", default=None, help="APP_NOW；默认真实时钟（判据②要求真实时钟）")
    ap.add_argument("--notify-dry-run", action="store_true", default=True)
    ap.add_argument("--watch", action="store_true",
                    help="常驻：每 --interval 秒跑一���（默认干跑，不写库）")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--rounds", type=int, default=0, help="--watch 最多跑几轮（0=无限；测试用）")
    ap.add_argument("--stop-file", default=None, help="--watch 见到该文件就退出")
    a = ap.parse_args(argv)

    if a.watch:
        import time
        base = [x for x in (argv if argv is not None else sys.argv[1:]) if x != "--watch"]
        rounds = 0
        while True:
            rounds += 1
            print(json.dumps({"watch_round": rounds}, ensure_ascii=False), flush=True)
            code = main(base)
            if a.stop_file and pathlib.Path(a.stop_file).exists():
                return code
            if a.rounds and rounds >= a.rounds:
                return code
            time.sleep(max(1, a.interval))

    src = pathlib.Path(a.source).resolve()
    db_path = pathlib.Path(a.db).resolve()
    # 入口先把"读的是哪个文件"打印出来：路径错/盘符错必须在这里就看见，而不是在后面当成逻辑失败
    print(json.dumps({"db_resolved": str(db_path), "db_exists": db_path.exists(),
                      "source_resolved": str(src), "source_exists": src.is_dir()},
                     ensure_ascii=False))
    if not src.is_dir():
        print(f"error: source_not_dir {src}", file=sys.stderr)
        return 2
    if not db_path.exists():
        print(f"error: db_not_found {db_path}", file=sys.stderr)
        return 2
    now = datetime.datetime.fromisoformat(a.now) if a.now else datetime.datetime.now(TZ)

    import candidates as cand
    import migrate

    db = sqlite3.connect(str(db_path))
    migrate.ensure_schema(db)

    # 排除清单从库里读，不从命令行读（Armand 2026-12-01 23:59）
    if a.declare_exclusion:
        import wlock
        lock = wlock.try_acquire(db_path.with_name("write.lock"), wait_s=1.0)
        if lock is None:
            print(json.dumps({"error": "write_lock_busy", "lock": str(db_path.with_name("write.lock"))},
                             ensure_ascii=False))
            return 4
        try:
            declared = []
            for spec in a.declare_exclusion:
                conv, _, reason = spec.partition(":")
                db.execute("""insert into conv_exclusions(platform, conv_id, reason, added_at, added_by)
                              values ('qq',?,?,?,'owner')
                              on conflict(platform,conv_id) do update set reason=excluded.reason,
                                added_at=excluded.added_at""",
                           (conv, reason or "declared", now.isoformat(timespec="seconds")))
                declared.append(conv)
            db.commit()
        finally:
            lock.release()
        print(json.dumps({"declared_exclusions": declared}, ensure_ascii=False))

    has_table = db.execute(
        "select count(*) from sqlite_master where type='table' and name='conv_exclusions'").fetchone()[0]
    if not has_table:
        # Carter 00:05：读不到库内排除表时，--apply 直接拒绝（不是警告）
        print(json.dumps({"error": "exclusions_table_missing",
                          "hint": "先 migrate/schema 建 conv_exclusions 并声明排除群"},
                         ensure_ascii=False), file=sys.stderr)
        db.close()
        return 4
    why_excluded = {r[0]: r[1] for r in db.execute("select conv_id, reason from conv_exclusions")}
    db_excluded = set(why_excluded)
    exclude = set(a.exclude) | set(db_excluded)
    have = existing_keys(db)
    new_rows = []
    per_file = {}
    skipped_excluded = 0
    for fname, conv, d, body in iter_source(src, set(a.exclude) | (set() if a.include_excluded else db_excluded)):
        key = (conv, d["sent_at"], int(d.get("qq_seq") or 0))
        if key in have:
            continue
        new_rows.append((fname, conv, d, body, key))
        per_file[fname] = per_file.get(fname, 0) + 1

    # 干跑判定：用真实时钟算新鲜度，不许用"导入时间"
    fresh_cut = (now - datetime.timedelta(hours=cand.FRESH_HOURS)).astimezone(TZ).isoformat(timespec="seconds")
    services = cand.service_senders(db, now) if db.execute(
        "select count(*) from records").fetchone()[0] else set()
    planned = []
    for fname, conv, d, body, key in new_rows:
        related, reason, snippet = cand.classify(body, addressee=d.get("addressee") or "none")
        if not related:
            continue
        stale = d["sent_at"] < fresh_cut
        strong = cand.is_strong(body, d.get("addressee") or "none")
        broadcast = (len(d.get("mentions") or [])) > 2
        by_service = reason == "mention" and str(d.get("sender") or "") in services
        popup = bool(strong or False) and not stale and not broadcast and not by_service
        planned.append({"conv4": conv[-4:], "sent_at": d["sent_at"], "reason": reason,
                        "popup": 1 if popup else 0, "stale": 1 if stale else 0,
                        "snippet": (snippet or "")[:40]})

    summary = {
        "mode": "apply" if a.apply else "dry-run",
        "now": now.isoformat(timespec="seconds"),
        "new_rows": len(new_rows),
        "excluded_from_db": sorted(db_excluded),
        "include_excluded": bool(a.include_excluded),
        # 打开这个开关的人应该看到"当初为什么排除"，而不是只有一串 id（Armand 00:09）
        "why_excluded": {k: why_excluded[k] for k in sorted(why_excluded)} if a.include_excluded else {},
        "files_touched": per_file,
        "would_be_candidates": len(planned),
        "would_popup": sum(p["popup"] for p in planned),
        "stale_skipped": sum(p["stale"] for p in planned),
        "sample": planned[:5],
    }
    print(json.dumps(summary, ensure_ascii=False))

    if a.apply and not db_excluded and not a.include_excluded:
        # 表在但空：说明"排除清单没声明过"，这时导入会把本该排除的群灌回来 -> 拒绝
        print(json.dumps({"error": "exclusions_empty",
                          "hint": "先 --declare-exclusion 声明排除群，或显式 --include-excluded"},
                         ensure_ascii=False), file=sys.stderr)
        db.close()
        return 4

    if not a.apply or not new_rows:
        db.close()
        return 0

    import wlock
    lock = wlock.try_acquire(db_path.with_name("write.lock"), wait_s=1.0)
    if lock is None:
        print(json.dumps({"error": "write_lock_busy"}, ensure_ascii=False))
        db.close()
        return 4
    try:
        import importer
        import migrate
        migrate.ensure_schema(db)
        rows = [{
            "platform": "qq", "conv_id": conv, "sent_at": d["sent_at"],
            "rowid": int(d.get("qq_seq") or 0),
            "sender_id": str(d.get("sender") or "") or None,
            "sender_unknown": 0 if d.get("sender") else 1,
            "body": body, "content_types": ["text"],
            "addressee": d.get("addressee") or "none",
            "mentions": len(d.get("mentions") or []),
            "content_hash": hashlib.sha256(body.encode()).hexdigest(),
            "hash12": hashlib.sha256(body.encode()).hexdigest()[:12],
            "captured_at": d.get("captured_at") or now.isoformat(timespec="seconds"),
            "source_ref": f"ntqq:{fname}:seq:{d.get('qq_seq')}",
            "evidence": "observed", "manifest_sha": "ntqq-l2",
        } for _f, conv, d, body, _k in new_rows]
        stats = importer.import_records(db, rows)
        scan = cand.scan(db, now, limit=200000)
        # 判据③：每条候选都能回查四元组
        missing = db.execute(
            "select count(*) from candidates c where not exists ("
            "  select 1 from records r where r.platform=c.platform and r.conv_id=c.conv_id"
            "    and c.source_key = c.conv_id||'|'||r.sent_at||'|'||r.rowid)").fetchone()[0]
        popup_n = db.execute("select count(*) from candidates where popup=1").fetchone()[0]
        outbox_n = db.execute("select count(*) from outbox").fetchone()[0]
        print(json.dumps({"import": stats, "scan": scan, "candidates_unresolvable": missing,
                          "candidates_total": db.execute("select count(*) from candidates").fetchone()[0],
                          "popup_rows": popup_n, "outbox_rows": outbox_n,
                          "criterion_4_popup_eq_outbox": popup_n == outbox_n,
                          "notify_dry_run": a.notify_dry_run}, ensure_ascii=False))
    finally:
        lock.release()
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
