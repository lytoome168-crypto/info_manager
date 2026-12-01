"""变异测试：证明"篡改被抓到"不是空转，并且**红必须是"测试自己判红"**（Carter 2026-12-01 23:51）。

三态判定（`killed` / `survived` / `invalid_mutant`）：
- `invalid_mutant`：树跑不起来（stderr 有 Traceback/SyntaxError/ImportError）、超时、
  或根本没跑到目标用例（stdout 里没有 `FAIL <目标用例>` 这一行）。
  **它既不是抓到也不是没抓到，它什么都不是**——两种混沌必须分开记。
- `killed`：stdout 有 `FAIL <目标用例>`，stderr 干净，退出码等于测试自己的失败码（1）。
- `survived`：`FAILS 0` 且退出码 0 —— 说明"篡改没被抓到"。

每条变异必须同时给出：
1. `mutated=true`（篡改前后 sha256 不同）；
2. 未篡改副本上目标用例是绿的（否则红不是变异造成的）；
3. 分类结果等于预期（`killed` 或 `invalid_mutant`）。
"""
from __future__ import annotations

import hashlib
import pathlib
import shutil
import subprocess
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
import tempfile

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

IGNORE = shutil.ignore_patterns(".sandbox*", ".git", "__pycache__", "*.db", "*.lock", "models", ".live*")

# (名称, 文件, 原文, 替换文, 目标用例, 预期分类, 本应改变的可观测值)
# 判 survived 时必须能写出最后一项；写不出来的只能是 neutralised / invalid_mutant（Carter 00:05）
MUTATIONS = [
    ("replay_created_false_to_true", "serve.py",
     'dict(first, created=False, replayed=True, created_at=prev["at"])',
     'dict(first, created=True, replayed=True, created_at=prev["at"])',
     "replay", "killed", "重放响应里的 created 字段"),
    ("same_state_200_to_422", "serve.py",
     'return 200, {"ok": True, "noop": True, "changed": False,',
     'return 422, {"ok": True, "noop": True, "changed": False,',
     "status_same_noop", "killed", "同态转换的 HTTP 状态码"),
    # 第三态探针（Armand 23:47 的枪）：语法错误 -> 必须判 invalid_mutant，不许算 killed
    ("syntax_error_probe", "serve.py",
     "def handle_write(path: str, body: dict)",
     "def handle_write(path: str, body: dict))",
     "create_ok", "invalid_mutant", "树根本跑不起来（无行为可言）"),
    # 第四态探针（Armand 00:04 的枪）：改端口号被"读启动行真实端口"这个设计中和
    ("port_plus_one_neutralised", "serve.py",
     "server = ThreadingHTTPServer((BIND_HOST, port), Handler)",
     "server = ThreadingHTTPServer((BIND_HOST, port + 1), Handler)",
     "create_ok", "neutralised", "无：用例从启动行读真实端口，端口号不进入任何断言"),
]

CRASH_MARKERS = ("Traceback", "SyntaxError", "ImportError", "ModuleNotFoundError")


def _sha(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _classify(case: str, run: subprocess.CompletedProcess, observable: str) -> tuple[str, str]:
    out = run.stdout or ""
    err = run.stderr or ""
    if any(m in err for m in CRASH_MARKERS):
        return "invalid_mutant", "stderr 有崩溃标记"
    if f"FAIL {case}" in out:
        if run.returncode == 1:
            return "killed", "指名 FAIL + 退出码 1"
        return "invalid_mutant", f"指名 FAIL 但退出码 {run.returncode}"
    if "FAILS 0" in out and run.returncode == 0:
        if not observable or observable.startswith("无"):
            # 写不出"本应改变哪个可观测值" -> 只能是 neutralised，不许记 survived
            return "neutralised", "变异被设计中和（无可观测差异可断言）"
        return "survived", f"未抓到，本应改变：{observable}"
    return "invalid_mutant", f"没跑到目标用例（rc={run.returncode}, 无 'FAIL {case}'）"


def main() -> int:
    rc = 0
    for name, rel, old, new, case, expect, observable in MUTATIONS:
        work = pathlib.Path(tempfile.mkdtemp()) / "tree"
        shutil.copytree(ROOT, work, ignore=IGNORE)
        base = work.parent / "baseline"
        shutil.copytree(ROOT, base, ignore=IGNORE)

        target = work / rel
        before = _sha(target)
        text = target.read_text(encoding="utf-8")
        if old not in text:
            print(f"FAIL {name}: 变异锚点没找到（{old[:40]}）")
            rc += 1
            continue
        target.write_text(text.replace(old, new, 1), encoding="utf-8")
        after = _sha(target)
        mutated = before != after

        def run_case(tree: pathlib.Path) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(tree / "tests" / "test_write_order.py"),
                                   "--cases", case], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=180)

        base_run = run_case(base)
        base_ok = "FAILS 0" in (base_run.stdout or "") and base_run.returncode == 0
        mut_run = run_case(work)
        verdict, why = _classify(case, mut_run, observable)

        print(f"{name}:")
        print(f"  mutated={str(mutated).lower()} before={before[:12]} after={after[:12]}")
        print(f"  未篡改副本 {case} -> {'绿' if base_ok else '红'}")
        print(f"  篡改后分类 = {verdict}（{why}）  预期 = {expect}")
        good = mutated and base_ok and verdict == expect
        print(("ok   " if good else "FAIL ") + f"{name} 的三条证据齐全且分类正确")
        rc += 0 if good else 1

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
