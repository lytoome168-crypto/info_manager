"""群配置（R1/R2）：每群单独配置、新群默认静默可改、跨群不继承。

三态：
  unset         从未设置过（新群进库前就是这个状态；行为等同"只收集"但**有意区分**）
  collect_only  只收集，不出声
  audible       可出声（相关度高时才弹，见 decide()）

候选集与弹窗分离（R2）：相关度高的公告即使群是"安静"的，也必须进候选集，只是不弹。
"""
from __future__ import annotations

import sqlite3

STATES = ("unset", "collect_only", "audible")


def state_of(con: sqlite3.Connection, platform: str, conv_id: str) -> str:
    row = con.execute("select state from groups where platform=? and conv_id=?",
                      (platform, conv_id)).fetchone()
    return row[0] if row else "unset"


def set_state(con: sqlite3.Connection, platform: str, conv_id: str, state: str,
              at: str, note: str | None = None) -> None:
    if state not in STATES:
        raise ValueError(f"bad state: {state}")
    con.execute("""insert into groups(platform, conv_id, state, updated_at, note)
                   values (?,?,?,?,?)
                   on conflict(platform,conv_id) do update set
                     state=excluded.state, updated_at=excluded.updated_at, note=excluded.note""",
                (platform, conv_id, state, at, note))


def decide(con: sqlite3.Connection, platform: str, conv_id: str, related: bool) -> dict:
    """返回 {state, collect, candidate, popup}。

    - collect：是否收进档案（三态都收——"没设置"不等于"不收"）
    - candidate：是否进候选集（相关度高才进；与群是否安静无关）
    - popup：是否弹给 owner。**R2′：相关性高于静默** —— related 时无视群设置直接弹；
      不相关时只有 audible 才弹。
    """
    state = state_of(con, platform, conv_id)
    return {"state": state, "collect": True, "candidate": bool(related),
            "popup": bool(related) or state == "audible"}
