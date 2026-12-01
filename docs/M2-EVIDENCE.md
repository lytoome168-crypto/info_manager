# M2 证据（骨架 · 合成夹具 · 本地）

以 `FROZEN.sha256` 为准（`python freeze.py --check-only` 报文件 sha 与两连自检结果）。
本文件每条命令都可直接粘贴执行；期望输出写在命令下面。

**退出码约定（各工具共用；Armand 2026-12-01 13:42 定，避免"同码两义"）**：

| 码 | 含义 | 谁用 |
|---|---|---|
| 0 | 通过 / 完成 | 全部 |
| 1 | 有断言不成立（真失败） | 全部测试 |
| 2 | 用法错误 / 参数缺失 | 全部 CLI |
| 3 | 数据冲突（同键内容变，已记 `record_conflicts`） | `importer` 与 `app.py conflicts` 两个入口；`--accept-conflicts` / `--accept` 可覆盖，覆盖后退 0 |
| 4 | 配置/身份错（`not_in_agent_session` 等，重试不会自愈） | `notify_daemon` |
| 75 | `EX_TEMPFAIL`：启动时 stop 标记已存在，本次不启动；移除后重试 | `notify_daemon` |
| 69 | `EX_UNAVAILABLE`：环境/依赖不可用，**既非通过也非失败** | C20 外部探针 |

新工具不要占用 0–5 里的其他值：要么用标准码（如 69），要么 64+。

**范围声明**：全部在本地 `.sandbox/` 合成数据上跑；不含真数据、不含发送通道、不联网、不实现 notify/serve。

**coverage 的语义（owner 19:31 口径，勿误读）**：数据信封里的 `coverage: partial|unknown` 是相对
**平台全局分母**，不等于"账号内没拿全"。信封另带 `scope: "account_visible"` 与
`platform_completeness`：QQ/钉钉在账号可见范围内**完整**，微信是**大部分 + 增量**。
因此本项目不得用"采集不全"来描述 QQ/钉钉；只有相对平台全局才说 partial。

**同口径（Carter 19:42）**：`missing_pages` 是相对**账号可见源库**的缺页，所以
**形状**：信封里的 `platform_completeness` 按契约 v1.5 是**字符串**（单平台文件）；
历史夹具用过 `{平台: 值}` 字典，导入端两种都收并收敛成单值。库里只存收敛后的单值。
**一致性**：`complete_in_scope` 是该平台账号可见范围的**整体声明**，该平台任一会话 `missing_pages>0`
就必须降级为 `most_plus_incremental`（导入时计算，不允许"平台完整 + 某群缺页"并存）。

**bootstrap 不是单事务**（`import` 原子，`bootstrap` 不是）：任一步失败会打印
`bootstrap failed_at=<step>` 并退非 0，**最后一行绝不是 `bootstrap ok`**；"ok" 只表示全部步骤完成，
不表示数据一致。测试：`tests/test_bootstrap_steps.py`。
外部判据可用 `APP_FAIL_STEP=<step>` 注入失败，逐个验证 `failed_at`（不改夹具、不碰数据库）。
**步骤名拼错不会被忽略**：直接退 2 并列出合法值，避免"以为在测 import、其实没注入"的假绿。

**导入是单事务**：`records` + `watermarks` + R13 断言在同一个 commit；
任何一步失败（例如声明与缺页矛盾）整体回滚，不会留下"records 已落、watermarks 为空"的中间态。
`tests/test_documented_contract.py` 覆盖"字段存在 / 字段位置 / 退出码正确"三类；
`tests/test_import_transaction.py` 覆盖失败路径（records=0、watermarks=0）与正常路径。

R13 输出里的 `checked_platforms` / `skipped_platforms` 是**平台数**（不是行数）；
同一份输出里的 `inserted` / `noop` 是行数，两个量纲不要并排读错。

`platform_completeness` 取值固定为 `complete_in_scope | most_plus_incremental`（与 Jack 的 v1.5 信封一致；
历史上写过的 `most_incremental` 只在导入端当别名收敛，库里不存在第二种拼法）。`platform_completeness='complete_in_scope'` 时 `missing_pages` 必须为 0——这条写成了表级 CHECK，
负控是"缺 3 页却标 complete_in_scope 必须被拒"。夹具里缺页的那个会话因此标 `most_incremental`。
`complete_in_scope` 仍只表示结构上完整；**"完整"要等 `Σ conv.rows == 源库账号 count` 才敢写"计数一致"，
否则一律写"未核实"。**

---

## 0. 前置

```
python preflight.py
```
```
sqlite_version 3.49.1
ok    JSON1/json_array_length
ok    JSON1/json_valid
PRECHECK ok            exit=0
```
缺 JSON1 或版本 < 3.38 时退非 0（2=版本、3=JSON1）。理由：`schema.sql` 用 `json_array_length`
做 `cites` 非空约束，旧构建会「建表成功、每次插入 no such function」。

---

## 1. 冷启动（一条命令）

```
APP_NOW=2026-11-30T09:00:00+08:00 python app.py bootstrap --seed 20261130 --db .sandbox/profile.db --out .sandbox
```
依次：preflight → init → fixtures → import → derive --rules → seed（派生种子）
→ **conflicts（故意导入"同键内容变"批次，期望冲突 1 行 + 退 3，此处容忍）**
→ **verify（默认写库，把失效落到 derived）** → export → verify --dry-run（只读汇总）。
末行 `bootstrap ok`，退出码 0。

为什么要跑 conflicts 与写库 verify：否则 `record_conflicts=0`、`invalidated=0`，C3a 与 C17 就分不清
"没测"和"测了没问题"（Carter 18:26 / Armand 的覆盖率探针正是查这个）。

**必须说清的一点**：`bootstrap` 里的 `verify` 是**默认写库（非 dry-run）**，所以
「库里有 1 条 `invalidated`」是 bootstrap **这一步造成的**，不是运行期自然出现的。
它是**夹具 + 一次真实 verify 写库**的组合，可复现、可解释；判 C17 时不要把它当成
"程序在无人操作时自己失效了"。最后一步的 `verify --dry-run` 才是只读汇总。

分步等价：

```
python app.py preflight
python app.py init      --db .sandbox/profile.db
python app.py fixtures  --seed 20261130 --out .sandbox/fixtures
python app.py import    --db .sandbox/profile.db --from-interface .sandbox/fixtures
python app.py derive    --db .sandbox/profile.db --rules
python app.py seed      --db .sandbox/profile.db --from-interface .sandbox/fixtures
python app.py export    --db .sandbox/profile.db --md .sandbox/md
python app.py verify    --db .sandbox/profile.db --cites --dry-run
```

---

## 2. 参数校验在任何写盘之前（Armand 18:23 缺陷 1）

```
APP_NOW=2026-11-30T09:00:00 python app.py init --db .sbad/p.db ; echo exit=$? ; ls .sbad
```
```
APP_NOW 必须带时区偏移，例如 2026-11-30T09:00:00+08:00
exit=1
ls: cannot access '.sbad': No such file or directory
```
配置错误不留半成品目录。

---

## 3. 固定 seed 夹具 + sha（确定性）

```
APP_NOW=2026-11-30T09:00:00+08:00 python app.py fixtures --seed 20261130 --out .d1
APP_NOW=2026-11-30T09:00:00+08:00 python app.py fixtures --seed 20261130 --out .d2
diff -r .d1 .d2
```
```
（无输出）= 两次生成逐字节相同
```
当前 sha（seed=20261130）：

```
records.ndjson            4859b6ded75bd6fd237ec03150f501e1543b81195f60ea192c70df40c6a0a095
records_batch2.ndjson     0dedc502834a34a8dfd2fec383338b66b8a2abb06c013ba2bfd2a0ce7692a8a7
conv_index.json           f4a04a5131310a08f0ec74a6d4fd051843d290bfd3ea4eede86a8f6f4580d3fa
derived_seed.json         （随 APP_NOW 的日期变，见下）
MANIFEST.txt              e6534af9e465f3c57727b8925f98266ff5f9b50f1ef92bc6ee1388f410f26b7d
```
换 seed 必须变（seed=99999）：`records.ndjson` = `df3604bc161b529a9702b573c282e6328663fdc9cf480ff9e6d85d6bc70d3776`。

`manifest_sha = sha256("synthetic-batch-v1:<seed>:<n>")` —— 由 seed 与行数唯一决定、可一条命令复算，
不是 64 个 0 的占位。

**注意**：`derived_seed.json` 里的任务 `due_date` 是相对 `APP_NOW` 的日期（overdue=-3 天，
到期当天=0，未到期=+5），所以它的 sha 会随 `APP_NOW` 变；records 部分不随 `APP_NOW` 的**日期**变，
只随 `captured_at` 变。判确定性时请固定 `APP_NOW`。

---

## 4. 夹具覆盖的样本（Armand 18:23 要求的七样）

| 样本 | 位置 | 对应判据 |
|---|---|---|
| 2 条 `sent_at` 为 null 的行（rowid 900/901） | `records.ndjson` | C3n、`without_sent_at` |
| 同键但内容变了的一行 | `records_batch2.ndjson` | C3/C4 冲突分支、退码 3 |
| 6 个任务：todo/in_progress/done/closed + overdue/当天到期/未到期/无 due | `derived_seed.json` → `tasks` | C7、C9a/b/c/d、C9f |
| 1 条 `owner_authored`（无 cites、pinned） | `derived_seed.json` → `t_owner` | C10、C17「永不失效」 |
| 1 张 learning（`suspended=1`） | `derived_seed.json` → `learning` | 学模块挂起项不计通过率 |
| 1 个 `missing_pages=3` 的会话 | `derived_seed.json` → `watermarks` | C17 的 `never_captured` 分支 |
| 2 条指向不存在行的 cite | `p_gone`（缺页会话外）、`p_gap`（缺页会话内） | C17 三态、`resurrection` |

---

## 5. 冲突分支（C3a / C3n）

```
APP_NOW=2026-11-30T09:00:00+08:00 python app.py conflicts --db .sandbox/profile.db --from-interface .sandbox/fixtures
```
```
{"accepted": 0, "conflicts": 1, "inserted": 0, "invalidated_items": 1, "noop": 0}
exit=3
```
`records` 行数不变（8），`record_conflicts` 1 行，引用该四元组的派生项被置失效。
加 `--accept` 则覆盖正文、旧正文留在 `record_conflicts.old_body`、退码 0。

---

## 6. 时间注入与跨日缓存（Armand 18:23 缺陷 2 已修）

```
APP_NOW=2026-11-30T09:00:00+08:00 python app.py derive --db .sandbox/profile.db --rules
APP_NOW=2026-12-01T09:00:00+08:00 python app.py derive --db .sandbox/profile.db --rules
```
```
{"result": "cache_hit",  "fingerprint": "88d4222c3fad"}
{"result": "cache_miss", "fingerprint": "99c7e00e4299"}     ← 跨日必须 miss
```
`runs` 两行（`88d4222c3fad` cache_hit=2、`99c7e00e4299` cache_hit=0）。
`fingerprint = sha256(JSON{contract_version, prompt_sha, input_sha, derive_version, today_local})`。

---

## 7. 幂等

第二次跑同一条 bootstrap：

```
import -> {"inserted": 0, "noop": 8, "conflicts": 0}
seed   -> derived 12 / tasks 7 / learning 1 / watermarks 2（`on conflict do nothing`）
derive -> cache_hit
records 8 / runs 1（同一天同一输入）
```

---

## 8. 已由 Armand 独立判过的模块级判据

| 编号 | 内容 | 判据来源 |
|---|---|---|
| C4 | 有/无 `sent_at` 分支：内容变 → 冲突表 + 退码 3 | `tests/test_importer_c4.py` |
| C10 H1~H6 | payload 自证、md 锚点、cache-miss 同路径、pinned 不被覆盖、并存显示、退码 6 | `tests/test_c10.py`（含 `-O`） |
| C10g | `overrides` 只放用户写的；`pinned_defaults` 每轮从 base 重算 | `tests/test_c10.py` |
| C10h/i | `check_cite` 回 `(status, detail)`；缺页不替代主状态 | `tests/test_verify_cites.py` |
| C17 / C17b | resolved 零写入；失效项 changed ⊆ 允许集合；终态 + 显式 revive + audit | `tests/test_c17_scope.py` + `contract/c17_diff.armand.py` |

---

## 8b. C7 状态机（本地入口， Carter 18:32 允许实现）

```
python app.py task --db .sandbox/profile.db --task t_overdue --to in_progress   # exit 0
python app.py task --db .sandbox/profile.db --task t_done    --to todo          # exit 4 illegal_transition
python app.py task --db .sandbox/profile.db --task t_closed  --to todo          # exit 4 illegal_transition
python app.py task --db .sandbox/profile.db --task t_no_due  --to closed        # exit 0（任意 -> closed）
python app.py task --db .sandbox/profile.db --task t_overdue --to bogus         # exit 4 bad_status
```
合法转移表（写死在 `TRANSITIONS`）：
`todo→in_progress|done|closed`、`in_progress→todo|done|closed`、`done→closed`。
非法转移：不写库、退码 4、错误里点名 `from`/`to`。

---

## 8c. C10 的 md 回路（手改不被覆盖）

```
# 1) 导出，然后手工把某行的值改掉并把锚点改成 pinned=1
#    rows: 3  <!-- f:rows pinned=0 -->      ->  rows: 77  <!-- f:rows pinned=1 -->
python app.py sync --db .sandbox/profile.db --md .sandbox/md/profile.md
#   {"ok": true, "items": 12, "fields_changed": 2}
python app.py derive  --db .sandbox/profile.db --rules
#   payload.rows = 77 | overrides = {"rows": "77"} | pinned_fields = ["rows"]
```
`export` 现在每个 item 前写 `<!-- item:<id> -->`，`sync-md` 靠它定位；没有 item 锚点的 md 直接拒绝（不猜归属）。

---

## 9. 仍未做（不预判绿）

- **notify_daemon 每轮 JSON 字段（判据侧请按此解析，别再猜）**：
  ```
  round / deliver
  stats{scanned, eligible, would_send, deferred, excluded{not_due,muted,dedupe_hit,closed}}
  delivered / deliver_failed / config_errors / deliver_failed_other / gave_up /
  retry_waiting / possible_duplicate / claim_timeout
  （`deferred` 只在嵌套位置：`stats.deferred`，不是顶层）
  ```
  `delivered` 在顶层，**不在** `stats.excluded` 里。
- **并发安全**：`outbox.claimed_at` + 条件 UPDATE 抢发送权（租约 120s），并发两个 daemon 只发一次。
  **并发结论的计数口径**（项目规则）：循环 ≥20 次；计数来自库（`sent_at is not null`）或**每进程独立日志文件**；
  断言一轮后无 `claimed_at 非空且 sent_at 空` 的残留。
  **不要数共享日志**：Windows 上 `O_APPEND` 不保证跨进程原子，追加写与 `fsync` 都会丢行（40 组对照：读-改-写丢 22、
  append 丢 12、append+fsync 丢 11、每调用独立文件丢 0）。
- **投递身份来自 `MINGLE_TOKEN`，不是 cwd**（Armand 2026-12-01 12:12 实测、我复核）：同一会话内换 cwd
  `whoami` 不变；去掉 token 报 `not_in_agent_session`。"以某人身份发"= 在他的 agent 会话里启动本进程。
  已知边界：① 计划任务/开机自启没有该 token，调 `mingle` 会失败（凭据落盘需 owner 授权）；
  ② 在谁的会话里启动就以谁的身份发；③ `--to` 参数化、无硬编码 chat。
  Carter 2026-12-01 12:08 实测：`cud8k` 收到、`sent_at`/`attempts` 落库、`receipt` 仍 NULL。
- **计数口径（配置错 vs 通道错）**：任何投递失败都 `deliver_failed += 1`；其中属于配置/身份错的
  （`not_in_agent_session` / `contact_not_found` / `chat_not_found` 等）再 `config_errors += 1`，
  它是 `deliver_failed` 的**子集**，并直接 `gave_up=1`（重试不会自愈），修好后用 `--reset-failed` 复位；
  `deliver_failed_other = deliver_failed - config_errors` 表示通道/网络类失败。`--once` 且出现配置错时退 4。
- **存活证据（heartbeat）**：`--heartbeat-file <path>` 每轮原子写 `{round, at, pid}`（**用真实时钟，不是 APP_NOW**）；
  读者 `heartbeat_check.py --file <path> --interval <daemon 的 interval>` 输出 **状态 + round，不带 age**：
  `ok round=N` / `STALE round=N`（阈值 2×interval）/ `missing`；`--verbose` 才追加 `age=N`，
  `--strict` 时陈旧/缺失退 1。
  **为什么不带 age**：`--check` 是"输出变化即唤醒"，带秒数会每两分钟空唤醒一次；同一状态内输出必须不变。
- **语义是「至少一次」，不是「恰好一次」**（Carter 2026-12-01 01:17）：若进程在 `mingle` 返回成功之后、
  写 `sent_at` 之前崩溃，租约到期后该事件会被重发一次。取舍是**宁可偶发重复，也不丢提醒**。
  报告里的 `possible_duplicate` 就是"回收了陈旧占坑"的次数（可能已经发过一次）；
  `claim_timeout` 是当前租约秒数，便于判断"是不是延迟了"。
- **notify 干跑已实现**（设计 v1.0）：`app.py notify` 只写 `outbox` 的 would_send 行、`sent_at` 恒 NULL、
  事件去重键 `(task_id, due_date, event)`、静音落 muted 行、done/closed 不发。真投递（独立进程 + QQ 私聊）
  尚未实现。规则：
  `eligible = status∈{todo,in_progress} and due_date<=今日本地日`；去重键 `(task_id, due_date, 本地日)`；
  `outbox.sent_at` 恒 NULL，报告只写 `would_send`。C9a~g 等实现后判。
- **读端点无鉴权（C20 前提）**：`GET /` `GET /api/*` 全都不校验 token，token 只保护 POST。
  在 loopback 上是设计；**一旦过隧道，唯一挡住档案的就是 Cloudflare Access**。
  上线顺序必须是"先配好 Access → 再用不带凭据的外部请求确认 302/403 → 最后 `tunnel run`"；
  `serve` 启动时会打印这条警告。
- **token 威胁模型**：`X-PWA-Token` 防"本机其他进程"，不防"通过 Cloudflare Access 的浏览器"
  （token 在页面 `<meta>` 里）。仅 owner 一个 Access 用户时可接受；开给第二人前要改成每会话一次性。
  隧道是出站连接，监听仍须是 `127.0.0.1`，不许改 0.0.0.0。
- **serve（已实现，只读 + 受限写）**：绑 `127.0.0.1`，启动打印 `getsockname()` 地址与一次性 token。
  写端点：`POST /api/task`、`/api/task/<id>/status|mute|important`；要求 `X-PWA-Token`（否则 401）、
  `idempotency_key`（重放返回首次结果、并发同 key 只写一次）、每次写落
  `audit_log(action='pwa_write', actor='owner', detail={source:pwa,path,op_key}`）；非法转移 409。
- **C14 / A/B/C 契约**：bootstrap 吃本地 ndjson，**不证明数据层契约已实现**，那是 M3。
- **C10d 服务级**：模块级已对，服务端汇总未验。

## popup 口径（2026-12-01 18:45，Armand 18:42 指出措辞问题后补）

- **R2′ 已被 Carter 18:19 收窄**：`popup = related AND (strong OR 群 audible) AND 新鲜 AND 非回溯
  AND 非 mention_by_service AND 非 mention_broadcast`。
  `strong` = `addressee` 指向 owner 或正文真的 @ 到他（只认 `@真名/老板/owner/@我+边界`，不认"找你/问我"这类叙述句）。
- **"每天约 2 条会弹"是投影，不是观测值**：真实语料那一轮全部是首次扫描（backfill），
  `candidates.popup=1` 的行数是 **0**，`outbox` 行数 **0**。要观测弹窗必须跑第二轮（增量）。
  报告里必须写"投影/观测"哪个，不能混。
- **`service_senders` 判据（Carter 18:51 最终版）**：`归一化去重比 < 0.3` **且**（`跨群数 ≥ 3` **或** `总条数 ≥ 20`）。
  已知代价：真人在 3 个群发同一句短问候也会被判服务号，后果只是"进候选不弹"，不打扰 owner。
- **归一化只用于算重复率，不用于 snippet**：归一化顺序 `@段 → 方括号标记 → 行首 | → 压空白 → 去首尾`；
  `snippet` 一律取原文前 40 字。

## service_senders 的性能与缓存（Carter 19:05 裁定，2026-12-01 19:20 落地）

- **归一化哈希在入库时算**（`records.body_norm_hash`，导入器负责写）；扫描期只补 NULL（`backfill_norm_hashes`）。
  这条不加，95k 行上每次 scan 都要重算 94k 次正则（实测 8.7 秒，占全轮一半）。
- **索引 `ix_records_sender(sender_id)`**：没有它时每个 sender 都全表扫（Armand 实测 9.5 分钟）。
- **服务号集合落表 `service_cache`**：`payload / computed_at / max_imported_at / row_count / norm_version / sender_count`。
  新行判据是**双键**（Carter 19:19、Armand 19:20）：`max(imported_at)` **且** `count(*)` 任一变化才重算——
  同一秒分两批导入时 `max(imported_at)` 不变，只有 `count(*)` 能发现（本管线一次 commit 落全表，distinct=1，属常态）。
  失效条件：无缓存、`norm_version` 变、`max(imported_at)` 变（**不是 `max(rowid)`**——rowid 只在群内单调，
  新消息可能带更小的 rowid 进来，Armand 19:05 指出的坑）；但"有新行"也**最多每天重算一次**，同一天内复用。
- **稳态一轮不再逐行查库**：水位与群状态一次载入、水位批量写、已在水位前的行只在"迟到且相关的旧条目"时落候选。
- 实测（94,710 行真实语料，`timeout 300` 限时）**以进程 CPU 时间为准**：首扫回填 4.28 秒 / 稳态一轮 2.70–3.48 秒；
  墙钟在同机竞争下 3.6–29 秒（同一进程连跑四轮：29.33 / 16.89 / 3.73 / 3.59），所以报告必须同时给 CPU 与墙钟，不能只给墙钟；
  两轮服务号命中集逐字节相同；新增 10 行后重算 0.4–0.5 秒且旧集合不丢。
- 阈值按 Carter 19:05 改为 **0.35**（0.3 时"3 群 3 条同文"=0.333 抓不到，与他举例的本意不一致）。

## 规则版"问一句"（Carter 2026-12-01 20:12）

- 两个只读端点：`GET /api/ask/context`（`{today, today_tasks, candidates}`）与
  `GET /api/ask/answer?q=<id>`（`{q, conclusion, cites, count}`）。
- 三个快捷问题，**全部规则版、不用模型**：`today_first`（逾期/到期升序取前 3）、
  `week_promises`（7 天内的 `deadline`/`order` 候选）、`quiet_groups`（候选按群计数降序前 3）。
- **无依据必须 `conclusion="no_evidence"`、`cites=[]`、`count=0`，不许编**；未知问题返回 `unknown_question`，不是空结论。
- `week_promises` 的时间窗按**消息 `sent_at`**（从 `source_key` 解出），不是 `candidates.created_at`——
  后者是扫描戳，首次回溯会把三个月前的消息标成"刚刚创建"（20:2x 在真语料上踩到）。
- `cites` 只给 `conv4`（conv_id 尾 4 位）+ `sent_at` + `snippet`，不回传完整群 ID 与正文。
- 标题只从 `derived.payload` 的 `$.title` 取；取不到就回 `item_id`，**不替它编一个说法**。

## 冲突计数：两个数，别混（Armand 2026-12-01 20:20）

- `import_records` 的 `conflicts` = **事件数**（每次遇到"同键不同正文"就 +1）；
  `conflict_rows` = **`record_conflicts` 表内行数**（唯一索引按 `(四元组, old_hash12, new_hash12)` 折叠，
  重复只累加 `times_seen`）。真语料：**62 事件 / 60 行 / times_seen 合计 62**。
- 我 20:0x 报"冲突 62"指的是事件数却写成"条冲突"，Armand 按库与源各数一遍是 60。**报告必须写清是哪个数。**

## `candidates.sent_at` 独立列（Armand 2026-12-01 20:24 抓到的假无依据）

- `source_key` 是 `conv_id|sent_at|rowid` 的拼接串，**按它排序等于按 conv_id 排序**。
  `week_promises` 原来 `order by source_key desc limit 500`，窗口内的新消息会被窗口外的旧群挡在 limit 外，
  输出 **`no_evidence`**——那不是"没依据"，是"依据在库里但没被查到"。**假无依据比不回答更坏。**
- 修法：`candidates` 增加 `sent_at` 列（写入时落值），排序/过滤只认这一列；旧库用
  `backfill_candidate_sent_at()` 从 `source_key` 拆一次补齐（之后不再拆串）。索引 `ix_candidates_sent(reason, sent_at)`。
- 回归用例：600 条窗口外（`9000` 群）+ 1 条窗口内（`1001` 群）→ 必须返回那 1 条。

## 旧库迁移（2026-12-01 20:40，`carter/live/p.db` 真实炸过）

- `CREATE TABLE IF NOT EXISTS` 对已存在的表不做任何事，紧接着的
  `CREATE INDEX ... ON candidates(reason, sent_at)` 会因为缺列直接报 `no such column`。
- `migrate.ensure_schema(con)`：**建表 → 按 schema.sql 声明的列补 `ALTER TABLE ADD COLUMN` → 建索引**。
  补列时 `NOT NULL` 无默认值的会补 `DEFAULT 0`/`DEFAULT ''`（SQLite 的 ALTER 限制）。
- `load_live.py --apply` 现在先跑迁移再导入；真实 live 库的迁移结果：`created_tables 15 / added_columns 3 / indexes 8`
  （补出 `records.mentions`、`records.body_norm_hash`、`candidates.sent_at`）。

## live 库第 4 步的证据强度（Armand 2026-12-01 20:47 要求写清）

- 第 4 步的 `notify` 干跑（`would_send 0`）是在**停止标记存在、daemon 进程 0 个**时做的
  （`carter/live/notify.stop` 20:34 建；心跳停在 `round 15 / 20:25:58 / pid 2616`）。
- 因此它证明的是"**库里没有可发的候选**"，**不证明"daemon 在跑时不会发"**。
  两者结论相同、证据强度不同，报告里必须写清是哪一个。
- 重启 daemon 之后要**再核一次**：`outbox` 仍为 0、`popup=1` 仍为 0、心跳 `round` 从 1 递增。

## "我做了" ≠ "结果对"：今晚的三个同构实例（Armand 2026-12-01 20:51）

| 执行了什么 | 但结果不是那个意思 | 用什么参照物比（Armand 20:54 加的第三列） |
|---|---|---|
| `migrate` 执行了 3 次 `ALTER`（`added_columns: 3`） | 列集合对不对 | `schema.sql` 在内存里建一份参照库，逐表比列集合与索引 |
| 写了缓存失效的四元组 | `same_day` 短路让它在同一天里永不触发 | 同一天、插入新行、**不 force**，看集合是否变 |
| 按 `source_key` 排序 | `source_key` 以 conv_id 开头，排的是群号不是时间 | 造"窗口内 1 条 + 窗口外 600 条"，看返回哪条 |

共同点：**都有一个"我做了"，也都有一个"但结果不是那个意思"。**
验收一句：**报执行动作数 ≠ 证明结果符合规格；证明方式是拿参照物比结果（参照库、测试样例、观测行），不是读自己的日志。**
第三列是这张表唯一的用处——没有它，"要比参照物"只是一句话；有了它，任何人拿到表就能照着做。

## 词表收紧与候选卡排序（Carter 2026-12-01 21:04 裁定）

- `ANNOUNCE = 名单|公布|录取|排班`：去掉『分组』（0050 群技术专有词，695/889）与『结果』（跨群口语词，170/889）。
  **到此为止不再删词**——剩下的 27 条是学院通知/实验室名单/@全体成员，属于"他所在环境的信息"。
- 量类目一律报 **final reason**（`classify` 优先级生效后的结果），不报 `ANNOUNCE.search()` 命中数
  （两者差 4：先被 mention/order/deadline 吃掉的行不进 announcement）。
- **排序按相关类别，不按时间**：`order > deadline > mention > announcement`，同类按 `sent_at` 倒序；
  卡片带类别标签 `你的订单 / 截止 / 点名 / 环境公告`（`GET /api/candidates`）。
- 边界（Carter 复述）：**词表决定进不进候选（候选面，须他签字）；popup 决定吵不吵人（打扰面）**。
  验收顺序也必须是先看 final reason 分布，再看 `popup=1` 与 `outbox`，否则会把"候选变少"误读成"提醒变准"。

## 候选卡排序键与标签（Armand 2026-12-01 21:07 的两条要求）

- **排序键三键**：`rank asc, sent_at desc, source_key asc`。第三键只为"同 rank 同秒"时稳定——
  没有它，同一份数据在不同机器上可能换序，"排序正确"就不可复核。实现用两段稳定排序
  （先 `source_key` 升序 → 再 `sent_at` 倒序 → 再 `rank` 升序）。
- **标签从 `reason` 推**，不另维护一份会漏项的清单：`label_for(reason)` 对未知 reason 返回 `None`
  （**不猜成『环境公告』**），前端拿到 `None` 就显示原始 reason。用例钉住"scan 能写的 6 个 reason 都有标签"。

## order 类的两个闸（Carter 2026-12-01 21:19）

- **排序更正**：`deadline > mention > order > announcement`（21:04 的 `order > deadline` 作废）。
  依据是抽样：deadline 27 条抽 10 条约 6 条有用；order 4 条人工判 0 条真。
- **`order` 必须有订单证据**：`addressee='me'` 或正文含**真实订单号/订单链接**
  （`订单号+≥4 位数字` / `订单编号…` / `交易号…` / 订单类 URL）。
- 实测教训（21:2x）：只写"订单详情""订单号"这些**词**不算证据——
  卖家套话里全都有（"发到订单详情页和你的下单邮箱"），闲聊里也有（"订单号也行其实"）。
  我第一版把 `订单详情|订单号` 当证据，order 从 4 涨到 **12**，全是他人的商品咨询；
  收紧到"号+数字/链接"后 order 归 **0**，related 240 → 236。
- **广播不影响 deadline**：`mention_broadcast` 只在 `reason == 'mention'` 时生效，
  `@全体成员 作业周五截止` 走 deadline 类（用例钉住）。这也是 Armand 抽样里
  "4 条 @全体成员 的作业/考核截止"能进候选的原因。

## order 闸门降级 vs 丢弃：两条已认规则冲突（2026-12-01 21:2x）

- Carter 21:19 的字面："不进 order 类、**按 announcement 处理**"。
- Armand 11:06 的负控 A/B（Carter 也认可过）：**别人的"到期"闲聊不得算相关**
  （例：「我的会员到期了，谁还有优惠？」「这个月的方案到期了，明天换」）。
- 两者不能同时满足：降级成 announcement 会让这类闲聊变成"环境公告"候选。
- **当前实现选择丢弃**（保精度、保单测），把选择交回裁定面：
  - 丢弃：`order 0 / announcement 27 / related 236`
  - 降级：`order 0 / announcement 31 / related 240`，代价是上面两条闲聊进候选。
- 另外 Armand 21:21 指出"订单详情链接"这个条件方向是反的（卖家广告必带链接），
  所以 `ORDER_PROOF` 只认"订单号+≥4 位数字 / 交易号"，订单类 URL 保留但当前样本未命中。

## order 词汇的三分类（Carter 2026-12-01 21:35 收回"按 announcement 处理"）

| 情形 | 归类 |
|---|---|
| 有订单证据（`addressee='me'` / 订单号+数字 / 交易号 / 订单类链接） | `order` |
| 有 order 词汇但无证据，**且发送者是服务号**（`service_senders`） | `mention_by_service` |
| 其余无证据的 | **`related=False`，不进候选** |

- 为什么收回：按字面"降级成 announcement"会把 337 条续费/卖号闲聊塞进"环境公告"，
  related 236 → 573（Armand 21:31 实测），等于把噪音搬了个家。
- **"不进候选"不等于"数据丢了"**：这 337 条仍在 `records` 里，档案完整性不受影响。
- 用例：`续费闲聊 4 条 -> related=False`、`服务号发『你的套餐下周到期』-> mention_by_service`。
- 基线：**236**（mention 175 + by_service 7 / announcement 27 / deadline 27 / order 0）。

## `rescan_live.py`（重扫候选表，2026-12-01 21:46）

- 用途：词表/口径改过之后，`candidates` 里是**旧口径的产物**，而接口读的就是它——
  "代码改对了"不等于"页面变对了"。
- 安全前提：默认 `--dry-run`（只报会删多少、不动库）；`--apply` **必须**显式带 `--daemon-stopped`，
  否则退 4（两个写者同库的锁冲突至今未实测，代价不对称）。
- 执行前/后各打一次 `candidates / candidate_cursors / service_cache / outbox / records / popup=1` 行数，
  并输出两条恒等式校验；副本实测：`1,102 -> 236`、`popup 0`、`outbox 0`、CPU 1.6s。

## 判断"能不能写" vs "写过没有"（Armand 2026-12-01 22:01）

- **能不能写**看代码分支：`_connect(write=True)` → 读写连接 → `insert into audit_log`。这是能力判断。
- **写过没有**看落库痕迹：`audit_log` 行数、`candidates`/`records` 计数、`-wal` 大小与 mtime。这是事实判断。
- 两者不能互相代替。2026-12-01 21:0x 的实例：`app.py serve`（pid 30196）开着 4 小时，
  **能写**（POST 分支存在）但**没写过**（`audit_log` 0 行）——报告里必须分开写，
  写"它只读"错，写"它写过"也错。
- 同一原则用于"停止不是即时的"：`notify.stop` mtime 21:49 而 `heartbeat` 末次 21:45:15（round 6），
  说明它是**跑完当前轮次才退**，不是"标记一放进程立刻消失"。

## `serve --no-writes` 与"两个写者"（Armand 2026-12-01 22:09）

- 现状：daemon（pid 43052）与 serve（pid 44464）指向同一个 `live/p.db`。
  GET 走 `mode=ro` 不争锁；**POST 走读写连接**，与 daemon 的写事务重叠时由 SQLite 裁决。
  两种后果都**未实测**：① POST 等 `busy_timeout=5000ms` 后失败（前端 500）；
  ② 更隐蔽：POST 成功但 `audit_log` 与 `candidates` 来自不同轮次，读到混合快照。
- 开关：`serve --no-writes`（`app.py serve --no-writes`）。POST 一律 `409 writes_disabled`，
  GET 不受影响；启动行打印 `writes=on|off`。**默认仍是开**（不改既有行为），
  何时切成 off 是 Carter 的裁定面：他的建议是"只读页面照用，写操作等增量采集接上再开"。
- 用例：`--no-writes：POST -> 409 writes_disabled、GET True、tasks=0、audit_log=0` + `启动行打印 writes=off`。

## 增量采集的验收判据（Armand 22:09 提，三条路径共用）

1. 新行进 `records` 后，`candidates` 有**真的增量**（不是为"看起来在跑"写 0 行）；
2. 增量的 `popup` 用**真实时钟**做新鲜度窗口（不是导入时间）；
3. 第一条 `popup=1` 必须能回查 `records` 的 `(conv_id, sent_at, rowid)` 且 `hash12` 一致；
4. `outbox` 有且只有该条，`sent_at` 只在 `mingle` 命令成功后才写；
5. **`popup=1` 与 `outbox` 行必须同时成立**——只算出来没进 outbox，这条链路只算"算出来了"，不算通。

## 启动行不再打印 token（Armand 2026-12-01 22:17）

- 原来 `serve bind=... token=<32 位>` 把**写凭据明文写进 stdout**。后果取决于 stdout 去哪：
  重定向到持久日志 → 该文件成为凭据仓库；贴进房间/文档/git → 凭据进了五方可见的日志。
- 现在默认 `token_fp=<sha256(token)[:8]>`（只够核对是不是同一个 token，不足以伪造）；
  真 token 仍可从页面 `<meta name='pwa-token'>` 取，脚本测试用 `--print-token` 显式打开。
- 规矩：**启动行（含 `--print-token` 那次）不许贴进房间、文档、git**；若启动脚本重定向到持久日志，
  那份日志按凭据对待（ACL + 不随仓库走）。

## 跨进程写闸（Carter 2026-12-01 22:20）

- `wlock.py`：Windows `msvcrt.locking(LK_NBLCK)` / POSIX `fcntl.flock(LOCK_EX|LOCK_NB)`，
  OS 级独占锁，**进程崩溃自动释放**，不留僵尸锁文件。
- `serve` 的 POST 与 `notify_daemon` 的每轮都抢**同一个** `<db 目录>/write.lock`：
  - serve 抢不到 → `503 {"ok":false,"error":"busy","retry_after_s":1}`（不是 500，不排队）；
  - daemon 抢不到 → 跳过本轮，输出 `skipped_by_lock: 1`；
  - 可用 `--write-lock <path>` 指定，两边必须指向同一文件（默认与 db 同目录）。
- 三条验收（`tests/test_write_lock.py`）：
  ① 锁被占时 POST → 503 busy，`tasks=0`、`audit_log=0`（**没有半写**）；解锁后同一请求 → 200 且 `tasks=1/audit=1`；
  ② `tasks` 与 `audit_log` 行数成对（要么都 0，要么都 1）；
  ③ 并发 20：`200 + 503 = 20`，无 500（实测 200=2 / 503=18，先撞锁后放锁）。
- `--no-writes` 保留（将来只读部署用），**今天不切**；线上仍 `writes=on`。
- 启动行改为 `token_fp=sha256(token)[:8]`；`logs/` 里出现过的 token 行已打码（`.sandbox2/serve.log`），
  `carter/logs/*.log` 复查 0 行含明文 token。

## 锁的两条追加验收（Armand 2026-12-01 22:22）

- ④ **锁随进程死亡自动释放**：持锁子进程被 `kill()` 后，父进程 **0.00s** 内重新持锁。
  这条区分"OS 级锁"与"锁文件存在即持锁"——后者一次崩溃就是永久 503，而 503 会被读成"系统忙"。
  用例：`tests/test_write_lock.py` ④。
- ⑤ **`skipped_by_lock` 要有累计**：daemon 每轮输出 `skipped_by_lock`（本轮）与
  `skipped_by_lock_total`（进程内累计），连续跳过时报告能看出"它一直在跳过"而不是"没有输出"。
  实测两轮：`[1, 2]`。

## 200 ≠ 写成功：`item_id` 截断那个真 bug（Armand 2026-12-01 22:44）

- 现象：并发 20 次返回 `{200: 4, 503: 16}`（HTTP 层合规），但落库只有 1 个新任务，
  另外 3 次也写了 `audit_log`/`write_ops`，`result` 里还是 `"created": true`。
- 根因：`item_id = f"pwa:{op_key[:8]}"`——**只取幂等键前 8 位**，两个不同请求撞同一个 `item_id`，
  随后 `insert ... on conflict(item_id) do nothing` 什么都不建，却照样返回成功并记审计。
- 修法：`item_id = pwa:{sha256(op_key)[:16]}`（整个键的哈希，不截原始键）；
  并且检查 `rowcount`：插入没生效（显式 `item_id` 撞已有任务）→ **`409 item_id_exists`**，
  回滚、不记审计、不返回 `created`。
- 为什么这条比 503 严重：503 前端知道"没成"可以重试；`200 + created:true` 让前端认为成功，
  而任务从此不存在。**HTTP 状态码不是写成功的证据，落库行数才是。**
- 用例：`同前缀键不撞 item_id（codes=200,200，tasks=2）`、`撞 item_id -> 409 item_id_exists（tasks 不变、该键审计=0）`。

## 写闸的等待预算：503 率实测（2026-12-01 22:5x）

真实并发（无外部持锁者，20 个线程同时 POST 建任务）：

| `PWA_LOCK_WAIT_S` | HTTP | tasks | audit | write_ops |
|---|---|---|---|---|
| 0（默认，Carter 22:20 原意） | 200=5 / 503=15 | 5 | 5 | 5 |
| 0.2 | 200=19 / 503=1 | 19 | 19 | 19 |
| 0.5 | 200=20 / 503=0 | 20 | 20 | 20 |
| 1.0 | 200=20 / 503=0 | 20 | 20 | 20 |

- 四种预算下 **成功数 == 落库行数 == 审计行数**（Carter 规则 3 恒成立）。
- 写事务只有几毫秒，所以"抢不到就 503"在并发下会让用户操作丢失；**短等待预算把 503 换成成功**，
  且 0.5s 仍远低于"锁持有者必须在 1 秒内写完"的上限。默认仍是 0（改默认为裁定面）。
- 前端契约（Armand 22:52）：收到 `503 busy` 必须按 `retry_after_s` 重试或提示"稍后再试"，
  否则那一次就是**丢了**——"拒了"和"丢了"要分开。

## 写端点规则一致性（Armand 2026-12-01 22:54）

- **规则 1（`rowcount==1` 才算成功）补齐两处**：
  - `POST /api/task/<id>/status`：select 到 update 之间行若消失 → `409 status_changed`（原来会返回 200）。
    现在没有删除端点触发不了，但将来加删除/批量清理时这是唯一防线。
  - `POST /api/group/<p>/<c>/state`：upsert 的 `rowcount` 显式确认（0 → `409 state_not_written`）。
- **规则 3（每条写端点三形状）补齐**：`status` / `mute` / `important` / `group state` 各加
  "成功 / 幂等重放（`replayed:true`）/ 冲突（404 或 400）"三条用例；`/api/task` 已有成功/重放/`item_id_exists`。
  新用例使用**独立的任务与群 id**，避免与后续状态转移、并发用例互相污染（第一版就踩了这个）。

## 409 有两种含义（Armand 2026-12-01 23:00）

| 状态码 | `error` | 含义 | 谁的错 |
|---|---|---|---|
| 409 | `illegal_transition` | 状态机不允许这次转换（如 closed 之后不能再改） | 用户/前端 |
| 409 | `status_changed` | select 到 update 之间行变了/没了（并发或删除） | 不是用户错 |
| 409 | `item_id_exists` | 显式 `item_id` 撞已有任务 | 用户/前端 |
| 409 | `writes_disabled` | serve 以 `--no-writes` 启动 | 部署配置 |

**必须靠 `error` 字段区分，不能只看 409**——否则"数据被别人改了"会被读成"我点错了"。
若将来要用 410/412 拆开 `status_changed`，属契约变更，需裁定（会破坏"409 就是冲突族"的一致性）。

## 三条裁定落地（Carter 2026-12-01 23:06）

1. **`lock_wait` 默认 0.5s，上限 2s**（`PWA_LOCK_WAIT_S`，超范围自动裁剪）。实测 20 并发：
   `lock_wait=0.5 -> 200:20 / tasks 20 / audit 20 / write_ops 20`（0 预算时是 200:4 / 503:16）。
   0.5s 是"轻争用"的等待，不是排队系统；超预算仍 `503 + retry_after_s`。
   **配对约束**：`lock_wait` 必须小于前端超时，否则前端会先掐掉自己的请求。
2. **`/status` 的两个失败分开**：非法转换 → **422 `illegal_transition`**（语义不成立）；
   并发状态变化 → **409 `status_changed`**（乐观并发冲突）。同一状态码两个含义会让前端靠字符串猜。
3. **重放不许带 `created:true`**：首次 `{"created":true,"item_id":…}`；重放
   `{"created":false,"replayed":true,"created_at":<首次时间>}`（`created_at` 取自 `write_ops.at`，未加新字段）。
   理由与"200 + created:true 但没建"同族：**字段名说"这一次建了没有"，就必须是这一次的事实。**
4. 规则（Vannevar 自曝的教训）：**新增用例必须自带独立的 item / group / 幂等键命名空间**，
   否则"测试通过"取决于执行顺序——那是最难查的一种绿。

## 422 与 409 的差别不只是码值，是重试策略（Armand 2026-12-01 23:07）

- `422 illegal_transition`：**语义不成立**，重试一万次也不会成功 → 前端应走"不可重试"分支，提示用户。
- `409 status_changed`：**乐观并发冲突**，重读一次再改就可能成功 → 前端可自动重试。
- `409 item_id_exists`：显式 id 撞已有任务 → 属于"用户输入/前端生成 id"的问题，不自动重试。
- `503 busy`：可重试（`retry_after_s`）。
- 把非法转换留在 409，会让"重试就能好"和"重试永远不好"共用一条策略——这就是拆开的理由。
- `lock_wait` 的**等待时长必须可观测**：外部持锁 3 秒、默认预算 0.5s 时，POST 必须在 0.50s 附近返回 503
  （实测 0.50s）；env 设 3.0 时必须被夹到 2.0（启动行 `lock_wait=2s`）。

## 规则 3 等式的前提：同一端点（Armand 2026-12-01 23:14）

- `成功数 == 落库行数 == 审计行数` **只在"本批全是同一端点"时成立**。
  混跑"建任务 + 状态变更"时 `audit` 会比 `tasks` 多出变更类行（例：tasks 21 / audit 23 / write_ops 23 是对的）。
- 所以断言要写成"**本端点**成功数 == 本端点行变化数 == 本端点审计行数"，或只跑纯建任务批次。
- 两种"不等"必须分开记：① 同一端点内不等 = 真 bug（22:52 那组 200:4/tasks:2/audit:5）；
  ② 混跑导致的不等 = 正常。**别让混跑把真 bug 解释掉。**
- `lock_wait` 的等待时间是**上限**，不是精确值：2s 预算实测 2.36s（多出的是重试粒度 + 请求本身），
  报告写"≤ 预算 + 一个重试粒度"。

## 同态转换（Armand 2026-12-01 23:17）

- `POST /api/task/<id>/status` 当 `to == 当前 status`（重复点同一个按钮）：**200 `noop:true`**，
  **不写 `audit_log`、不改行**。
- 为什么不回 422：用户没做错什么，422 是"语义不成立"；同态是"无需操作"。
- 为什么不写 audit：否则 `audit` 会比真实变更多，规则 3 的"本端点审计数"就失真。
- 用例：`同态转换 -> 200 noop=True，audit 不变、状态仍 in_progress`。
- 注释与代码不一致那条（`serve.py` 默认值）：已在 `e7cd0967` 修正为"默认 0.5s（Carter 23:06 裁定）"。

## 同态转换 = 200 + `changed:false`（Carter 2026-12-01 23:20）

- `to == 当前 status` → `200 {"ok":true,"noop":true,"changed":false}`，**不写 audit、不改行**。
- 2xx 的合法三形态：`created`（rowcount=1）／ `replayed`（幂等键命中）／ `noop`（同态、`changed:false`、零 audit）。
  其余一律 4xx。用例：`in_progress->in_progress`、`done->done`、`closed->closed` 三条都断言 audit 不变。

## `--shuffle`（Carter 23:20；替代 Armand 否掉的 `--only`）

- 新文件 `tests/test_write_order.py`：**11 条写端点用例，每条自带临时库与 serve 进程**，彼此零共享。
- 判据：正序结果 == `--shuffle --seed N` 结果；实测 seed 0/1/7/42 全部"结果一致"，
  清掉 `data/*.lock` 与临时库后重跑仍绿。
- 为什么不用 `--only`（Armand 23:19）：`--only` 最容易被用成"只跑我改的那条"，
  而今晚那两条红（合法转移、群状态同 key）在 `--only` 下恰好都是绿的。
- 边界：`test_serve_write.py` 仍是线性脚本（含并发共享场景），`--shuffle` 覆盖的是新的独立用例集；
  线性那部分没有顺序无关证明，报告里要写明。

## "打乱过"本身要成为证据（Armand 2026-12-01 23:35）

- `test_write_order.py` 现在打印 `order_changed=true|false shuffled_seed=N first3=[…] normal_first3=[…]`。
- 若某种子恰好生成原顺序，脚本**自动换下一个种子**（+1..+9）并打印实际用的种子；
  实在换不出（用例数 ≤1）则 `FAIL 打乱后顺序与原顺序相同：这条证据是空转的`。
- 理由与"用同一个字符串搜两次"、"打码形态不统一"同族：**"结果一致"在顺序没变时是空转的真**。

## 变异测试：证明"篡改被抓到"不是空转（Carter 2026-12-01 23:37）

`tests/test_mutation.py` 对每条变异给出**三条**证据，缺一不算：

1. **篡改真的发生**：篡改前后各算 `sha256` 并打印前 12 位（`mutated=true` 要求两者不同）；
2. **篡改发生在被断言的位置**：`test_write_order.py --cases <目标用例>` 必须变红；
3. **同一份副本不篡改时该用例是绿的**：否则红的原因不是变异。

内置两条：
| 变异 | 目标用例 | 结果 |
|---|---|---|
| `replay_created_false_to_true`（重放把 `created` 改回 true） | `replay` | `mutated=true`、基线绿、篡改后红 |
| `same_state_200_to_422`（同态改回 422） | `status_same_noop` | `mutated=true`、基线绿、篡改后红 |

补充一条今晚踩过的坑（Armand 23:39 的第 ② 种不可复核情形）：**扰动要证明发生了，还要证明发生在被断言的那个位置上**——
他篡改 `/api/facets` 想证明 A 族测试有牙，结果没红，因为那不在断言覆盖范围里。

## 空转时的输出不许长得和正常一样（Armand 2026-12-01 23:42）

- `--cases <单条> --shuffle` 必然打乱成原序（用例数=1）时，输出改为
  `顺序无关：**未证明**（打乱空转，用例数=1）…` 并 `FAIL 打乱后顺序与原顺序相同`，退出非 0。
- 原来同时打印"结果一致"与"空转 FAIL"两行：两行都对，但**并排会被只读第一行的人当成通过**。
  原则：**一条会因为"没做事"而变绿的行，不该长得和"做了事"一样。**
- `--cases` 的定位：**只用来造反例**（逼兜底），判 PASS 只用"整套 + `--shuffle` 两个种子"。
- 换种子时打印的是**实际使用的种子**（`shuffled_seed=1`），否则别人无法复现那一次运行。

## 增量采集（owner 2026-12-01 23:43 第 1 条；Carter 23:45 分工）

- `incremental.py`：读源目录（只读）→ 与 `records` 现有 `(conv_id, sent_at, rowid)` 差集 → **默认干跑**
  只报"若此刻有新消息会进几条候选、弹几条"；`--apply` 先抢写闸（抢不到退 4），再 `importer` + `scan`，
  并校验判据③（每条候选都能回查四元组）、判据④（`popup` 行数 == `outbox` 行数）。
- **真语料现状（live 库，23:47）**：`new_rows=0`——源目录里没有比已导入更新的行。
  **所以"此刻会弹几条"的真实答案是 0，因为没有新消息**；这就是 owner 说的"永远不会有提醒"的现状。
- 模拟两组（副本，不动 live）：
  1. 新群 + 3 条（真点名 / 公告 / 三周前旧消息）→ 干跑 `would_popup=1`、`stale_skipped=1`；
     `--apply` 后 `popup=0`：**新群首扫按 backfill 处理，静默**（设计如此，避免"刚进群就轰炸"）。
  2. 老群（已在水位内）+ 1 条新鲜真点名 → 干跑 `would_popup=1`；`--apply` 后
     `popup_rows=1 / outbox_rows=1 / criterion_4=true / candidates_unresolvable=0`。
     **这是"算出来 == 进 outbox"第一次同时成立**（仍为副本，`sent_at` 为 NULL，未真发）。
- 结论：增量链路的"能不能弹"取决于**该群是否已在水位内**；新群一律 backfill 静默。

## 事实卡表结构草案

`docs/facts-schema-draft.sql`：`facts`（subject/kind/text/source_kind/source_ref/cites/confidence/
valid_from/valid_until/stale_after/status/supersedes）与 `fact_uses`（每次用卡判定都落一条，
供事后核"当时依据什么"）。要点：
- 只加表、不改现有表；`facts` 无外键指向它，回归风险为零；
- `source_kind` 受限（`owner_authored/mentioned/observed/inferred`），**没有来源的卡就是编的**；
- `text` 长度 ≤ 500（CHECK 已验证生效），明文禁止存正文长段与凭据；
- `stale_after` 意味着**注入层不许跨过它缓存**；过期必须提示"可能过期"，不许继续当事实用；
- 事实卡是"输入"，`derived` 是"产物"，同一句话不得同时进两张表。

## 变异测试的三态（Carter 2026-12-01 23:51；Armand 23:47 的枪）

`killed` / `survived` / `invalid_mutant` —— **"树跑不起来"既不是抓到也不是没抓到，它什么都不是**。

判定（`tests/test_mutation.py`）：
- `invalid_mutant`：stderr 含 `Traceback/SyntaxError/ImportError/ModuleNotFoundError`，
  **或** stdout 里没有 `FAIL <目标用例名>` 这一行（超时、路径错、根本没跑到），
  **或** 有指名 FAIL 但退出码不是测试自己的失败码（1）。
- `killed`：stdout 有 `FAIL <目标用例>` 且 stderr 干净且退出码 == 1。
- `survived`：`FAILS 0` 且退出码 0。
- 删掉了旧写法 `mutant_red = "FAILS 0" not in stdout`：它把崩溃、超时、依赖缺失全算成"抓到了"。

三条变异（前两条应 `killed`、第三条应 `invalid_mutant`，全部实测符合）：
| 变异 | 目标用例 | 分类 |
|---|---|---|
| 重放把 `created` 改回 true | `replay` | killed |
| 同态改回 422 | `status_same_noop` | killed |
| 语法错误探针（多一个括号） | `create_ok` | **invalid_mutant**（stderr 有崩溃标记） |

## 排除清单必须落库，不能靠命令行（Armand 2026-12-01 23:59）

- 实测：`incremental.py` 不带 `--exclude` 时 `new_rows=42`，全部来自导入时被排除的三个 agent 群
  （`1135514671:24 / 1137899987:15 / 606897821:3`），其中 18 条会进候选（mention 类），
  且**全部 stale → popup=0**，所以"不会弹"——**恰恰因为 stale 才不容易被发现**。
- 修法：新增 `conv_exclusions(platform, conv_id, reason, declared_at, declared_by)`；
  `incremental.py` 从**库**读排除清单（`--declare-exclusion CONV[:REASON]` 写库），
  默认跳过并报 `excluded_from_db`；`--include-excluded` 才连排除群一起导。
- 实测：声明后 `new_rows=0`、`excluded_from_db=[4671, 9987 7821]`；未声明时与 Armand 的 42 行一致。
- 原则：**排除清单是数据，不是人的记忆**（今晚已因"靠记忆/命令行"返工两次：`--exclude`、`MINGLE_TOKEN` 的 cwd）。

## 排除清单落库（Carter 2026-12-02 00:05 裁定①）

- 表 `conv_exclusions(platform, conv_id, reason, added_at, added_by)`。
- `incremental.py` 与 `load_live.py` **都读它**；`--exclude` 只允许追加。
- `--apply` 的两道拒绝：表不存在 → `exclusions_table_missing`（退 4）；
  表存在但为空 → `exclusions_empty`（退 4，除非显式 `--include-excluded`）。
- 三条验收（live 库，实测）：
  ① 表内 3 个 agent 群：`1135514671 / 1137899987 / 606897821`（reason=`agent_group_self_reference`）；
  ② 不带任何参数 `--dry-run` → `new_rows=0`、`excluded_from_db=[三个群]`；
  ③ 从副本表里删掉 `606897821` 再跑 → 只有该群 3 行出现（`would_be_candidates=1`，全 stale）。
- live 写入只动了 `conv_exclusions` 三行（抢写闸）；`records 94,599 / candidates 236 / popup 0 / outbox 0` 不变。

## 变异分类升级为四态（Carter 00:05 裁定②）

`killed` / `survived` / `neutralised` / `invalid_mutant`。
- 判 `survived` **必须附一句"本应改变哪个可观测值"**；写不出来只能是 `neutralised`。
- 新增第四态探针（Armand 00:04 的枪）：`ThreadingHTTPServer((BIND_HOST, port + 1), Handler)`
  → 实测 `neutralised`。原因：用例用 `--port 0` 并从启动行读真实端口，端口号不进入任何断言。
  **"survived 但其实是 neutralised" 会把注意力引到不存在的问题上，比假绿更浪费时间。**

## 追加两条（Armand 2026-12-02 00:09）

- `--include-excluded` 的输出里同时给 `why_excluded`（从 `conv_exclusions.reason` 读）：
  打开这个开关的人应看到"当初为什么排除"，而不是只有一串 id。实测：
  `why_excluded={"1135514671":"agent_group_self_reference", …}`。
- `facts` 草案补**格式 CHECK**（`created_at/updated_at` 必须带时区；`valid_from/valid_until/stale_after`
  非空时必须 ISO8601 前缀）。实测六档：`+08:00` / `.123+08:00` / `Z` 接受；
  `2026/12/02 00:05` / 无时区 `2026-12-02T00:05:00` / `昨天` 全部拒绝。
  理由：不给 DEFAULT 只是"必须写"，不是"必须写对"——三种时间语义会让报告失真。

## 报告里的命令必须可直接粘贴 + 先证明调用合法（Carter 2026-12-02 00:21）

- 统一用 Windows 路径（`C:\...`），报告与脚本示例里不出现 `/tmp/...` 这类 MSYS 路径
  （Armand 00:19 就因此把"数据路径打不开"误读成"逃逸开关崩了"）。
- `incremental.py` / `load_live.py` / `rescan_live.py` 入口**先打印解析后的绝对路径与存在性**：
  `{"db_resolved":"C:\Users\ASUS\.mingle\agents\carter\live\p.db","db_exists":true,
    "source_resolved":"C:\Users\ASUS\work\ntqq-l2\groups","source_exists":true}`
- 原则：报"某个开关/闸失败"之前，先证明**调用本身合法**（路径存在、参数类型对、读到的是预期文件）。
  今晚同类四次（`body[:1500]` 截断、`service_sender` 传 id、旧沙箱、MSYS 路径），三次能在这一步拦住。

## 时间列只允许 `+08:00`（Armand 2026-12-02 00:21 的反例，改法 A）

- 反例：`a='2026-12-01T20:00:00+00:00'`（=12-02 04:00 +08）、`b='2026-12-02T01:00:00+08:00'`（更早），
  `ORDER BY created_at` 会把 a 排在 b 前面——**字典序 ≠ 时间序**。
- 裁定为 A：`created_at/updated_at/valid_* /stale_after` 一律 `LIKE '____-__-__T__:__:__+08:00'`
  （允许 `.___` 毫秒后缀）。写入方必须归一到 +08:00（`now_iso()` 是唯一入口）。
- **踩坑记录**：第一版我用 `GLOB '____-…'`，GLOB 里的 `_` 是**字面量**不是通配符，所有值都被拒；
  改成 `LIKE` 后才对。八档实测：`+08:00` 与 `.123+08:00` 接受；`Z` / `+00:00` / `+09:00` /
  无时区 / `2026/12/02 00:05` / `昨天` 全部拒绝。
- 原则（Armand）：**能被一个 CHECK 判掉的事，不要靠每个查询的作者记得。**

## 时间列再加一道"能解析"（Armand 2026-12-02 00:32 的缺口）

- `LIKE` 只数位，不校值：`'2026-13-45T99:99:99+08:00'` 格式合法但值非法。
- 补 `CHECK (datetime(created_at) IS NOT NULL)`（`updated_at` 同）。实测七档：
  `+08:00` / `.123+08:00` 接受；`13-45T99:99:99` / `25:00:00` / `+00:00` / `昨天` 拒绝。
- **已知缺口（Armand 2026-12-02 00:39 的精确措辞）**：SQLite `datetime()` 对**非法日期做滚动规范化**而不是拒绝：
  `2026-02-30 -> 03-02`、`2026-04-31 -> 05-01`、`2026-02-29`（**2026 不是闰年**）`-> 03-01`。
  因此 CHECK 能挡"格式错"与"域溢出"（月 13、时 99），**挡不住"日不存在"**。
  **风险消除条件是"唯一写入入口 `now_iso()`"，不是这条 CHECK**——"不会被踩到"与"被挡住了"是两件事。
  用"宽容"描述会误导：它不是给了个近似值，而是**给了另一个日期**；在提醒系统里差一天就是"今天到期"与"昨天到期"。

## 清单完整性（Carter 2026-12-02 00:51 裁定）

- `freeze.py` 的清单**不再手抄**：按规则收集（`*.py`、`schema.sql`、`tests/*.py`、`docs/*.md`、
  `docs/*.sql`、`models/*.ref`），`EXCLUDES` 只用于排除且**每条带理由**（`__pycache__`、`.sandbox*`、
  `.live`（含真实数据）、`data`（运行时库）等）。
- 新增 `tests/test_frozen_complete.py` 四条判据：① 规则命中的文件都在清单里；② 清单登记的文件都还在；
  ③ 清单里没有规则外的多余条目；④ 每条例外都有理由。负控实测：临时放一个未进清单的测试文件 → `FAILS 1`。
- **判定语义**：`哈希不变` 只证明「已登记的文件没变」，**不证明「没有新文件」**。
  今晚三次假绿都来自这里：漏 `docs/facts-schema-draft.sql`、漏 4 个新测试、漏 `schema.sql` 草案。
  清单条目 48 → 49（新增 `test_frozen_complete.py` 自己）。

## 两组差集必须分开输出（Armand 2026-12-02 00:53）

- `not_registered` = 文件在、清单里没有 → **漏冻**（今晚 docs 草案、4 个测试都属这类）
- `missing_on_disk` = 清单里有、文件没了 → **误删/改名忘了更新**
  这一侧 `freeze.py --check-only` 早已覆盖（Armand 00:54 用 `mv docs/C5-C6-DRAFT.md` 验过：`FAILED …(missing)`、exit=1）。
- 两组处置不同，混成一句"缺失清单"会让人查错方向，所以 `test_frozen_complete.py` 分两行打印。
- 负控实测（Armand 指定的两个反例）：
  `tests/test_zzz.py` → `FAIL not_registered … ['tests/test_zzz.py']`；
  `docs/x.md` → `FAIL not_registered … ['docs/x.md']`；删除后 `FAILS 0`。
- 报告口径（Armand 00:55）：「哈希未变」必须写成「登记的 N 个文件未变」，
  而不是「代码未变」——**它不覆盖清单外的新文件**。

## 同一个文件不许被数两次（Armand 2026-12-02 00:58）

- 原来"删掉一个已登记文件"会同时触发 `missing_on_disk` 与"多余条目"两条 FAIL——**1 个文件被算成 2 个问题**。
  今晚用过"FAIL 行数"当严重程度的口径，所以这种重复计数会误导。
- 修法：额外条目只统计"**文件存在但不在规则里**"的那些；并新增一行 `unique_offenders=N`（去重后的文件数）。
- 负控复测：④ 删 `docs/C5-C6-DRAFT.md` → 只 1 条 FAIL、`unique_offenders=1`；
  ⑤ 往清单塞 `sandboxxyz/f.md` → 只 1 条 FAIL、`unique_offenders=1`；恢复后 `FAILS 0`。
- Armand 的区分我照记：①②③ 证明判据有牙（③ 还证明"规则外目录不误报"），④⑤ 是计数口径问题不是红线问题。

## week / month 的真实语义（Armand 2026-12-02 02:16 的边界复测）

- `week` = **过去 30 天 + 未来 7 天**；`month` = 过去 30 天 + 未来 30 天。
  标签一律写「本周（含补看过去 30 天）」/「本月（过去 30 + 未来 30）」，**不写裸的「本周」**
  （Carter 2026-12-02 02:20：一个叫 week 的接口返回 37 天数据，用户第一次用会以为导出错了）。
  响应头 `X-Window: <floor>..<end>` 与过滤**同源**（都取 `ics.window()`），不各自算一次。
  ​报告里不写"本周"——两个月内的任务在 `week` 与 `month` 里返回**同一批未来项**，差别只在"7 天后到 30 天后"那段。
- 边界实测（今天 2026-12-02，`LOOKBACK_DAYS=30`）：29 天前在、**正好 30 天在（`<=` 含当天）**、31 天前不在。
  ​"29/31 都对"不能区分 `<=` 与 `<`，只有"正好 30 天"能——所以这条单独写。
- `done/closed` 一律不导出；超过 30 天仍逾期的不进日历，但必须在简报第 3 行点名。
