"""事实卡：唯一时间入口 + 闰日/格式漂移 + 过期提示 + 用卡留痕（owner 2026-12-02 01:41 第 2 条）。"""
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

import facts  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return c


def main():
    rc = 0

    # 1) now_iso 唯一入口：永远带 +08:00；朴素时间按 +08 解释
    naive = datetime.datetime(2026, 12, 2, 8, 0)
    rc += ok(f"now_iso(朴素) -> {facts.now_iso(naive)}", facts.now_iso(naive) == "2026-12-02T08:00:00+08:00")
    utc = datetime.datetime(2026, 12, 2, 0, 0, tzinfo=datetime.timezone.utc)
    rc += ok(f"now_iso(UTC) 归一到 +08（{facts.now_iso(utc)}）",
             facts.now_iso(utc) == "2026-12-02T08:00:00+08:00")

    # 2) 两条判据 + 只认 +08:00：闰日与日不存在必须拒（Armand 2026-12-02 00:43/00:39）
    good = ["2026-12-02T08:00:00+08:00", "2026-12-02T08:00:00+08:00"]
    for v in good:
        try:
            facts.check_iso(v); okv = True
        except facts.BadTime:
            okv = False
        rc += ok(f"接受 {v}", okv)
    bad = {
        "2026-02-29T08:00:00+08:00": "非闰年 2/29（2026 不是闰年）",
        "2026-02-30T08:00:00+08:00": "2/30",
        "2026-04-31T08:00:00+08:00": "4/31",
        "2026-12-02T25:00:00+08:00": "小时 25",
        "2026-12-02T08:00:00Z": "Z 会漂移成 +00:00",
        "2026-12-02T08:00:00+00:00": "非 +08:00 偏移",
        "2026/12/02 08:00": "非 ISO 形态",
    }
    for v, why in bad.items():
        try:
            facts.check_iso(v); rejected = False
        except facts.BadTime:
            rejected = True
        rc += ok(f"拒绝 {v}（{why}）", rejected)
    # 2028 是闰年，2/29 必须接受 —— 证明不是"一律拒 2/29"
    rc += ok("接受 2028-02-29（闰年）",
             facts.check_iso("2028-02-29T08:00:00+08:00") == "2028-02-29T08:00:00+08:00")

    # 3) 写卡走唯一入口：坏时间不落库
    c = db()
    fid = facts.add(c, subject="owner", kind="policy", text="今年高考政策 X",
                    source_kind="owner_authored", confidence=0.9,
                    valid_until="2027-06-30T23:59:59+08:00")
    n = c.execute("select count(*) from facts").fetchone()[0]
    rc += ok(f"写卡成功（{fid[:14]}…，facts={n}）", n == 1 and fid.startswith("fact:"))
    try:
        facts.add(c, subject="owner", kind="policy", text="坏的", source_kind="owner_authored",
                  valid_until="2026-02-30T00:00:00+08:00")
        raised = False
    except facts.BadTime:
        raised = True
    rc += ok("坏 valid_until 直接拒绝、不写库（2/30）", raised and
             c.execute("select count(*) from facts").fetchone()[0] == 1)

    # 4) 幂等：同 subject+kind+text -> 同一个 fact_id，不新增行
    facts.add(c, subject="owner", kind="policy", text="今年高考政策 X", source_kind="owner_authored",
              confidence=0.95)
    n2 = c.execute("select count(*) from facts").fetchone()[0]
    rc += ok(f"同一事实重复写入不新增行（{n2}）", n2 == 1)

    # 5) 过期判定：valid_until 之前不 stale，之后 stale
    f = dict(c.execute("select * from facts").fetchone())
    before = datetime.datetime(2027, 6, 1, 0, 0, tzinfo=TZ)
    after = datetime.datetime(2027, 7, 1, 0, 0, tzinfo=TZ)
    rc += ok("valid_until 之前不算过期", facts.is_stale(f, before) is False)
    rc += ok("valid_until 之后算过期（到期日当天也算）", facts.is_stale(f, after) is True)

    # 6) recall 默认过滤过期；include_stale 才给
    got = facts.recall(c, "owner", now=after)
    got_all = facts.recall(c, "owner", now=after, include_stale=True)
    rc += ok(f"recall 默认不给过期（{len(got)} 条）、include_stale 才给（{len(got_all)} 条）",
             len(got) == 0 and len(got_all) == 1)

    # 7) 用卡留痕：was_stale 记录当时是否已过期
    facts.record_use(c, fid, "classify", "高考政策", now=before)
    facts.record_use(c, fid, "classify", "高考政策", now=after)
    rows = c.execute("select was_stale from fact_uses order by id").fetchall()
    rc += ok(f"用卡留痕 was_stale = {[r[0] for r in rows]}（过期后那次记 1）",
             [r[0] for r in rows] == [0, 1])

    # 8) status 受限：写不走 add() 的 status 时，CHECK 仍然挡非法值
    try:
        c.execute("update facts set status='deleted'")
        blocked = False
    except sqlite3.IntegrityError:
        blocked = True
    rc += ok("status 白名单生效（deleted 被拒）", blocked)

    # 9) 公共函数不要求调用方先设 row_factory（Armand 2026-12-02 02:39）
    plain = sqlite3.connect(":memory:")            # 故意不设 row_factory
    plain.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    pid = facts.add(plain, subject="owner", kind="identity", text="杭电学生",
                    source_kind="owner_authored")
    try:
        got_plain = facts.recall(plain, "owner")
        facts.record_use(plain, pid, "classify")
        plain_ok = len(got_plain) == 1
    except Exception as exc:                       # noqa: BLE001
        got_plain, plain_ok = repr(exc), False
    rc += ok(f"普通连接（未设 row_factory）也能 recall（{got_plain}）", plain_ok)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
