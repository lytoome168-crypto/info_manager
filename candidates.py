"""候选集：从群消息里挑出"与他直接相关"的条目（R2′），并决定是否弹。

R2′（owner 2026-12-01 11:00）：**相关性高于静默** —— 直接点名、他购买的服务/订单、
名单/结果公布、带截止日的事，即使群设为安静也要弹。

只存触发片段（snippet）与原因（reason），不复制整条正文；去重键 `conv_id|sent_at|rowid`。
"""
from __future__ import annotations

import datetime
import re
import sqlite3

TZ = datetime.timezone(datetime.timedelta(hours=8))

# 触发来源（Carter 11:00：通知正文必须能解释"为什么弹"）
# 主体条件（Armand 11:06）：只命中词不算相关——"我的会员到期了"是别人的事。
# 除 announcement 外，必须出现 owner 的称呼/@，或消息 addressee 指向 owner。
OWNER_TERMS = ("@我", "@owner", "@老板", "老板你", "你那个", "你的")
# Carter 21:19：order 类必须**真的指向他的订单**——`addressee='me'` 或正文含**真实订单号/订单链接**。
# 注意（21:2x 实测）：只写"订单详情""订单号"这些词不算——卖家套话里全有（"发到订单详情页和你的下单邮箱"），
# 闲聊里也有（"订单号也行其实"）。所以要求"订单号+数字"或订单类链接。
# 理由：OWNER_TERMS 里的"你的"会把所有商家套话（"适合你的情况""你的下单邮箱"）都判成与他有关，
# 而真正的订单事件（他买的套餐到期）通常带订单号，或者干脆就是发给他的。
ORDER_PROOF = re.compile(r"订单号[:：\s]*\d{4,}|订单编号[:：\s]*\d{4,}|交易号[:：\s]*\d{4,}"
                          r"|https?://\S*(?:order|trade|pay|buy)\S*")
# 点名：@ + owner 的称呼（含真名），以及"叫我/找你/问你"这类直接指向
MENTION = re.compile(r"@\s*(我|owner|老板|勰悴勰)|叫我|找你|问你")
ORDER = re.compile(r"订单|套餐|续费|到期|退款|发货")
DEADLINE = re.compile(r"截止|deadline|DDL|最晚|之前提交")
# Carter 21:04 裁定：去掉『分组』(0050 群技术专有词, 695/889)与『结果』(跨群口语词, 170/889)。
# 889 -> 197 -> 27（final reason），到此为止不再删词：剩下的学院通知/实验室名单/@全体成员
# 属于"他所在环境的信息"，再删会把真公告删掉。
ANNOUNCE = re.compile(r"名单|公布|录取|排班")
# 复合词误命中（真实数据 2026-12-01 17:38 抓到）：白名单/黑名单 不是"名单公布"，
# "各分组/分组名"不是"名单公布"。命中这些词时把该片段从待匹配文本里剔掉再判。
FALSE_COMPOUNDS = re.compile(r"白名单|黑名单|分组名|各分组|分组讨论|分组设置|分组管理")
FILE_MSG = re.compile(r"^\s*\[文件\]")


def _has_owner_subject(body: str, addressee: str | None, owner_terms) -> bool:
    """主体是 owner：正文有他的称呼，**或**这条消息的 addressee 明确指向他。

    `addressee='other'` 不算（那是发给别人的），这是 2026-12-01 18:07 Armand 抓到的：
    原来把"非 none"一律当主体，导致 @别人 的消息也算与他相关。
    """
    terms = tuple(owner_terms or OWNER_TERMS)
    if any(t in body for t in terms):
        return True
    return (addressee or "").strip().lower() in ("me", "owner")


def classify(body: str, addressee: str | None = None, owner_terms=None,
             service_sender: bool = False) -> tuple[bool, str | None, str | None]:
    """返回 (related, reason, snippet)。

    规则（Carter 11:05 四条信号 + Armand 11:06 的主体条件）：
      mention      正文点名 owner
      order        订单/套餐/到期… **且**主体是 owner（点名或 addressee 指向 owner）
      deadline     截止/DDL…      与 announcement 同宽（owner 原话四类并列），
                   但排除"别人的第一人称"（我的/我这边 … 且没点名 owner）
      announcement 名单/结果/公布  —— 无条件（Carter 的端到端样本要求）
    """
    if not body:
        return False, None, None
    cleaned = FALSE_COMPOUNDS.sub("", body)
    subject = _has_owner_subject(cleaned, addressee, owner_terms)
    # addressee 指向 owner 本身就是点名（Armand 18:07）：不必再等关键词
    if (addressee or "").strip().lower() in ("me", "owner"):
        return True, "mention", body[:40]
    if FILE_MSG.match(body):
        # 文件消息：跳过 order/deadline/announcement（"[文件] 社团总名单.xlsx" 不是"名单公布"），
        # 但**点名照跑**——"[文件] @勰悴勰 名单.xlsx" 或发给他的文件仍然相关（Armand 18:07）
        if subject and MENTION.search(cleaned):
            return True, "mention", body[:40]
        if (addressee or "").strip().lower() in ("me", "owner"):
            return True, "mention", body[:40]
        return False, None, None
    for reason, pat in (("mention", MENTION), ("order", ORDER),
                        ("deadline", DEADLINE), ("announcement", ANNOUNCE)):
        m = pat.search(cleaned)
        if not m:
            continue
        if reason == "order":
            addr_me = (addressee or "").strip().lower() in ("me", "owner")
            if not (addr_me or ORDER_PROOF.search(body)):
                # 两条更早的规则优先于 21:19 的"降级成 announcement"：
                #   ① 发给**别人**的（addressee='other'）与他无关（Armand 18:07）
                #   ② 别人的第一人称（"我的会员到期了"）不是他的事（Armand 11:06 的负控 A/B）
                # 这里**丢弃**而不是降级成 announcement。
                # Carter 21:19 的字面是"按 announcement 处理"，但降级会让
                # "这个月的方案到期了，明天换" 这类**别人的到期闲聊**变成"环境公告"候选，
                # 直接违反 Armand 11:06 的负控 A/B（那条也是 Carter 认可过的）。
                # 两条规则冲突时我先保负控（保精度），把选择权交回裁定面。
                # Carter 21:35 三分类的②：无证据但**发送者是服务号** -> mention_by_service
                # （"你的套餐下周到期"这类商家真通知走这条路；普通人的"续费/封号"闲聊仍然丢弃）
                if service_sender:
                    return True, "mention_by_service", body.strip()[:40]
                continue
        if reason == "deadline" and not subject:
            # 与 announcement 同宽，但"我的 ddl 是明天"这种别人的第一人称不算
            if re.search(r"我的|我这边|我这", body):
                continue
        # snippet 一律取**原文**前 40 字，不按归一化文本的偏移切（Armand 18:35：归一化只用于算比值）
        return True, reason, body.strip()[:40]
    return False, None, None


FRESH_HOURS = 24          # 新鲜度窗口默认 24 小时（可被 CAND_FRESH_HOURS 覆盖）


def _advance(con, platform, conv_id, sent_at, rowid, backfill, stamp) -> None:
    """推进水位：**只前进不后退**。

    每条处理过的记录都要推进（包括不相关/被跳过的），但必须比较当前水位——
    否则扫到"水位之前"的旧记录时会把 cursor 拉回去，下一轮又把新记录当旧记录重扫
    （Armand 11:32 的反向 bug：同一批数据三轮 scanned=9/8/9）。
    """
    cur = con.execute("select last_sent_at, last_rowid from candidate_cursors "
                      "where platform=? and conv_id=?", (platform, conv_id)).fetchone()
    if cur and cur[0] is not None:
        key_new = (sent_at or "", rowid or 0)
        key_old = (cur[0], cur[1] or 0)
        if key_new <= key_old:
            return                        # 不后退
    con.execute("""insert into candidate_cursors(platform, conv_id, last_sent_at, last_rowid,
                   backfilled, updated_at) values (?,?,?,?,?,?)
                   on conflict(platform,conv_id) do update set
                     last_sent_at=excluded.last_sent_at, last_rowid=excluded.last_rowid,
                     backfilled=excluded.backfilled, updated_at=excluded.updated_at""",
                (platform, conv_id, sent_at, rowid, 1 if backfill else 0, stamp))


def _dedupe_key_body(body: str) -> str:
    """归一化（只用于算服务号重复率，**不用于 snippet**）：顺序固定。

    1) 去掉开头的 `@名字` 段   2) 去掉 `[未识别]/[图片]/[表情]` 这类方括号标记
    3) 去掉行首分隔符 `|`      4) 连续空白压成一个   5) 去首尾空白
    不删正文里的事实（数字、日期、链接都留）。
    """
    s = re.sub(r"^\s*@\S+\s*(?:\|)?", "", body or "")      # 1 开头的 @段
    s = re.sub(r"\[(?:未识别|图片|表情)\]", " ", s)           # 2 方括号标记
    s = re.sub(r"^[\s\|]+", "", s)                          # 3 行首分隔符
    s = re.sub(r"\s+", " ", s)                               # 4 压缩空白
    return s.strip()                                        # 5 去首尾


NORM_VERSION = "norm-1"          # 归一化算法版本；变更必须让 service_cache 失效
SERVICE_CACHE_KEY = "service_senders"
SERVICE_MAX_RATIO = 0.35          # Carter 19:05：0.3 时"3 群 3 条同文"=1/3=0.333 抓不到
SERVICE_MIN_CONVS = 3             # 入口一：跨群 >= 3
SERVICE_MIN_MSGS = 20             # 入口二：总条数 >= 20


def _norm_hash(body: str) -> str:
    import hashlib
    return hashlib.sha256(_dedupe_key_body(body).encode("utf-8")).hexdigest()[:16]


def backfill_norm_hashes(con: sqlite3.Connection, batch: int = 5000) -> int:
    """把 body_norm_hash 为 NULL 的行补上（只补 NULL，幂等）。"""
    done = 0
    while True:
        rows = con.execute("select platform, conv_id, sent_at, rowid, body from records "
                           "where body_norm_hash is null and body is not null "
                           "limit ?", (batch,)).fetchall()
        if not rows:
            return done
        con.executemany("update records set body_norm_hash=? where platform=? and conv_id=? "
                        "and sent_at=? and rowid=?",
                        [(_norm_hash(b), p_, c_, t_, r_) for p_, c_, t_, r_, b in rows])
        con.commit()
        done += len(rows)


def _compute_services(con: sqlite3.Connection) -> set[str]:
    """一条 GROUP BY 算完（不把正文搬进 Python）。

    uniq 用 body_norm_hash 的去重数；索引 ix_records_sender 让它在 sender 上走索引。
    """
    rows = con.execute(
        "select sender_id, count(distinct conv_id) as convs, count(*) as total, "
        "       count(distinct body_norm_hash) as uniq "
        "  from records "
        " where body_norm_hash is not null and sender_id is not null and trim(sender_id) <> '' "
        " group by sender_id").fetchall()
    out = set()
    for sender, convs, total, uniq in rows:
        if total <= 0:
            continue
        ratio = uniq / total
        if ratio < SERVICE_MAX_RATIO and (convs >= SERVICE_MIN_CONVS or total >= SERVICE_MIN_MSGS):
            out.add(sender)
    return out


def service_senders(con: sqlite3.Connection, now: datetime.datetime | None = None,
                    *, force: bool = False) -> set[str]:
    """服务号/群机器人集合，**带落表缓存**（Carter 2026-12-01 19:05）。

    失效条件（任一）：没有缓存 / norm_version 变了 / max(imported_at) 变了（有新行）。
    但"有新行"也要**最多每天重算一次**：同一天内已算过就复用。
    """
    import json as _json

    today = (now or datetime.datetime.now(TZ)).astimezone(TZ).strftime("%Y-%m-%d")
    # 四元组（Carter 19:34）：(max(imported_at), count(distinct imported_at), count(*), norm_version)
    max_imported, distinct_imported, row_count = con.execute(
        "select coalesce(max(imported_at), ''), count(distinct imported_at), count(*) from records").fetchone()
    row = con.execute("select payload, computed_at, max_imported_at, norm_version, row_count, "
                      "       distinct_imported_at "
                      "  from service_cache where cache_key=?", (SERVICE_CACHE_KEY,)).fetchone()
    if row and not force:
        payload, computed_at, cached_max, cached_norm, cached_rows, cached_distinct = row
        same_norm = cached_norm == NORM_VERSION
        # 双键（Carter 19:19）：同一秒分两批导入时 max(imported_at) 不变，只有 count 能发现
        same_rows = (cached_max == max_imported and cached_rows == row_count
                     and cached_distinct == distinct_imported)
        # 不放"同一天就复用"的短路（Armand 20:08 复现的真 bug）：生产形态是当天持续进新行，
        # same_day 恒真 -> 新服务号到第二天才进判定，那一天里它的 @ 仍会弹。
        if same_norm and same_rows:
            return set(_json.loads(payload))

    backfill_norm_hashes(con)
    services = _compute_services(con)
    payload = _json.dumps(sorted(services), ensure_ascii=False)
    con.execute(
        "insert into service_cache(cache_key, payload, computed_at, max_imported_at, norm_version, "
        "                          sender_count, row_count, distinct_imported_at) "
        "values (?,?,?,?,?,?,?,?) on conflict(cache_key) do update set "
        "payload=excluded.payload, computed_at=excluded.computed_at, "
        "max_imported_at=excluded.max_imported_at, norm_version=excluded.norm_version, "
        "sender_count=excluded.sender_count, row_count=excluded.row_count, "
        "distinct_imported_at=excluded.distinct_imported_at",
        (SERVICE_CACHE_KEY, payload, now.astimezone(TZ).isoformat(timespec="seconds")
         if now else datetime.datetime.now(TZ).isoformat(timespec="seconds"),
         max_imported, NORM_VERSION, len(services), row_count, distinct_imported))
    con.commit()
    return services


# 强信号只认"真的 @ 到他"，不认叙述句（"找你""问你"）与 "@我是谁" 这类用户名
STRONG_MENTION = re.compile(r"@\s*(?:勰悴勰|老板|owner|我(?:\s|$|[\s,，。:：!！?？]))")


def is_strong(body: str, addressee: str | None = None, owner_terms=None) -> bool:
    """第二道闸（Armand 2026-12-01 18:13）：能不能**弹**，与"能不能进候选"分开。

    strong = 真正"有人在群里喊他"：addressee 指向 owner，或正文 @ 了他的称呼。
    announcement/order/deadline 即使命中（related=True）也**只是候选**，
    只有在群设为 audible（owner 主动同意出声）时才弹——否则每天会有几十条推送。
    """
    if not body:
        return (addressee or "").strip().lower() in ("me", "owner")
    if (addressee or "").strip().lower() in ("me", "owner"):
        return True
    cleaned = FALSE_COMPOUNDS.sub("", body)
    return bool(STRONG_MENTION.search(cleaned))


def backfill_candidate_sent_at(con: sqlite3.Connection) -> int:
    """给旧库补 candidates.sent_at（从 source_key 拆一次，之后只认列）。"""
    n = 0
    for (sk,) in con.execute("select source_key from candidates where sent_at is null").fetchall():
        parts = str(sk).split("|")
        sent = parts[1] if len(parts) > 1 else None
        if sent:
            con.execute("update candidates set sent_at=? where source_key=?", (sent, sk))
            n += 1
    if n:
        con.commit()
    return n


def scan(con: sqlite3.Connection, now: datetime.datetime, *, limit: int = 500,
         fresh_hours: int | None = None) -> dict:
    """扫未处理过的记录，写入 candidates（幂等）。"""
    import groups

    import os

    hours = fresh_hours if fresh_hours is not None else int(os.environ.get("CAND_FRESH_HOURS", FRESH_HOURS))
    fresh_cut = (now - datetime.timedelta(hours=hours)).astimezone(TZ).isoformat(timespec="seconds")
    stamp = now.astimezone(TZ).isoformat(timespec="seconds")
    rows = con.execute(
        "select platform, conv_id, sent_at, rowid, body, addressee, sender_id, mentions from records "
        "where body is not null order by sent_at, rowid limit ?", (limit,)).fetchall()
    services = service_senders(con, now)
    backfill_candidate_sent_at(con)
    # 一次性载入水位/首次扫描标记：原来逐行 `con.execute` 两次，94k 行要多花十几秒
    cursors = {(p_, c_): (t_, r_) for p_, c_, t_, r_ in con.execute(
        "select platform, conv_id, last_sent_at, last_rowid from candidate_cursors")}
    adv: dict = {}
    stats = {"scanned": 0, "related": 0, "popup": 0, "skipped": 0,
             "skipped_by_age": 0, "backfill": 0}
    # 记录本轮开始前的累计值，末尾算增量
    stats["_prev_aged"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and aged=1").fetchone()[0]
    stats["_prev_bf"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and backfill=1").fetchone()[0]
    # backfill 按"群"判定一次：本轮扫描开始时该群有没有水位（不是逐条判定）
    existing_keys = {k for (k,) in con.execute("select source_key from candidates")}
    gstate = {(p_, c_): st_ for p_, c_, st_ in con.execute(
        "select platform, conv_id, state from groups")}
    all_convs = {(p_, c_) for (p_, c_) in con.execute(
        "select distinct platform, conv_id from records where body is not null")}
    first_scan_convs = {k for k in all_convs if k not in cursors}
    for platform, conv_id, sent_at, rowid, body, addressee, sender_id, mentions in rows:
        cur = cursors.get((platform, conv_id))
        # 是否已在水位之前（只影响"算不算新扫描"，**不影响能否弹**，Carter 11:34）
        passed = bool(cur and cur[0] is not None and
                      ((sent_at or "") < cur[0] or
                       ((sent_at or "") == cur[0] and (rowid or 0) <= (cur[1] or 0))))
        backfill = (platform, conv_id) in first_scan_convs   # 首次扫这个群（逐群判定一次）

        related, reason, snippet = classify(body, addressee=addressee,
                                            service_sender=sender_id in services)
        stale = bool(sent_at) and sent_at < fresh_cut
        key = f"{conv_id}|{sent_at}|{rowid}"
        state = gstate.get((platform, conv_id), "unset")
        # 水位批量推进：只记每群最新一串，循环结束后一次性写（94k 行原本 94k 次 SELECT+UPDATE）
        _prev = adv.get((platform, conv_id))
        if _prev is None or (sent_at or "", rowid or 0) > (_prev[0], _prev[1]):
            adv[(platform, conv_id)] = (sent_at, rowid, backfill)

        if passed:
            # 已在水位之前：本轮不计数、不推进水位。
            # 但**迟到补进来的旧相关条目**仍要落一条 aged/backfill 候选（否则历史会缺），
            # 已有候选的键直接跳过——这就是稳态一轮接近 O(新行) 的原因。
            if not related or key in existing_keys:
                continue
            # 迟到但新鲜的仍可弹（"迟到"不是"作废"）；回溯产物不弹
            late_popup = (is_strong(body, addressee) or state == "audible")                 and not stale and not backfill and not (reason == "mention" and sender_id in services)                 and not (mentions or 0) > 2
            con.execute("""insert or ignore into candidates(platform, conv_id, source_key, sent_at, reason,
                           related, popup, group_state, snippet, created_at, aged, backfill)
                           values (?,?,?,?,?,1,?,?,?,?,?,?)""",
                        (platform, conv_id, key, sent_at, reason, 1 if late_popup else 0, state,
                         snippet, stamp, 0 if backfill else (1 if stale else 0), 1 if backfill else 0))
            existing_keys.add(key)
            continue

        if related:
            d = {"state": state, "popup": True if state != "collect_only" else True}
            stats["related"] += 1
        else:
            d = {"state": state, "popup": state == "audible"}
            stats["skipped"] += 1
        stats["scanned"] += 1
        if backfill:
            stats["backfill"] += 1
        if not related:
            continue

        # 能不能弹只取两件事：相关 + 新鲜；与水位无关（Carter 11:34 的口径）
        # Carter 18:19 收窄 R2′：只有"真人、单独或 ≤2 人点名"才弹；
        # 服务号（mention_by_service）与群发 @（mention_broadcast）进候选但不弹。
        # 广播判据**只挂在 mention 上**（Armand 21:21 要求写死）：
        # deadline/announcement 类走不到这里，所以"@全体成员 作业周五截止"不会被广播过滤吃掉。
        # 将来若有人把 at_all 接进 broadcast，必须同时确认它不影响 deadline/announcement。
        by_service = reason == "mention" and (sender_id in services)
        broadcast = reason == "mention" and (mentions or 0) > 2
        if by_service:
            reason = "mention_by_service"
        elif broadcast:
            reason = "mention_broadcast"
        strong = is_strong(body, addressee)
        popup = bool(related) and (strong or state == "audible")             and not stale and not backfill and not by_service and not broadcast
        if stale:
            stats["skipped_by_age"] += 1
        con.execute("""insert or ignore into candidates(platform, conv_id, source_key, sent_at, reason,
                       related, popup, group_state, snippet, created_at, aged, backfill)
                       values (?,?,?,?,?,1,?,?,?,?,?,?)""",
                    (platform, conv_id, key, sent_at, reason, 1 if popup else 0,
                     state, snippet, stamp,
                     # 写入时就互斥（Armand 11:50）：回溯产物不计 aged
                     0 if backfill else (1 if stale else 0),
                     1 if backfill else 0))
        existing_keys.add(key)
        if popup:
            body_txt = popup_body(platform, conv_id, reason, snippet or "", sent_at)
            cur_out = con.execute("""insert or ignore into outbox(to_channel, body, would_send_at, sent_at,
                           muted, task_id, event, due_date, reason, dedupe_key, trigger)
                           values ('qq-dm', ?, ?, NULL, 0, NULL, 'candidate', NULL, ?, ?, ?)""",
                                  (body_txt, stamp, reason, f"cand:{key}", reason))
            if cur_out.rowcount:
                stats["popup"] += 1
    for (p_, c_), (t_, r_, bf_) in adv.items():
        _advance(con, p_, c_, t_, r_, bf_, stamp)
    con.commit()
    # 两个计数从表推，天然不随重扫变化（Carter 11:48）
    # 以下四个是**累计表计数**；同时给本轮增量，避免"累计数"被当成"本轮数"（Armand 17:38 的恒等式）
    prev_aged = stats.pop("_prev_aged", 0)
    prev_bf = stats.pop("_prev_bf", 0)
    stats["aged_out"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and aged=1").fetchone()[0]
    stats["backfilled_silent"] = con.execute(
        "select count(*) from candidates where related=1 and popup=0 and backfill=1").fetchone()[0]
    stats["delta_aged_out"] = stats["aged_out"] - prev_aged
    stats["delta_backfilled_silent"] = stats["backfilled_silent"] - prev_bf
    # 兼容旧报告：skipped_by_age 作为 aged_out 的别名
    stats["skipped_by_age"] = stats["aged_out"]
    return stats


def popup_body(platform: str, conv_id: str, reason: str, snippet: str,
               sent_at: str | None = None) -> str:
    """通知正文必须带触发来源（Carter 11:00），否则"为什么弹"不可解释。"""
    why = {"mention": "点名你", "order": "你的订单/服务", "deadline": "有截止日",
           "announcement": "名单/结果公布"}.get(reason, reason)
    when = ""
    if sent_at:
        try:
            when = f"（{datetime.date.fromisoformat(sent_at[:10]).strftime('%m-%d')} 发布）"
        except ValueError:
            when = ""
    return f"[群消息] {conv_id}{when} 触发原因：{why}｜片段：{snippet}"
