# C5 / C6 改写预注册（本地模型路径，尚未实现）

设计 v1.0 已把"本地 3B 模型"列为下一步（权重未下载，选型等 owner）。本文先把**判据改写**写死，
避免换模型那天顺手保留"逐字节相同"而变成一次假绿。

## 现状（`derive --rules`，确定性替身）

- C5：同一 fingerprint 第二次运行 → `cache_hit`，且输出与第一次**逐字节相同**；
- C6：清 `runs`+`derived` 后重跑 → 允许不同，但两次都要进 `runs`，且能 diff 出变化。

## 换模型后的改写（预注册，Carter 2026-12-01 00:55 收下 Armand 的判法）

**C5′（缓存命中不出模型）**
```
runs.model_called 计数：缓存命中时不得增加。
只断言"返回了旧 payload"不算 —— 它无法区分"没调模型"和"调了又丢弃"。
```
实现要求：
1. `runs.model_called` 是**累计调用次数**（不是布尔）；命中路径必须显式不调用、不加计数；
2. 测试：连续两次同 fingerprint 运行 → 第二次 `model_called` 与第一次相同；
3. 反向负控：故意在命中路径调用一次模型 → 计数增加，测试必须红。

**C6′（无缓存重算可解释）**
```
允许两次输出不同；但必须：
  (a) 两次都进 runs（input_sha / prompt_sha / derive_version / model_id / quant / model_called）；
  (b) derive diff 能逐项列出变了哪几条；
  (c) fingerprint 含 model_id 与量化档（Q4 与 Q8 不得共享 fingerprint）。
```

## fingerprint 变更（换模型时）

```
sha256(JSON{contract_version, prompt_sha, input_sha, derive_version, today_local,
            model_id, quant})
```
`rules` 路径写 `model_id="rules"`、`quant=null`，因此旧 fingerprint 不会与新模型路径相撞。

## adapter 骨架（已建，不启用）

`llm_adapter.py`：`LocalModel(path, expected_sha, enabled=False)`。
- `available()` = 已启用 且 权重存在；
- `generate()` 在未启用 / 权重缺失 / sha 不符 / 未接推理后端时**一律抛 `ModelUnavailable`**，
  **不静默返回空字符串**——静默回退就是假绿；
- `check()` 只报告状态（不存在、大小、sha 是否匹配），供报告与判据用，不抛异常。

接后端（llama.cpp / ollama）时只换 `generate()` 内部，接口不变；届时 C5′ 的 `model_calls_delta` 由调用处计数。

## 权重文件（清单式冻结）

权重 2,104,932,768 字节、sha256 `626b4a66…5c62d`，**不进 FROZEN 全量清单**；FROZEN 只记
`models/MODEL.sha256.ref`（其中含 `D:/models/.../MODEL.sha256` 的哈希）。校验链：
`FROZEN` → `MODEL.sha256` → 权重。

**许可证**：Qwen Research License，正文 `LICENSE`（sha256 `ef52482b…32d0f9`）在模型目录并记进
`models/MODEL.sha256.ref`；条款原文 `"Non-Commercial" ... research or evaluation purposes only`、
`If you are commercially using the Materials, you shall request a license from us`。
商用需另向阿里云取得授权；对外使用前先告知 owner。

## 权重文件（旧）

模型权重进 `FROZEN.sha256`（否则"同一版本"没有意义）。**下载需 owner 授权**，当前未下载、未引用。
