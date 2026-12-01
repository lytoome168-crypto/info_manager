# profile-mvp 骨架

个人人物档案程序的骨架。**不含真数据、不含发送通道**，只被合成夹具驱动。

基准：`FROZEN.sha256`（`python freeze.py --check-only` 报文件 sha；`sha256sum -c` 验内容）。
判据一律以 `FROZEN.sha256` 指向的这份为准，聊天里的 sha 列表会腐烂。

## 三条"机制必须显式"的规矩

这三条都来自实际踩过的坑，不是风格偏好。

1. **判据依赖的机制不能随运行模式变。** 用 `assert` 表达不变量的代码在 `python -O` 下会被整体剥掉，
   判据随之消失而没人发现。契约违规一律抛 `DeriveContractError`（普通 Exception），并保留
   `python -O tests/...` 的跑法。
2. **允许集合写成常量，不写成注释。** `C17_ALLOWED_FIELDS` / `C17_ALLOWED_FIELDS_RESOLVED = set()`
   是代码；若只写在文档或注释里，下一次改动就会与它不一致，而测试仍绿。
3. **事务边界要么全程自己管，要么全交给驱动，不混。** 显式 `BEGIN` 与 sqlite3 的隐式事务混用会得到
   `cannot start a transaction within a transaction`；本项目统一交给驱动（一次 `commit`，异常 `rollback`）。

## 模型与许可

- 权重**不进** `FROZEN.sha256` 全量清单（2GB 会让 `sha256sum -c` 每次多几秒到几十秒）。
  校验链：`FROZEN`（几行文本）→ `D:/models/qwen2.5-3b-instruct-q4/MODEL.sha256` → 权重文件；
  仓库里只留 `models/MODEL.sha256.ref`（记清单哈希、权重哈希、大小、许可）。
- 权重只在本机、只下载不外发；`llm_adapter` 未启用，缺 `expected_sha` 或 sha 不符一律**拒跑**。
- **许可证**：Qwen Research License（正文在模型目录 `LICENSE`，sha256 `ef52482b…32d0f9`，
  已记进 `models/MODEL.sha256.ref`）。条款原文要点：`"Non-Commercial" shall mean for research or
  evaluation purposes only`；`If you are commercially using the Materials, you shall request a license from us`。
  **商用需另向阿里云取得授权**；任何对外使用前必须先告知 owner。

## 其它硬规矩

- `sent_at` 与 `captured_at` 分开存，**`captured_at` 永不替代 `sent_at`**；`served_at >= max(captured_at)`。
- `hash12` 原样存，**绝不自己重算**；正文变了但源 hash 没变 → no-op。
- 记录主键是四元组；`sent_at IS NULL` 的行另有部分唯一索引，否则 SQLite 的 PK 对 NULL 不去重。
- 派生项 `origin=owner_authored` 才允许空 `cites`；其余空 cites 由 DB CHECK 拒绝。
- `invalidated` 三件套互斥：0 时 at/reason 必须空；1 时两者必须非空。
- 复活是**终态**：不自动回 0，只能 `revive_item()` 显式执行并写 `audit_log`。
- 报告层字段（`disposition`、`platform_evidence`、`human_note`）不改写库语义。
- `coverage: partial|unknown` 是**相对平台全局分母**；数据信封另带 `scope: account_visible`——
  QQ/钉钉在账号可见范围内完整、微信是 most+incremental。**不要用"采集不全"描述 QQ/钉钉。**

## 文件

| 文件 | 作用 |
|---|---|
| `schema.sql` | 10 表：records / record_conflicts / watermarks / derived / tasks / learning / runs / outbox / person_link / audit_log |
| `preflight.py` | 建库前置：SQLite 版本 + JSON1 |
| `importer.py` | C4 三分类导入（先查 hash 再分类），冲突留档 + 退码 3 |
| `derive_apply.py` | C10：base/overrides/pinned_defaults 三分、payload 自证、md 锚点、导出退码 6 |
| `verify_cites.py` | `verify --cites`：四态 + disposition + 显式复活 + 审计 + C17 允许集合 |
| `intent_norm.py` | 去重归一化的唯一基准 |
| `freeze.py` | 生成 FROZEN.sha256（LF、原子写、两连自检、输出自身 sha） |

## 跑

```
python preflight.py
python tests/schema_negative.py
python tests/test_importer_c4.py
python tests/test_c10.py
python tests/test_verify_cites.py
python tests/test_c17_scope.py
python freeze.py
```
