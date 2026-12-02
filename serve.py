"""只读视图 + 受限写端点的本地 PWA 骨架。

约束（设计 v1.0，owner 2026-12-01 10:03 全按建议）：
- **只绑 127.0.0.1**；启动打印的地址来自 `server.socket.getsockname()`；
- 启动生成**一次性 token**，注入页面；所有 POST 必须带 `X-PWA-Token`，否则 401；
- 每次写：`write_ops` 幂等（同 `idempotency_key` 只生效一次，重放返回首次结果）
  + `audit_log(action='pwa_write', actor='owner', detail=<source=pwa,path,op_key>)`；
- 任务状态转移沿用 `app.py task` 的同一张合法表，非法转移 409；
- 不配置 Cloudflare、不建 Tunnel、无账号体系。

**token 的威胁模型（Armand 2026-12-01 12:54）**：`X-PWA-Token` 防的是**同一台机器上的其他进程**，
不是远程用户。过隧道后，任何通过 Cloudflare Access 的浏览器都能从页面 `<meta>` 里拿到它。
- 只有 owner 一个 Access 用户 → 可接受；
- 将来给第二个人开 Access → 该 token 等同共享，届时改成每会话一次性、或明确"Access 通过即视为本人"。
隧道本身**不需要**也不许把监听改成 0.0.0.0：出站连接就够。
"""
from __future__ import annotations

import datetime
import hashlib
import os
import json
import pathlib
import re
import secrets
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TZ = datetime.timezone(datetime.timedelta(hours=8))
BIND_HOST = "127.0.0.1"          # 唯一的监听地址（测试断言不含通配地址）
TOKEN = secrets.token_urlsafe(18)
DB_PATH = "data/profile.db"
# 写端点总开关（Armand 2026-12-01 22:09）：daemon 在跑时，serve 的 POST 是第二个写者。
# 默认开着（历史行为）；--no-writes 时 POST 一律 409，GET 不受影响。
WRITES_ENABLED = True
# 跨进程写闸（Carter 22:20）：POST 与 daemon 抢同一把锁；抢不到回 503，不排队、不半写。
WRITE_LOCK_PATH = "data/write.lock"
# 抢不到锁时最多等多久（秒）。**默认 0.5s**（Carter 2026-12-01 23:06 裁定；此前是 0 = 立即 503）。
# 0.5s 是"轻争用"的等待，不是排队系统；实测 20 并发从 200:4/503:16 变成 200:20。
# 上限 2s：超预算仍返回 503 + retry_after_s。注意与前端超时的配对：lock_wait 必须小于前端超时。
# 实测口径（Armand 23:19）：2s 预算 + 外部持锁 3s -> POST 在 2.36s 返回 503，
# 即"≤ 预算 + 一个重试粒度"；**上限不是精确值**。
LOCK_WAIT_S = min(2.0, max(0.0, float(os.environ.get("PWA_LOCK_WAIT_S", "0.5"))))  # 上限 2s
PRINT_TOKEN = False        # True 时启动行打印真 token（只给自动化测试用）

TRANSITIONS = {
    ("todo", "in_progress"), ("todo", "done"), ("todo", "closed"),
    ("in_progress", "todo"), ("in_progress", "done"), ("in_progress", "closed"),
    ("done", "closed"),
}
STATUSES = ("todo", "in_progress", "done", "closed")

PAGES = ("/", "/today", "/important", "/facets", "/settings")


def _now() -> str:
    return datetime.datetime.now(TZ).isoformat(timespec="seconds")


def _connect(write: bool = False) -> sqlite3.Connection:
    if write:
        con = sqlite3.connect(DB_PATH, timeout=5)
        con.execute("pragma busy_timeout=5000")
    else:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(sql: str, args=()) -> list[dict]:
    con = _connect()
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def api_payload(path: str, query: dict | None = None) -> dict:
    today = datetime.datetime.now(TZ).date().isoformat()
    query = query or {}
    # APP_NOW 优先：探针/测试要可复现（与 app.py 的确定性口径一致）
    _env_now = os.environ.get("APP_NOW")
    _now = (datetime.datetime.fromisoformat(_env_now) if _env_now
            else datetime.datetime.now(TZ))
    if path == "/api/ics":
        import ics
        con = _connect()
        rng = (query.get("range") or ["week"])[0]
        try:
            body = ics.from_db(con, rng, _now)
            floor_d, end_d = ics.window(rng, _now)
        except ValueError as exc:
            con.close()
            return {"error": str(exc), "__status__": 400,
                    "allowed": ["week", "month", "all"]}
        finally:
            con.close()
        hdrs = {}
        if floor_d and end_d:
            # 头与过滤同源（Carter 2026-12-02 02:20）：week 实际是"过去 30 天 + 未来 7 天"，
            # 头里写明窗口，免得用户以为导出错了
            hdrs["X-Window"] = f"{floor_d}..{end_d}"
        return {"__raw__": body, "__ctype__": "text/calendar; charset=utf-8",
                "__disposition__": f'attachment; filename="profile-{rng}.ics"',
                "__headers__": hdrs}
    if path == "/api/candidates":
        import ask
        con = _connect()
        try:
            return ask.candidates_page(con, limit=int((query.get("limit") or ["20"])[0]))
        finally:
            con.close()
    if path == "/api/ask/context":
        import ask
        con = _connect()
        try:
            return ask.context(con, _now.astimezone(TZ).date())
        finally:
            con.close()
    if path == "/api/ask/answer":
        import ask
        con = _connect()
        try:
            return ask.answer(con, (query.get("q") or [""])[0], _now)
        finally:
            con.close()
    if path == "/api/today":
        return {"today": today, "items": _rows(
            "select item_id, status, due_date, muted, important from tasks "
            "where status in ('todo','in_progress') and due_date is not null and due_date <= ? "
            "order by due_date", (today,))}
    if path == "/api/important":
        return {"items": _rows(
            "select item_id, status, due_date, important from tasks "
            "where coalesce(important,0)=1 order by due_date")}
    if path == "/api/facets":
        return {"items": _rows(
            "select item_id, kind, origin, invalidated from derived order by item_id")}
    m = re.fullmatch(r"/api/group/([^/]+)/([^/]+)/state", path)
    if m:
        platform, conv_id = m.group(1), m.group(2)
        rows = _rows("select state, updated_at from groups where platform=? and conv_id=?",
                     (platform, conv_id))
        # 没有行 => 显式返回 'unset'，不折叠成默认值（C18-1）
        return {"platform": platform, "conv_id": conv_id,
                "state": rows[0]["state"] if rows else "unset",
                "updated_at": rows[0]["updated_at"] if rows else None,
                "stored": bool(rows)}
    if path == "/api/groups":
        return {"items": _rows("select platform, conv_id, state, updated_at, note from groups "
                               "order by platform, conv_id"),
                "states": ["unset", "collect_only", "audible"],
                "default_for_new_group": "collect_only_behavior_but_stored_as_unset"}
    if path.startswith("/api/task/") and path.endswith("/status"):
        item_id = path.split("/")[3]
        rows = _rows("select item_id, status from tasks where item_id=?", (item_id,))
        if not rows:
            return {"error": "not_found"}
        return {"item": rows[0]}
    if path == "/api/settings":
        return {"quiet_hours": "23:00-08:00", "readonly_writes": False,
                "token_required": True, "source": "pwa"}
    return {"error": "not_found"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        if "__raw__" in payload:                 # 非 JSON 响应（ICS）
            self._send(code, payload["__raw__"].encode("utf-8"), payload["__ctype__"])
            return
        self._send(code, json.dumps(payload, ensure_ascii=False).encode(), "application/json")

    def do_GET(self):                      # noqa: N802
        path = self.path.split("?")[0]
        query = {}
        if "?" in self.path:
            from urllib.parse import parse_qs
            query = parse_qs(self.path.split("?", 1)[1])
        if path.startswith("/api/"):
            payload = api_payload(path, query)
            # 未知 /api：404，不用 200+error（Carter 11:05 第 2 条）
            if "__raw__" in payload:
                self.send_response(200)
                self.send_header("Content-Type", payload["__ctype__"])
                self.send_header("Content-Disposition", payload["__disposition__"])
                for k, v in (payload.get("__headers__") or {}).items():
                    self.send_header(k, v)
                raw = payload["__raw__"].encode("utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            status = payload.pop("__status__", None)
            if status is None:
                status = 200 if payload.get("error") != "not_found" else 404
            self._json(status, payload)
            return
        if path not in PAGES:
            self._send(404, b"not found", "text/plain")
            return
        title = {"/": "今日", "/today": "今日", "/important": "重要",
                 "/facets": "分面", "/settings": "设置"}.get(path, path)
        links = "".join(f"<li><a href='{p}'>{p}</a></li>" for p in PAGES)
        html = (f"<!doctype html><meta charset='utf-8'><title>{title}</title>"
                f"<h1>{title}</h1><p>只读视图 + 受限写端点（POST 需 X-PWA-Token）</p>"
                f"<meta name='pwa-token' content='{TOKEN}'>"
                f"<ul>{links}</ul>")
        self._send(200, html.encode(), "text/html; charset=utf-8")

    def do_POST(self):                     # noqa: N802
        if not WRITES_ENABLED:
            self._json(409, {"ok": False, "error": "writes_disabled",
                             "note": "serve 以 --no-writes 启动；读端点可用，写端点关闭"})
            return
        if self.headers.get("X-PWA-Token") != TOKEN:
            self._json(401, {"ok": False, "error": "token_required"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"ok": False, "error": "bad_json"})
            return
        path = self.path.split("?")[0]
        import wlock
        lock = wlock.try_acquire(WRITE_LOCK_PATH, wait_s=LOCK_WAIT_S)
        if lock is None:                      # daemon 正在写：给出可判的 503，而不是等 5 秒后 500
            self._json(503, {"ok": False, "error": "busy", "retry_after_s": 1})
            return
        try:
            code, payload = handle_write(path, body)
        except sqlite3.Error as exc:
            code, payload = 500, {"ok": False, "error": f"db:{exc}"}
        finally:
            lock.release()
        self._json(code, payload)

    def log_message(self, *_a):
        return


def _audit(con, path: str, op_key: str, extra: dict) -> None:
    detail = json.dumps(dict(extra, source="pwa", path=path, op_key=op_key), ensure_ascii=False)
    con.execute("""insert into audit_log(at,actor,action,item_id,detail) values (?,?,?,?,?)""",
                (_now(), "owner", "pwa_write", extra.get("item_id"), detail))


def handle_write(path: str, body: dict) -> tuple[int, dict]:
    op_key = body.get("idempotency_key")
    if not op_key or not isinstance(op_key, str):
        return 400, {"ok": False, "error": "idempotency_key_required"}

    con = _connect(write=True)
    try:
        # 幂等：同 key 重放 -> 返回首次结果（并发下靠主键冲突只写一次）
        prev = con.execute("select result, at from write_ops where op_key=?", (op_key,)).fetchone()
        if prev:
            con.close()
            # Carter 23:06：重放**不许**带 created:true——它描述"这一次建了没有"，
            # 重放这一次没有建。首次写入时间用 created_at 补回去。
            first = json.loads(prev["result"])
            # `created` 只在**建资源**那个端点有意义（`/api/task`）。改期、改状态、静音的
            # 重放里带 `created:false` 是个空词，前端会读成"这次没建成"（Armand 2026-12-02 10:11）。
            # 所以：原结果里有 created 才把它置 false，没有就不加这个键。
            replay = dict(first, replayed=True, created_at=prev["at"])
            if "created" in first:
                replay["created"] = False
            return 200, replay

        if path == "/api/task" and body.get("title"):
            # item_id 用**整个 op_key 的哈希**，不许截前 8 位（Armand 22:44）：
            # 前 8 位相同的两个不同请求会撞同一个 item_id，随后 `on conflict do nothing`
            # 什么都不建，却仍然返回 created:true —— 前端以为成功，任务从此不存在。
            item_id = body.get("item_id") or                 f"pwa:{hashlib.sha256(op_key.encode()).hexdigest()[:16]}"
            due = body.get("due_date")
            con.execute("""insert into derived(item_id,kind,origin,cites,authored_by,authored_at,pinned,
                           payload,derive_version,created_at,updated_at)
                           values (?,?,?,?,?,?,?,?,?,?,?)
                           on conflict(item_id) do nothing""",
                        (item_id, "task", "owner_authored", "[]", "owner", _now(), 1,
                         json.dumps({"title": body["title"], "due_date": due}, ensure_ascii=False),
                         "pwa-1", _now(), _now()))
            cur = con.execute("""insert into tasks(item_id,intent_sha,origin_ref,due_date,status,important)
                           values (?,?,?,?,?,?)
                           on conflict(item_id) do nothing""",
                        (item_id, f"pwa:{op_key}", f"pwa:{op_key}", due, "todo",
                         1 if body.get("important") else 0))
            if not cur.rowcount:
                # 显式 item_id 撞已有任务：**不许报 created:true**，也不许记审计
                con.rollback()
                con.close()
                return 409, {"ok": False, "error": "item_id_exists", "item_id": item_id}
            result = {"ok": True, "item_id": item_id, "created": True}
            _audit(con, path, op_key, {"item_id": item_id})

        elif re.fullmatch(r"/api/task/[^/]+/status", path):
            item_id = path.split("/")[3]
            to = body.get("to")
            row = con.execute("select status from tasks where item_id=?", (item_id,)).fetchone()
            if row is None:
                con.close()
                return 404, {"ok": False, "error": "task_not_found"}
            if to not in STATUSES:
                con.close()
                return 400, {"ok": False, "error": "bad_status"}
            if to == row["status"]:
                # 同态（重复点同一个按钮）：用户没做错什么，不该得 422。
                # 回 200 + noop:true，**不写 audit、不改行**（否则 audit 会比真实变更多）。
                con.close()
                return 200, {"ok": True, "noop": True, "changed": False,
                             "item_id": item_id, "status": to}
            if (row["status"], to) not in TRANSITIONS:
                con.close()
                # Carter 23:06：语义不成立用 422，与并发冲突的 409 status_changed 分开
                return 422, {"ok": False, "error": "illegal_transition",
                             "from": row["status"], "to": to}
            cur = con.execute("update tasks set status=? where item_id=?", (to, item_id))
            if cur.rowcount == 0:
                # Carter 规则 1（Armand 22:54）：select 到 update 之间行若消失，必须显式失败，
                # 不许返回 200。现在没有删除端点触发不了，但将来加删除/批量清理时这是唯一防线。
                con.rollback()
                con.close()
                return 409, {"ok": False, "error": "status_changed", "item_id": item_id}
            result = {"ok": True, "item_id": item_id, "from": row["status"], "to": to}
            _audit(con, path, op_key, {"item_id": item_id, "from": row["status"], "to": to})

        elif re.fullmatch(r"/api/group/[^/]+/[^/]+/state", path):
            _, _, _, platform, conv_id, _ = path.split("/")
            state = body.get("state")
            if state not in ("unset", "collect_only", "audible"):
                con.close()
                return 400, {"ok": False, "error": "bad_state",
                             "allowed": ["unset", "collect_only", "audible"]}
            cur = con.execute("""insert into groups(platform, conv_id, state, updated_at)
                           values (?,?,?,?)
                           on conflict(platform,conv_id) do update set
                             state=excluded.state, updated_at=excluded.updated_at""",
                        (platform, conv_id, state, _now()))
            if cur.rowcount == 0:      # upsert 必然影响 1 行；若为 0 说明语义变了，不许静默成功
                con.rollback()
                con.close()
                return 409, {"ok": False, "error": "state_not_written"}
            result = {"ok": True, "platform": platform, "conv_id": conv_id, "state": state}
            _audit(con, path, op_key, {"item_id": f"{platform}/{conv_id}", "state": state})

        elif re.fullmatch(r"/api/task/[^/]+/mute", path):
            item_id = path.split("/")[3]
            muted = 1 if body.get("muted") else 0
            cur = con.execute("update tasks set muted=? where item_id=?", (muted, item_id))
            if cur.rowcount == 0:
                con.close()
                return 404, {"ok": False, "error": "task_not_found"}
            result = {"ok": True, "item_id": item_id, "muted": muted}
            _audit(con, path, op_key, {"item_id": item_id, "muted": muted})

        elif re.fullmatch(r"/api/task/[^/]+/important", path):
            item_id = path.split("/")[3]
            important = 1 if body.get("important") else 0
            cur = con.execute("update tasks set important=? where item_id=?", (important, item_id))
            if cur.rowcount == 0:
                con.close()
                return 404, {"ok": False, "error": "task_not_found"}
            result = {"ok": True, "item_id": item_id, "important": important}
            _audit(con, path, op_key, {"item_id": item_id, "important": important})

        elif re.fullmatch(r"/api/task/[^/]+/due", path):
            # Carter 2026-12-02 09:53：改到期日（前端 v2/v3 都在用，后端原来没有）
            item_id = path.split("/")[3]
            raw = body.get("due", body.get("due_date"))
            if raw is not None and (not isinstance(raw, str) or
                                    not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw)):
                con.close()
                return 422, {"ok": False, "error": "bad_due", "got": raw,
                             "allowed": "YYYY-MM-DD 或 null（清空）"}
            if raw is not None:
                try:
                    datetime.date.fromisoformat(raw)     # 挡 2026-02-30 这类"格式对、日期不存在"
                except ValueError:
                    con.close()
                    return 422, {"ok": False, "error": "bad_due", "got": raw,
                                 "why": "日期不存在"}
            row = con.execute("select due_date from tasks where item_id=?", (item_id,)).fetchone()
            if row is None:
                con.close()
                return 404, {"ok": False, "error": "task_not_found"}
            old_due = row["due_date"]
            if old_due == raw:
                # 同值：不写、不记审计，但也不是错误（与 status 的同态 noop 同口径）
                con.close()
                return 200, {"ok": True, "item_id": item_id, "from": old_due, "to": raw,
                             "changed": False}
            cur = con.execute("update tasks set due_date=? where item_id=?", (raw, item_id))
            if cur.rowcount == 0:            # select 与 update 之间行变了/没了
                con.rollback()
                con.close()
                return 409, {"ok": False, "error": "status_changed", "item_id": item_id}
            result = {"ok": True, "item_id": item_id, "from": old_due, "to": raw, "changed": True}
            # due_date 变了是业务变更，必须落审计（与 status 同）
            _audit(con, path, op_key, {"item_id": item_id, "from": old_due, "to": raw})

        else:
            con.close()
            return 404, {"ok": False, "error": "not_found"}

        con.execute("insert into write_ops(op_key, at, path, result) values (?,?,?,?)",
                    (op_key, _now(), path, json.dumps(result, ensure_ascii=False)))
        con.commit()
        con.close()
        return 200, result
    except sqlite3.IntegrityError:
        # 并发同 key：另一进程已写入，读回它的结果
        con.rollback()
        prev = con.execute("select result from write_ops where op_key=?", (op_key,)).fetchone()
        con.close()
        if prev:
            return 200, dict(json.loads(prev["result"]), replayed=True)
        return 409, {"ok": False, "error": "conflict"}
    except BaseException:
        con.rollback()
        con.close()
        raise


def main(argv) -> int:
    global DB_PATH, WRITES_ENABLED, PRINT_TOKEN, WRITE_LOCK_PATH
    port = 8765
    for i, a in enumerate(argv):
        if a == "--no-writes":
            WRITES_ENABLED = False
        if a == "--print-token":
            PRINT_TOKEN = True
        if a == "--write-lock" and i + 1 < len(argv):
            WRITE_LOCK_PATH = argv[i + 1]
        if a == "--db" and i + 1 < len(argv):
            DB_PATH = argv[i + 1]
        if a == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
    # 默认与 db 同目录：daemon 用的也是 <db 目录>/write.lock，两边必须指向同一个文件
    if WRITE_LOCK_PATH == "data/write.lock":
        WRITE_LOCK_PATH = str(pathlib.Path(DB_PATH).with_name("write.lock"))
    server = ThreadingHTTPServer((BIND_HOST, port), Handler)
    host, real_port = server.socket.getsockname()[:2]
    # 凭据不落 stdout（Armand 2026-12-01 22:17）：默认只打印指纹，客户端从页面 <meta> 取真 token。
    # 需要它做脚本测试时显式 --print-token；那一行**不许贴进房间/文档/git**。
    tok_field = f"token={TOKEN}" if PRINT_TOKEN else         f"token_fp={hashlib.sha256(TOKEN.encode()).hexdigest()[:8]}"
    print(f"serve bind={host}:{real_port} db={DB_PATH} {tok_field} "
          f"writes={'on' if WRITES_ENABLED else 'off'} lock={WRITE_LOCK_PATH} "
          f"lock_wait={LOCK_WAIT_S:g}s", flush=True)
    # 读端点无鉴权：公网暴露必须由 Cloudflare Access 承担（Armand 2026-12-01 12:58）
    print("WARN 读端点(GET)无鉴权，仅 POST 校验 token；对外暴露前必须先配好 Access，"
          "并先用不带凭据的外部请求确认得到 302/403 而不是 200", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
