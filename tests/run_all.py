"""跑全部用例并**分别计数 pass/fail/skip**（Carter 2026-12-02 04:21）。

为什么不用 `for f in tests/*.py` + `grep "FAILS 0"`：
- grep 判文本，会把"skip 但退出 0"的用例当成红（今晚真实发生过）；
- 只报"全绿/不全绿"，看不出"跳了几条"。

判据：
  退出码 0 且输出了 `SKIPPED n` -> skip（n 累加）
  退出码 0 其它                -> pass
  退出码非 0                   -> fail，并打印该用例最后三行
末尾打印 `SUMMARY pass=P fail=F skip=S`，fail>0 时退出 1。
"""
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent


def main() -> int:
    files = sorted(p for p in ROOT.glob("*.py") if p.name != "run_all.py")
    passed = failed = skipped = 0
    failures = []
    for f in files:
        r = subprocess.run([sys.executable, str(f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        m = re.search(r"^SKIPPED (\d+)", out, re.M)
        if r.returncode != 0:
            failed += 1
            failures.append((f.name, out.strip().splitlines()[-3:]))
        elif m:
            skipped += int(m.group(1))
        else:
            passed += 1
    for name, tail in failures:
        print(f"FAILED {name}")
        for line in tail:
            print("    " + line[:160])
    print(f"SUMMARY pass={passed} fail={failed} skip={skipped} total={len(files)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
