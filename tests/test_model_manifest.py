"""权重清单：adapter 能从 MODEL.sha256 读 sha；仓库里的 ref 与真实清单一致（若存在）。"""
import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from llm_adapter import LocalModel, ModelUnavailable  # noqa: E402

REF = ROOT / "models" / "MODEL.sha256.ref"


def ok(label, cond):
    print(("ok   " if cond else "FAIL ") + label)
    return 0 if cond else 1


def main():
    rc = 0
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


if __name__ == "__main__":
    sys.exit(main())
