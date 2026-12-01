"""清单完整性（Carter 2026-12-02 00:51 裁定②）。

判据：
1. `freeze.collect()` 命中的每个文件都必须出现在 `FROZEN.sha256` —— 漏冻直接 FAIL 并列出缺失；
2. `FROZEN.sha256` 里登记的每个文件都必须仍存在 —— 删文件不同步清单也 FAIL；
3. 每条例外都必须能说出理由（`freeze.EXCLUDES` 的值非空）。

为什么需要它：今晚两次"改了文件但冻结哈希没变"，都是文件根本没进清单
（`docs/facts-schema-draft.sql`、4 个新测试）。**"哈希没变"只证明"已登记的文件没变"，不证明"没有新文件"。**
"""
import pathlib
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import freeze  # noqa: E402


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def listed() -> set[str]:
    out = set()
    for line in (ROOT / "FROZEN.sha256").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        out.add(line.split("*", 1)[1].strip())
    return out


def main() -> int:
    rc = 0
    have = set(freeze.collect())
    frozen = listed()

    # 两组差集必须分开输出（Armand 00:53）：处置不同，混在一起会让人查错方向
    not_registered = sorted(have - frozen)          # 文件在、没登记 -> 漏冻
    gone = sorted(f for f in frozen if not (ROOT / f).exists())   # 登记了、文件没了 -> 误删/改名
    rc += ok(f"not_registered 为空（{len(have)} 个命中文件；漏冻 {not_registered[:6]}"
             f"{'…' if len(not_registered) > 6 else ''}）", not not_registered)
    for m in not_registered:
        print(f"       not_registered: {m}")
    rc += ok(f"missing_on_disk 为空（不存在 {gone[:6]}）", not gone)
    for m in gone:
        print(f"       missing_on_disk: {m}")

    # 只把"文件存在但不在规则里"算多余；文件不在磁盘上的由 missing_on_disk 报，不复计（Armand 00:58）
    extra = sorted(f for f in (frozen - have) if (ROOT / f).exists())
    rc += ok(f"清单里没有规则外的多余条目（多余 {extra[:6]}）", not extra)

    offenders = sorted(set(not_registered) | set(gone) | set(extra))
    print(f"unique_offenders={len(offenders)}" + (f" {offenders[:6]}" if offenders else ""))

    no_reason = [k for k, v in freeze.EXCLUDES.items() if not (v or "").strip()]
    rc += ok(f"每条例外都有理由（无理由 {no_reason}）", not no_reason)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
