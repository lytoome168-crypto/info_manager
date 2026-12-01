"""Windows 弹窗（Toast）通道——按 `notes/windows-toast-design-2026-12-02.md`。

三条不能违反的：
1. **23:00–08:00 不弹**（静默段由外层判，本模块也拒绝调用，双保险）；
2. **发不出去不许静默丢**：失败必须同时留下
   ① 一行 `toast_failed reason=…` 日志，② outbox 里一条 **QQ 私聊** 的同文本投递记录；
3. 同一任务同一天只弹一次（`tag=task_id` 覆盖），不堆叠。

`Scenario` 一律 `Default`（`Alarm` 会强制打断全屏，设计文档明确禁）。
PowerShell 路径可注入（`TOAST_POWERSHELL` 或参数），以便测试失败路径时不必真的关掉系统通知。
"""
from __future__ import annotations

import datetime
import pathlib
import subprocess

TZ = datetime.timezone(datetime.timedelta(hours=8))
QUIET_FROM, QUIET_TO = 23, 8

APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"

PS_TEMPLATE = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@'
{xml}
'@)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
$toast.Tag = '{tag}'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}').Show($toast)
Write-Output 'toast-ok'
"""


def xml_payload(title: str, body: str, buttons: list[str] | None = None,
                scenario: str = "Default", sound: bool = False) -> str:
    esc = lambda s: (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    actions = ""
    if buttons:
        actions = "<actions>" + "".join(
            f'<action content="{esc(b)}" arguments="{esc(b)}" activationType="foreground"/>'
            for b in buttons[:3]) + "</actions>"
    audio = "<audio silent=\"true\"/>" if not sound else "<audio src=\"ms-winsoundevent:Notification.Default\"/>"
    return ("<toast scenario=\"{sc}\"><visual><binding template=\"ToastGeneric\">"
            "<text>{t}</text><text>{b}</text></binding></visual>{a}{au}</toast>").format(
        sc=scenario, t=esc(title), b=esc(body), a=actions, au=audio)


def in_quiet_hours(now: datetime.datetime) -> bool:
    t = now.astimezone(TZ)
    return t.hour >= QUIET_FROM or t.hour < QUIET_TO


def show(title: str, body: str, tag: str = "profile", buttons: list[str] | None = None,
         now: datetime.datetime | None = None, powershell: str = "powershell",
         log_path: pathlib.Path | None = None, quiet: bool | None = None,
         sound: bool = False, timeout: int = 20) -> dict:
    """弹一条；返回 {sent, deferred, reason}。**不写 outbox**（回退由调用方或 `send_with_fallback` 做）。"""
    now = now or datetime.datetime.now(TZ)
    if quiet is None:
        quiet = in_quiet_hours(now)
    if quiet:
        _log(log_path, "toast_deferred reason=quiet_hours")
        return {"sent": False, "deferred": True, "reason": "quiet_hours"}

    xml = xml_payload(title, body, buttons, scenario="Default", sound=sound)
    ps = PS_TEMPLATE.replace("{xml}", xml).replace("{tag}", tag).replace("{app_id}", APP_ID)
    try:
        p = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
        ok = p.returncode == 0 and "toast-ok" in (p.stdout or "")
        reason = "" if ok else (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:200]
    except Exception as exc:                       # noqa: BLE001 - 弹窗失败不能抛给调用方
        ok, reason = False, f"{type(exc).__name__}: {exc}"
    if ok:
        _log(log_path, f"toast_ok tag={tag}")
        return {"sent": True, "deferred": False, "reason": ""}
    _log(log_path, f"toast_failed reason={reason}")
    return {"sent": False, "deferred": False, "reason": reason}


def _log(log_path: pathlib.Path | None, line: str) -> None:
    if log_path is None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def enqueue_fallback(con, body: str, dedupe_key: str, reason: str, now: datetime.datetime) -> bool:
    """失败回退：写一条 QQ 私聊的 outbox 行（同一文本）。已存在同键则不动。"""
    cur = con.execute(
        """insert or ignore into outbox(to_channel, body, would_send_at, sent_at, muted, task_id, event,
                                        due_date, reason, dedupe_key, trigger)
           values ('qq-dm', ?, ?, NULL, 0, NULL, 'toast_fallback', NULL, ?, ?, NULL)""",
        (body, now.astimezone(TZ).isoformat(timespec="seconds"), f"toast_failed:{reason}"[:60],
         dedupe_key))
    con.commit()
    return cur.rowcount == 1


def send_with_fallback(con, title: str, body: str, tag: str, dedupe_key: str,
                       now: datetime.datetime | None = None, **kwargs) -> dict:
    """弹窗；失败则**同时**留日志与 outbox 回退行（Armand 2026-12-02 01:44 的判据）。"""
    now = now or datetime.datetime.now(TZ)
    res = show(title, body, tag=tag, now=now, **kwargs)
    res["fallback_enqueued"] = False
    if not res["sent"] and not res["deferred"]:
        text = f"{title}\n{body}"
        res["fallback_enqueued"] = enqueue_fallback(con, text, dedupe_key, res["reason"] or "unknown", now)
    return res
