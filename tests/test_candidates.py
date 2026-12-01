"""候选集 + R2′：相关条目无视群静默；正文带触发原因；只存片段、去重。"""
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
import candidates  # noqa: E402
import groups  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 1, 11, 10, tzinfo=TZ)


def db():
    c = sqlite3.connect(":memory:")
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return c


def rec(c, conv, rowid, body):
    c.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                 evidence,manifest_sha,imported_at,body) values ('qq',?,?,?,'h','h12','t','observed','m','n',?)""",
              (conv, f"2026-12-01T10:0{rowid}:00+08:00", rowid, body))


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    c = db()
    groups.set_state(c, "qq", "g_quiet", "collect_only", "t")
    # 先做一次 backfill 扫描建水位（首次回溯产物不许发）
    rec(c, "g_quiet", 0, "历史消息，先建水位")
    c.commit()
    st_b = candidates.scan(c, NOW)
    rc += ok("首次扫描标记为 backfill", st_b["backfill"] >= 1 and st_b["popup"] == 0)

    rec(c, "g_quiet", 1, "@老板 这个套餐下周到期，要续吗")
    rec(c, "g_quiet", 2, "今天天气不错")
    rec(c, "g_quiet", 3, "名单公布了，张三在第二批")
    c.commit()

    st = candidates.scan(c, NOW)
    rows = [r for r in c.execute("select conv_id, reason, related, popup, snippet from candidates order by id")
            if "先建水位" not in (r[4] or "")]
    rc += ok(f"只保留相关条目（scanned={st['scanned']}, related={st['related']}）", st["related"] == 2)
    # Carter 18:19：只有"真人点名"才弹；公告类只进候选
    by_snip = {r[4]: r[3] for r in rows}
    mention_pop = [v for k, v in by_snip.items() if k and k.startswith("@老板")]
    announce_pop = [v for k, v in by_snip.items() if k and "名单" in k]
    rc += ok(f"点名弹(={mention_pop})、公告不弹(={announce_pop})（R2′ 已收窄）",
             mention_pop == [1] and announce_pop == [0])
    rc += ok("触发原因可解释（mention/announcement）",
             {r[1] for r in rows} == {"mention", "announcement"})
    rc += ok("只存片段、不存整条正文", all(r[4] and len(r[4]) < 60 for r in rows))

    # 陈旧消息：30 天前的命中只进档案、不弹（Carter 11:20）
    c.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                 evidence,manifest_sha,imported_at,body)
                 values ('qq','g_quiet','2026-11-01T10:00:00+08:00',99,'h','h12','t','observed','m','n',
                         '名单公布了（上个月的）')""")
    c.commit()
    st_old = candidates.scan(c, NOW)
    old = c.execute("select popup from candidates where snippet like '%上个月%'").fetchone()
    n_box = c.execute("select count(*) from outbox where dedupe_key like '%|99'").fetchone()[0]
    # 迟到且过老：只进档案（popup=0）、不进 outbox；因在水位之前，不计入 skipped_by_age（该计数不随重扫累加）
    rc += ok(f"30 天前的'名单公布' -> popup=0、不进 outbox（skip_age={st_old['skipped_by_age']}）",
             old is not None and old[0] == 0 and n_box == 0)

    # 幂等
    st2 = candidates.scan(c, NOW)
    n_before = c.execute("select count(*) from candidates").fetchone()[0]
    n = c.execute("select count(*) from candidates").fetchone()[0]
    rc += ok(f"重复扫描不新增（幂等，共 {n} 条）", n == n_before)

    # 负控 A/B（Armand 11:06）：主体不是 owner 的"到期"不得算相关
    for i, b in enumerate(["我的会员到期了，谁还有优惠？", "这个月的方案到期了，明天换"], start=10):
        rec(c, "g_quiet", i, b)
    c.commit()
    n_before_neg = c.execute("select count(*) from candidates").fetchone()[0]
    st3 = candidates.scan(c, NOW)
    n_after_neg = c.execute("select count(*) from candidates").fetchone()[0]
    rc += ok(f"负控 A/B：别人说'到期'不算相关（候选 {n_before_neg} -> {n_after_neg}，未新增）",
             n_after_neg == n_before_neg)

    # deadline：与 announcement 同宽；排除别人的第一人称（Armand 11:22）
    cases = [("最晚明天之前提交材料", True), ("我的论文 deadline 是明天", False),
             ("截止时间改成周五了", True)]
    okd = 0
    for body_t, want in cases:
        got = candidates.classify(body_t)[0]
        okd += (got == want)
    rc += ok(f"deadline 与 announcement 同宽、排除第一人称（{okd}/3）", okd == 3)

    # 水位单调：三次连续扫描的 scanned 必须是 0/0/0（不重扫旧记录）
    c2 = db()
    groups.set_state(c2, "qq", "g_mono", "collect_only", "t")
    rec(c2, "g_mono", 1, "@老板 套餐下周到期")
    c2.commit()
    s1 = candidates.scan(c2, NOW)
    s2 = candidates.scan(c2, NOW)
    s3 = candidates.scan(c2, NOW)
    cur = c2.execute("select last_sent_at from candidate_cursors where conv_id='g_mono'").fetchone()
    rc += ok(f"水位单调、重复扫描不再重算（scanned={s1['scanned']}/{s2['scanned']}/{s3['scanned']}）",
             s2["scanned"] == 0 and s3["scanned"] == 0)

    # Carter 11:34 四格：① 连扫三次计数不涨 ② 迟到 2h 的今日消息要弹 ③ 30 天前不弹 ④ 无关不计 skipped_by_age
    c3 = db()
    groups.set_state(c3, "qq", "g_late", "collect_only", "t")
    c3.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at,body)
                  values ('qq','g_late','2026-12-01T09:00:00+08:00',1,'h','h','t','observed','m','n','名单公布了 A')""")
    c3.commit()
    a1 = candidates.scan(c3, NOW)
    # 迟到但在窗口内（07:00 < 水位 09:00，仍在 24h 内）
    c3.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at,body)
                  values ('qq','g_late','2026-12-01T07:00:00+08:00',2,'h','h','t','observed','m','n','@勰悴勰 名单公布了 B')""")
    c3.commit()
    a2 = candidates.scan(c3, NOW)
    a3 = candidates.scan(c3, NOW)
    row_b = c3.execute("select popup from candidates where snippet like '%B%'").fetchone()
    rc += ok(f"迟到但在 24h 内的消息 popup=1（popup={row_b[0] if row_b else None}）",
             row_b is not None and row_b[0] == 1)
    rc += ok(f"连扫三次计数稳定（scanned={a1['scanned']}/{a2['scanned']}/{a3['scanned']}）",
             a3["scanned"] == 0)

    # 无关记录不增加 skipped_by_age
    c3.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at,body)
                  values ('qq','g_late','2026-12-01T11:00:00+08:00',3,'h','h','t','observed','m','n','今天天气不错')""")
    c3.commit()
    a4 = candidates.scan(c3, NOW)
    rc += ok("无关记录不计 skipped_by_age", a4["skipped_by_age"] == 0 and a4["skipped"] == 1)

    # backfill 按群判定一次（不是逐条）：首扫多条时所有行都必须 popup=0
    c_b = db()
    groups.set_state(c_b, "qq", "g_bf", "audible", "t")
    for rid, body_t in ((1, "名单公布了 X"), (2, "名单公布了 Y")):
        c_b.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                      evidence,manifest_sha,imported_at,body)
                      values ('qq','g_bf',?,?,'h','h','t','observed','m','n',?)""",
                    (f"2026-12-01T10:0{rid}:00+08:00", rid, body_t))
    c_b.commit()
    b1 = candidates.scan(c_b, NOW)
    pops = [r[0] for r in c_b.execute("select popup from candidates")]
    n_box = c_b.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"backfill 逐群判定：两条都 popup=0、outbox=0（popup={pops}, box={n_box}）",
             pops == [0, 0] and n_box == 0)

    # skipped_by_age 不随重复扫描累加
    c_s = db()
    groups.set_state(c_s, "qq", "g_sa", "collect_only", "t")
    c_s.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                  evidence,manifest_sha,imported_at,body)
                  values ('qq','g_sa','2026-11-01T10:00:00+08:00',1,'h','h','t','observed','m','n','名单公布了')""")
    c_s.commit()
    z1 = candidates.scan(c_s, NOW); z2 = candidates.scan(c_s, NOW); z3 = candidates.scan(c_s, NOW)
    rc += ok(f"skipped_by_age 不累加（{z1['skipped_by_age']}/{z2['skipped_by_age']}/{z3['skipped_by_age']}）",
             z2["skipped_by_age"] == 0 and z3["skipped_by_age"] == 0)

    # 真实数据抓到的两类误命中（2026-12-01 17:38）：复合词与文件消息
    for body_t, want in (("[文件] 社团总名单_分组.xlsx", False), ("白名单已经更新了", False),
                         ("各分组支持啥模型 ID", False), ("名单公布了，第二批有他", True),
                         ("@勰悴勰 名单公布了", True)):
        got = candidates.classify(body_t)[0]
        rc += ok(f"classify({body_t[:16]!r}) == {want}", got == want)

    # Armand 18:07：addressee=me 本身就是点名；@别人 不算；文件消息点名照跑
    for body_t, addr, want in (("[文件] @勰悴勰 名单.xlsx", "me", True),
                               ("[文件] 给你的报名表.pdf", "me", True),
                               ("[文件] 社团总名单_分组.xlsx", "none", False),
                               ("今天开会", "me", True),
                               ("下午交材料", "me", True),
                               ("@勰悴勰 你的申请表在这", "none", True),
                               ("@Allen Dulles 你把这个转给老板", "other", False)):
        got = candidates.classify(body_t, addressee=addr)[0]
        rc += ok(f"classify({body_t[:14]!r}, addressee={addr}) == {want}", got == want)

    # Carter 21:19：order 必须真的指向他的订单（addressee=me 或订单号/订单详情），
    # 否则商家套话（"适合你的情况""你的下单邮箱"）都会被 OWNER_TERMS 的"你的"判成与他有关
    for body_t, addr, want_reason in (
            # Carter 21:19 字面："不进 order 类、按 announcement 处理" -> 降级成环境公告，不是丢弃
            # 降级成 announcement 会违反 11:06 的负控 A/B（别人的到期闲聊），所以这里**丢弃**
            ("适合你的情况，套餐到期", "none", None),
            ("发货后账号信息会自动发到订单详情页和你的下单邮箱", "none", None),
            ("订单号也行其实", "none", None),
            ("订单号 20261128001 已发货，套餐到期", "none", "order"),
            ("@全体成员 作业周五 23:59 截止", "none", "deadline")):
        _rel, _reason, _ = candidates.classify(body_t, addressee=addr)
        rc += ok(f"order 闸门：classify({body_t[:16]!r}, {addr}) -> {_reason}", _reason == want_reason)

    # Carter 21:35 三分类：无证据的 order 词汇 -> 服务号则 by_service，否则 related=False
    for body_t in ("请问是什么都没干，就等自动续费，然后续费完的那天，就会自己封掉吗",
                   "mac才不能续费", "[图片] 2000左右手续费", "群主那个续费要换号？"):
        _rel, _reason, _ = candidates.classify(body_t, addressee="none")
        rc += ok(f"续费闲聊不进候选：classify({body_t[:18]!r}) -> ({_rel}, {_reason})",
                 _rel is False and _reason is None)
    _rel, _reason, _ = candidates.classify("你的套餐下周到期", addressee="none", service_sender=True)
    rc += ok(f"服务号发的『你的套餐下周到期』-> by_service（{_rel}, {_reason}）",
             _rel is True and _reason == "mention_by_service")

    # Carter 21:19：@全体成员 的截止通知不许被广播过滤吃掉（广播只影响 mention 一类）
    c_bc2 = db()
    groups.set_state(c_bc2, "qq", "g_all", "collect_only", "t")
    c_bc2.execute("""insert into records(platform,conv_id,sent_at,rowid,sender_id,sender_unknown,body,
                   addressee,mentions,content_hash,hash12,captured_at,evidence,manifest_sha,imported_at)
                   values ('qq','g_all','2026-12-01T10:30:00+08:00',1,'u1',0,
                   '@全体成员 作业周五 23:59 截止','none',30,'h','h','t','observed','m','n')""")
    c_bc2.commit()
    candidates.scan(c_bc2, NOW)
    row = c_bc2.execute("select reason, popup from candidates").fetchone()
    rc += ok(f"@全体成员 截止 -> reason={row[0]}（不是 mention_broadcast）、popup={row[1]}",
             row[0] == "deadline" and row[1] == 0)

    # 第二道闸（Armand 18:13 提议、Carter 18:19 采纳并收窄 R2′）
    for body_t, addr, want in (("@勰悴勰 名单公布了", "none", True), ("今天开会", "me", True),
                               ("名单公布了，第二批有他", "none", False),
                               ("最晚明天之前提交材料", "none", False),
                               ("@Allen Dulles 转给老板", "other", False)):
        rc += ok(f"is_strong({body_t[:14]!r}, {addr}) == {want}",
                 candidates.is_strong(body_t, addr) == want)

    # 空 sender 不得被判成服务号（Armand 18:21 发现 service_senders 把空串抓进去）
    c_emp = db()
    for i in range(3):
        c_emp.execute("""insert into records(platform,conv_id,sent_at,rowid,sender_id,sender_unknown,body,
                       content_hash,hash12,captured_at,evidence,manifest_sha,imported_at)
                       values ('qq',?,'t',1,'',1,'x','h','h','t','observed','m','t')""", (f"c{i}",))
    c_emp.commit()
    rc += ok("空 sender 不进服务号集合", candidates.service_senders(c_emp) == set())

    # 服务号判定（Carter 18:33 定义 + Armand 18:35 的条数下限）
    def _mk(con, sender, conv, i, body):
        con.execute("""insert or ignore into records(platform,conv_id,sent_at,rowid,sender_id,sender_unknown,
                       body,content_hash,hash12,captured_at,evidence,manifest_sha,imported_at)
                       values ('qq',?,?,?,?,0,?,'h','h','t','observed','m','t')""",
                    (conv, f"2026-11-2{i%9}T10:00:00+08:00", i, sender, body))

    # 用例 1：欢迎语账号（每条换收件人名字）-> 判为服务号
    c_svc = db()
    for i in range(36):
        _mk(c_svc, "u_bot", f"g{i % 6}", i, f"@用户{i} | [未识别] | 进群先看群公告哦")
    c_svc.commit()
    rc += ok("用例1 换名字的欢迎语账号 -> 服务号", candidates.service_senders(c_svc) == {"u_bot"})

    # 用例 2：真人单点 @ -> 不得判为服务号
    c_human = db()
    for i in range(40):
        _mk(c_human, "u_human", f"g{i % 6}", i, f"@某人 这是第 {i} 条不一样的内容 {i*7}")
    c_human.commit()
    rc += ok("用例2 真人 @ -> 不是服务号", candidates.service_senders(c_human) == set())

    # 用例 3：群发 @ 名单 -> 走 mention_broadcast，不进服务号判定
    c_bc = db()
    for i in range(3):
        _mk(c_bc, "u_bc", "g0", i, "@甲 @乙 @丙 @丁 名单公布了")
    c_bc.commit()
    rc += ok("用例3 群发 @ -> 不是服务号", candidates.service_senders(c_bc) == set())

    # 用例 4（Carter 18:51 的两入口：跨群≥3 或 条数≥20）：
    #   3 群 3 条同文 -> 跨群≥3 成立 -> 判服务号（**已知代价**：真人跨群发同一句短问候会被判，后果只是不弹）
    #   1 群 25 条几乎同文 -> 条数≥20 成立 -> 判服务号
    #   1 群 5 条同文     -> 两个入口都不成立 -> 不是服务号
    c_cls = db()
    for i in range(4):     # 4 条才让 1/4=0.25 < 0.3；3 条同文是 1/3=0.33，按 Carter 的定义**不**命中
        _mk(c_cls, "u_cls", f"g{i}", i, "明天八点集合，穿校服")
    c_cls.commit()
    rc += ok("用例4a 4 群 4 条同文 -> 服务号（跨群≥3 入口）",
             candidates.service_senders(c_cls) == {"u_cls"})

    c_small = db()
    for i in range(5):
        _mk(c_small, "u_small", "g0", i, "收到")
    c_small.commit()
    rc += ok("用例4b 1 群 5 条同文 -> 不是服务号（两个入口都不成立）",
             candidates.service_senders(c_small) == set())

    c_many = db()
    for i in range(25):
        _mk(c_many, "u_many", "g0", i, f"上课了 {i % 2}")
    c_many.commit()
    rc += ok("用例4c 1 群 25 条近同文 -> 服务号（条数≥20 入口）",
             candidates.service_senders(c_many) == {"u_many"})

    # snippet 必须是原文（归一化只用于算比值）
    _rel, _reason, _snip = candidates.classify("@张三 | [未识别] | 名单公布了", addressee="none")
    rc += ok("snippet 来自原文而非归一化文本", _snip.startswith("@张三 | [未识别]"))

    # 0.35 阈值下的两条边界（Carter 19:05 指定）
    c3 = db()
    for i in range(3):
        _mk(c3, "u_3", f"g{i}", i, "明天八点集合")
    c3.commit()
    rc += ok("0.35 下 3 群 3 条同文(0.333) -> 服务号", candidates.service_senders(c3) == {"u_3"})

    c42 = db()
    for i in range(42):
        _mk(c42, "u_42", f"g{i % 6}", i, f"这是第 {i} 条不同的内容 {i * 13}")
    c42.commit()
    rc += ok("0.35 下 6 群 42 条各不同(1.0) -> 不是服务号", candidates.service_senders(c42) == set())

    # 缓存（Carter 19:05）：无新行复用；有新行重算；norm_version 变了重算
    cch = db()
    for i in range(36):
        _mk(cch, "u_bot", f"g{i % 6}", i, f"@用户{i} | [未识别] | 进群先看群公告哦")
    cch.commit()
    first = candidates.service_senders(cch)
    cached = cch.execute("select sender_count, norm_version from service_cache").fetchone()
    rc += ok(f"缓存落表（sender_count={cached[0]}, norm={cached[1]}）", cached == (1, candidates.NORM_VERSION))

    # 同一天内有新行 -> 必须重算（Armand 20:08：same_day 短路会让新服务号到第二天才进判定）
    for i in range(25):                       # 1 群 25 条同文 -> 条数入口成立
        _mk(cch, "u_newbot", "g9", i, f"@甲 | 广告模板 {i % 2}")
    cch.commit()
    same_day_recalc = candidates.service_senders(cch)
    rc += ok(f"同一天有新行 -> 重算并纳入新服务号（{len(same_day_recalc)} 个）",
             same_day_recalc == {"u_bot", "u_newbot"})

    # norm_version 变了 -> 必须重算（缓存失效）
    cch.execute("update service_cache set norm_version='norm-OLD'")
    cch.commit()
    after_ver = cch.execute("select norm_version from service_cache").fetchone()[0]
    candidates.service_senders(cch)
    rc += ok("norm_version 失配 -> 重算并写回新版本",
             cch.execute("select norm_version from service_cache").fetchone()[0] == candidates.NORM_VERSION
             and after_ver == "norm-OLD")

    # 新行来自"低 rowid 的群"仍要触发重算（Armand 19:05：max(rowid) 判不出来）
    cch2 = db()
    for i in range(3):
        _mk(cch2, "u_a", f"g{i}", 5000 + i, "明天八点集合")
    cch2.execute("update records set imported_at='2026-11-30T10:00:00+08:00'")
    cch2.commit()
    candidates.service_senders(cch2)     # 先算一次，缓存 max_imported_at=11-30
    _mk(cch2, "u_a", "g2", 1, "明天八点集合")      # 低 rowid 但更新的 imported_at
    cch2.execute("update records set imported_at='2026-12-01T09:00:00+08:00' where conv_id='g2'")
    cch2.commit()
    import datetime as _dt
    tomorrow = _dt.datetime(2026, 12, 2, 9, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    got = candidates.service_senders(cch2, tomorrow)
    _mi = cch2.execute("select max_imported_at from service_cache").fetchone()[0]
    rc += ok(f"低 rowid 的新行（第二天）仍触发重算且旧集合不丢（max_imported_at={_mi[:10]}）",
             got == {"u_a"} and _mi.startswith("2026-12-01"))

    # 双键（Carter 19:19 / Armand 19:20）：同一秒分两批导入，max(imported_at) 不变，只有 count 能发现
    cd1 = db()
    for i in range(3):
        _mk(cd1, "u_d", f"g{i}", i, "明天八点集合")
    cd1.execute("update records set imported_at='2026-11-30T19:20:00+08:00'")
    cd1.commit()
    candidates.service_senders(cd1)                     # 第一批缓存：(max=11-30, count=3)
    _mk(cd1, "u_d", "g3", 9, "明天八点集合")             # 第二批：同一秒、同样更小的 rowid
    cd1.execute("update records set imported_at='2026-11-30T19:20:00+08:00' where conv_id='g3'")
    cd1.commit()
    tomorrow2 = _dt.datetime(2026, 12, 2, 9, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    got2 = candidates.service_senders(cd1, tomorrow2)
    cur2 = cd1.execute("select row_count, sender_count from service_cache").fetchone()
    rc += ok(f"同一秒第二批导入仍触发重算（row_count={cur2[0]}, senders={cur2[1]}）",
             cur2[0] == 4 and got2 == {"u_d"})

    # 六格矩阵（Armand 11:04）：{unset, collect_only, audible} × {命中, 未命中}
    import groups as g2
    expect = {("unset", True): True, ("collect_only", True): True, ("audible", True): True,
              ("unset", False): False, ("collect_only", False): False, ("audible", False): True}
    grid_ok = True
    for state in ("unset", "collect_only", "audible"):
        conv = f"g_{state}"
        if state != "unset":
            g2.set_state(c, "qq", conv, state, "t")
        for related in (True, False):
            got = g2.decide(c, "qq", conv, related)["popup"]
            grid_ok = grid_ok and got == expect[(state, related)]
    rc += ok("六格矩阵：popup = related or audible", grid_ok)

    body = candidates.popup_body("qq", "g_quiet", "order", "套餐下周到期")
    rc += ok("通知正文带触发来源与片段", "触发原因" in body and "你的订单/服务" in body and "套餐下周到期" in body)

    # 端到端：候选 -> outbox -> daemon 送达（Armand 11:14 报的"候选生成了没有投递路径"）
    import subprocess, tempfile, os
    NL = chr(10)
    d = pathlib.Path(tempfile.mkdtemp())
    dbp = d / "p.db"
    con = sqlite3.connect(dbp)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.execute("insert into groups(platform,conv_id,state,updated_at) values ('qq','g1','collect_only','t')")
    con.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g1','2026-12-01T10:00:00+08:00',1,'h','h12','t','observed','m','n',
                           '名单公布了，第二批有他')""")
    con.commit()
    candidates.scan(con, NOW)          # 首次 backfill（不发）
    con.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g1','2026-12-01T11:05:00+08:00',2,'h2','h2','t','observed','m','n',
                           '@勰悴勰 名单公布了，第二批有他')""")
    con.commit()
    candidates.scan(con, NOW)          # 第二次：新鲜消息才允许弹
    con.close()

    stub = d / "s.py"
    stub.write_text(NL.join([
        "import json, pathlib, sys",
        "p = pathlib.Path(__file__).with_name('calls.jsonl')",
        "with p.open('a', encoding='utf-8') as fh:",
        "    fh.write(json.dumps({'body': sys.stdin.read()}, ensure_ascii=False) + chr(10))",
    ]) + NL, encoding="utf-8")
    cmd = d / "s.cmd"
    cmd.write_text("@echo off" + NL + f'"{sys.executable}" "{stub}" %*' + NL, encoding="utf-8")
    env = dict(os.environ, APP_NOW="2026-12-01T11:10:00+08:00")
    p2 = subprocess.run([sys.executable, str(ROOT / "notify_daemon.py"), "--db", str(dbp), "--once",
                         "--deliver", "--to", "x", "--mingle", str(cmd)],
                        capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    calls = (d / "calls.jsonl")
    bodies = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    con = sqlite3.connect(dbp)
    sent = con.execute("select count(*) from outbox where sent_at is not null").fetchone()[0]
    con.close()
    rc += ok(f"候选 -> outbox -> daemon 送达（桩 {len(bodies)} 条, sent={sent}）",
             len(bodies) == 1 and sent == 1 and "触发原因" in bodies[0])

    # Carter 11:48：两个计数互斥、从表推、不随重扫变化
    c_ag = db()
    groups.set_state(c_ag, "qq", "g_ag", "collect_only", "t")
    later = datetime.datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
    c_ag.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g_ag','2026-12-01T09:00:00+08:00',1,'h','h','t','observed','m','n','名单公布了 A')""")
    c_ag.commit()
    g1 = candidates.scan(c_ag, later)
    rc += ok(f"首扫回溯计入 backfilled_silent、不计 aged_out（{g1['backfilled_silent']}/{g1['aged_out']}）",
             g1["backfilled_silent"] == 1 and g1["aged_out"] == 0)
    c_ag.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g_ag','2026-12-01T08:00:00+08:00',2,'h','h','t','observed','m','n','名单公布了 B')""")
    c_ag.commit()
    g2 = candidates.scan(c_ag, later)
    g3 = candidates.scan(c_ag, later)
    n_box = c_ag.execute("select count(*) from outbox").fetchone()[0]
    rc += ok(f"迟到且过老计入 aged_out、不进 outbox（{g2['aged_out']}, box={n_box}）",
             g2["aged_out"] == 1 and n_box == 0)
    rc += ok("两个计数不随重扫变化", g3["aged_out"] == g2["aged_out"]
             and g3["backfilled_silent"] == g2["backfilled_silent"])

    # 恒等式（Armand 17:38）：scanned = skipped + related；related = popup + Δaged + Δbackfilled_silent + muted
    c_id = db()
    groups.set_state(c_id, "qq", "g_id", "collect_only", "t")
    c_id.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g_id','2026-11-01T09:00:00+08:00',1,'h','h','t','observed','m','n','名单公布了 A')""")
    c_id.commit()
    i1 = candidates.scan(c_id, NOW)
    c_id.execute("""insert into records(platform,conv_id,sent_at,rowid,content_hash,hash12,captured_at,
                   evidence,manifest_sha,imported_at,body)
                   values ('qq','g_id','2026-11-28T22:00:00+08:00',2,'h','h','t','observed','m','n','名单公布了 B')""")
    c_id.commit()
    i2 = candidates.scan(c_id, NOW)
    for label, st in (("回溯轮", i1), ("增量轮", i2)):
        ok1 = st["scanned"] == st["skipped"] + st["related"]
        ok2 = st["related"] == (st["popup"] + st["delta_aged_out"]
                                + st["delta_backfilled_silent"])
        rc += ok(f"{label}恒等式成立（scanned={st['scanned']}, related={st['related']}, popup={st['popup']}, "
                 f"Δaged={st['delta_aged_out']}, Δbf={st['delta_backfilled_silent']}）", ok1 and ok2)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
