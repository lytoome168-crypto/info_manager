"""派生应用层：C10 的单一路径。

规则（对应 Armand 的 H1~H6，17:05 修三处）：
H1 payload 是渲染源。三份东西分开（C10g）：
   base            派生算出来的值
   overrides       用户写的值（只放用户写的，系统绝不往里写）
   pinned_defaults 钉住但用户没改值时沿用的 base 值（系统生成，可审计）
   payload = merge(base, pinned_defaults, overrides)   —— 用户写的永远最后覆盖
   "钉住"与"改过"是两件事；钉住但不改值不抛异常。
   - 契约违规抛 DeriveContractError，不用 assert（python -O 会剥掉断言，路径会静默）。
H2 md 每行带稳定锚点 `<!-- f:<field> pinned=<0|1> -->`。
H3 cache-hit 与 cache-miss 调用同一个 apply()。
H4 源失效：保留值 + 标 invalidated；原因三选一都必须可达（row_gone / hash_mismatch / missing_pages）。
   owner_authored 无 cites，永不失效。
H5 pinned=1 且 invalidated=1：值照常显示 + `⚠ 已失效`。
H6 导出前校验文件未被外部修改；被改过 abort（退码 6）。
时间一律带 +08:00。
"""
from __future__ import annotations
import json, hashlib, os, tempfile, datetime

EXIT_EDIT_CONFLICT = 6
TZ = datetime.timezone(datetime.timedelta(hours=8))
REASONS = ("row_gone", "hash_mismatch", "missing_pages", "row_changed")

class DeriveContractError(Exception):
    """派生契约违规（不是断言，-O 下也照样抛）。"""

def now() -> str:
    return datetime.datetime.now(TZ).isoformat(timespec="seconds")

def merge(base: dict, overrides: dict) -> dict:
    out = dict(base); out.update(overrides or {}); return out

def apply(data: dict) -> dict:
    base = dict(data.get("base") or {})
    overrides = dict(data.get("overrides") or {})          # 用户写的，不往里补任何系统值
    pinned = list(data.get("pinned_fields") or [])
    pinned_defaults = {}
    for f in pinned:                                        # 钉住但用户没改值 -> 锁定首次见到的 base 值
        if f not in overrides:
            pinned_defaults[f] = base.get(f)
    payload = merge(base, pinned_defaults)
    payload.update(overrides)                               # 用户写的最后覆盖
    for f in pinned:
        expect = overrides[f] if f in overrides else pinned_defaults[f]
        if payload.get(f) != expect:
            raise DeriveContractError(f"pinned field {f}: payload {payload.get(f)!r} != expected {expect!r}")
    out = dict(data)
    out["overrides"] = overrides                             # 保持"只放用户写的"
    out["pinned_defaults"] = pinned_defaults
    out["payload"] = payload
    assert_invariant(out)
    return out

def assert_invariant(data: dict) -> None:
    """H1 自证（独立可调用，便于负控）：payload 必须等于 base+pinned_defaults+overrides 的合并，
    且用户 overrides 最后覆盖、pinned 字段值必须来自 overrides 或 pinned_defaults。"""
    base = dict(data.get("base") or {})
    defaults = dict(data.get("pinned_defaults") or {})
    overrides = dict(data.get("overrides") or {})
    expect = merge(base, defaults)
    expect.update(overrides)
    if data.get("payload") != expect:
        raise DeriveContractError(f"payload {data.get('payload')!r} != expected {expect!r}")
    for f in data.get("pinned_fields") or []:
        want = overrides[f] if f in overrides else defaults.get(f)
        if (data.get("payload") or {}).get(f) != want:
            raise DeriveContractError(f"pinned field {f} lost")

def render_md(title: str, items: list[dict]) -> str:
    lines = [f"# {title}", ""]
    for it in items:
        inv = " ⚠ 已失效" if it.get("invalidated") else ""
        if it.get("item_id"):
            lines.append(f"<!-- item:{it['item_id']} -->")
        for field, value in it["payload"].items():
            pinned = 1 if field in it.get("pinned_fields", []) else 0
            lines.append(f"{field}: {value}{inv}  <!-- f:{field} pinned={pinned} -->")
        lines.append("")
    return "\n".join(lines)

def _sha(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except FileNotFoundError:
        return None

def export_atomic(path: str, content: str, expected_prev_sha: str | None) -> int:
    if _sha(path) != expected_prev_sha:
        return EXIT_EDIT_CONFLICT
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".md-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)
    return 0

PRIORITY = {"not_found": "row_gone", "hash_mismatch": "hash_mismatch", "missing_pages": "missing_pages"}
_ORDER = ("row_gone", "hash_mismatch", "missing_pages")

class ReviveBlocked(Exception):
    """存在未处理冲突时不允许 revive（C17c，Carter 18:32 硬版）。"""


def invalidate_by_cites(item: dict, check) -> tuple[dict, dict]:
    """check(cite) -> 'resolved'|'not_found'|'hash_mismatch'|'missing_pages'，或 (status, detail)

    返回 (item, stats)；stats 含 checked / without_sent_at / resolved / 各原因计数。
    """
    stats = {"checked": 0, "without_sent_at": 0, "resolved": 0, "not_found": 0,
             "hash_mismatch": 0, "missing_pages": 0, "disambiguated_by_hash12": 0}
    if item.get("origin") == "owner_authored":
        return item, stats
    reasons = []
    for c in item.get("cites") or []:
        stats["checked"] += 1
        if not (c.get("sent_at") or ""):
            stats["without_sent_at"] += 1
        got = check(c)
        status, detail = got if isinstance(got, tuple) else (got, None)
        if detail and detail.get("disambiguated_by") == "hash12":
            stats["disambiguated_by_hash12"] = stats.get("disambiguated_by_hash12", 0) + 1
        if status == "resolved":
            stats["resolved"] += 1
        elif status in PRIORITY:
            stats[status] += 1
            reasons.append(PRIORITY[status])
        else:
            raise DeriveContractError(f"unknown cite status {status!r}")
    if not reasons:
        return item, stats
    reason = next(r for r in _ORDER if r in reasons)     # 最坏的那个胜出
    out = dict(item)
    out["invalidated"] = True
    out["invalidated_at"] = now()
    out["invalidated_reason"] = reason
    return out, stats
