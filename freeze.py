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
FILES = [
    "schema.sql",
    "preflight.py",
    "importer.py",
    "derive_apply.py",
    "verify_cites.py",
    "notify.py",
    "notify_daemon.py",
    "heartbeat_check.py",
    "serve.py",
    "llm_adapter.py",
    "groups.py",
    "candidates.py",
    "freeze.py",
    "intent_norm.py",
    "tests/schema_negative.py",
    "tests/test_importer_c4.py",
    "tests/test_c10.py",
    "tests/test_verify_cites.py",
    "tests/test_c17_scope.py",
    "tests/test_watermarks_shape.py",
    "tests/test_import_transaction.py",
    "tests/test_bootstrap_steps.py",
    "tests/test_notify_c9.py",
    "tests/test_notify_daemon.py",
    "tests/test_c5_delta.py",
    "tests/test_serve_loopback.py",
    "tests/test_serve_write.py",
    "tests/test_llm_adapter.py",
    "tests/test_model_manifest.py",
    "tests/test_groups.py",
    "tests/test_candidates.py",
    "tests/test_documented_contract.py",
    "models/MODEL.sha256.ref",
    "README.md",
    "app.py",
    "docs/M2-EVIDENCE.md",
    "docs/C5-C6-DRAFT.md",
]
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
