"""`verify --cites` 的真实产者：把每条 cite 落到 records 上，给出状态 + 命中行。

状态（主状态只有四个）：resolved | not_found | hash_mismatch | missing_pages
- 键命中 1 行：hash12 一致 -> resolved；不同 -> hash_mismatch
- 键命中多行（cite 里没有 platform）：hash12 唯一匹配 -> resolved；0 匹配 -> hash_mismatch；
  >=2 匹配 -> missing_pages（真不可判）
- 键未命中：主状态一律 not_found；该 conv 在**其他平台**有缺页只作 detail 暴露
  （C10i：缺页不等于"这条不存在"，拿它替代主状态会把 A 平台的缺口记到 B 的引用上）

detail 至少带 platform/rowid/hash12（C10h）：
- explain 能说清"命中的是哪一条"
- 靠 hash 消歧的场景可审计（detail["disambiguated_by"]="hash12"）
- 下游能按 (platform, conv_id) 分组，与 watermarks 主键对齐
"""
from __future__ import annotations
import json
import datetime
import sqlite3

STATES = ("resolved", "not_found", "hash_mismatch", "missing_pages")


def _row_dict(row) -> dict:
    """sqlite3.Row 或普通 tuple 都能转成 dict（C17d：不假定调用方设了 row_factory）。"""
    return dict(zip(("platform", "rowid", "hash12"), tuple(row)))


def check_cite(db: sqlite3.Connection, cite: dict) -> tuple[str, dict]:
    conv_id, rowid = cite.get("conv_id"), cite.get("rowid")
    sent_at = cite.get("sent_at") or None
    hash12 = cite.get("hash12")
    detail: dict = {"cite": {"conv_id": conv_id, "sent_at": sent_at, "rowid": rowid, "hash12": hash12},
                    "rows": [], "ambiguous": False, "disambiguated_by": None,
                    "other_platforms_with_missing_pages": [], "platform_evidence": [],
                    "disposition": None}

    # 位置索引：调用方可能没设 row_factory（C17d）
    if sent_at is None:
        rows = db.execute("select platform, rowid, hash12 from records "
                          "where conv_id=? and rowid=? and sent_at is null", (conv_id, rowid)).fetchall()
    else:
        rows = db.execute("select platform, rowid, hash12 from records "
                          "where conv_id=? and sent_at=? and rowid=?", (conv_id, sent_at, rowid)).fetchall()
    rows = [tuple(r) for r in rows]

    if not rows:
        # M2 报告要能分辨三种"查不到"（Armand 17:20）：真没抓到 / 不确定 / 源里大概真没了
        per_platform = db.execute("""
            select w.platform, w.conv_id, w.coverage, w.missing_pages,
                   (select count(*) from records r
                     where r.platform=w.platform and r.conv_id=w.conv_id) as rows_in_db
              from watermarks w where w.conv_id=?
            union all
            select r.platform, r.conv_id, null as coverage, 0 as missing_pages,
                   count(*) as rows_in_db
              from records r
             where r.conv_id=? and not exists (select 1 from watermarks w2
                     where w2.platform=r.platform and w2.conv_id=r.conv_id)
             group by r.platform, r.conv_id""", (conv_id, conv_id)).fetchall()
        detail["platform_evidence"] = [
            dict(zip(("platform", "conv_id", "coverage", "missing_pages", "rows_in_db"), tuple(r)))
            for r in per_platform]
        detail["other_platforms_with_missing_pages"] = [
            {"platform": r["platform"], "conv_id": r["conv_id"], "missing_pages": r["missing_pages"]}
            for r in detail["platform_evidence"] if (r["missing_pages"] or 0) > 0]
        if any((r["rows_in_db"] or 0) > 0 and r["coverage"] == "partial" and not (r["missing_pages"] or 0)
               for r in detail["platform_evidence"]):
            detail["disposition"] = "gone_likely"
        elif any(r["coverage"] == "unknown" for r in detail["platform_evidence"]):
            detail["disposition"] = "unknown_coverage"
        else:
            detail["disposition"] = "never_captured"
        return "not_found", detail

    matched = [r for r in rows if r[2] == hash12]
    if len(rows) == 1:
        detail["rows"] = [_row_dict(r) for r in rows]
        return ("resolved" if matched else "hash_mismatch"), detail

    detail["rows"] = [_row_dict(r) for r in rows]
    detail["human_note"] = (f"{len(rows)} 条同键，其中 {len(matched)} 条 hash 相同"
                            + ("，不可判" if len(matched) >= 2 else ""))
    if len(matched) == 1:
        detail["rows"] = [_row_dict(matched[0])]
        detail["disambiguated_by"] = "hash12"
        detail["human_note"] = f"{len(rows)} 条同键，靠 hash12 唯一指向 {matched[0][0]}"
        return "resolved", detail
    if not matched:
        return "hash_mismatch", detail
    detail["ambiguous"] = True
    return "missing_pages", detail


# C17 精确口径（Armand 17:26 / Carter 17:26）：
#   本轮仍 resolved 的 item：允许变化集合 = 空集（verify_disposition、updated_at 都不许刷）
#   本轮判为失效的 item：只允许下面这 5 个键变化
C17_ALLOWED_FIELDS = {"invalidated", "invalidated_at", "invalidated_reason",
                      "verify_disposition", "updated_at"}
C17_ALLOWED_FIELDS_RESOLVED: set[str] = set()


def verify_item(db, item: dict) -> tuple[dict, dict, list[dict]]:
    """返回 (写库用的 item, 写库 stats, 每条 cite 的明细)。明细是报告层数据，不入库。"""
    from derive_apply import invalidate_by_cites
    details: list[dict] = []

    def _check(cite):
        status, detail = check_cite(db, cite)
        details.append({"status": status, **detail})
        return status, detail

    new, stats = invalidate_by_cites(item, _check)
    # 把握度随结论一起走：能判"大概率真没了"与"我们不知道抓全没有"不是一回事
    if new.get("invalidated"):
        disps = {d.get("disposition") for d in details if d.get("status") == "not_found" and d.get("disposition")}
        if len(disps) == 1:
            new["verify_disposition"] = disps.pop()
        elif disps:
            new["verify_disposition"] = "unknown_coverage"   # 混合时按最保守的记
    return new, stats, details


def _cites_of(db, item_id: str):
    row = db.execute("select invalidated, invalidated_reason, cites from derived where item_id=?",
                     (item_id,)).fetchone()
    if row is None:
        return None
    return bool(row[0]), row[1], json.loads(row[2] or "[]")


def resurrection_candidates(db, items) -> dict[str, list[str]]:
    """已标失效、但引用现在能解析的 item（Carter 17:26 终态；17:28 两列可见性；17:30 修 C17b）。

    **状态一律从库里读**，不读调用方传进来的 dict —— 否则"verify 前的 items 列表"这种
    最自然的写法会让它静默返回空，看起来像"没有可复活的项"。
    入参只用来取 item_id，可以是 dict 或字符串。
    """
    full, partial, pending = [], [], []
    for it in items:
        iid = it["item_id"] if isinstance(it, dict) else it
        got = _cites_of(db, iid)
        if got is None:
            continue
        invalidated, reason, cites = got
        if not invalidated or not cites:
            continue
        if reason == "row_changed":
            # 保留旧正文，所以 cites 仍能解析；但依据已变、冲突未处理 —— 不是"源恢复"
            pending.append(iid)
            continue
        statuses = [check_cite(db, c)[0] for c in cites]
        n_ok = sum(1 for st in statuses if st == "resolved")
        if n_ok == len(statuses):
            full.append(iid)
        elif n_ok:
            partial.append(iid)
    return {"full": full, "partial": partial, "pending_conflict": pending}


def _pending_conflicts(db, cites) -> list[dict]:
    """该 item 的 cites 上还有未处理（accepted_at IS NULL）的冲突。"""
    out = []
    for c in cites:
        rows = db.execute("""select platform, conv_id, rowid, old_hash12, new_hash12
                               from record_conflicts
                              where conv_id=? and rowid=? and accepted_at is null
                                and (sent_at is ? or sent_at=?)""",
                          (c.get("conv_id"), c.get("rowid"), c.get("sent_at"), c.get("sent_at"))).fetchall()
        out.extend(dict(zip(("platform", "conv_id", "rowid", "old_hash12", "new_hash12"), tuple(r)))
                   for r in rows)
    return out


def revive_item(db, item_id: str, actor: str, note: str = "") -> dict:
    """显式恢复：清 invalidated*/verify_disposition 并写审计。不自动发生。

    C17c：cites 上存在未处理冲突时**拒绝** —— 否则恢复到"有效"后，下一次 import 会静默推翻它。
    """
    from derive_apply import ReviveBlocked

    row = db.execute("select cites from derived where item_id=?", (item_id,)).fetchone()
    if row is None:
        raise ReviveBlocked(f"{item_id}: not found")
    pending = _pending_conflicts(db, json.loads(row[0] or "[]"))
    if pending:
        raise ReviveBlocked(f"{item_id}: {len(pending)} 条未处理冲突，先处理冲突再恢复")
    now = __import__("datetime").datetime.now(
        __import__("datetime").timezone(__import__("datetime").timedelta(hours=8))).isoformat(timespec="seconds")
    try:
        cur = db.execute("""update derived set invalidated=0, invalidated_at=NULL, invalidated_reason=NULL,
                            verify_disposition=NULL, updated_at=? where item_id=? and invalidated=1""",
                         (now, item_id))
        db.execute("insert into audit_log(at,actor,action,item_id,detail) values (?,?,?,?,?)",
                   (now, actor, "revive", item_id, note))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"ok": True, "item_id": item_id, "cleared": cur.rowcount}


def apply_verification(db, items) -> dict:
    """把失效结论写库：invalidated* 与 verify_disposition 同事务（Carter 17:24）。"""
    rep = verify_all(db, items)
    try:
        for it in rep["items"]:      # sqlite3 隐式事务：commit 前全部更新同一事务

            if not it.get("invalidated"):
                continue
            db.execute("""update derived set invalidated=1, invalidated_at=?, invalidated_reason=?,
                          verify_disposition=?, updated_at=? where item_id=?""",
                       (it["invalidated_at"], it["invalidated_reason"], it.get("verify_disposition"),
                        it["invalidated_at"], it["item_id"]))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return rep


def explain_item(db, item_id: str) -> dict:
    """explain 的最小实现：结论 + 撤回依据 + 把握度。"""
    row = db.execute("""select item_id, kind, origin, cites, invalidated, invalidated_at,
                               invalidated_reason, verify_disposition from derived where item_id=?""",
                     (item_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "not_found"}
    d = dict(row)
    d["ok"] = True
    return d


DISPOSITIONS = ("gone_likely", "unknown_coverage", "never_captured")

def verify_all(db, items) -> dict:
    """报告层：写库语义不变（仍只写 row_gone/hash_mismatch/missing_pages），
    disposition 与 platform_evidence 只出现在返回值里，随 not_found 样本一起出。

    Carter 17:22 明示：这一层不改写库、不升判据；coverage=unknown 被写成 row_gone 是
    **偏强的结论**，必须靠报告显式标注来防误读——所以每条 not_found 都带 disposition。
    """
    summary = {"resurrection_candidates": [], "partial_resolved": [], "pending_conflict_items": [],
               "checked_items": 0, "resolved": 0, "not_found": 0, "hash_mismatch": 0,
               "missing_pages": 0, "no_cites": 0, "without_sent_at": 0, "invalidated_now": 0,
               "disambiguated_by_hash12": 0,
               "disposition": {d: 0 for d in DISPOSITIONS},
               "written_reason": {"row_gone": 0, "hash_mismatch": 0, "missing_pages": 0}}
    out = []
    for it in items:
        summary["checked_items"] += 1
        if it.get("origin") != "owner_authored" and not (it.get("cites") or []):
            summary["no_cites"] += 1
        new, st, details = verify_item(db, it)
        for d in details:
            if d.get("status") == "not_found" and d.get("disposition"):
                summary["disposition"][d["disposition"]] += 1
        if new.get("invalidated") and new.get("invalidated_reason"):
            summary["written_reason"][new["invalidated_reason"]] = summary["written_reason"].get(new["invalidated_reason"], 0) + 1
        for k in ("resolved", "not_found", "hash_mismatch", "missing_pages"):
            summary[k] += st.get(k, 0)
        summary["without_sent_at"] += st.get("without_sent_at", 0)
        summary["disambiguated_by_hash12"] += st.get("disambiguated_by_hash12", 0)
        new["_newly_invalidated"] = bool(new.get("invalidated")) and not bool(it.get("invalidated"))
        if new["_newly_invalidated"]:
            summary["invalidated_now"] += 1
        report_item = dict(new)
        report_item.pop("_newly_invalidated", None)
        report_item["verification"] = details          # 报告层，不入库
        out.append(report_item)
    cands = resurrection_candidates(db, [i["item_id"] for i in items])
    summary["resurrection_candidates"] = cands["full"]
    summary["partial_resolved"] = cands["partial"]
    summary["pending_conflict_items"] = cands["pending_conflict"]
    return {"items": out, "summary": summary}
