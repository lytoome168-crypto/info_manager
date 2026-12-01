"""本地 3B 模型 adapter 骨架（**不启用**）。

设计 v1.0：模型只在本机跑、权重只下载不外发；derive 默认走 rules（确定性替身），
只有显式 `--derive=model` 且权重存在、sha 与 FROZEN 一致时才可能启用。

当前没有权重（下载由 carter 的独立任务线做，14:00 之后），所以：
- `LocalModel.available()` 返回 False；
- 任何尝试生成都会抛 `ModelUnavailable`，而不是"静默返回空"——静默回退就是假绿。
"""
from __future__ import annotations

import hashlib
import pathlib

DEFAULT_PATH = pathlib.Path(r"D:/models/qwen2.5-3b-instruct-q4/qwen2.5-3b-instruct-q4_k_m.gguf")


class ModelUnavailable(RuntimeError):
    """权重缺失 / sha 不符 / 未启用。调用方必须当失败处理，不许回退成空字符串。"""


def sha256_of(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class LocalModel:
    def __init__(self, path: pathlib.Path | str = DEFAULT_PATH, expected_sha: str | None = None,
                 enabled: bool = False, manifest: pathlib.Path | str | None = None) -> None:
        self.path = pathlib.Path(path)
        self.manifest = pathlib.Path(manifest) if manifest else None
        self.expected_sha = expected_sha or self._read_manifest()
        self.enabled = enabled

    def _read_manifest(self) -> str | None:
        """从 `sha256sum` 格式的清单读权重哈希：`<64hex>  <filename>`。

        只认正规格式：第一列必须是 64 位十六进制。**不是就抛错**——
        否则 "把 MODEL.sha256.ref（key<TAB>value）当清单传进来" 会被解析成
        sha=weight_file，然后报 "sha 不匹配"，把排查方向带偏到"权重坏了、重下 2GB"。
        """
        if not self.manifest or not self.manifest.exists():
            return None
        import re as _re

        hex64 = _re.compile(r"^[0-9a-f]{64}$")
        for line in self.manifest.read_text(encoding="utf-8").splitlines():
            parts = line.strip().split()
            if len(parts) < 2 or parts[1].lstrip("*") != self.path.name:
                continue
            if not hex64.match(parts[0]):
                raise ModelUnavailable(
                    f"manifest 格式不符：{self.manifest} 期望 `<sha256>  <{self.path.name}>`，"
                    f"但第一列是 {parts[0]!r}（MODEL.sha256.ref 是给 FROZEN 的记录，不是清单）")
            return parts[0]
        return None

    def available(self) -> bool:
        return self.enabled and self.path.exists()

    def check(self) -> dict:
        """报告状态；不抛异常（供报告与判据用）。"""
        info = {"path": str(self.path), "exists": self.path.exists(), "enabled": self.enabled,
                "size": self.path.stat().st_size if self.path.exists() else 0,
                "sha_ok": None}
        if self.path.exists() and self.expected_sha:
            info["sha_ok"] = sha256_of(self.path) == self.expected_sha
        # 三态：None 表示"没校验"（权重不存在或未配 expected_sha），不是 False/True 二选一
        info["sha_required_missing"] = bool(self.path.exists() and not self.expected_sha)
        return info

    def generate(self, prompt: str, *, max_tokens: int = 512) -> str:
        """占位实现：没有权重时显式失败。接上 llama.cpp/ollama 时替换这里，接口不变。"""
        if not self.enabled:
            raise ModelUnavailable("model path disabled (derive 默认走 rules)")
        if not self.path.exists():
            raise ModelUnavailable(f"weights not found: {self.path}")
        if not self.expected_sha:
            # 权重存在但没配 sha：拒绝跑，否则"校验过"是假的（Armand 10:28 的提醒）
            raise ModelUnavailable("expected_sha not configured; refusing to run unverified weights")
        if sha256_of(self.path) != self.expected_sha:
            raise ModelUnavailable("weights sha256 mismatch (FROZEN)")
        raise ModelUnavailable("no inference backend wired yet (adapter skeleton only)")
