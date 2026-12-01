"""生成 FROZEN.sha256 并自检两次（Armand 17:06 的窗口问题 + 17:08 的 CRLF 问题）。

冻结必须是最后一步写：原子替换 + 连续两次自检 + LF 换行（Git Bash 的 sha256sum 不剥 \r）。

用法:
  python freeze.py              # 生成并自检
  python freeze.py --check-only # 只自检，不写
退出 0 = 冻结稳定且 bash 可直接 `sha256sum -c`
"""
import hashlib
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).parent

# 清单**不手抄**（Carter 2026-12-02 00:51）：按规则收集，手写白名单只用于"排除"，且每条给理由。
# 背景：今晚两次"改了文件但冻结哈希没变"，都是因为文件根本没进清单（docs 草案、4 个新测试）。
INCLUDE_GLOBS = [
    "*.py",              # 顶层脚本
    "schema.sql",
    "tests/*.py",        # 全部测试，不许漏
    "docs/*.md",
    "docs/*.sql",
    # models/*.ref 不进清单：models/ 被 .gitignore 忽略，clone 后不存在，会把每条分支都判成 missing
]
# 排除项：每条必须能说出"为什么不冻"
EXCLUDES = {
    "__pycache__": "编译缓存，非源码",
    ".sandbox": "测试沙箱产物，可重建",
    ".sandbox2": "测试沙箱产物，可重建",
    ".cand": "候选抽样临时库",
    ".shape": "临时形状探针",
    ".stub": "测试桩目录",
    ".wf": "工作流临时目录",
    ".live": "真实库副本/沙箱，含真实数据，禁止进冻结核",
    "data": "运行时数据目录（库文件），非源码",
}


def collect() -> list[str]:
    """按规则收集；(路径, 是否命中排除) 只用于可读性，返回排序后的相对路径。"""
    picked: set[str] = set()
    for pat in INCLUDE_GLOBS:
        for p in ROOT.glob(pat):
            if not p.is_file():
                continue
            rel = p.relative_to(ROOT).as_posix()
            if any(part in EXCLUDES for part in rel.split("/")):
                continue
            picked.add(rel)
    return sorted(picked)


FILES = collect()

FREEZE = ROOT / "FROZEN.sha256"


def write() -> None:
    lines = []
    for name in FILES:
        path = ROOT / name
        if not path.exists():
            raise SystemExit(f"missing {name}")
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()} *{name}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")   # 只写 LF
    tmp = FREEZE.with_suffix(".tmp")
    tmp.write_bytes(payload)
    tmp.replace(FREEZE)                                    # 原子替换


def check() -> list[str]:
    bad = []
    for line in FREEZE.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition(" *")
        path = ROOT / name
        if not path.exists():
            bad.append(f"{name}(missing)")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            bad.append(name)
    return bad


if __name__ == "__main__":
    if "--check-only" not in sys.argv:
        write()
    if b"\r" in FREEZE.read_bytes():
        print("FAIL FROZEN 含 CRLF：Git Bash 的 sha256sum -c 会全红")
        sys.exit(2)
    for i in (1, 2):
        bad = check()
        print(f"check {i}: " + ("OK" if not bad else "FAILED " + ",".join(bad)))
        if bad:
            sys.exit(1)
        time.sleep(0.2)
    # 报快照时带上"是哪一份 OK"，两边才能对齐（Carter 17:12 的格式）
    print(f"FROZEN sha256 {hashlib.sha256(FREEZE.read_bytes()).hexdigest()}")
    print("FROZEN stable (LF)")
