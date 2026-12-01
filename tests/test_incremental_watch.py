"""增量接 live 的干跑版：--watch 每轮报数、**干跑不写库**（Carter 2026-12-02 01:43 第 6 件）。"""
import json
import os
import pathlib
import sqlite3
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
import migrate  # noqa: E402

NL = chr(10)


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    d = pathlib.Path(tempfile.mkdtemp())
    db = d / "p.db"
    c = sqlite3.connect(str(db)); migrate.ensure_schema(c)
    # 排除清单声明（干跑也要读库）
    c.execute("insert into conv_exclusions(platform,conv_id,reason,added_at,added_by)"
              " values ('qq','111','agent_group','t','owner')")
    c.commit(); c.close()

    src = d / "src"; src.mkdir()
    rows = [
        {"group": "222", "group_name": "g", "sender": "u1", "sent_at": "2026-12-02T08:00:00+08:00",
         "body": "@勰悴勰 交材料", "qq_seq": 1, "addressee": "me", "mentions": ["3757862196"]},
        {"group": "111", "group_name": "agent", "sender": "u2", "sent_at": "2026-12-02T08:01:00+08:00",
         "body": "@勰悴勰 自指消息", "qq_seq": 2, "addressee": "me", "mentions": []},
    ]
    (src / "group_222.jsonl").write_text(NL.join(json.dumps(r, ensure_ascii=False) for r in rows),
                                         encoding="utf-8")

    env = dict(os.environ, APP_NOW="2026-12-02T08:05:00+08:00")
    p = subprocess.run([sys.executable, str(ROOT / "incremental.py"), "--db", str(db),
                        "--source", str(src), "--watch", "--interval", "1", "--rounds", "2",
                        "--dry-run"],
                       capture_output=True, text=True, env=env, encoding="utf-8", errors="replace",
                       timeout=120)
    lines = [l for l in (p.stdout or "").splitlines() if l.startswith("{")]
    rounds = [json.loads(l) for l in lines if "watch_round" in l]
    summaries = [json.loads(l) for l in lines if "new_rows" in l]
    rc += ok(f"watch 跑了 2 轮（{len(rounds)}）", len(rounds) == 2)
    rc += ok(f"每轮都报数（{len(summaries)} 条摘要）", len(summaries) == 2)
    rc += ok(f"干跑：只算 1 条新行、排除清单生效（new_rows={summaries[0]['new_rows']}）",
             summaries[0]["new_rows"] == 1 and summaries[0]["excluded_from_db"] == ["111"])

    c2 = sqlite3.connect(str(db))
    n_rec = c2.execute("select count(*) from records").fetchone()[0]
    n_cand = c2.execute("select count(*) from candidates").fetchone()[0]
    c2.close()
    rc += ok(f"干跑不写库（records={n_rec}, candidates={n_cand}）", n_rec == 0 and n_cand == 0)

    print(f"FAILS {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
