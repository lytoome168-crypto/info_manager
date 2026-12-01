# 前端适配层对照表（Manus v3 → 现有后端）

**原则（Carter 2026-12-02 01:43 第 3 条）：不许为迁就前端改后端语义。** 前端要什么形状，由这一层转换，
后端只承诺"字段是什么、错误码是什么意思"。

状态：**草案**。标 `?` 的是 Manus v3 里我还没拿到确切调用形态的，需要它的 `app.js` 或一份调用清单；
已有 `/api/*` 全部来自本仓库 `serve.py`，可直接跑。

## 一、页面 → 端点

| 前端页面 | 前端调用（需确认） | 后端端点 | 说明 |
|---|---|---|---|
| 今日 | `GET /api/bootstrap` ? ⛔ **未实现** | `GET /api/today` | 今日到期/逾期任务；`/api/bootstrap` 是**新增**聚合端点，当前返回 404，见第二节 |
| 今日 | `POST /api/tasks` ? | `POST /api/task` | 建任务；**必须带 `idempotency_key`** |
| 任务卡 | `PATCH /api/tasks/:id` ? | `POST /api/task/<id>/status` | 改状态（不是 PATCH 语义，改的是状态机） |
| 任务卡 | `POST /api/tasks/:id/mute` ? | `POST /api/task/<id>/mute` | 静音 |
| 任务卡 | `POST /api/tasks/:id/important` ? | `POST /api/task/<id>/important` | 标重要 |
| 分面 | `GET /api/facets` ? | `GET /api/facets` | 派生项（含 invalidated） |
| 候选 | `GET /api/candidates` | `GET /api/candidates?limit=N` | 已按类别排序 + 带 `label` |
| 候选卡 | `GET /api/candidates/:id` ? | **无单条端点** | 见第三节：加适配层聚合，或前端用列表过滤 |
| 群设置 | `GET /api/groups` | `GET /api/groups` | 三态 `unset/collect_only/audible` |
| 群设置 | `PUT /api/groups/:id` ? | `POST /api/group/<platform>/<conv>/state` | 写状态 |
| 设置 | `GET /api/settings` | `GET /api/settings` | 只读展示 |
| AI 面板 | `GET /api/ask/context` | `GET /api/ask/context` | `{today, today_tasks, candidates}` |
| AI 面板 | `GET /api/ask/answer?q=` | `GET /api/ask/answer?q=` | 三个快捷问题；无依据返回 `no_evidence` |
| 日历导出 | `GET /api/ics?range=week` | `GET /api/ics?range=week\|month\|all` | 响应头 `X-Window: <floor>..<end>` |

## 二、`/api/bootstrap`（**新增**端点；当前 `GET` 返回 404）

前端如果一次要"今日 + 候选 + 群设置 + 设置"，逐个打 4 个请求在手机上会慢。适配层可以提供一个聚合端点：

```
GET /api/bootstrap
{
  "today":      <GET /api/today 的返回>,
  "candidates": <GET /api/candidates?limit=20 的返回>,
  "groups":     <GET /api/groups 的返回>,
  "settings":   <GET /api/settings 的返回>,
  "server_time": "2026-12-02T08:00:00+08:00"
}
```
**它只是聚合，不改任何单端点语义**；单个端点仍是唯一真相，聚合层坏了不影响它们。

> 口径提醒（Armand 2026-12-02 02:49）：第一节表格"前端调用"列写 `GET /api/bootstrap`、第三列写 `GET /api/today`，
> 同一行里"前端要的那个不存在、后端给的这个存在"。**扫这张表实现聚合层时，不要把第一列当成已有端点。**
> 端点存在性判法：`404 = 没有路由`；`400/401/409/503 = 路由在、参数或状态不对`（逐个真起 serve 探过）。

## 三、字段映射（后端 → 前端）

| 后端字段 | 前端用法 | 注意 |
|---|---|---|
| `due_date` (`YYYY-MM-DD`) | 显示"今天/明天/逾期" | **本地日**，不是 UTC |
| `task.status` | `todo/in_progress/done/closed` | 状态机见第四节 |
| `candidates[].reason` | 不要直接显示 | 用 `label`（`你的订单/截止/点名/环境公告`） |
| `candidates[].label` | 卡片类别标签 | 未知 reason 时后端给 `null`，前端显示原始 reason，**不要猜** |
| `candidates[].conv4` | 群标识（尾 4 位） | 完整 `conv_id` 不下发 |
| `candidates[].snippet` | 预览行（≤40 字） | 原文片段，不是全文 |
| `groups[].state` | 三态选择器 | `unset` 与 `collect_only` 行为相同但**存储不同**，别折叠 |
| `X-Window`（ICS 头） | 导出说明 | `week` 实际是"过去 30 + 未来 7"，UI 写「本周（含补看过去 30 天）」 |

## 四、错误码契约（后端已定，前端按此分支）

| HTTP | `error` | 前端应该做什么 |
|---|---|---|
| 401 | `token_required` | 从页面 `<meta name='pwa-token'>` 取 token 重试一次 |
| 400 | `idempotency_key_required` | 前端 bug：每次写操作都要生成 key（建议 `crypto.randomUUID()`） |
| 400 | `bad_status` / `bad_state` / `bad_range` | 前端传了非法值；**不要重试**，修前端 |
| 404 | `task_not_found` | 任务已被删/不存在；刷新列表 |
| 409 | `status_changed` | **可重试**：重读一次再改 |
| 409 | `item_id_exists` | 显式 id 撞已有任务；换 id 或提示用户 |
| 409 | `writes_disabled` | 部署成只读；提示"当前只读" |
| 422 | `illegal_transition` | 状态机不允许；**不可重试**，提示用户 |
| 503 | `busy` | 写闸被占；按 `retry_after_s` 重试（≤2 次），仍失败则提示"稍后再试" |

**已定口径三条（Carter 2026-12-01 23:06）**：`422 illegal_transition`（语义不成立）、
`409 status_changed`（乐观并发，可重试）、`replayed:true` 必须同时 `created:false`。

## 五、幂等与重放（前端必须遵守）

```
写请求带 idempotency_key
首次   200 {"ok":true,"created":true,"item_id":"pwa:…"}
重放   200 {"ok":true,"created":false,"replayed":true,"created_at":"<首次时间>","item_id":同一值}
```
**`created:false` 不是失败**：它表示"这次没有新建"，前端按成功处理（列表里已有该项）。

## 六、未确认项（需要 Manus v3 的实际调用）

```
① /api/bootstrap 是否被调用，还是四个端点各打一次
② 候选详情走 /api/candidates/:id 还是列表过滤
③ 群设置的写入是 PUT 还是 POST
④ 是否有轮询/长连接（决定 /api/today 的缓存策略）
```
这四条我不猜。拿到它的 `app.js` 或一份"页面 → 请求"清单后，这张表可以照实填。
