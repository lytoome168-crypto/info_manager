"""冷启动前置：SQLite 能力探测。缺 JSON1 时 schema 能建但每次插入都会 no such function，
所以在建库之前就红，而不是等到第一次写。
用法: python preflight.py   退出 0 = 可建库
"""
import sqlite3, sys

MIN = (3, 38, 0)  # partial index 需要 3.8+，JSON1 内建约 3.38+

def main() -> int:
    print("sqlite_version", sqlite3.sqlite_version)
    db = sqlite3.connect(":memory:")
    try:
        ver = tuple(int(x) for x in sqlite3.sqlite_version.split("."))
    except ValueError:
        ver = (0,)
    if ver < MIN:
        print(f"FAIL sqlite {sqlite3.sqlite_version} < required {'.'.join(map(str,MIN))}")
        return 2
    for expr, label in (("json_array_length('[]')", "JSON1/json_array_length"),
                        ("json_valid('{}')", "JSON1/json_valid")):
        try:
            db.execute(f"select {expr}").fetchone()
            print("ok   ", label)
        except sqlite3.OperationalError as e:
            print(f"FAIL {label}: {e}")
            return 3
    print("PRECHECK ok")
    return 0

if __name__ == "__main__":
    sys.exit(main())
