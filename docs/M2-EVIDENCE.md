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
