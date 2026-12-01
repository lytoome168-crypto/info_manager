"""serve 只绑 loopback、打印地址来自 getsockname、只读、四屏可访问。"""
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING
import time
import urllib.request

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    env = dict(os.environ, APP_NOW="2026-12-01T09:00:00+08:00")
    db = str(ROOT / ".sandbox" / "profile.db")
    if not pathlib.Path(db).exists():
        print("skip: 需要先 bootstrap 生成 .sandbox/profile.db")
        print("SKIPPED 1（无沙箱库）")
        print("FAILS 0")
        return 0

    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "serve", "--db", db, "--port", "0", "--print-token"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env=env)
    try:
        line = ""
        for _ in range(20):                       # 跳过可能的告警行，只找 bind 行
            line = proc.stdout.readline().strip()
            if "serve bind=" in line:
                break
        m = re.match(r"serve bind=(\S+):(\d+) ", line)
        rc += ok(f"启动打印 bind 地址（{line}）", bool(m))
        host, port = m.group(1), int(m.group(2))
        token = re.search(r"token=(\S+)", line).group(1)
        rc += ok("绑定地址是 127.0.0.1", host == "127.0.0.1")
        rc += ok("不是 0.0.0.0 / ::", host not in ("0.0.0.0", "::", ""))

        # 实际能连上的地址必须与打印一致
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            rc += ok("打印地址与实际监听一致（127.0.0.1 可连）", True)

        for path in ("/", "/today", "/important", "/facets", "/settings", "/api/today"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                body = r.read()
            rc += ok(f"GET {path} 200", r.status == 200 and len(body) > 0)

        # 写端点默认要求 token：无 token 一律 401（不再有"裸 POST 405"那条）
        req = urllib.request.Request(f"http://127.0.0.1:{port}/today", data=b"x", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            rc += ok("无 token 的 POST 必须 401", False)
        except urllib.error.HTTPError as e:
            rc += ok(f"无 token 的 POST 必须 401（{e.code}）", e.code == 401)

        # 写端点必须带 token
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/task",
                                     data=b'{"title":"x","idempotency_key":"k1"}', method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=5)
            rc += ok("无 token 的 POST 必须 401", False)
        except urllib.error.HTTPError as e:
            rc += ok(f"无 token 的 POST 必须 401（{e.code}）", e.code == 401)

        # 绑定常量必须字面是 loopback（不再 grep 全文：注释里出现"不要用通配地址"是正当的）
        src = (ROOT / "serve.py").read_text(encoding="utf-8")
        bind_line = [l for l in src.splitlines() if l.startswith("BIND_HOST")][0]
        rc += ok(f"BIND_HOST 字面是 loopback（{bind_line.strip()}）", bind_line.strip().startswith('BIND_HOST = "127.0.0.1"'))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print("FAILS", rc)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
