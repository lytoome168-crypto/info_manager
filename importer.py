"""记录导入：先按键查已有 hash 再分类，绝不依赖唯一索引替我们分类。

分类（C4）：
  不存在                       -> insert
  存在且 hash12 相同           -> no-op（幂等）
  存在且 hash12 不同           -> 保留旧正文 + 写 record_conflicts + 该四元组的派生项 invalidated
                                  + 进程退码 3（除非 --accept-conflicts）
--accept-conflicts：用新正文覆盖旧正文，但旧正文整条留在 record_conflicts.old_body。
"""
from __future__ import annotations
import sqlite3, json, datetime, sys
from typing import Iterable, Mapping

CONFLICT_EXIT = 3

def _now() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")

def _key(r: Mapping) -> tuple:
    return (r["platform"], r["conv_id"], r["sent_at"], r["rowid"])

def _find(db, r) -> tuple[str, str | None]:
    """返回 (状态, 旧 hash12)。无 sent_at 时用 (platform,conv_id,rowid) 定位（同 ux_records_no_ts）。"""
    if r["sent_at"] is None:
        row = db.execute(
            "select hash12 from records where platform=? and conv_id=? and rowid=? and sent_at is null",
            (r["platform"], r["conv_id"], r["rowid"])).fetchone()
    else:
        row = db.execute(
            "select hash12 from records where platform=? and conv_id=? and sent_at=? and rowid=?",
            _key(r)).fetchone()
    return ("absent", None) if row is None else ("present", row[0])

def _invalidate_citers(db, r, reason: str) -> int:
    """把引用该四元组的派生项置失效。cites 是 json 数组，用 LIKE 粗筛 + json 精筛。"""
    ts = r["sent_at"] if r["sent_at"] is not None else ""
    needle = json.dumps({"conv_id": r["conv_id"], "sent_at": ts, "rowid": r["rowid"]})
    sub = needle[:-1]  # 去掉右花括号，容忍 hash12 在末尾
    n = 0
    for item_id, cites in db.execute(
            "select item_id, cites from derived where invalidated=0 and cites like ?", (f"%{sub}%",)).fetchall():
        if any(c.get("conv_id") == r["conv_id"] and c.get("rowid") == r["rowid"]
               and (c.get("sent_at") or "") == ts for c in json.loads(cites)):
            disp = "not_applicable" if reason == "row_changed" else None
            db.execute("""update derived set invalidated=1, invalidated_at=?, invalidated_reason=?,
                          verify_disposition=coalesce(?, verify_disposition), updated_at=? where item_id=?""",
                       (_now(), reason, disp, _now(), item_id))
            n += 1
    return n

def import_records(db: sqlite3.Connection, rows: Iterable[Mapping], *, accept_conflicts: bool = False,
                   commit: bool = True) -> dict:
    # conflicts = **事件数**（每次遇到"同键不同正文"就 +1）
    # conflict_rows = **表内行数**（唯一索引按 (四元组, old_hash12, new_hash12) 折叠，重复只累加 times_seen）
    # 两者不相等是正常的：真语料上 62 事件 / 60 行（Armand 20:20 指出我报错了口径）
    stats = {"inserted": 0, "noop": 0, "conflicts": 0, "accepted": 0, "invalidated_items": 0}
    for r in rows:
        state, old = _find(db, r)
        if state == "absent":
            from candidates import _norm_hash      # 入库时就算归一化哈希（Carter 19:05）
            db.execute("""insert into records(platform,conv_id,sent_at,rowid,sender_id,sender_unknown,body,
                          content_types,addressee,body_norm_hash,content_hash,hash12,captured_at,source_ref,
                          evidence,manifest_sha,imported_at)
                          values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (r["platform"], r["conv_id"], r["sent_at"], r["rowid"], r.get("sender_id"),
                        int(r.get("sender_unknown", 0)), r.get("body"),
                        json.dumps(r.get("content_types", []), ensure_ascii=False), r.get("addressee"),
                        _norm_hash(r.get("body") or ""),
                        r["content_hash"], r["hash12"], r["captured_at"], r.get("source_ref"),
                        r.get("evidence", "observed"), r["manifest_sha"], _now()))
            stats["inserted"] += 1
        elif old == r["hash12"]:
            stats["noop"] += 1
        else:  # 内容变了：不是"重复"，是冲突
            stats["conflicts"] += 1
            db.execute("""insert into record_conflicts(platform,conv_id,sent_at,rowid,old_hash12,new_hash12,
                          old_body,detected_at,accepted_at,times_seen,last_seen_at)
                          values (?,?,?,?,?,?,?,?,?,1,?)
                          on conflict(platform,conv_id,rowid,coalesce(sent_at,''),old_hash12,new_hash12)
                          do update set times_seen=times_seen+1, last_seen_at=excluded.last_seen_at,
                                        accepted_at=coalesce(excluded.accepted_at, record_conflicts.accepted_at)""",
                       (r["platform"], r["conv_id"], r["sent_at"], r["rowid"], old, r["hash12"],
                        _old_body(db, r), _now(), _now() if accept_conflicts else None, _now()))
            stats["invalidated_items"] += _invalidate_citers(db, r, "row_changed")
            if accept_conflicts:
                if r["sent_at"] is None:
                    db.execute("update records set body=?, content_hash=?, hash12=?, imported_at=? "
                               "where platform=? and conv_id=? and rowid=? and sent_at is null",
                               (r.get("body"), r["content_hash"], r["hash12"], _now(),
                                r["platform"], r["conv_id"], r["rowid"]))
                else:
                    db.execute("update records set body=?, content_hash=?, hash12=?, imported_at=? where platform=? and conv_id=? and sent_at=? and rowid=?",
                               (r.get("body"), r["content_hash"], r["hash12"], _now(), *_key(r)))
                stats["accepted"] += 1
    if commit:
        db.commit()
    stats["conflict_rows"] = db.execute("select count(*) from record_conflicts").fetchone()[0]
    return stats

def _old_body(db, r) -> str | None:
    if r["sent_at"] is None:
        q = db.execute("select body from records where platform=? and conv_id=? and rowid=? and sent_at is null",
                       (r["platform"], r["conv_id"], r["rowid"])).fetchone()
    else:
        q = db.execute("select body from records where platform=? and conv_id=? and sent_at=? and rowid=?", _key(r)).fetchone()
    return q[0] if q else None

def exit_code(stats: Mapping, accept: bool) -> int:
    return 0 if (accept or stats["conflicts"] == 0) else CONFLICT_EXIT
