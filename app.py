"""profile_app —— 冷启动入口（M2 证据用）。

命令：
  python app.py preflight
  python app.py init     --db data/profile.db
  python app.py fixtures --seed 20261130 --out out/fixtures
  python app.py import   --db data/profile.db --from-interface out/fixtures
  python app.py derive   --db data/profile.db --rules
  python app.py export   --db data/profile.db --md out/md
  python app.py verify   --db data/profile.db --cites --dry-run
  python app.py bootstrap --seed 20261130 --db data/profile.db --out out

时间注入：环境变量 APP_NOW（ISO8601，必须带偏移）。所有"现在"都走 now()，
跨日/跨月/闰日靠它跑，不等真日期。
确定性：fixtures 由 --seed 唯一决定；derive --rules 无模型、无网络，同输入同输出。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).parent
TZ = timezone(timedelta(hours=8))
DEFAULT_NOW = "2026-11-30T09:00:00+08:00"


def now() -> datetime:
    raw = os.environ.get("APP_NOW", DEFAULT_NOW)
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise SystemExit("APP_NOW 必须带时区偏移，例如 2026-11-30T09:00:00+08:00")
    return dt.astimezone(TZ)


def now_s() -> str:
    return now().isoformat(timespec="seconds")


def _sha(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fingerprint(payload) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


# ---------------------------------------------------------------- preflight / init
def cmd_preflight(_args) -> int:
    import preflight

    return preflight.main()


def _clean_sidecars(db_path: pathlib.Path) -> list[str]:
    """复用路径前清旁路文件（Carter 20:29）：残留 -wal/-shm 会让 SQLite 重放上一次事务。"""
    removed = []
    for suffix in ("-wal", "-shm"):
        p = pathlib.Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()
            removed.append(p.name)
    return removed


def cmd_init(args) -> int:
    db = pathlib.Path(args.db)
    removed = _clean_sidecars(db)
    if removed:
        print(f"cleaned sidecars: {', '.join(removed)}")
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.commit()
    con.close()
    print(f"init ok -> {db}")
    return 0


# ---------------------------------------------------------------- fixtures
def _det(seed: int, tag: str) -> str:
    return hashlib.sha256(f"{seed}:{tag}".encode()).hexdigest()


def _derived_seed(seed: int, conv_id: str, conv_id2: str, rec1: dict, rec2: dict) -> dict:
    """派生层种子：让 C7/C9/C10/C17 的样本存在。全是合成数据，cite 一律指向真实存在的行
    （唯一例外是 p_gone，它故意指向不存在的 rowid，用来验 C17 的三态）。"""
    today = now().date()

    def d(n: int) -> str:
        return (today + timedelta(days=n)).isoformat()

    base_cite = {"conv_id": rec1["conv_id"], "sent_at": rec1["sent_at"], "rowid": rec1["rowid"]}
    base_cite["hash12"] = rec1["hash12"]
    cite2 = {"conv_id": rec2["conv_id"], "sent_at": rec2["sent_at"], "rowid": rec2["rowid"],
             "hash12": rec2["hash12"]}

    tasks = [
        ("t_overdue", "todo", d(-3), "sha-overdue", "origin-overdue"),
        ("t_due_today", "in_progress", d(0), "sha-today", "origin-today"),
        ("t_not_due", "todo", d(5), "sha-future", "origin-future"),
        ("t_no_due", "todo", None, "sha-nodue", "origin-nodue"),
        ("t_done", "done", d(-10), "sha-done", "origin-done"),
        ("t_closed", "closed", d(-10), "sha-closed", "origin-closed"),
    ]
    items, task_rows = [], []
    for iid, status, due, isha, oref in tasks:
        items.append({"item_id": iid, "kind": "task", "origin": "cited", "cites": [dict(base_cite)],
                      "payload": {"title": iid, "due_date": due}})
        task_rows.append({"item_id": iid, "intent_sha": isha, "origin_ref": oref,
                          "due_date": due, "status": status})

    items.append({"item_id": "t_owner", "kind": "task", "origin": "owner_authored", "cites": [],
                  "payload": {"title": "owner 手写任务", "due_date": d(1)},
                  "authored_by": "owner", "authored_at": now_s(), "pinned": 1})
    task_rows.append({"item_id": "t_owner", "intent_sha": "sha-owner",
                      "origin_ref": "owner_authored", "due_date": d(1), "status": "todo"})

    # 故意失效：指向不存在的行（C17 三态 + resurrection 判据要用）
    items.append({"item_id": "p_gone", "kind": "profile", "origin": "cited",
                  "cites": [{"conv_id": rec1["conv_id"], "sent_at": "2026-01-01T00:00:00+08:00",
                             "rowid": 424242, "hash12": "deadbeefcafe"}],
                  "payload": {"conv_id": rec1["conv_id"], "note": "引用已不存在"}})

    # 缺页会话里查不到：走 never_captured 分支（C10i 之后 missing_pages 不再替代主状态）
    items.append({"item_id": "p_gap", "kind": "profile", "origin": "cited",
                  "cites": [{"conv_id": rec2["conv_id"], "sent_at": "2026-01-02T00:00:00+08:00",
                             "rowid": 999, "hash12": "cafebabefeed"}],
                  "payload": {"conv_id": rec2["conv_id"], "note": "缺页会话里查不到"}})

    items.append({"item_id": "l1", "kind": "learning", "origin": "cited", "cites": [dict(cite2)],
                  "payload": {"summary": "合成学习卡 1"}})

    return {
        "items": items,
        "tasks": task_rows,
        "learning": [{"item_id": "l1", "card_id": "card-1", "summary": "合成学习卡 1",
                      "review_at": d(3), "suspended": 1}],
        "watermarks": [
            # 缺 3 页的会话不能标 complete_in_scope（同口径），用 most_incremental
            {"platform": "qq", "conv_id": rec2["conv_id"], "missing_pages": 3, "coverage": "partial",
             "scope": "account_visible", "platform_completeness": "most_plus_incremental"},
            {"platform": "qq", "conv_id": rec1["conv_id"], "missing_pages": 0, "coverage": "partial",
             "scope": "account_visible", "platform_completeness": "most_plus_incremental"},
            # 完整样本放在没有缺页的平台上（Carter 20:20 一致性规则）
            {"platform": "dingtalk", "conv_id": "conv_ding_1", "missing_pages": 0, "coverage": "partial",
             "scope": "account_visible", "platform_completeness": "complete_in_scope"},
            # 微信用例：让 most_plus_incremental 这条分支真的被数据碰过一次
            {"platform": "wechat", "conv_id": "conv_wechat_1", "missing_pages": 2, "coverage": "unknown",
             "scope": "account_visible", "platform_completeness": "most_plus_incremental"},
        ],
    }


def cmd_seed(args) -> int:
    """把派生种子装载进库（测试数据，不是业务流程）。"""
    out = pathlib.Path(args.from_interface)
    doc = json.loads((out / "derived_seed.json").read_text(encoding="utf-8"))
    # 单一写入者：conv_index 覆盖的平台由 import 写，seed 只补它没覆盖的平台
    index_platforms = set()
    idx_path = out / "conv_index.json"
    if idx_path.exists():
        idx_doc = json.loads(idx_path.read_text(encoding="utf-8"))
        index_platforms.add(idx_doc.get("platform"))
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    try:
        skipped = 0
        for w in doc.get("watermarks", []):
            # 单一真相：watermarks 只由 conv_index 信封写；seed 里保留的样本一律跳过
            skipped += 1
            continue
            con.execute("""insert into watermarks(platform,conv_id,missing_pages,coverage,scope,
                           platform_completeness,manifest_sha,last_scan_at)
                           values (?,?,?,?,?,?,?,?)
                           on conflict(platform,conv_id) do update set
                             missing_pages=excluded.missing_pages, coverage=excluded.coverage,
                             scope=excluded.scope, platform_completeness=excluded.platform_completeness""",
                        (w["platform"], w["conv_id"], w["missing_pages"], w["coverage"],
                         w.get("scope"), w.get("platform_completeness"), "seed", now_s()))
        for it in doc["items"]:
            con.execute("""insert into derived(item_id,kind,origin,cites,inferred,invalidated,pinned,
                           authored_by,authored_at,payload,derive_version,created_at,updated_at)
                           values (?,?,?,?,?,0,?,?,?,?,?,?,?)
                           on conflict(item_id) do nothing""",
                        (it["item_id"], it["kind"], it["origin"],
                         json.dumps(it["cites"], ensure_ascii=False),
                         1 if it.get("inferred") else 0,
                         1 if it.get("pinned") else 0,
                         it.get("authored_by"), it.get("authored_at"),
                         json.dumps(it["payload"], ensure_ascii=False),
                         "seed-1", now_s(), now_s()))
        for t in doc["tasks"]:
            con.execute("""insert into tasks(item_id,intent_sha,origin_ref,due_date,status)
                           values (?,?,?,?,?) on conflict(item_id) do nothing""",
                        (t["item_id"], t["intent_sha"], t["origin_ref"], t["due_date"], t["status"]))
        for l in doc["learning"]:
            con.execute("""insert into learning(item_id,card_id,summary,review_at,suspended)
                           values (?,?,?,?,?) on conflict(item_id) do nothing""",
                        (l["item_id"], l["card_id"], l["summary"], l["review_at"], l["suspended"]))
        con.commit()
    except Exception:
        con.rollback()
        raise
    _assert_platform_consistency(con)
    n = {t: con.execute(f"select count(*) from {t}").fetchone()[0]
         for t in ("derived", "tasks", "learning", "watermarks")}
    n["seed_watermarks_skipped"] = skipped
    con.close()
    print(json.dumps(n, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_fixtures(args) -> int:
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    seed = int(args.seed)
    base = datetime(2026, 11, 24, 9, 0, tzinfo=TZ)

    convs, records = [], []
    for ci in range(2):
        conv_id = f"conv_{_det(seed, 'c' + str(ci))[:8]}"
        rows = []
        for ri in range(3):
            h = _det(seed, f"r{ci}{ri}")
            sent = (base + timedelta(days=ri, hours=ci)).isoformat(timespec="seconds")
            rows.append({
                "platform": "qq",
                "conv_id": conv_id,
                "sent_at": sent,
                "rowid": ri + 1,
                "sender_id": "u" + _det(seed, f"u{ci}{ri}")[:6],
                "sender_unknown": False,
                "body": f"合成正文 {ci}-{ri}",
                "content_types": ["text"],
                "addressee": "none",
                "content_hash": h,
                "hash12": h[:12],
                "captured_at": now_s(),
                "source_ref": f"synthetic:{conv_id}:{ri + 1}",
                "evidence": "observed",
                "fixture": True,
                "manifest_sha": "",  # 批次 MANIFEST，写文件前统一填
            })
        records.extend(rows)
        missing = 3 if ci == 1 else 0      # 第二个会话故意缺 3 页；conv_index 是唯一真相
        convs.append({
            "conv_id": conv_id,
            "conv_name": f"合成会话{ci}",
            "name_unknown": False,
            "is_group": True,
            "rows": len(rows),
            "first_sent_at": rows[0]["sent_at"],
            "last_sent_at": rows[-1]["sent_at"],
            "missing_pages": missing,
            "fixture": True,
        })

    # 批次 MANIFEST：由 seed 与行数唯一决定，可复算（不是"占位 0"）
    batch = f"synthetic-batch-v1:{seed}:{len(records)}"
    manifest_sha = hashlib.sha256(batch.encode()).hexdigest()
    for r in records:
        r["manifest_sha"] = manifest_sha

    envelope = {
        "ok": True,
        "iface": "conv_index",
        "platform": "qq",
        "fixture": True,
        "served_at": now_s(),
        "evidence": "observed",
        # owner 19:31 口径：coverage 是相对"平台全局分母"，不是"账号内拿全没有"。
        # 账号可见范围内 QQ/钉钉完整、微信 most+incremental，用 scope 表达，别对外说"采集不全"。
        "coverage": "partial",
        "scope": "account_visible",
        # 平台整体声明由 convs 聚合决定：有任何会话缺页就降级
        "platform_completeness": ("complete_in_scope"
                                  if all((cv.get("missing_pages") or 0) == 0 for cv in convs)
                                  else "most_plus_incremental"),
        "gaps": {
            "name_unknown": 0,
            "sender_unknown": 0,
            "sent_time_unknown": 0,
            "missing_pages": 0,
            "degraded_reason": None,
        },
    }
    extra = {
        "conv_index.wechat.json": dict(envelope, platform="wechat",
                                       platform_completeness="most_plus_incremental",
                                       coverage="unknown",
                                       convs=[{"conv_id": "conv_wechat_1", "conv_name": "合成微信会话",
                                               "name_unknown": False, "is_group": False, "rows": 1,
                                               "first_sent_at": None, "last_sent_at": None,
                                               "missing_pages": 2, "fixture": True}]),
        "conv_index.dingtalk.json": dict(envelope, platform="dingtalk",
                                         platform_completeness="complete_in_scope",
                                         convs=[{"conv_id": "conv_ding_1", "conv_name": "合成钉钉会话",
                                                 "name_unknown": False, "is_group": True, "rows": 1,
                                                 "first_sent_at": None, "last_sent_at": None,
                                                 "missing_pages": 0, "fixture": True}]),
    }
    for name, doc_ in extra.items():
        (out / name).write_text(
            json.dumps(doc_, ensure_ascii=False, indent=1, sort_keys=True) + chr(10),
            encoding="utf-8", newline=chr(10))
    (out / "conv_index.json").write_text(
        json.dumps(dict(envelope, convs=convs), ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records]
    (out / "records.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    (out / "MANIFEST.txt").write_text(batch + "\n", encoding="utf-8", newline="\n")
    # 7 条 sent_at 为 null 的行（C3n / without_sent_at 需要）
    null_rows = []
    for i in range(2):
        h = _det(seed, f"null{i}")
        null_rows.append({
            "platform": "qq", "conv_id": convs[0]["conv_id"], "sent_at": None, "rowid": 900 + i,
            "sender_id": "u" + _det(seed, f"nu{i}")[:6], "sender_unknown": True,
            "body": f"无时间行 {i}", "content_types": ["text"], "addressee": "none",
            "content_hash": h, "hash12": h[:12], "captured_at": now_s(),
            "source_ref": f"synthetic:null:{i}", "evidence": "observed",
            "fixture": True, "manifest_sha": manifest_sha,
        })
    all_records = records + null_rows
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in all_records]
    (out / "records.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    # 第二批：同键但内容变了（C3 冲突分支 / 退码 3）
    changed = dict(records[0])
    changed["body"] = changed["body"] + "（改过）"
    changed["content_hash"] = "f" * 64
    changed["hash12"] = "f" * 12
    (out / "records_batch2.ndjson").write_text(
        json.dumps(changed, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    # 派生种子：任务四态 + overdue/未到期/无 due、owner_authored、learning、缺页、失效 cite
    seed_doc = _derived_seed(seed, convs[0]["conv_id"], convs[1]["conv_id"],
                             records[0], records[3])
    (out / "derived_seed.json").write_text(
        json.dumps(seed_doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8", newline="\n")

    manifest = {n: _sha(out / n) for n in
                ("conv_index.json", "conv_index.wechat.json", "conv_index.dingtalk.json",
                 "records.ndjson", "records_batch2.ndjson",
                 "derived_seed.json", "MANIFEST.txt")}
    (out / "FIXTURES.sha256").write_text(
        "\n".join(f"{v} *{k}" for k, v in sorted(manifest.items())) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps({"seed": seed, "records": len(all_records), "manifest_sha": manifest_sha,
                      "manifest": manifest}, ensure_ascii=False, sort_keys=True))
    return 0


# ---------------------------------------------------------------- import
def _adapter_read(dirpath: pathlib.Path) -> list[dict]:
    rows = []
    for line in (dirpath / "records.ndjson").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r["platform"] not in ("qq", "dingtalk", "wechat"):
            raise SystemExit(f"拒绝导入：platform={r['platform']!r}（只收三值）")
        if r.get("fixture") is not True:
            # 真实数据必须显式不带 fixture 标记；这里只是不静默混入
            pass
        rows.append(r)
    return rows


def _assert_platform_consistency(con) -> dict:
    """R13（库侧）：complete_in_scope 当且仅当该平台所有行 missing_pages == 0。

    行级 CHECK 只能挡单行，挡不住"信封说完整、另一行缺页"，所以按平台聚合再断一次。
    """
    # 分母固定为"导入时信封的声明快照"（Carter 20:24），不是行上的当前值
    rows = con.execute("""
        select platform,
               min(envelope_platform_completeness) as env,
               sum(case when coalesce(missing_pages,0) > 0 then 1 else 0 end) as gap_rows,
               count(*) as n
          from watermarks group by platform
    """).fetchall()
    stats = {"checked_platforms": 0, "skipped_platforms": 0, "skipped": []}
    for platform, env, gap_rows, n in rows:
        if env is None:
            stats["skipped_platforms"] += 1   # 不可判，但必须可见（Carter 20:31）
            stats["skipped"].append(platform)
            continue
        stats["checked_platforms"] += 1
        if env == "complete_in_scope" and gap_rows:
            raise SystemExit(f"R13: {platform} 信封声明 complete_in_scope，但有 {gap_rows}/{n} 行缺页")
        if env == "most_plus_incremental" and gap_rows == 0:
            raise SystemExit(f"R13: {platform} 信封声明 most_plus_incremental，但 {n} 行全部缺页为 0")
    print(json.dumps({"R13": stats}, ensure_ascii=False))
    return stats


def _write_watermarks_from_index(con, src: pathlib.Path, *, commit: bool = True) -> int:
    """按每份 conv_index*.json 的信封与 convs 写 watermarks。

    写入 `envelope_platform_completeness` 快照（R13 的唯一分母），seed 不得改它。
    """
    total = 0
    try:
        for path in sorted(src.glob("conv_index*.json")):
            total += _write_one_index(con, path)
        if commit:
            con.commit()
    except sqlite3.IntegrityError as e:
        con.rollback()
        # 声明与缺页矛盾时，行级 CHECK 或 R13 都会到这里：统一成"退非 0 + 可读原因"
        raise SystemExit(f"watermarks 写入被拒（声明与缺页矛盾）：{e}")
    return total


def _write_one_index(con, path: pathlib.Path) -> int:
    """单份 conv_index 的写入。"""
    if not path.exists():
        return 0
    doc = json.loads(path.read_text(encoding="utf-8"))
    scope = doc.get("scope")
    platform = doc.get("platform", "qq")
    per_raw = doc.get("platform_completeness")
    # 形状：契约 v1.5 是字符串；历史夹具是 {平台: 值}。两种都收，但库里只存收敛后的单值。
    if isinstance(per_raw, str):
        per = {platform: per_raw}
    elif isinstance(per_raw, dict):
        per = dict(per_raw)
    elif per_raw is None:
        per = {}                       # 显式"没有声明"才允许空
    else:
        raise SystemExit(
            f"platform_completeness 形状非法：{type(per_raw).__name__}（只允许 str / dict / null）")
    ALIAS = {"most_incremental": "most_plus_incremental", "most+incremental": "most_plus_incremental"}
    per = {k: ALIAS.get(v, v) for k, v in per.items()}
    convs = doc.get("convs") or []
    # 不静默降级（Armand 20:29）：生产者声明原样保存，声明与缺页矛盾时由 R13 报错，
    # 而不是我们替他改成一个"看起来对"的值。
    declared = per.get(platform)
    # 写库前先比对"声明"与"convs 推导值"，给一句人话；不让人去读 SQL CHECK 表达式
    derived = ("complete_in_scope"
               if all((cv.get("missing_pages") or 0) == 0 for cv in convs)
               else "most_plus_incremental")
    if declared is not None and declared != derived:
        gaps = [f"{cv['conv_id']}(缺 {cv.get('missing_pages', 0)} 页)"
                for cv in convs if (cv.get("missing_pages") or 0) > 0]
        if declared == "complete_in_scope":
            raise SystemExit(
                f"声明与数据矛盾：平台 {platform} 声明 complete_in_scope，但会话 {', '.join(gaps)} 有缺页；"
                f"请把声明改成 most_plus_incremental 或补齐缺页")
        raise SystemExit(
            f"声明与数据矛盾：平台 {platform} 声明 {declared}，但没有任何会话缺页；"
            f"声明应为 complete_in_scope")
    coverage = doc.get("coverage", "unknown")
    n = 0
    for cv in convs:
        con.execute("""insert into watermarks(platform,conv_id,missing_pages,coverage,scope,
                       platform_completeness,envelope_platform_completeness,manifest_sha,last_scan_at)
                       values (?,?,?,?,?,?,?,?,?)
                       on conflict(platform,conv_id) do update set
                         missing_pages=excluded.missing_pages, coverage=excluded.coverage,
                         scope=excluded.scope, platform_completeness=excluded.platform_completeness,
                         envelope_platform_completeness=excluded.envelope_platform_completeness""",
                    (platform, cv["conv_id"], cv.get("missing_pages", 0), coverage, scope,
                     declared, declared, doc.get("manifest_sha", ""), now_s()))
        n += 1
    return n


def cmd_import(args) -> int:
    from importer import exit_code, import_records

    src = pathlib.Path(args.from_interface)
    if not (src / "records.ndjson").exists():
        print(json.dumps({"ok": False, "error": "usage", "detail":
                          f"缺少 {src/'records.ndjson'}（--from-interface 应指向夹具目录）"},
                         ensure_ascii=False))
        return 2                      # 码表：2 = 用法错误
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    try:
        # 单事务：records + watermarks + R13 一次 commit；任一步失败整体回滚
        stats = import_records(con, _adapter_read(pathlib.Path(args.from_interface)), commit=False)
        _write_watermarks_from_index(con, pathlib.Path(args.from_interface), commit=False)
        _assert_platform_consistency(con)
        con.commit()
    except BaseException:
        con.rollback()
        con.close()
        raise
    con.close()
    print(json.dumps(stats, ensure_ascii=False, sort_keys=True))
    return exit_code(stats, False)


# ---------------------------------------------------------------- derive (rules)
def cmd_conflicts(args) -> int:
    """导入"第二批（内容已变）"，期望：冲突 1 行 + 退码 3（C3a / C3n 的入口）。"""
    from importer import exit_code, import_records

    src = pathlib.Path(args.from_interface)
    if not (src / "records_batch2.ndjson").exists():
        print(json.dumps({"ok": False, "error": "usage", "detail":
                          f"缺少 {src/'records_batch2.ndjson'}（--from-interface 应指向夹具目录）"},
                         ensure_ascii=False))
        return 2                      # 码表：2 = 用法错误
    rows = [json.loads(l) for l in (src / "records_batch2.ndjson").read_text(encoding="utf-8").splitlines() if l.strip()]
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    stats = import_records(con, rows, accept_conflicts=bool(args.accept))
    con.close()
    print(json.dumps(stats, ensure_ascii=False, sort_keys=True))
    return exit_code(stats, bool(args.accept))


def cmd_derive(args) -> int:
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    rows = con.execute("select * from records order by conv_id, sent_at, rowid").fetchall()
    input_sha = _fingerprint([dict(r) for r in rows])
    today_local = now().date().isoformat()
    fp = _fingerprint({
        "contract_version": "v1.4",
        "prompt_sha": "rules",
        "input_sha": input_sha,
        "derive_version": "rules-1",
        "today_local": today_local,      # 跨日必须 miss：否则接上"今天"相关逻辑会命中昨天的结果
    })
    hit = con.execute("select fingerprint from runs where fingerprint=?", (fp,)).fetchone()
    # C5′：本次是否调了模型。rules 路径恒 0；APP_MODEL_STUB=called 可注入"调了一次"，
    # 让"命中路径调了模型必须红"这条负控在无权重时也能构造。
    stub_called = os.environ.get("APP_MODEL_STUB") == "called"
    delta = 1 if stub_called else 0

    by_conv: dict[str, list] = {}
    for r in rows:
        by_conv.setdefault(r["conv_id"], []).append(r)
    items = []
    for conv_id, rs in sorted(by_conv.items()):
        cites = [{"conv_id": conv_id, "sent_at": r["sent_at"], "rowid": r["rowid"], "hash12": r["hash12"]}
                 for r in rs]
        items.append({
            "item_id": f"conv:{conv_id}",
            "cites": cites,
            "payload": {
                "conv_id": conv_id,
                "rows": len(rs),
                "first_sent_at": rs[0]["sent_at"],
                "last_sent_at": rs[-1]["sent_at"],
            },
        })
    try:
        from derive_apply import apply

        for it in items:
            row = con.execute(
                "select overrides, pinned_fields, pinned, origin from derived where item_id=?",
                (it["item_id"],)).fetchone()
            data = {
                "base": it["payload"],
                "overrides": json.loads(row["overrides"] or "{}") if row else {},
                "pinned_fields": json.loads(row["pinned_fields"] or "[]") if row else [],
            }
            # 主路径必须过 apply()：base -> merge(overrides, pinned_defaults) -> payload
            applied = apply(data)
            con.execute(
                """insert into derived(item_id,kind,origin,cites,payload,overrides,pinned_defaults,
                                       derive_version,created_at,updated_at)
                   values (?,?,?,?,?,?,?,?,?,?)
                   on conflict(item_id) do update set
                     cites=excluded.cites,
                     payload=excluded.payload,
                     overrides=excluded.overrides,
                     pinned_defaults=excluded.pinned_defaults,
                     updated_at=excluded.updated_at
                   where derived.origin <> 'owner_authored'""",
                (it["item_id"], "profile", "cited",
                 json.dumps(it["cites"], ensure_ascii=False),
                 json.dumps(applied["payload"], ensure_ascii=False),
                 json.dumps(applied["overrides"], ensure_ascii=False),
                 json.dumps(applied["pinned_defaults"], ensure_ascii=False),
                 "rules-1", now_s(), now_s()),
            )
        if hit is None:
            con.execute(
                """insert into runs(fingerprint,contract_version,prompt_sha,input_sha,derive_version,
                                    output_sha,started_at,finished_at,cache_hit,model_called,model_calls_delta)
                   values (?,?,?,?,?,?,?,?,0,?,?)""",
                (fp, "v1.4", "rules", input_sha, "rules-1",
                 _fingerprint([i["payload"] for i in items]), now_s(), now_s(), delta, delta),
            )
        else:
            con.execute("""update runs set cache_hit=cache_hit+1,
                           model_called=model_called+?, model_calls_delta=? where fingerprint=?""",
                        (delta, delta, fp))
        con.commit()
    except Exception:
        con.rollback()
        raise
    con.close()
    print(json.dumps({"result": "cache_miss" if hit is None else "cache_hit",
                      "items": len(items), "fingerprint": fp[:12]}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- export
def cmd_export(args) -> int:
    from derive_apply import render_md

    out = pathlib.Path(args.md)
    out.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    items = []
    for r in con.execute("select * from derived order by item_id"):
        items.append({
            "item_id": r["item_id"],
            "payload": json.loads(r["payload"]),
            "pinned_fields": json.loads(r["pinned_fields"] or "[]"),
            "invalidated": bool(r["invalidated"]),
        })
    con.close()
    (out / "profile.md").write_text(render_md("个人档案（合成数据）", items),
                                    encoding="utf-8", newline="\n")
    print(f"export ok -> {out / 'profile.md'}")
    return 0


# ---------------------------------------------------------------- verify
def cmd_verify(args) -> int:
    from verify_cites import verify_all

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    items = []
    for r in con.execute("select * from derived order by item_id"):
        items.append({
            "item_id": r["item_id"],
            "origin": r["origin"],
            "cites": json.loads(r["cites"] or "[]"),
            "invalidated": bool(r["invalidated"]),
        })
    rep = verify_all(con, items)
    con.close()
    print(json.dumps(rep["summary"], ensure_ascii=False, sort_keys=True))
    if args.dry_run:
        bad = rep["summary"]["hash_mismatch"] + rep["summary"]["missing_pages"]
        return 3 if bad else 0
    return 0


# ---------------------------------------------------------------- bootstrap
TRANSITIONS = {
    ("todo", "in_progress"), ("todo", "done"), ("todo", "closed"),
    ("in_progress", "todo"), ("in_progress", "done"), ("in_progress", "closed"),
    ("done", "closed"),
}
STATUSES = ("todo", "in_progress", "done", "closed")


def cmd_task(args) -> int:
    """任务状态转移（C7）。合法转移表写死，非法直接拒且不写库。"""
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    row = con.execute("select status from tasks where item_id=?", (args.task,)).fetchone()
    if row is None:
        con.close()
        print(json.dumps({"ok": False, "error": "task_not_found", "task_id": args.task}, ensure_ascii=False))
        return 4
    src, dst = row["status"], args.to
    if dst not in STATUSES:
        con.close()
        print(json.dumps({"ok": False, "error": "bad_status", "to": dst}, ensure_ascii=False))
        return 4
    if (src, dst) not in TRANSITIONS:
        # 不写库、退码 4、点名转移：C7 要的就是“拒绝且点名”
        con.close()
        print(json.dumps({"ok": False, "error": "illegal_transition", "from": src, "to": dst},
                         ensure_ascii=False))
        return 4
    con.execute("update tasks set status=? where item_id=?", (dst, args.task))
    con.commit()
    con.close()
    print(json.dumps({"ok": True, "task_id": args.task, "from": src, "to": dst}, ensure_ascii=False))
    return 0


def _coerce_like(original, text: str):
    """md 里的值都是文本；按原值类型还原，避免 int 字段被写成字符串（类型漂移）。"""
    if isinstance(original, bool):
        return text.strip().lower() in ("true", "1", "yes")
    if isinstance(original, int):
        try:
            return int(text)
        except ValueError:
            return text
    if isinstance(original, float):
        try:
            return float(text)
        except ValueError:
            return text
    return text


ITEM_ANCHOR = __import__("re").compile(r"^<!-- item:(?P<id>.+) -->$")
FIELD_ANCHOR = __import__("re").compile(
    r"^(?P<field>[^:]+): (?P<value>.*?)(?: ⚠ 已失效)?  <!-- f:(?P<f>[^ ]+) pinned=(?P<p>[01]) -->$")


def cmd_sync_md(args) -> int:
    """把用户在 profile.md 里的手改读回 `overrides`（C10 的 md 回路）。

    只认带锚点的行：先 `<!-- item:<id> -->` 定位所属派生项，再逐字段读值。
    值与会库内 payload 不同则写入 overrides；锚点 pinned=1 同时把字段加进 pinned_fields。
    没有 item 锚点的 md 直接拒绝（不猜归属）。
    """
    path = pathlib.Path(args.md)
    if not path.exists():
        print(json.dumps({"ok": False, "error": "md_not_found", "path": str(path)}, ensure_ascii=False))
        return 4
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    parsed: dict[str, dict[str, tuple[str, bool]]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = ITEM_ANCHOR.match(line.strip())
        if m:
            current = m.group("id")
            parsed.setdefault(current, {})
            continue
        m = FIELD_ANCHOR.match(line.rstrip())
        if not m:
            continue
        if current is None:
            con.close()
            print(json.dumps({"ok": False, "error": "md_missing_item_anchor",
                              "hint": "每个字段行前必须有 <!-- item:<id> -->"}, ensure_ascii=False))
            return 4
        parsed[current][m.group("f")] = (m.group("value"), m.group("p") == "1")
    changed = 0
    for item_id, fields in parsed.items():
        row = con.execute("select payload, overrides, pinned_fields from derived where item_id=?",
                          (item_id,)).fetchone()
        if row is None:
            continue
        payload = json.loads(row["payload"] or "{}")
        overrides = json.loads(row["overrides"] or "{}")
        pinned_fields = json.loads(row["pinned_fields"] or "[]")
        for field, (value, is_pinned) in fields.items():
            if str(payload.get(field)) != value:
                overrides[field] = _coerce_like(payload.get(field), value)
                changed += 1
            if is_pinned and field not in pinned_fields:
                pinned_fields.append(field)
        con.execute("update derived set overrides=?, pinned_fields=?, updated_at=? where item_id=?",
                    (json.dumps(overrides, ensure_ascii=False),
                     json.dumps(pinned_fields, ensure_ascii=False), now_s(), item_id))
    con.commit()
    con.close()
    print(json.dumps({"ok": True, "items": len(parsed), "fields_changed": changed}, ensure_ascii=False))
    return 0


def _validate_args(a) -> None:
    """所有校验在写盘之前完成（Armand 18:23 缺陷 1）。"""
    now()                      # APP_NOW 必须可解析且带偏移
    if not str(a.seed).isdigit():
        raise SystemExit(f"--seed 必须是整数：{a.seed!r}")
    if a.cmd == "import" and not a.from_interface:
        raise SystemExit("import 需要 --from-interface")


def cmd_notify(args) -> int:
    """C9 干跑：算事件、写 outbox（would_send），不发送。"""
    import notify

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    p = notify.apply(con, now(), dry_run=True)
    con.close()
    print(json.dumps(p, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_candidates(args) -> int:
    """扫候选集（R2′）：相关条目进 candidates，是否弹由群配置决定。"""
    import candidates as cand

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    stats = cand.scan(con, now())
    n = con.execute("select count(*) from candidates").fetchone()[0]
    con.close()
    print(json.dumps(dict(stats, stored=n), ensure_ascii=False, sort_keys=True))
    return 0


def cmd_digest(args) -> int:
    import datetime as _dt
    import digest as dg
    con = sqlite3.connect(args.db)
    try:
        env_now = os.environ.get("APP_NOW")
        now = (_dt.datetime.fromisoformat(env_now) if env_now
               else _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))))
        res = dg.ensure(con, now, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    finally:
        con.close()


def cmd_serve(args) -> int:
    import serve
    argv = ["--db", args.db, "--port", str(args.port)]
    if getattr(args, "no_writes", False):
        argv.append("--no-writes")
    if getattr(args, "print_token", False):
        argv.append("--print-token")
    return serve.main(argv)


def cmd_bootstrap(args) -> int:
    """按序执行；任一步失败打印 `bootstrap failed_at=<step>` 并退非 0。

    "bootstrap ok" 只表示**全部步骤都完成**，不表示数据一致（import 原子，bootstrap 不是）。
    """
    out = pathlib.Path(args.out)
    fixtures = out / "fixtures"
    TOLERATE = {3}   # 冲突分支是夹具故意造的，不当失败
    steps = [
        ("preflight", cmd_preflight, None, set()),
        ("init", cmd_init, args, set()),
        ("fixtures", cmd_fixtures, argparse.Namespace(seed=args.seed, out=str(fixtures)), set()),
        ("import", cmd_import, argparse.Namespace(db=args.db, from_interface=str(fixtures)), set()),
        ("derive", cmd_derive, argparse.Namespace(db=args.db, rules=True), set()),
        ("seed", cmd_seed, argparse.Namespace(db=args.db, from_interface=str(fixtures)), set()),
        ("conflicts", cmd_conflicts,
         argparse.Namespace(db=args.db, from_interface=str(fixtures), accept=False), TOLERATE),
        ("verify-write", cmd_verify, argparse.Namespace(db=args.db, cites=True, dry_run=False), set()),
        ("export", cmd_export, argparse.Namespace(db=args.db, md=str(out / "md")), set()),
        ("verify-read", cmd_verify, argparse.Namespace(db=args.db, cites=True, dry_run=True), TOLERATE),
    ]
    injected = os.environ.get("APP_FAIL_STEP")
    names = [n for n, *_ in steps]
    if injected and injected not in names:
        # Carter 21:47：不改钩子语义（仍不注入、仍退 0），但"忽略"必须出声——
        # 静默忽略会让"以为在测 import、其实没注入"变成假绿
        sys.stderr.write(
            f"WARN APP_FAIL_STEP={injected!r} 不是合法步骤，本次未注入任何失败；"
            f"合法值：{', '.join(names)}" + chr(10))
    for name, fn, a, tolerate in steps:
        if injected and injected == name:
            # 供外部判据注入失败：验证每一步的 failed_at 都能被单独构造
            print(f"bootstrap failed_at={name}: InjectedFailure: APP_FAIL_STEP={name}")
            return 2
        try:
            rc = fn(a)
        except BaseException as exc:                      # noqa: BLE001 - 任何失败都要可定位
            print(f"bootstrap failed_at={name}: {type(exc).__name__}: {exc}")
            return 2
        if rc and rc not in tolerate:
            print(f"bootstrap failed_at={name} rc={rc}")
            return rc
    print("bootstrap ok")
    return 0


def main(argv) -> int:
    p = argparse.ArgumentParser(prog="profile_app")
    p.add_argument("cmd", choices=["preflight", "init", "fixtures", "import", "derive",
                                   "seed", "export", "verify", "conflicts", "task", "sync", "notify", "candidates",
                                   "digest", "serve", "bootstrap"])
    p.add_argument("--db", default="data/profile.db")
    p.add_argument("--out", default="out")
    p.add_argument("--md")
    p.add_argument("--seed", default="20261130")
    p.add_argument("--from-interface", dest="from_interface")
    p.add_argument("--rules", action="store_true")
    p.add_argument("--cites", action="store_true")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--accept", action="store_true")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-writes", dest="no_writes", action="store_true",
                   help="关闭 POST 写端点（daemon 在跑时不引入第二个写者）")
    p.add_argument("--print-token", dest="print_token", action="store_true",
                   help="启动行打印真 token（仅自动化测试；默认只打印指纹）")
    p.add_argument("--task")
    p.add_argument("--to")
    p.add_argument("--file")
    a = p.parse_args(argv)
    _validate_args(a)          # 先校验，再碰文件：配置错误不留半成品目录
    table = {"preflight": cmd_preflight, "init": cmd_init, "fixtures": cmd_fixtures,
             "import": cmd_import, "derive": cmd_derive, "seed": cmd_seed, "export": cmd_export,
             "verify": cmd_verify, "conflicts": cmd_conflicts, "task": cmd_task,
             "sync": cmd_sync_md, "notify": cmd_notify, "candidates": cmd_candidates, "digest": cmd_digest,
             "serve": cmd_serve, "bootstrap": cmd_bootstrap}
    return table[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
