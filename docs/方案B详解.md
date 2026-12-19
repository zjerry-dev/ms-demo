# 方案 B 详解：单机切网下的持久化任务队列与独立 worker

> 作者：Jerry · zjerry-dev  
> 返回：[项目总览](../README.md)

## 1. 问题是什么

这个项目有一个很现实的约束：

- 外网环境可以访问公开来源、抓取文章，也可以调用外部模型；
- 内网环境才能使用内网模型、提交知识库；
- 为了抓一篇文章，整台机器需要在 public 和 intranet 之间切换；
- 如果让 Agent 在同一轮对话里一直等着切网、抓取和清洗，那么网络切换可能把 Agent 自己的连接也切断。

于是有了一个朴素的问题：**能不能让 Agent 只负责“想做什么”，真正需要等待的事情交给一个不会因为聊天断开而消失的后台进程？**

## 2. 三个方案，为什么最后选 B

| 方案 | 思路 | 取舍 |
|---|---|---|
| A：独立管理通道 | 给 Agent 留一条不受切网影响的管理入口 | 需要额外管理入口或机器，不适合当前单机场景 |
| **B：持久化队列 + 独立 worker** | Agent 只入队，worker 后台按阶段执行 | 当前选择；实现成本适中，状态可以持久化 |
| C：不整机切网 | 双网卡、代理或双 worker 分区处理 | 需要 IT 提供网络条件，当前没有实施 |

选 B 不是因为它“最先进”，而是因为它在当前约束下把不确定性收拢到了可检查的地方：Agent 的会话不必等待，任务状态保存在 SQLite，worker 中断后可以续跑。

## 3. 完整流程

```text
DSH 行业热点 Agent
  → 调用 hotspot_ingest_url
  → POST /api/jobs/ingest
  → ingest_jobs 新增一行：status=queued, stage=queued
  → 返回 job_id

飞书群 / 单聊 @机器人 + 链接
  → bot.enqueue_message_text
  → ingest_jobs 新增一行：status=queued, stage=queued
  → 先回“已加入后台队列，任务 #N”
  → job_notifications 记录原会话

独立 worker
  → 领取最早排队的任务：status=running, stage=claimed, attempts+=1
  → 切到 public（本地模拟）
  → 健康检查
  → 抓取文章正文
  → 切回 intranet（本地模拟）
  → 健康检查
  → 调用配置的内网模型清洗
  → status=done，保存 article_id、draft_hash
  → 待审核草稿出现
  → 通知线程把审核卡片发回原飞书会话

人工审核
  → 在审核页或飞书卡片点“确认入库”
  → 生成 Markdown、本地 git commit、推送测试远端
```

这里 Agent 不负责等待抓取，也不负责切网。它只是任务的生产者；worker 是任务的执行者。

## 4. 数据模型

`ingest_jobs` 是方案 B 的核心表，记录：

- `id`：任务编号；
- `url` / `source`：目标链接和来源；
- `status`：`queued` / `running` / `done` / `failed` / `uncertain`；
- `stage`：更细的阶段，如 `claimed`、`switching_public`、`fetching_public`、`switching_intranet`、`cleaning_intranet`、`requeued`；
- `attempts`、`started_at`、`finished_at`；
- `article_id`、`draft_hash`；
- `error`、`result_json`。

另有 `network_state` 保存当前 profile，`network_events` 记录切换历史和健康检查结果；`articles`、`drafts`、`approvals`、`commits` 继续负责文章、草稿、审核和提交；`job_notifications` 记录 `job_id`、原 `chat_id`、发送时间和错误，用于把终态结果送回发起任务的飞书会话。发送成功后才标记 `sent_at`，bot 重启后会补发未发送的通知；重试 job 会重置对应通知。

关键点：任务状态不放在页面内存里，也不放在聊天上下文里，而是放在数据库里。因此页面、Agent、worker 都能读到同一份事实。

## 5. 网络 profile：先做成可测试的状态机

| profile | 含义 | 允许的事情 |
|---|---|---|
| `public` | 公网环境（模拟） | 抓取公开来源 |
| `intranet` | 内网环境（模拟） | 内网清洗、审核提交 |
| `uncertain` | 健康检查失败或切换异常 | 暂停需要网络的操作，等待人工恢复 |

当前“切网”只是修改 SQLite 状态并做健康检查：public 检查约定的公网 URL 是否可达；intranet 检查本地知识库和 CodeHub 测试远端是否可达。**这不是实际的 xGate，也没有真正断开网卡。**

但它仍然有用：它验证了“什么状态允许什么操作”的闸门逻辑。真正接 xGate 时，只需要把“改状态 + 健康检查”换成本地固定动作。

## 6. worker 的可靠性设计

- **单实例锁**：同一台机器上只允许一个 worker 运行。重复启动时会提示已有 worker，并退出。
- **中断续跑**：worker 启动时把遗留的 `running` 任务重新放回队列，标记 `stage=requeued`，之后继续处理。
- **重复提交**：同一 URL 还在 queued/running 时再次提交，会复用同一个 job，不会重复入队。
- **状态更新**：每个阶段都会写数据库，页面看到的是最新状态，而不是猜测。
- **重试限制**：只有 failed/uncertain 才允许重试；done 任务重试会返回 409；重试复用原 job，`attempts` 递增。
- **人工边界**：worker 只生成待审核草稿；确认入库和拒绝都只能由白名单审核人操作。

## 7. 让失败可重复：故障注入

为了验证“不是只有成功路径能跑”，worker 支持只在本地测试用的故障参数：

- `--sim-delay-ms 2000`：每个阶段多停 2 秒，便于看到中间状态；
- `--sim-fail-stage switch_public`：模拟切 public 失败；
- `--sim-fail-stage fetch`：模拟抓正文失败；
- `--sim-fail-stage switch_intranet`：模拟切回内网失败；
- `--sim-fail-stage clean`：模拟清洗失败。

预期结果：

| 故障 | 任务最终状态 | 留下什么 |
|---|---|---|
| 切 public 失败 | uncertain | 没有文章，profile 标记为不确定 |
| 抓取失败 | failed | 没有文章，任务可重试 |
| 切回 intranet 失败 | uncertain | 正文已保存，等恢复后重试 |
| 清洗失败 | failed | 正文在，没有草稿 |

重试时应先让 profile 恢复正常，再用**不带故障参数**的 worker 启动，否则重试还会继续碰到同一个注入故障。

## 8. 怎样验证与演示

1. API 健康检查：`GET http://127.0.0.1:8787/api/health`；
2. 检查当前 profile 为 `intranet`；
3. 入队一条未入库的文章链接，拿到 job_id；
4. 审核页顶部看到“后台任务 #N”及阶段；
5. 等 `done`，看到待审核草稿；
6. 人工确认，看到 commit；打开 CodeHub 测试远端首页，看到新提交和文章标题；
7. 需要展示失败分支时，用延迟/故障参数重启 worker，演示完恢复普通 worker。

当前测试包括：重复提交不重复建任务、done 不可重试、worker 单实例锁、四种故障注入、失败重试、中断后续跑和延迟模式。这些测试尽量在临时 SQLite / 临时 git 仓库中进行，不污染演示数据库。

## 9. 边界与下一步

- 目前切网、内网模型、CodeHub 远端都是本地模拟；
- 2026-12-18 已验证：真实飞书里的带链接消息已经接入方案 B 队列（`bot.enqueue_message_text` → `ingest_jobs` → worker → `job_notifications` → 审核卡片回到原会话）。成功路径已在真实飞书测试中通过，另用临时 DB 验证了失败通知、重试后重新通知与多会话登记；
- 真实 xGate 下的 Agent 断连、网络重连、跨环境模型可达性，还需要真实网络条件验证；
- 下一步是替换真实 xGate 适配、内网模型和 CodeHub 测试仓库，并补齐飞书新入口的异常回归（失败、重试、bot 重启补发）与审计场景。

## 10. 一句话总结

方案 B 的核心不是“队列”这个词，而是把三件事分开：

> **Agent 负责决定，worker 负责等待；SQLite 负责记住；人负责最后确认。**

相关文章：[项目总览](../README.md) · 动手验收：[方案 B 完整测试指南](方案B完整测试指南.md)
