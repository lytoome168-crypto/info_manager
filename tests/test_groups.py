"""群配置三态 + 候选集与弹窗分离（R1/R2）。"""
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
import groups  # noqa: E402


def db():
    c = sqlite3.connect(":memory:")
    c.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return c


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    c = db()

    # 新群：未设置，但"未设置"≠"显式只收集"
    rc += ok("新群 state=unset（不是 collect_only）", groups.state_of(c, "qq", "g1") == "unset")
    d = groups.decide(c, "qq", "g1", related=False)
    rc += ok("新群：仍收集、不弹", d["collect"] is True and d["popup"] is False)

    # R2：相关度高的公告进候选集，即使群是安静的
    groups.set_state(c, "qq", "g1", "collect_only", "2026-12-01T11:00:00+08:00")
    d = groups.decide(c, "qq", "g1", related=True)
    # R2′：相关性高于静默 —— 相关时无视群设置直接弹
    rc += ok("只收集 + 相关 -> 进候选且**弹**（R2′ 相关性高于静默）",
             d["candidate"] is True and d["popup"] is True and d["collect"] is True)

    # audible 才可能弹
    groups.set_state(c, "qq", "g2", "audible", "2026-12-01T11:00:00+08:00")
    rc += ok("可出声 + 相关 -> 弹", groups.decide(c, "qq", "g2", related=True)["popup"] is True)
    d_aud = groups.decide(c, "qq", "g2", related=False)
    rc += ok("可出声 + 不相关 -> 仍弹（群里开了声）、但不进候选集",
             d_aud["popup"] is True and d_aud["candidate"] is False)

    # C18-5：公告类（与他直接相关）必须进候选，即使群只收集
    groups.set_state(c, "qq", "g_ann", "collect_only", "2026-12-01T11:05:00+08:00")
    d_ann = groups.decide(c, "qq", "g_ann", related=True)
    rc += ok("公告类样本 + collect -> 进候选且弹（R2′）",
             d_ann["candidate"] is True and d_ann["popup"] is True)

    # 跨群不继承
    rc += ok("另一个群仍是 unset（跨群不继承）", groups.state_of(c, "qq", "g3") == "unset")

    # 状态值非法必须拒
    try:
        groups.set_state(c, "qq", "g1", "silent", "t")
        rc += ok("非法状态被拒", False)
    except ValueError:
        rc += ok("非法状态被拒", True)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
