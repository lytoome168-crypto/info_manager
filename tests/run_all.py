r"""跑全部用例并**分别计数 pass/fail/skip**（Carter 2026-12-02 04:21）。

为什么不用 `for f in tests/*.py` + `grep "FAILS 0"`：
- grep 判文本，会把"skip 但退出 0"的用例当成红（今晚真实发生过）；
- 只报"全绿/不全绿"，看不出"跳了几条"。

判据（严格版，Armand 2026-12-02 04:38 的负控②要求文档与实现一致）：
  非 0 退出码                          -> fail
  或 输出里有行首 `FAILS n` 且 n > 0     -> fail（**即使退出码是 0**——"打印失败却退 0"是测试自身的 bug）
  退出码 0 且有行首 `SKIPPED n`         -> skip（n 累加）
  退出码 0 且有行首 `FAILS 0`           -> pass
  退出码 0 但**两者都没有**             -> fail（没有结尾声明，就等于"结果不可判"；
                                         否则"打印失败却退 0"会被漏掉——Armand 04:49）
只认行首 `^FAILS (\d+)$` 与 `^SKIPPED (\d+)`：`WARN ... FAIL ...` 这类正文不得被当成判定。
末尾打印 `SUMMARY pass=P fail=F skip=S`，fail>0 时退出 1。
"""
import os
import pathlib
import re
import subprocess
import sys

# 中文 Windows 的默认控制台编码是 gbk：不设 PYTHONIOENCODING 时，
# 打印中文输出会 UnicodeEncodeError 崩掉（Carter 2026-12-02 05:24 在干净 clone 上撞到）。
# 入口自己把 stdout/stderr 切成 utf-8 + errors=replace——**不要求使用者先设环境变量**。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):     # 非 tty / 老版本 python
        pass

ROOT = pathlib.Path(__file__).parent


def main() -> int:
    files = sorted(p for p in ROOT.glob("*.py") if p.name != "run_all.py")
    passed = failed = skipped = 0
    failures = []
    # 子进程也强制 UTF-8：中文 Windows 默认 cp936，用例里 print 中文/符号会 UnicodeEncodeError。
    # 这一步在**代码里**做，不是让使用者去设环境变量（Carter 2026-12-02 05:24）。
    child_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for f in files:
        r = subprocess.run([sys.executable, str(f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=child_env)
        out = (r.stdout or "") + (r.stderr or "")
        m_skip = re.search(r"^SKIPPED (\d+)", out, re.M)
        m_fail = re.search(r"^FAILS (\d+)", out, re.M)
        fail_n = int(m_fail.group(1)) if m_fail else 0
        if r.returncode != 0 or fail_n > 0:
            failed += 1
            # 编码失败与断言失败分开标（Armand 2026-12-02 05:51）：
            # 新增用例忘了 reconfigure 时，GBK 控制台下它自己会崩，现象是"这一条红、其余绿"，
            # 看起来像这条用例坏了——标成 ENCODING 能省下一次误查。
            kind = "ENCODING" if "UnicodeEncodeError" in out else "ASSERT"
            failures.append((f"{f.name}", out.strip().splitlines()[-3:], kind))
        elif m_skip:
            skipped += int(m_skip.group(1))
        elif m_fail:
            passed += 1
        else:
            failed += 1
            failures.append((f.name, ["缺少结尾声明（FAILS n / SKIPPED n）——结果不可判"], "ASSERT"))
    for name, tail, kind in failures:
        print(f"FAILED[{kind}] {name}")
        for line in tail:
            print("    " + line[:160])
    print(f"SUMMARY pass={passed} fail={failed} skip={skipped} total={len(files)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
