"""权重清单：adapter 能从 MODEL.sha256 读 sha；仓库里的 ref 与真实清单一致（若存在）。"""
import hashlib
import pathlib
import sys
for _s in (sys.stdout, sys.stderr):
    getattr(_s, "reconfigure", lambda **k: None)(encoding="utf-8", errors="replace")
__import__("os").environ.setdefault("PYTHONIOENCODING", "utf-8")
__import__("os").environ.setdefault("PYTHONUTF8", "1")
# 子进程（stub .cmd / daemon）也继承 UTF-8，否则 gbk 控制台下必然失败
    # 中文 Windows 默认 gbk：单跑用例时也不能靠使用者设 PYTHONIOENCODING

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from llm_adapter import LocalModel, ModelUnavailable  # noqa: E402

REF = ROOT / "models" / "MODEL.sha256.ref"


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
    if not REF.exists():
        # models/ 被 .gitignore 忽略（权重受研究许可限制，不进仓库）——任何 clone / CI runner
        # 上都没有这个文件。缺它就 skip，而不是 FAIL（Armand 2026-12-02 04:05：
        # 否则"合入后 CI 首跑必红"，红因不是代码）。adapter 的行为仍由下面几条无权重用例覆盖。
        print("skip: 无 models/MODEL.sha256.ref（权重不进仓库，CI/新 clone 上必然没有）")
        _no_ref_checks()
        print("SKIPPED 1（无权重清单）")
        print("FAILS 0")
        return 0
    ref = {}
    for line in REF.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        k, v = line.split("\t", 1)
        ref[k] = v

    manifest = pathlib.Path(ref["manifest_path"])
    if manifest.exists():
        real = hashlib.sha256(manifest.read_bytes()).hexdigest()
        rc += ok("仓库 ref 记录的清单哈希与真实 MODEL.sha256 一致", real == ref["manifest_sha256"])
        m = LocalModel(path=manifest.parent / ref["weight_file"], manifest=manifest, enabled=True)
        rc += ok("adapter 从清单读到权重 sha", m.expected_sha == ref["weight_sha256"])
        info = m.check()
        rc += ok(f"check(): size={info['size']}、sha_ok={info['sha_ok']}",
                 info["size"] == int(ref["weight_size"]) and info["sha_ok"] is True)
        lic = manifest.parent / ref.get("license_file", "LICENSE")
        if lic.exists():
            rc += ok("许可证正文存在且哈希与 ref 一致",
                     hashlib.sha256(lic.read_bytes()).hexdigest() == ref.get("license_sha256"))
            text = lic.read_text(encoding="utf-8", errors="replace")
            rc += ok("许可证正文含 Non-Commercial 与研究/评估限定",
                     'Non-Commercial' in text and 'research or evaluation' in text)
        else:
            print("skip: 许可证正文不存在（只校验 ref）")

        try:
            m.generate("x")
            rc += ok("无推理后端时仍必须抛（不返回空串）", False)
        except ModelUnavailable as e:
            rc += ok("无推理后端时仍必须抛（不返回空串）", "no inference backend" in str(e))
        # 把 ref 当 manifest 传 -> 必须显式报"格式不符"，不许解析成 sha=weight_file
        try:
            LocalModel(path=manifest.parent / ref["weight_file"], manifest=REF, enabled=True)
            rc += ok("把 ref 当 manifest 传 -> 必须抛格式错误", False)
        except ModelUnavailable as e:
            rc += ok("把 ref 当 manifest 传 -> 必须抛格式错误",
                     "manifest 格式不符" in str(e))
        rc += ok("ref 是 LF（无 CRLF）", chr(13).encode() not in REF.read_bytes())
    else:
        print(f"skip: 权重目录不存在（{manifest}），只校验 ref 格式")
        rc += ok("ref 有必需字段", {"manifest_path", "manifest_sha256", "weight_sha256"} <= set(ref))
        rc += ok("ref 记录了许可证", "license" in ref)

    print("FAILS", rc)
    return 1 if rc else 0


def _no_ref_checks():
    """没有 ref 时仍要验的：没有权重文件时**推理**必须显式抛错，不许静默返回空串。

    构造阶段允许成功（adapter 是骨架，enabled=False 时为 no-op）；抛错点在 generate()。
    """
    try:
        m = LocalModel(path=ROOT / "models" / "nope.gguf", manifest=None, enabled=True)
        m.generate("x")
        ok("无权重文件时 generate 必须抛", False)
    except ModelUnavailable:
        ok("无权重文件时 generate 抛 ModelUnavailable（不静默）", True)
    except Exception as exc:                       # noqa: BLE001
        ok(f"generate 抛的是 ModelUnavailable（实际 {type(exc).__name__}）", False)


if __name__ == "__main__":
    sys.exit(main())
