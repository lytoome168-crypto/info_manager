"""读 notify_daemon 的心跳文件，判断"还活着吗"。

**输出必须在同一状态内保持不变**——Mingle 的 `--check` 是"输出变化即唤醒"，
带 `age=<秒>` 会让它每两分钟空唤醒一次（Armand 2026-12-01 14:50 的实测）。

用法：
  python heartbeat_check.py --file <heartbeat.json> --interval 600 [--verbose] [--strict]

默认输出（拿到 `--check` 用）：
  ok round=<n>        新鲜
  STALE round=<n>     超过 2×interval（只在从 ok 翻过来的那一刻变化一次）
  missing             文件不存在
  unreadable          内容坏了

--verbose 追加 `age=<秒>`（人看用，别给 --check）
--strict 时 STALE / missing / unreadable 退 1（给计划任务用）；默认恒退 0
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sys

TZ = datetime.timezone(datetime.timedelta(hours=8))


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="heartbeat_check")
    ap.add_argument("--file", required=True)
    ap.add_argument("--interval", type=int, default=600, help="daemon 的 --interval（秒）")
    ap.add_argument("--verbose", action="store_true", help="追加 age=<秒>（不要给 --check 用）")
    ap.add_argument("--strict", action="store_true", help="陈旧/缺失时退 1")
    a = ap.parse_args(argv)

    def out(state: str, round_no=None, age=None) -> int:
        parts = [state]
        if round_no is not None:
            parts.append(f"round={round_no}")
        if a.verbose and age is not None:
            parts.append(f"age={age}")
        print(" ".join(parts))
        if a.strict and state in ("STALE", "missing", "unreadable"):
            return 1
        return 0

    path = pathlib.Path(a.file).expanduser()
    if not path.exists():
        return out("missing")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.datetime.fromisoformat(doc["at"])
    except (ValueError, KeyError):
        return out("unreadable")
    age = int((datetime.datetime.now(TZ) - at).total_seconds())
    limit = 2 * max(1, a.interval)
    return out("STALE" if age > limit else "ok", doc.get("round"), age)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
