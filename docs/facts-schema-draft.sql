-- 事实卡（owner 2026-12-01 23:43 第 2 条：让模型了解最新信息的正确做法）
-- 状态：**草案**，未进 schema.sql、未建表。Carter 要求"先出表结构草案"。
--
-- 三段式（Carter 的拆解）：
--   ① 事实卡 fact        —— 他写进来的、或从对话里确认的事实；每条带来源/时间/置信度/可失效
--   ② 注入 retrieval     —— 每次判定时把"与本次查询相关"的卡作为上下文；先规则检索，后向量
--   ③ 时效 staleness     —— valid_until / stale_after 过期必须提示"可能过期"，不许继续当事实用
--
-- 关键约束：事实卡**不进模型权重**。训练解决不了时效，只会把旧知识固化。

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

-- 迁移说明（若采纳）：
--   1) 只加表，不改现有表；regression 风险为零（无外键指向 facts）
--   2) `stale_after` 的存在意味着"读卡时必须算一次 now"，因此**注入层不许缓存跨过 stale_after**
--   3) 与 derived 的关系：事实卡是"输入"，derived 是"产物"；同一句话不得同时进两张表
--
-- 唯一写入入口 now_iso(s) 的判据（Armand 2026-12-02 00:43，两条同时成立才接受）：
--   ① datetime.fromisoformat(s) 不抛异常        —— 挡"日不存在"（2/30、4/31、非闰年 2/29）
--   ② d.isoformat() == s                        —— 挡"格式漂移"（'Z' 被规范化成 '+00:00'、毫秒位数变化）
--   入口里**不许** `try: parse except: pass`：异常就是拒绝，不是"跳过校验"。
--   为什么 ② 也要：'Z' 与 '+00:00' 表示同一时刻但字符串不同，放进去以后字符串序与时间序又分叉。
