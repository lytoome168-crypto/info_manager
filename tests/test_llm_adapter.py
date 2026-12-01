"""模型 adapter 骨架：没有权重时必须显式失败，不许静默回退（否则是假绿）。"""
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
from llm_adapter import LocalModel, ModelUnavailable  # noqa: E402


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    m = LocalModel(path=ROOT / "models" / "not-there.gguf")
    rc += ok("默认不启用、权重缺失时 available=False", m.available() is False)
    try:
        m.generate("x")
        rc += ok("未启用时 generate 必须抛 ModelUnavailable", False)
    except ModelUnavailable:
        rc += ok("未启用时 generate 必须抛 ModelUnavailable", True)

    m.enabled = True
    try:
        m.generate("x")
        rc += ok("启用但权重缺失 -> 仍必须抛（不静默返回空）", False)
    except ModelUnavailable as e:
        rc += ok("启用但权重缺失 -> 仍必须抛（不静默返回空）", "weights not found" in str(e))

    info = m.check()
    rc += ok("check() 报告状态而不抛异常", info["exists"] is False and info["size"] == 0)

    # 权重存在但没配 expected_sha -> 必须拒跑（否则"校验过"是假的）
    tmp = ROOT / "models"
    tmp.mkdir(exist_ok=True)
    fake = tmp / "fake.gguf"
    fake.write_bytes(b"x" * 32)
    try:
        m2 = LocalModel(path=fake, expected_sha=None, enabled=True)
        rc += ok("check() 对未配 sha 的权重给出 sha_required_missing=True",
                 m2.check()["sha_required_missing"] is True and m2.check()["sha_ok"] is None)
        try:
            m2.generate("x")
            rc += ok("权重在但没有 expected_sha -> 必须拒跑", False)
        except ModelUnavailable as e:
            rc += ok("权重在但没有 expected_sha -> 必须拒跑", "expected_sha not configured" in str(e))
        good = LocalModel(path=fake, expected_sha="0" * 64, enabled=True)
        try:
            good.generate("x")
            rc += ok("sha 不符 -> 必须抛 mismatch", False)
        except ModelUnavailable as e:
            rc += ok("sha 不符 -> 必须抛 mismatch", "sha256 mismatch" in str(e))
    finally:
        fake.unlink(missing_ok=True)

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
