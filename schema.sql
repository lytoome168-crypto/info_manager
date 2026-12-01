-- profile-mvp schema v0.1  (M1 冻结形状v1.4; 不入真数据，仅骨架)
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- 1) 源记录镜像：主键=四元组；只 INSERT OR IGNORE + 冲突表，永不 UPDATE 源行
CREATE TABLE IF NOT EXISTS records (
  platform      TEXT NOT NULL CHECK (platform IN ('qq','dingtalk','wechat')),
  conv_id       TEXT NOT NULL,
  sent_at       TEXT,                      -- 平台时间；NULL => sent_time_unknown
  rowid         INTEGER NOT NULL,
  sender_id     TEXT,
  sender_unknown INTEGER NOT NULL DEFAULT 0,
  body          TEXT,
  content_types TEXT,                      -- json array
  addressee     TEXT,
  mentions      INTEGER NOT NULL DEFAULT 0,   -- 被 @ 的人数（0 表示没 @ 人）
  content_hash  TEXT NOT NULL,
  hash12        TEXT NOT NULL,             -- 源给的 hash 前 12 位，绝不自己重算
  captured_at   TEXT NOT NULL,             -- 契约字段：绝不替代 sent_at
  source_ref    TEXT,
  evidence      TEXT NOT NULL CHECK (evidence IN ('observed','reported')),
  manifest_sha  TEXT NOT NULL,             -- 引用必须可回溯到批次 MANIFEST
  imported_at   TEXT NOT NULL,
  body_norm_hash TEXT,                     -- 归一化正文的哈希（算服务号重复率用，带 NORMS 版本）
  PRIMARY KEY (platform, conv_id, sent_at, rowid)
);
CREATE INDEX IF NOT EXISTS ix_records_conv_time ON records(platform, conv_id, sent_at);
-- 洞1修正：SQLite 的 PK 对 NULL 不去重，(sent_at IS NULL) 的行会重复导入
CREATE UNIQUE INDEX IF NOT EXISTS ux_records_no_ts
  ON records(platform, conv_id, rowid) WHERE sent_at IS NULL;
-- 服务号判定要按 sender 聚合；没有这个索引时每个 sender 都要全表扫（Armand 19:00 实测 9.5 分钟）
CREATE INDEX IF NOT EXISTS ix_records_sender ON records(sender_id);

-- 群级排除清单：**落库，不靠命令行参数与人的记忆**（Armand 2026-12-01 23:59）
-- 背景：incremental.py 不带 --exclude 时会把导入时排除的 agent 群当成新行灌回来（实测 42 行）
CREATE TABLE IF NOT EXISTS conv_exclusions (
  platform  TEXT NOT NULL DEFAULT 'qq',
  conv_id   TEXT NOT NULL,
  reason    TEXT NOT NULL,                -- 人可读的解释，例如 'agent_group_self_reference'
  added_at  TEXT NOT NULL,                -- Carter 00:05 的列名
  added_by  TEXT NOT NULL DEFAULT 'owner',
  PRIMARY KEY (platform, conv_id)
);

-- 服务号集合的缓存（Carter 19:05）：只在有新行时重算，且最多每天一次
CREATE TABLE IF NOT EXISTS service_cache (
  cache_key      TEXT PRIMARY KEY,
  payload        TEXT NOT NULL,            -- JSON 数组
  computed_at    TEXT NOT NULL,
  max_imported_at TEXT,                    -- 全局单调的"有没有新行"判据（**不能用 max(rowid)**，rowid 只在群内单调）
  row_count      INTEGER NOT NULL DEFAULT 0, -- 与 max_imported_at 组成双键：同一秒分两批导入时只有它能发现新行
  distinct_imported_at INTEGER NOT NULL DEFAULT 0,  -- 四元组的第三项（Carter 19:34）：挡住"删一批又补一批同数量"
  norm_version   TEXT NOT NULL,            -- 算法版本；变更必须让缓存失效
  sender_count   INTEGER NOT NULL DEFAULT 0
);

-- 2) 导入冲突：--accept-conflicts 覆盖时旧正文整条留档，不抹历史
CREATE TABLE IF NOT EXISTS record_conflicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL, conv_id TEXT NOT NULL, sent_at TEXT, rowid INTEGER NOT NULL,
  old_hash12 TEXT NOT NULL, new_hash12 TEXT NOT NULL, old_body TEXT,
  detected_at TEXT NOT NULL, accepted_at TEXT,
  times_seen INTEGER NOT NULL DEFAULT 1,
  last_seen_at TEXT
);
-- 同一条冲突重复出现只累加 times_seen，不再新增行（C3 幂等在冲突分支也必须成立）
CREATE UNIQUE INDEX IF NOT EXISTS ux_conflicts
  ON record_conflicts(platform, conv_id, rowid, coalesce(sent_at,''), old_hash12, new_hash12);

-- 3) 水位：F9 冻结形状 = per-conv rows_scope；floor + 回补标记
CREATE TABLE IF NOT EXISTS watermarks (
  platform TEXT NOT NULL, conv_id TEXT NOT NULL,
  floor_rowid INTEGER, last_seen_rowid INTEGER,
  rows_total INTEGER NOT NULL DEFAULT 0,
  rows_included INTEGER NOT NULL DEFAULT 0,
  rows_excluded INTEGER NOT NULL DEFAULT 0,
  missing_pages INTEGER NOT NULL DEFAULT 0,
  backfill_needed INTEGER NOT NULL DEFAULT 0,
  coverage TEXT NOT NULL CHECK (coverage IN ('partial','unknown')),  -- 没有 full；相对平台全局
  -- owner 19:31 / Carter 19:38：coverage 这一列有两种读法，必须自带解释
  scope TEXT CHECK (scope IS NULL OR scope = 'account_visible'),
  platform_completeness TEXT
    CHECK (platform_completeness IS NULL
           OR platform_completeness IN ('complete_in_scope','most_plus_incremental')),
  -- Carter 20:24：R13 只允许一个分母——导入时信封的声明快照；seed 不得改它
  envelope_platform_completeness TEXT
    CHECK (envelope_platform_completeness IS NULL
           OR envelope_platform_completeness IN ('complete_in_scope','most_plus_incremental')),
  manifest_sha TEXT NOT NULL, last_scan_at TEXT NOT NULL,
  PRIMARY KEY (platform, conv_id),
  -- 同口径（Carter 19:42）：missing_pages 是相对账号可见源库的缺页，
  -- 所以"账号可见内完整"与"缺了页"不能同时成立
  CHECK (platform_completeness IS NULL OR platform_completeness <> 'complete_in_scope'
         OR missing_pages = 0)
);

-- 4) 派生项：结论层。无 cites 只有 owner_authored 一类允许
CREATE TABLE IF NOT EXISTS derived (
  item_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('profile','task','learning','promise','person_page','decision')),
  origin TEXT NOT NULL CHECK (origin IN ('cited','owner_authored','inferred')),
  cites TEXT NOT NULL DEFAULT '[]',        -- json [{conv_id,sent_at,rowid,hash12}]
  inferred INTEGER NOT NULL DEFAULT 0,
  invalidated INTEGER NOT NULL DEFAULT 0,
  invalidated_at TEXT,
  invalidated_reason TEXT
    CHECK (invalidated_reason IS NULL OR invalidated_reason IN ('row_gone','hash_mismatch','missing_pages','row_changed')),
  -- 报告层把握度落库（Carter 17:24 裁定收 Armand 的加列方案）：
  -- 与 invalidated* 同事务写入；不改三选一、不改 M1 文本。
  verify_disposition TEXT
    CHECK (verify_disposition IS NULL OR verify_disposition
           IN ('gone_likely','unknown_coverage','never_captured','not_applicable')),
  -- C10g：三份数据分开存，explain 才能答"用户到底改过没有"
  pinned_defaults TEXT NOT NULL DEFAULT '{}',
  pinned INTEGER NOT NULL DEFAULT 0,
  pinned_fields TEXT NOT NULL DEFAULT '[]',
  overrides TEXT NOT NULL DEFAULT '{}',
  payload TEXT NOT NULL,                   -- json
  authored_by TEXT, authored_at TEXT,      -- owner_authored 必须齐
  repeat_of TEXT REFERENCES derived(item_id),
  derive_version TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK (origin <> 'owner_authored' OR (authored_by='owner' AND authored_at IS NOT NULL AND pinned=1)),
  CHECK ((invalidated = 0 AND invalidated_at IS NULL AND invalidated_reason IS NULL)
      OR (invalidated = 1 AND invalidated_at IS NOT NULL AND invalidated_reason IS NOT NULL)),
  CHECK (json_valid(cites)),
  -- cited/inferred 必须至少 1 条引用；owner_authored 才允许空
  CHECK (origin = 'owner_authored' OR json_array_length(cites) >= 1)
);

-- 5) 任务：状态机在代码里写死，DB 只做约束兜底
CREATE TABLE IF NOT EXISTS tasks (
  item_id TEXT PRIMARY KEY REFERENCES derived(item_id),
  intent_sha TEXT NOT NULL,                -- intent_norm.py 的 sha256，唯一基准
  origin_ref TEXT NOT NULL,                -- 产生它的记录四元组串或 owner_authored
  due_date TEXT,                           -- YYYY-MM-DD (Asia/Shanghai 仅用于判定，输出带 +08:00)
  status TEXT NOT NULL CHECK (status IN ('todo','in_progress','done','closed')),
  duplicate_intent INTEGER NOT NULL DEFAULT 0,
  muted INTEGER NOT NULL DEFAULT 0,         -- 静音：该任务不再产生 would_send
  important INTEGER NOT NULL DEFAULT 0      -- PWA「标重要」
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_tasks_active
  ON tasks(origin_ref, intent_sha, due_date) WHERE status IN ('todo','in_progress');
-- 洞2修正：due_date 为 NULL 时上面的索引不生效（NULL 互不相等）
CREATE UNIQUE INDEX IF NOT EXISTS ux_tasks_active_nodue
  ON tasks(origin_ref, intent_sha) WHERE status IN ('todo','in_progress') AND due_date IS NULL;

-- 6) 派生运行：缓存键 = JSON 规范化 sha256(contract_version,prompt_sha,input_sha,derive_version)
CREATE TABLE IF NOT EXISTS runs (
  fingerprint TEXT PRIMARY KEY,
  contract_version TEXT NOT NULL, prompt_sha TEXT NOT NULL,
  input_sha TEXT NOT NULL, derive_version TEXT NOT NULL,
  model_id TEXT, provider TEXT,            -- rules 模式为 NULL（默认离线）
  model_called INTEGER NOT NULL DEFAULT 0, -- C5 判据：缓存命中时该计数不得增加
  model_calls_delta INTEGER NOT NULL DEFAULT 0, -- 本次运行调用了几次模型（命中=0，miss>=1）
  output_sha TEXT, started_at TEXT NOT NULL, finished_at TEXT, cache_hit INTEGER NOT NULL DEFAULT 0
);

-- 5b) 群配置（R1：没有全局静默默认；每群单独配置、新群默认静默可改、跨群不继承）
CREATE TABLE IF NOT EXISTS groups (
  platform TEXT NOT NULL, conv_id TEXT NOT NULL,
  -- unset = 从未设置过（与"显式设为只收集"是两件事，R1 要求区分）
  state TEXT NOT NULL DEFAULT 'unset'
    CHECK (state IN ('unset','collect_only','audible')),
  updated_at TEXT,
  note TEXT,
  PRIMARY KEY (platform, conv_id)
);

-- 5c) 候选集：群消息里"与他直接相关"的条目（R2′）。与是否弹窗分离存储。
CREATE TABLE IF NOT EXISTS candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL, conv_id TEXT NOT NULL,
  source_key TEXT NOT NULL UNIQUE,        -- conv_id|sent_at|rowid，防重复（**不要靠拆它取字段**）
  sent_at TEXT,                           -- 消息时间（与 source_key 里那段同值；排序/过滤只认这一列）
  reason TEXT NOT NULL,                   -- mention/order/deadline/announcement
  related INTEGER NOT NULL DEFAULT 0,
  popup INTEGER NOT NULL DEFAULT 0,       -- 由 groups.decide() 决定（R2′ 可无视静默）
  group_state TEXT NOT NULL DEFAULT 'unset',
  snippet TEXT,                           -- 只存触发片段，不存整条正文
  created_at TEXT NOT NULL,
  -- 过老（超新鲜度窗口）：只进档案、不弹。与"首扫回溯"分开统计（Carter 11:48）
  aged INTEGER NOT NULL DEFAULT 0,
  backfill INTEGER NOT NULL DEFAULT 0     -- 是否为首次回溯产物（不发）
);

-- 5d) 候选扫描水位（像 watermarks）：每群只扫新消息；首次回溯产物不许发
CREATE INDEX IF NOT EXISTS ix_candidates_sent ON candidates(reason, sent_at);
CREATE TABLE IF NOT EXISTS candidate_cursors (
  platform TEXT NOT NULL, conv_id TEXT NOT NULL,
  last_sent_at TEXT, last_rowid INTEGER,
  backfilled INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY (platform, conv_id)
);

-- 6a-0) PWA 写操作幂等：同一个 idempotency_key 只生效一次，重放返回首次结果
CREATE TABLE IF NOT EXISTS write_ops (
  op_key TEXT PRIMARY KEY,
  at TEXT NOT NULL,
  path TEXT NOT NULL,
  result TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'owner'
);

-- 6a) 审计：撤回/复活这类"改变历史结论"的动作必须留痕（Carter 17:26 裁定：复活是显式命令）
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL
    CHECK (action IN ('revive','invalidate_manual','accept_conflicts','reset_failed','pwa_write',
                      'notify_send')),
  item_id TEXT, detail TEXT
);

-- 6b) 学习卡：M1 里交互形态挂起，但表结构必须在，否则它等于从设计里消失
CREATE TABLE IF NOT EXISTS learning (
  item_id TEXT PRIMARY KEY REFERENCES derived(item_id),
  card_id TEXT NOT NULL UNIQUE,
  summary TEXT NOT NULL,
  review_at TEXT,                    -- 复习日（b 形态；owner 未定 ad 前不改语义）
  interval_days INTEGER,
  last_reviewed_at TEXT,
  suspended INTEGER NOT NULL DEFAULT 0   -- a/b 未定：默认挂起，不进验收通过率
);

-- 7) 督促 outbox：dry-run 只写不发
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  to_channel TEXT NOT NULL, body TEXT NOT NULL,
  would_send_at TEXT NOT NULL, sent_at TEXT, muted INTEGER NOT NULL DEFAULT 0,
  -- C9：事件触发提醒。去重键 = (task_id, due_date, event)；同一事件不重复。
  task_id TEXT, event TEXT, due_date TEXT, reason TEXT,
  dedupe_key TEXT,
  -- Carter 00:55：重试必须可观测；"进程活着"不等于"该发的都发出去了"
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  next_retry_at TEXT,
  gave_up INTEGER NOT NULL DEFAULT 0,
  -- 默认静默时段（23:00–08:00）：窗口内的 would_send 记 deferred，08:00 后补发一次
  deferred INTEGER NOT NULL DEFAULT 0,
  -- 回执：我们拿不到阅读回执；sent_at 只表示"mingle 命令成功返回"
  receipt TEXT,
  -- 并发发送权（Armand 01:15）：先占坑再发，抢不到就跳过
  claimed_at TEXT,
  -- 触发来源（R2′）：mention/order/announcement/deadline；NULL 表示非 R2′ 触发，只允许 audible 群弹
  trigger TEXT CHECK (trigger IS NULL OR trigger IN ('mention','order','announcement','deadline'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_outbox_event ON outbox(dedupe_key);

-- 7f) 事实卡（owner 2026-12-02 01:41 第 2 条：让模型了解最新信息）
-- 只加表、不改现有表；事实卡是"输入"，derived 是"产物"
CREATE TABLE IF NOT EXISTS facts (
  fact_id      TEXT PRIMARY KEY,              -- 'fact:' || sha256(subject||kind||text)[:16]，可重算
  subject      TEXT NOT NULL,                 -- 谁的事实：'owner' / 'person:<contact_id>' / 'group:<conv_id>'
  kind         TEXT NOT NULL,                 -- 见下：取值受限，新增要改 CHECK（故意的）
  text         TEXT NOT NULL,                 -- 一句话事实，人可读；不做压缩、不存原文长段
  -- 来源：必须可回溯。至少一种来源非空，否则这条卡就是"编的"
  source_kind  TEXT NOT NULL
               CHECK (source_kind IN ('owner_authored','mentioned','observed','inferred')),
  source_ref   TEXT,                          -- 记录四元组串 / 'pwa:<op_key>' / 'ask:<id>'
  cites        TEXT NOT NULL DEFAULT '[]',    -- json [{conv_id,sent_at,rowid,hash12}]，同 derived.cites
  -- 可信与时效
  confidence   REAL NOT NULL DEFAULT 0.5
               CHECK (confidence >= 0.0 AND confidence <= 1.0),
  valid_from   TEXT                           -- ISO8601+08:00；空=未知起点
               CHECK (valid_from IS NULL OR valid_from LIKE '____-__-__T__:__:__+08:00'
                      OR valid_from LIKE '____-__-__T__:__:__.___+08:00'
                      OR valid_from LIKE '____-__-__T__:__:__.__+08:00'),
  valid_until  TEXT                           -- 绝对失效时间（政策/证件/学期）
               CHECK (valid_until IS NULL OR valid_until LIKE '____-__-__T__:__:__+08:00'
                      OR valid_until LIKE '____-__-__T__:__:__.___+08:00'
                      OR valid_until LIKE '____-__-__T__:__:__.__+08:00'),
  stale_after  TEXT                           -- 相对失效：超过这个时刻就该提示"可能过期"
               CHECK (stale_after IS NULL OR stale_after LIKE '____-__-__T__:__:__+08:00'
                      OR stale_after LIKE '____-__-__T__:__:__.___+08:00'
                      OR stale_after LIKE '____-__-__T__:__:__.__+08:00'),
  status       TEXT NOT NULL DEFAULT 'active'
               CHECK (status IN ('active','stale','retracted','superseded')),
  supersedes   TEXT,                          -- 被哪条新卡取代（同 subject+kind 的演进链）
  -- 审计：不给 DEFAULT（由写入方显式给，时间本身是事实），但**必须匹配 ISO8601 带时区**
  -- Armand 2026-12-02 00:09：不给默认值只是"必须写"，不是"必须写对"；三种时间语义会让报告失真
  -- **只允许 +08:00**（Armand 2026-12-02 00:21 的实例；用 LIKE 而非 GLOB——GLOB 的 `_` 是字面量）：多时区混存会让
  -- `ORDER BY created_at` 的字典序与绝对时刻相反（'20:00+00:00' 排在 '01:00+08:00' 前面而实际更晚）。
  -- 能被一个 CHECK 判掉的事，不要靠每个查询的作者记得去换算。
  created_at   TEXT NOT NULL
               CHECK (created_at LIKE '____-__-__T__:__:__+08:00'
                      OR created_at LIKE '____-__-__T__:__:__.___+08:00'
                      OR created_at LIKE '____-__-__T__:__:__.__+08:00')
               -- 格式合法 ≠ 值合法（Armand 2026-12-02 00:32）：'2026-13-45T99:99:99+08:00' 能过 LIKE，
               -- 但 datetime() 对它返回 NULL，所以再加一道"能解析"。已知残留：'2026-02-30' 会被规范化成 03-02。
               CHECK (datetime(created_at) IS NOT NULL),
  updated_at   TEXT NOT NULL
               CHECK (updated_at LIKE '____-__-__T__:__:__+08:00'
                      OR updated_at LIKE '____-__-__T__:__:__.___+08:00'
                      OR updated_at LIKE '____-__-__T__:__:__.__+08:00')
               CHECK (datetime(updated_at) IS NOT NULL),
  created_by   TEXT NOT NULL DEFAULT 'owner'
               CHECK (created_by IN ('owner','agent','import')),
  -- 明确不许出现的：正文长段、聊天原文、任何凭据
  CHECK (length(text) <= 500)
);

CREATE INDEX IF NOT EXISTS ix_facts_subject_kind ON facts(subject, kind, status);
CREATE INDEX IF NOT EXISTS ix_facts_valid ON facts(status, valid_until, stale_after);

-- kind 的取值与"什么情况下该建卡"（草案，等裁定）：
--   policy     政策/规则（如"今年高考政策 X"）—— 变化最快，必须带 valid_until
--   goal       他的目标/计划
--   identity   他的名字/角色/专业/年级
--   project    当前项目与分工
--   preference 工作方式偏好
--   constraint 硬约束（时间、预算、设备）
--   relation   谁是谁（person_link 之外的语义关系）
--   event_log  已发生的事实（"11-28 交了材料"）

-- 判定记录：每次"用事实卡做了判断"都落一条，用于事后核"当时依据什么"（也是将来训练的语料）
CREATE TABLE IF NOT EXISTS fact_uses (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  fact_id     TEXT NOT NULL REFERENCES facts(fact_id),
  used_at     TEXT NOT NULL,
  used_for    TEXT NOT NULL,                  -- 'classify' / 'ask:<q>' / 'notify' / 'derive'
  query       TEXT,                            -- 当时的查询/触发串（可为空）
  was_stale   INTEGER NOT NULL DEFAULT 0      -- 1=用的时候已经过期（必须同时向人提示）
);
CREATE INDEX IF NOT EXISTS ix_fact_uses_fact ON fact_uses(fact_id, used_at);

-- 8) 人物归并：候选由数据层给，confirmed 只能 owner 主 DM
CREATE TABLE IF NOT EXISTS person_link (
  person_a TEXT NOT NULL, person_b TEXT NOT NULL,
  cites TEXT NOT NULL, confidence REAL,
  state TEXT NOT NULL CHECK (state IN ('candidate','confirmed','rejected')),
  decided_by TEXT, decided_at TEXT,
  PRIMARY KEY (person_a, person_b),
  CHECK (state <> 'confirmed' OR decided_by='owner')
);
