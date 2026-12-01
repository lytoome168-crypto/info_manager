"""仓库自证：全新 clone 上必须能从它自己的清单校验通过（Carter 2026-12-02 03:05）。

为什么需要它：本地绿说明不了任何事——`FROZEN.sha256` 可能与提交进仓库的内容不一致
（工作树 CRLF、清单含未提交文件、生成时用了磁盘全量）。今晚这三种都出现过。

修正（Armand 2026-12-02 03:39 复现）：原版两个缺陷让它在"自证场景"里失效：
1. 硬编码 BRANCHES=["feat/ics-export"] —— 在别的分支上跑，验的是别人的分支；
2. 内层 clone 只带作者本地 refs/heads；别人的新 clone 里分支在 refs/remotes/origin/*，
   于是 checkout 必然失败（8 条里 7 条红）。
现在：默认验**当前分支**；目标 ref 依次尝试 origin/<br>、<br>、origin/HEAD、HEAD，并打印实际用的那个。
"""
import pathlib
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
CRLF = (chr(13) + chr(10)).encode()


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def current_branch(path: pathlib.Path) -> str:
    r = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=path)
    return (r.stdout or "").strip() or "HEAD"


def resolve_ref(dest: pathlib.Path, branch: str):
    """新 clone 里分支通常只在 origin/* 下；逐个试，返回可用的 ref。"""
    for cand in (f"origin/{branch}", branch, "origin/HEAD", "HEAD"):
        if _git("rev-parse", "--verify", "--quiet", cand, cwd=dest).returncode == 0:
            return cand
    return None


def main(argv=None):
    branches = (argv or sys.argv[1:]) or [current_branch(ROOT)]
    rc = 0
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        dest = tmp / "clone"
        # 默认配置 clone：不传 -c core.autocrlf=false（审查者走的就是这条路）
        subprocess.run(["git", "clone", "-q", str(ROOT), str(dest)], check=True,
                       capture_output=True, text=True)
        autocrlf = _git("config", "--get", "core.autocrlf", cwd=dest).stdout.strip()
        rc += ok(f"clone 用的是默认配置（autocrlf={autocrlf or '未设'}）", True)

        attr = dest / ".gitattributes"
        rc += ok(".gitattributes 存在（* -text）",
                 attr.exists() and "-text" in attr.read_text(encoding="utf-8"))

        for br in branches:
            ref = resolve_ref(dest, br)
            if ref is None:
                rc += ok(f"{br}: 内层 clone 里找不到可用 ref", False)
                continue
            co = _git("checkout", "-q", "-f", ref, cwd=dest)
            if co.returncode != 0:
                rc += ok(f"{br}: checkout {ref} 失败（{co.stderr.strip()[:80]}）", False)
                continue
            rc += ok(f"{br}: 内层 clone 用 {ref} 检出", True)

            out = subprocess.run([sys.executable, "freeze.py", "--check-only"], cwd=dest,
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace")
            good = "check 1: OK" in out.stdout and "check 2: OK" in out.stdout
            rc += ok(f"{br}: clone 后 check 1/2 OK", good)
            if not good:
                print("       " + (out.stdout or out.stderr).strip().splitlines()[0][:160])
            rc += ok(f"{br}: 清单本身不含 CRLF", CRLF not in (dest / "FROZEN.sha256").read_bytes())

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
