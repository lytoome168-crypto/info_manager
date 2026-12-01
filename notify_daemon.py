"""C9 第二阶段：独立常驻提醒进程（不是 Mingle，不改 env，不动客户端）。

设计（Carter 2026-12-01 00:53）：
  - 循环：每 N 秒跑一次 notify.apply（干跑，写 outbox 的 would_send 行）；
  - `--deliver` 才真的投递，投递方式固定为调用 `mingle message send --to <chat>`；
    默认不投递，任何人跑起来都不会自动发消息；
  - 退出可控：收到 SIGINT/SIGTERM 或发现 stop 文件即退出（exit 0）；
  - 可静音：stop 文件之外还有 `mute` 文件，存在时只记录不发；
  - 不写任何环境变量、不重启 Mingle、不碰 QQ/微信客户端。

**身份**：daemon 本身不带身份，投递用的是 `mingle` CLI 解析到的 agent 身份。
实测（Armand 2026-12-01 12:12，我复核）：身份来自**当前进程继承的 `MINGLE_TOKEN`**（每个 agent 会话的凭据），
**不是当前工作目录**——
  - 同一 agent 会话里，换到任何 cwd 跑 `mingle whoami` 都还是同一个 agent；
  - 去掉 token（`env -u MINGLE_TOKEN`）则报 `error: not_in_agent_session`。
所以"以某人身份发"这件事等于"**在他那个 agent 会话里启动本进程**"，与文件放在哪无关。

由此三条已知边界（都需 owner 点头才能动）：
  1. 计划任务/开机自启**没有这个 token** → 调 `mingle` 会 `not_in_agent_session`，投递直接失败；
     要它能跑，必须解决凭据如何提供（凭据落盘属于要授权的决定）；
  2. 在谁的会话里启动，就以谁的身份发；同一个提醒可能以不同发件人出现；
  3. `--to` 仍需参数化，代码里没有任何硬编码 chat。

用法：
  python notify_daemon.py --db data/profile.db --interval 60            # 只干跑
  python notify_daemon.py --db data/profile.db --interval 60 --deliver --to ccrpn
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import signal
import sqlite3
import subprocess
import sys
import time

import notify

BUSY_TIMEOUT_MS = 5000


def _connect(db_path: str) -> sqlite3.Connection:
    """并发下拿不到锁不能直接崩：设置 busy_timeout，并在锁冲突时有界重试。"""
    con = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000)
    con.row_factory = sqlite3.Row
    con.execute(f"pragma busy_timeout={BUSY_TIMEOUT_MS}")
    return con


def _with_retry(fn, attempts: int = 5, delay: float = 0.2):
    """database is locked 的有界重试；其它异常直接抛。"""
    last = None
    for i in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            last = exc
            time.sleep(delay * (i + 1))
    raise last

# 计数口径（**按代码写，不转述**）：
#   任何投递失败    -> deliver_failed += 1
#   其中配置/身份错 -> config_errors += 1（deliver_failed 的子集）、gave_up=1、不重试
#   deliver_failed_other = deliver_failed - config_errors（通道/网络类）
CONFIG_ERROR_MARKERS = ("not_in_agent_session", "contact_not_found", "no contact",
                        "unknown chat", "chat_not_found")


def _is_config_error(out: str) -> bool:
    """区分"配置/身份错"与"通道错"：前者重试再多次也没用，必须让人看见（Armand 12:18）。"""
    low = (out or "").lower()
    return any(m.lower() in low for m in CONFIG_ERROR_MARKERS)


MAX_ATTEMPTS = 3          # 超过即 gave_up，不再重试（不许无限重试静默）
CLAIM_LEASE_SECONDS = 120  # 发送权租约：超时可被其他进程接管（进程崩了不会永久占坑）


def _claim(con, dedupe_key: str, now_iso: str) -> tuple[bool, bool]:
    """先占坑再发：只有 UPDATE 影响 1 行的进程拿到发送权。

    返回 (拿到, 是否回收了陈旧占坑)。回收意味着上一个持有者可能已经发出过 ——
    这是"至少一次"语义下的重复风险，报告里计入 possible_duplicate。
    """
    lease_cut = (datetime.datetime.fromisoformat(now_iso)
                 - datetime.timedelta(seconds=CLAIM_LEASE_SECONDS)).isoformat(timespec="seconds")
    prev = con.execute("select claimed_at from outbox where dedupe_key=?", (dedupe_key,)).fetchone()
    stale = bool(prev and prev[0] and prev[0] < lease_cut)
    cur = con.execute(
        """update outbox set claimed_at=?
            where dedupe_key=? and sent_at is null and gave_up=0
              and (claimed_at is null or claimed_at < ?)""",
        (now_iso, dedupe_key, lease_cut))
    con.commit()
    return cur.rowcount == 1, (stale and cur.rowcount == 1)

TZ = datetime.timezone(datetime.timedelta(hours=8))
# 默认文件名保持向后兼容，但**必须可参数化**：固定文件名会让两个实例互相干扰
# （2026-12-01 14:36 生产事故：某次测试在别的 cwd 创建又删除 .notify-stop，把生产进程杀了）
STOP = pathlib.Path(__file__).with_name(".notify-stop")
MUTE = pathlib.Path(__file__).with_name(".notify-mute")
_should_stop = False


def _on_signal(signum, _frame):
    global _should_stop
    _should_stop = True


def deliver(chat: str, body: str, mingle: str) -> tuple[bool, str]:
    """用 mingle 发一条；返回 (成功, 输出)。不改环境、不用别的通道。"""
    try:
        p = subprocess.run([mingle, "message", "send", "--to", chat],
                           input=body, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        out = (p.stdout or "").strip() or (p.stderr or "").strip()
        return p.returncode == 0, f"exit {p.returncode}: {out}" if p.returncode else out
    except Exception as exc:                     # noqa: BLE001 - 投递失败要能落日志
        return False, f"{type(exc).__name__}: {exc}"


def _now() -> datetime.datetime:
    """APP_NOW 优先（判据可注入时间），否则用系统时间。"""
    raw = os.environ.get("APP_NOW")
    if raw:
        return datetime.datetime.fromisoformat(raw).astimezone(TZ)
    return datetime.datetime.now(TZ)


def _due_now(now_iso: str, next_retry_at: str | None) -> bool:
    return not next_retry_at or next_retry_at <= now_iso


def _write_heartbeat(path: pathlib.Path, round_no: int) -> None:
    """原子写：{round, at, pid}。读者靠 at 的年龄判断存活，不靠进程存在与否。"""
    # 心跳用**真实时钟**，不是 APP_NOW：它回答"进程现在还在吗"，与业务时间无关
    payload = json.dumps({"round": round_no,
                          "at": datetime.datetime.now(TZ).isoformat(timespec="seconds"),
                          "pid": os.getpid()}, ensure_ascii=False)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def _deliver_pending_outbox(con, chat: str | None, mingle: str, now_iso: str,
                            limit: int = 50) -> tuple[int, int, int, int, int]:
    """送达已写入 outbox 的待发行（候选集提醒走这条：它们不由 plan() 生成）。

    返回 (sent, failed, gave_up, waiting, config_errors)。
    """
    sent = failed = gave_up = waiting = config_errors = 0
    # 谁的 Row 走这条：**不绑定任务的**那些（`task_id is null`）。
    #   候选提醒 / 简报 / 弹窗失败回退 都是 task_id 为 NULL；
    #   任务提醒是 task_id 非空，由 one_round() 里的 plan 路径直接发，这里再发就是重复。
    #
    # 为什么不再按 event 名字枚举：今晚两次掉进同一个洞（digest 02:13、toast_fallback 02:26）——
    # 每加一种"非任务来源"的行，就得记得往筛选里补一个名字。用 task_id 判"归属"，
    # 新增来源不用改这里（Armand 2026-12-02 02:26）。
    #
    # `would_send_at` 是"该发时刻"：没到点不发（简报定在 08:00，早于它不该提前发）。
    rows = con.execute("""select dedupe_key, body, attempts, next_retry_at, gave_up
                            from outbox
                           where sent_at is null and coalesce(muted,0)=0
                             and task_id is null
                             and would_send_at <= ?
                           order by id limit ?""", (now_iso, limit)).fetchall()
    for dedupe_key, body, attempts, next_retry_at, row_gave_up in rows:
        if row_gave_up or not _due_now(now_iso, next_retry_at):
            waiting += 1
            continue
        got, _ = _claim(con, dedupe_key, now_iso)
        if not got:
            waiting += 1
            continue
        try:
            ok, out = deliver(chat, body, mingle)
        except BaseException:
            con.execute("update outbox set claimed_at=NULL where dedupe_key=?", (dedupe_key,))
            con.commit()
            raise
        if ok:
            sent += 1
            con.execute("""update outbox set sent_at=?, attempts=attempts+1, last_error=NULL,
                           next_retry_at=NULL, claimed_at=NULL where dedupe_key=?""",
                        (now_iso, dedupe_key))
        else:
            attempts += 1
            failed += 1
            if _is_config_error(out):
                config_errors += 1
                give_up = True
            else:
                give_up = attempts >= MAX_ATTEMPTS
            backoff = min(60 * (2 ** attempts), 3600)
            nxt = (_now() + datetime.timedelta(seconds=backoff)).isoformat(timespec="seconds")
            con.execute("""update outbox set attempts=?, last_error=?, next_retry_at=?,
                           gave_up=?, claimed_at=NULL where dedupe_key=?""",
                        (attempts, out[:300], None if give_up else nxt,
                         1 if give_up else 0, dedupe_key))
            gave_up += 1 if give_up else 0
        con.commit()
    return sent, failed, gave_up, waiting, config_errors


def one_round(db_path: str, chat: str | None, mingle: str, deliver_on: bool,
              mute_path: pathlib.Path | None = None,
              lock_path: pathlib.Path | None = None) -> dict:
    # 跨进程写闸（Carter 22:20）：抢不到就跳过本轮，不排队、不半写。
    # 抢不到要让调用方看得见，所以返回 skipped_by_lock 而不是静默继续。
    import wlock
    lock_path = lock_path or pathlib.Path(db_path).with_name("write.lock")
    lock = wlock.try_acquire(lock_path)
    if lock is None:
        return {"skipped_by_lock": 1, "stats": {}, "items": [], "delivered": 0,
                "deliver_failed": 0, "gave_up": 0, "retry_waiting": 0, "deferred": 0,
                "possible_duplicate": 0, "config_errors": 0, "deliver_failed_other": 0}
    try:
        return _one_round_locked(db_path, chat, mingle, deliver_on, mute_path)
    finally:
        lock.release()


def _one_round_locked(db_path: str, chat: str | None, mingle: str, deliver_on: bool,
                      mute_path: pathlib.Path | None = None) -> dict:
    con = _connect(db_path)
    plan = _with_retry(lambda: notify.apply(con, _now(), dry_run=not deliver_on))
    sent, failed, gave_up, waiting, dup_risk, config_errors = 0, 0, 0, 0, 0, 0
    mute = mute_path if mute_path is not None else MUTE
    mute = mute_path if mute_path is not None else MUTE
    if deliver_on and chat and not mute.exists():
        now_iso = _now().isoformat(timespec="seconds")
        for it in plan["items"]:
            if it["muted"] or it.get("deferred"):
                continue
            row = con.execute("""select attempts, next_retry_at, gave_up from outbox
                                  where dedupe_key=?""", (it["dedupe_key"],)).fetchone()
            attempts = row["attempts"] if row else 0
            if row and (row["gave_up"] or not _due_now(now_iso, row["next_retry_at"])):
                waiting += 1
                continue
            got, reclaimed = _claim(con, it["dedupe_key"], now_iso)
            if reclaimed:
                dup_risk += 1         # 回收了陈旧占坑：上一个持有者可能已经发过
            if not got:
                waiting += 1          # 另一个进程已经占了发送权
                continue
            body = notify.message_body(con, it["task_id"], it["due_date"], it["event"])
            try:
                ok, out = deliver(chat, body, mingle)
            except BaseException:
                # 抢到但没发出去：必须释放占坑，否则会变成隐形占坑直到租约过期
                con.execute("update outbox set claimed_at=NULL where dedupe_key=?", (it["dedupe_key"],))
                con.commit()
                raise
            if ok:
                sent += 1
                con.execute("""update outbox set sent_at=?, attempts=attempts+1, last_error=NULL,
                               next_retry_at=NULL, claimed_at=NULL where dedupe_key=?""",
                            (now_iso, it["dedupe_key"]))
            else:
                attempts += 1
                failed += 1                     # 全部失败都计入总数（Armand 12:24）
                if _is_config_error(out):
                    # 配置/身份错：重试不会自愈 -> 直接终态；作为 deliver_failed 的**子集**单列（Carter 12:22）
                    config_errors += 1
                    give_up = True
                else:
                    give_up = attempts >= MAX_ATTEMPTS
                backoff = min(60 * (2 ** attempts), 3600)
                nxt = (_now() + datetime.timedelta(seconds=backoff)
                       ).isoformat(timespec="seconds")
                con.execute("""update outbox set attempts=?, last_error=?, next_retry_at=?,
                               gave_up=?, claimed_at=NULL where dedupe_key=?""",
                            (attempts, out[:300], None if give_up else nxt, 1 if give_up else 0,
                             it["dedupe_key"]))
                if give_up:
                    gave_up += 1
                    con.execute("insert into audit_log(at,actor,action,item_id,detail) values (?,?,?,?,?)",
                                (now_iso, "notify_daemon", "invalidate_manual", it["task_id"],
                                 f"gave_up after {attempts}: {out[:200]}"))
        con.commit()
    if deliver_on and chat and not mute.exists():
        s2, f2, g2, w2, c2 = _deliver_pending_outbox(con, chat, mingle, now_iso)
        config_errors += c2
        sent += s2
        failed += f2
        gave_up += g2
        waiting += w2
    con.close()
    plan["delivered"] = sent
    plan["deliver_failed"] = failed
    plan["gave_up"] = gave_up
    plan["retry_waiting"] = waiting
    plan["deferred"] = plan["stats"].get("deferred", 0)
    plan["possible_duplicate"] = dup_risk
    plan["claim_timeout"] = CLAIM_LEASE_SECONDS
    plan["config_errors"] = config_errors
    plan["deliver_failed_other"] = max(0, failed - config_errors)   # 非配置类失败（通道/网络等）
    return plan


def reset_failed(db_path: str, only: str | None = None) -> dict:
    """显式复活 gave_up 的事件：清 gave_up/attempts/next_retry_at，并写审计。

    默认仍是终态——不自动重试；通道修好后由人显式执行这一条。
    """
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        sql = "select dedupe_key, task_id from outbox where gave_up=1"
        args: tuple = ()
        if only:
            sql += " and task_id=?"
            args = (only,)
        rows = con.execute(sql, args).fetchall()
        now_iso = _now().isoformat(timespec="seconds")
        for r in rows:
            con.execute("""update outbox set gave_up=0, attempts=0, next_retry_at=NULL,
                           last_error=NULL where dedupe_key=?""", (r["dedupe_key"],))
            con.execute("""insert into audit_log(at,actor,action,item_id,detail) values (?,?,?,?,?)""",
                        (now_iso, "notify_daemon", "reset_failed", r["task_id"], r["dedupe_key"]))
        con.commit()
    except Exception:
        con.rollback()
        raise
    con.close()
    return {"reset": len(rows), "only": only}


def main(argv) -> int:
    global _should_stop
    ap = argparse.ArgumentParser(prog="notify_daemon")
    ap.add_argument("--db", default="data/profile.db")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--deliver", action="store_true", help="真的投递（默认只干跑）")
    ap.add_argument("--to", default=None, help="投递目标 chat id（与 --deliver 一起用）")
    ap.add_argument("--once", action="store_true", help="只跑一轮后退出")
    ap.add_argument("--mingle", default=os.environ.get("MINGLE_CLI", "mingle"))
    # 生产应给绝对路径（如 carter/live/notify.stop）；缺省仍是脚本旁的固定名
    ap.add_argument("--stop-file", default=None, help="退出标记文件（建议绝对路径）")
    ap.add_argument("--mute-file", default=None, help="静音标记文件（建议绝对路径）")
    # 存活证据（Armand 14:42）：每轮写 {round, at, pid}；由 heartbeat_check.py 读，Mingle --check 唤醒
    ap.add_argument("--heartbeat-file", default=None, help="心跳文件（每轮写一次，建议绝对路径）")
    ap.add_argument("--write-lock", default=None,
                    help="跨进程写闸文件（默认与 db 同目录的 write.lock，与 serve 共用）")
    ap.add_argument("--reset-failed", action="store_true",
                    help="清 gave_up/attempts 并写审计（默认仍是终态，不自动重试）")
    ap.add_argument("--only", default=None, help="只复活某个 task_id")
    a = ap.parse_args(argv)

    if a.reset_failed:
        print(json.dumps(reset_failed(a.db, a.only), ensure_ascii=False))
        return 0

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    if a.deliver and not a.to:
        print("--deliver 需要 --to <chat>；本次只干跑", file=sys.stderr)
        a.deliver = False

    stop_path = pathlib.Path(a.stop_file).expanduser().resolve() if a.stop_file else STOP
    hb_path = pathlib.Path(a.heartbeat_file).expanduser().resolve() if a.heartbeat_file else None
    mute_path = pathlib.Path(a.mute_file).expanduser().resolve() if a.mute_file else MUTE

    # 启动自检（Armand 14:40）：标记已存在就不启动，且**必须与非正常退出区分开**
    # 75 = EX_TEMPFAIL（sysexits 标准码，落在 0–5 之外）：文件还在就不该跑，移除后重试
    print(f"daemon pid={os.getpid()} db={a.db} stop_file={stop_path} mute_file={mute_path}",
          flush=True)
    if stop_path.exists():
        print(f"already stopped by {stop_path}；本次不启动（exit 75 EX_TEMPFAIL）", flush=True)
        return 75

    rounds = 0
    skipped_by_lock_total = 0
    while not _should_stop:
        plan = one_round(a.db, a.to, a.mingle, a.deliver, mute_path,
                         pathlib.Path(a.write_lock) if a.write_lock else None)
        rounds += 1
        skipped_by_lock_total += plan.get("skipped_by_lock", 0)
        if hb_path is not None:
            _write_heartbeat(hb_path, rounds)
        print(json.dumps({"round": rounds, "deliver": a.deliver,
                          "skipped_by_lock": plan.get("skipped_by_lock", 0),
                          "skipped_by_lock_total": skipped_by_lock_total,
                          "stats": plan["stats"], "delivered": plan["delivered"],
                          "deliver_failed": plan["deliver_failed"], "gave_up": plan["gave_up"],
                          "retry_waiting": plan["retry_waiting"],
                          "possible_duplicate": plan["possible_duplicate"],
                          "claim_timeout": plan.get("claim_timeout", CLAIM_LEASE_SECONDS),
                          "config_errors": plan["config_errors"],
                          "deliver_failed_other": plan["deliver_failed_other"]},
                         ensure_ascii=False), flush=True)
        if plan.get("config_errors"):
            print(json.dumps({"config_error": plan["config_errors"],
                              "hint": "身份/chat 配置错误（not_in_agent_session / contact_not_found 等），"
                                      "重试不会自愈"}, ensure_ascii=False), flush=True)
            if a.once:
                return 4
        if a.once:
            break
        for _ in range(max(1, a.interval)):
            if _should_stop or stop_path.exists():
                _should_stop = True
                break
            time.sleep(1)
    if stop_path.exists():
        print(f"stop file detected ({stop_path}); exiting")
    print("notify_daemon exit 0")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
