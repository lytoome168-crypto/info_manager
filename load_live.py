"""把真实导出灌进目标库（Carter 19:34 的里程碑）。

只读源目录，绝不回写源；正文不进仓库（目标是库文件，不是版本控制里的东西）。
`--dry-run` 只数不写：先把要写什么说清楚，再动手。

用法：
  python load_live.py --db <target.db> --source "C:/Users/ASUS/work/ntqq-l2/groups" --dry-run
  python load_live.py --db <target.db> --source ... --apply
退出码：0 成功 / 3 有冲突需 --accept-conflicts / 2 用法错
"""
from __future__ import annotations
import argparse, datetime, hashlib, json, pathlib, sqlite3, sys

TZ = datetime.timezone(datetime.timedelta(hours=8))

def db_exclusions(db_path: str) -> set[str]:
    """从库里读排除清单（Carter 00:05：load_live 也要读它，默认生效）。"""
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            return {r[0] for r in con.execute("select conv_id from conv_exclusions")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def rows_from_source(src: pathlib.Path, exclude: set[str], require_group_name: bool = True):
    for p in sorted(src.glob("group_*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            conv = str(d.get("group") or p.stem.replace("group_", ""))
            if conv in exclude:
                continue
            if require_group_name and not d.get("group_name"):
                continue
            body = (d.get("body") or "").strip()
            if not body or not d.get("sent_at"):
                continue
            ch = hashlib.sha256(body.encode("utf-8")).hexdigest()
            yield {
                "platform": "qq", "conv_id": conv, "sent_at": d["sent_at"],
                "rowid": int(d.get("qq_seq") or 0), "sender_id": str(d.get("sender") or "") or None,
                "sender_unknown": 0 if d.get("sender") else 1,
                "body": body, "content_types": ["text"],
                "addressee": d.get("addressee") or "none",
                "mentions": len(d.get("mentions") or []),
                "content_hash": ch, "hash12": ch[:12],
                "captured_at": d.get("captured_at") or datetime.datetime.now(TZ).isoformat(timespec="seconds"),
                "source_ref": f"ntqq:{p.name}:seq:{d.get('qq_seq')}",
                "evidence": "observed", "manifest_sha": "ntqq-l2",
            }

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--apply", action="store_true", help="真正写入（默认 dry-run）")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="显式干跑（默认就是干跑，这个开关只为让命令读起来明确）")
    ap.add_argument("--accept-conflicts", action="store_true")
    ap.add_argument("--batch", type=int, default=5000)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)

    src = pathlib.Path(a.source)
    if not src.is_dir():
        print(f"error: source_not_dir {src}", file=sys.stderr); return 2
    exclude = set(a.exclude) | db_exclusions(a.db)

    total = 0
    convs = set()
    senders = set()
    for r in rows_from_source(src, exclude):
        total += 1; convs.add(r["conv_id"]); senders.add(r["sender_id"])
        if a.limit and total >= a.limit:
            break

    print(json.dumps({"db_resolved": str(pathlib.Path(a.db).resolve()),
                      "db_exist_before": pathlib.Path(a.db).exists(),
                      "source": str(src.resolve()), "rows": total, "convs": len(convs),
                      "senders": len(senders), "excluded": sorted(exclude),
                      "mode": "apply" if a.apply else "dry-run"}, ensure_ascii=False))
    if not a.apply:
        return 0

    import importer, migrate
    db = sqlite3.connect(a.db)
    # 旧库要先补列再建索引（live 库是早期 schema，直接 executescript 会炸在缺列上）
    print(json.dumps({"migrate": migrate.ensure_schema(db)}, ensure_ascii=False))
    batch, done = [], 0
    stats = {"inserted": 0, "noop": 0, "conflicts": 0, "accepted": 0, "invalidated_items": 0}
    conflict_keys = set()
    stop = False
    for r in rows_from_source(src, exclude):
        batch.append(r)
        if len(batch) >= a.batch:
            s = importer.import_records(db, batch, accept_conflicts=a.accept_conflicts)
            for k in stats:
                if k in s: stats[k] += s[k]
            stats["conflict_rows"] = s.get("conflict_rows", stats.get("conflict_rows", 0))
            done += len(batch); batch = []
            if a.limit and done >= a.limit:
                stop = True; break
    if batch:
        s = importer.import_records(db, batch, accept_conflicts=a.accept_conflicts)
        for k in stats:
            if k in s and k != "conflict_rows": stats[k] += s[k]
        stats["conflict_rows"] = s.get("conflict_rows", stats.get("conflict_rows", 0))
        done += len(batch)
    db.commit()
    n = db.execute("select count(*) from records").fetchone()[0]
    db.close()
    print(json.dumps({"written_batches": done, "records_in_db": n, **stats}, ensure_ascii=False))
    return importer.exit_code(stats, a.accept_conflicts)

if __name__ == "__main__":
    sys.exit(main())
