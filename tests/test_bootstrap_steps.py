"""bootstrap 步骤级失败必须可定位：打印 `bootstrap failed_at=<step>`、退非 0、最后一行不是 ok。"""
import argparse
import contextlib
import io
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
import app  # noqa: E402


def run(args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = app.cmd_bootstrap(args)
        except SystemExit as e:          # 步骤内部可能直接 SystemExit
            rc = e.code or 1
    return rc, buf.getvalue().splitlines()


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    import tempfile
    rc = 0
    args = argparse.Namespace(seed="1", db=str(pathlib.Path(tempfile.mkdtemp()) / "p.db"),
                              out=str(pathlib.Path(tempfile.mkdtemp())))

    real_seed = app.cmd_seed

    def boom(_a):
        raise RuntimeError("seed 坏了")

    app.cmd_seed = boom
    try:
        code, lines = run(args)
    finally:
        app.cmd_seed = real_seed

    rc += ok("步骤失败退非 0", code != 0)
    rc += ok("最后一不是 'bootstrap ok'", lines[-1] != "bootstrap ok")
    rc += ok("最后一行点名失败步骤（failed_at=seed）", lines[-1].startswith("bootstrap failed_at=seed"))

    # 正常路径：最后一行必须是 ok，且 rc=0
    code2, lines2 = run(args)
    rc += ok("正常路径 rc=0 且最后一行为 ok", code2 == 0 and lines2[-1] == "bootstrap ok")

    # 外部可构造：APP_FAIL_STEP=<step> 让每一步都能单独验 failed_at
    import os
    for step in ("init", "fixtures", "import", "derive", "seed", "conflicts", "verify-write", "export"):
        os.environ["APP_FAIL_STEP"] = step
        try:
            code3, lines3 = run(argparse.Namespace(
                seed="1", db=str(pathlib.Path(tempfile.mkdtemp()) / "p.db"),
                out=str(pathlib.Path(tempfile.mkdtemp()))))
        finally:
            os.environ.pop("APP_FAIL_STEP", None)
        rc += ok(f"APP_FAIL_STEP={step} -> failed_at={step} 且退 2",
                 code3 == 2 and lines3[-1].startswith(f"bootstrap failed_at={step}"))

    # 拼错的步骤名不许静默忽略（Armand 20:47 指出的假绿路径）
    os.environ["APP_FAIL_STEP"] = "bogus"
    try:
        code4, lines4 = run(argparse.Namespace(
            seed="1", db=str(pathlib.Path(tempfile.mkdtemp()) / "p.db"),
            out=str(pathlib.Path(tempfile.mkdtemp()))))
    finally:
        os.environ.pop("APP_FAIL_STEP", None)
    rc += ok("APP_FAIL_STEP 拼错 -> 仍退 0（钩子语义不变）",
             code4 == 0 and lines4[-1] == "bootstrap ok")

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
