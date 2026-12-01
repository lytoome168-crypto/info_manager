"""G3 首刀：从 Jack 的只读导出里抽 200–500 行，跑「候选 → 提醒」全链。

只读源：`C:/Users/ASUS/work/ntqq-l2/groups/*.jsonl`（QQ 群，Jack 导出，带 MANIFEST）
边界：
  · **只取有群名的群**；无群名的文件（如 group_0）默认排除，理由写进报告
  · **不取 1:1 会话**（QQ 导出本身就只是群；钉钉/微信这次不取，留接口）
  · 只取有 `body` 且 `sent_at` 可解析的行
  · 源没给 `content_hash` 的行，`hash12` 记空串并标注「无源哈希」，**不本地补算**（否则引用会伪造）
输出：`.g3/p.db`（合成库结构 + 真实记录）+ `.g3/summary.json`（计数、原因分布、可回溯样本）
**不打印正文**：报告只给计数、conv_id 尾部、时间与 reason。

用法：
  python g3_sample.py --limit 400 --days 30 --out .g3
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sqlite3
import sys

TZ = datetime.timezone(datetime.timedelta(hours=8))
SRC = pathlib.Path(r"C:/Users/ASUS/work/ntqq-l2/groups")
SCHEMA = pathlib.Path(__file__).parent / "schema.sql"


def load_rows(days: int, since: datetime.datetime, exclude: set[str]):
    rows, excluded = [], {"unnamed_group": 0, "no_body": 0, "old": 0, "bad_time": 0,
                          "declared_exclusion": 0}
    per_conv_kept = {}
    for path in sorted(SRC.glob("group_*.jsonl")):
        conv_hint = path.stem.replace("group_", "")
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not d.get("group_name"):
                excluded["unnamed_group"] += 1
                continue
            conv0 = str(d.get("group") or conv_hint)
            if conv0 in exclude:
                excluded["declared_exclusion"] += 1
                continue
            if not (d.get("body") or "").strip():
                excluded["no_body"] += 1
                continue
            try:
                sent = datetime.datetime.fromisoformat(d["sent_at"])
            except (KeyError, ValueError):
                excluded["bad_time"] += 1
                continue
            if sent < since:
                excluded["old"] += 1
                continue
            conv = str(d.get("group") or conv_hint)
            rows.append({
                "conv_id": conv,
                "conv_name": d.get("group_name"),
                "sent_at": d["sent_at"],
                "rowid": int(d.get("qq_seq") or 0),
                "sender_id": str(d.get("sender") or ""),
                "body": d["body"],
                "content_hash": d.get("content_hash") or "",
                "addressee": d.get("addressee") or "none",
                "mentions": len(d.get("mentions") or []),
                "xx": (d.get("mentions") or []),
            })
            per_conv_kept[conv] = per_conv_kept.get(conv, 0) + 1
    return rows, excluded, per_conv_kept


def pick(rows, limit: int):
    """跨群轮转取最新：先按 (conv, sent_at) 排序，再逐群取一条，直到 limit。"""
    by_conv = {}
    for r in rows:
        by_conv.setdefault(r["conv_id"], []).append(r)
    for v in by_conv.values():
        v.sort(key=lambda r: r["sent_at"], reverse=True)
    out, i = [], 0
    while len(out) < limit and any(len(v) > i for v in by_conv.values()):
        for conv in sorted(by_conv):
            v = by_conv[conv]
            if len(v) > i:
                out.append(v[i])
                if len(out) >= limit:
                    break
        i += 1
    return out


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=400)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--out", default=".g3")
    # ① 类排除（数据边界：agent 自己的对话，不是他的社交数据）。**必须事前声明**，写在 --exclude 里。
    ap.add_argument("--exclude", action="append", default=[],
                    help="conv_id，可重复；只用于 ① 类（数据不属于他），不用来筛掉误报")
    a = ap.parse_args(argv)

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    db_path = out / "p.db"
    if db_path.exists():
        db_path.unlink()
    for side in ("-wal", "-shm"):
        p = pathlib.Path(str(db_path) + side)
        if p.exists():
            p.unlink()

    now = datetime.datetime.now(TZ)
    since = now - datetime.timedelta(days=a.days)
    rows, excluded, per_conv = load_rows(a.days, since, set(a.exclude))
    picked = pick(rows, a.limit)

    import candidates as _cand        # 入库时就算归一化哈希（Carter 19:05：不要在扫描时补算）
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    for r in picked:
        r["norm_hash"] = _cand._norm_hash(r["body"])
        con.execute(
            """insert or ignore into records(platform,conv_id,sent_at,rowid,sender_id,sender_unknown,
                   body,content_types,addressee,mentions,content_hash,hash12,captured_at,source_ref,evidence,
                   manifest_sha,imported_at)
               values ('qq',?,?,?,?,0,?,?,?,?,?,?,?,?, 'observed','ntqq-l2',?)""",
            (r["conv_id"], r["sent_at"], r["rowid"], r["sender_id"], r["body"],
             json.dumps(["text"], ensure_ascii=False), r["addressee"], r["mentions"], r["content_hash"],
             r["content_hash"][:12], now.isoformat(timespec="seconds"),
             f"ntqq:group_{r['conv_id']}:seq:{r['rowid']}", r["captured_at"] if "captured_at" in r else now.isoformat(timespec="seconds")))
        con.execute("update records set body_norm_hash=? where platform='qq' and conv_id=? and sent_at=? and rowid=?",
                    (r["norm_hash"], r["conv_id"], r["sent_at"], r["rowid"]))
        con.execute("""insert or ignore into watermarks(platform,conv_id,rows_total,rows_included,
                       rows_excluded,missing_pages,coverage,scope,platform_completeness,manifest_sha,last_scan_at)
                       values ('qq',?,?,?,0,0,'partial','account_visible','complete_in_scope','ntqq-l2',?)""",
                    (r["conv_id"], 1, 1, now.isoformat(timespec="seconds")))
    con.commit()
    n_rec = con.execute("select count(*) from records").fetchone()[0]
    con.close()

    summary = {
        "generated_at": now.isoformat(timespec="seconds"),
        "source": str(SRC),
        "limit": a.limit, "days": a.days,
        "candidates_pool": len(rows),
        "picked": len(picked),
        "records_in_db": n_rec,
        "convs": len({r["conv_id"] for r in picked}),
        "excluded": excluded,
        "declared_exclusions": sorted(a.exclude),
        "no_source_hash": sum(1 for r in picked if not r["content_hash"]),
        "span": [min(r["sent_at"] for r in picked), max(r["sent_at"] for r in picked)] if picked else [],
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
