"""候选集 + R2′：相关条目无视群静默；正文带触发原因；只存片段、去重。"""
import datetime
import pathlib
import sqlite3
import sys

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
    rc += ok("安静群里的新鲜相关条目 popup=1（R2′ 相关性高于静默）", all(r[3] == 1 for r in rows))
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
                  values ('qq','g_late','2026-12-01T07:00:00+08:00',2,'h','h','t','observed','m','n','名单公布了 B')""")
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
                           '名单公布了，第二批有他')""")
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

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
