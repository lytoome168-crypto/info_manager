"""仓库自证：全新 clone 上必须能从它自己的清单校验通过（Carter 2026-12-02 03:05）。

为什么需要它：本地绿说明不了任何事——`FROZEN.sha256` 可能与**提交进仓库的内容**不一致
（工作树 CRLF、清单含未提交文件、生成时用了磁盘全量）。今晚这三种都出现过。

判据（用默认 git 配置，模拟"别人按 README 走"）：
1. `git clone <本仓库>` 到临时目录（**不传 `-c core.autocrlf=false`**）
2. 逐条 checkout 指定分支
3. `python freeze.py --check-only` 必须 `check 1: OK` 且 `check 2: OK`
4. 该 clone 的 `FROZEN.sha256` 不含 CRLF
"""
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).parent.parent
BRANCHES = ["feat/ics-export"]        # 传参可加别的分支；默认只验当前主干分支


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def clone(tmp: pathlib.Path) -> pathlib.Path:
    dest = tmp / "clone"
    subprocess.run(["git", "clone", "-q", str(ROOT), str(dest)], check=True,
                   capture_output=True, text=True)
    return dest


def main(argv=None):
    branches = (argv or sys.argv[1:]) or BRANCHES
    rc = 0
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        dest = clone(tmp)
        autocrlf = subprocess.run(["git", "-C", str(dest), "config", "--get", "core.autocrlf"],
                                  capture_output=True, text=True).stdout.strip()
        rc += ok(f"clone 用的是默认配置（autocrlf={autocrlf or '未设'}）", True)

        has_attr = (dest / ".gitattributes").exists()
        rc += ok(".gitattributes 存在（* -text）", has_attr and
                 "-text" in (dest / ".gitattributes").read_text(encoding="utf-8"))

        for br in branches:
            r = subprocess.run(["git", "-C", str(dest), "checkout", "-q", "-f", f"origin/{br}"],
                               capture_output=True, text=True)
            if r.returncode != 0:
                rc += ok(f"{br}: checkout 失败", False)
                continue
            out = subprocess.run([sys.executable, "freeze.py", "--check-only"], cwd=dest,
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace")
            good = "check 1: OK" in out.stdout and "check 2: OK" in out.stdout
            rc += ok(f"{br}: clone 后 check 1/2 OK", good)
            if not good:
                print("       " + (out.stdout or out.stderr).strip().splitlines()[0][:160])
            frozen = (dest / "FROZEN.sha256").read_bytes()
            rc += ok(f"{br}: 清单本身不含 CRLF（{frozen.count(b(chr(13)).decode() if False else b'')}）",
                     b"\r\n" not in frozen)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
