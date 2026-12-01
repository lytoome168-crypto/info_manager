"""把旧库演进到当前 schema（Carter 的 live 库是早期版本，缺 candidates.sent_at 等列）。

为什么要这个：`CREATE TABLE IF NOT EXISTS` 对已存在的表什么都不做，
后面的 `CREATE INDEX ... ON candidates(reason, sent_at)` 就会因为缺列直接炸
（2026-12-01 20:38 在 `carter/live/p.db` 上真实炸过）。

顺序：
  A 建表（只跑 CREATE TABLE）
  B 按 schema.sql 声明的列补 ALTER TABLE ADD COLUMN
  C 建索引（此时列都在了）
"""
from __future__ import annotations

import pathlib
import re
import sqlite3

SCHEMA = pathlib.Path(__file__).with_name("schema.sql")

_CONSTRAINT_PREFIX = ("CHECK", "PRIMARY", "UNIQUE", "FOREIGN", "CONSTRAINT")


def _statements(sql: str) -> list[str]:
    out, buf = [], []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        buf.append(line)
        if line.strip().endswith(";"):
            stmt = "\n".join(buf).strip()
            if stmt:
                out.append(stmt.rstrip(";").strip())
            buf = []
    return out


def _table_columns(sql: str) -> dict[str, list[tuple[str, str]]]:
    """{table: [(col, decl), ...]}，只取普通列，跳过约束行。"""
    tables: dict[str, list[tuple[str, str]]] = {}
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+)\s*\((.*?)\n\)", sql, re.S):
        name, body = m.group(1), m.group(2)
        cols = []
        for raw in body.split("\n"):
            line = re.sub(r"\s*--.*$", "", raw).strip().rstrip(",")   # 去掉尾随注释
            if not line or line.startswith(_CONSTRAINT_PREFIX):
                continue
            # 只接受 "name TYPE..."，且 TYPE 是 SQLite 类型关键字（挡住 CHECK 的续行）
            mm = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s+(TEXT|INTEGER|REAL|BLOB)\b(.*)", line, re.I)
            if mm:
                cols.append((mm.group(1), (mm.group(2) + mm.group(3)).strip()))
        tables[name] = cols
    return tables


def _addable(decl: str) -> str:
    """ALTER TABLE ADD COLUMN 不允许无默认值的 NOT NULL：补一个默认值。"""
    if "NOT NULL" in decl.upper() and "DEFAULT" not in decl.upper():
        if "INTEGER" in decl.upper():
            return re.sub(r"(?i)not null", "NOT NULL DEFAULT 0", decl)
        return re.sub(r"(?i)not null", "NOT NULL DEFAULT ''", decl)
    return decl


def ensure_schema(con: sqlite3.Connection, verbose: bool = False) -> dict:
    sql = SCHEMA.read_text(encoding="utf-8")
    stmts = _statements(sql)
    created = added = indexed = 0

    for st in stmts:                                   # A 建表
        if st.upper().startswith("CREATE TABLE"):
            con.execute(st)
            created += 1

    for table, cols in _table_columns(sql).items():     # B 补列
        have = {r[1] for r in con.execute(f"pragma table_info({table})")}
        for col, decl in cols:
            if col not in have:
                con.execute(f"alter table {table} add column {col} {_addable(decl)}")
                added += 1
                if verbose:
                    print(f"  + {table}.{col}")

    for st in stmts:                                   # C 建索引
        if "INDEX" in st.upper()[:40]:
            con.execute(st)
            indexed += 1

    con.commit()
    return {"created_tables": created, "added_columns": added, "indexes": indexed}


if __name__ == "__main__":
    import sys
    db = sys.argv[1] if len(sys.argv) > 1 else "data/profile.db"
    con = sqlite3.connect(db)
    print(ensure_schema(con, verbose=True))
    con.close()
