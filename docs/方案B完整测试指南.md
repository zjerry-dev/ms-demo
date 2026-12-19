# 方案 B 完整测试指南：从启动到验收

> 配套阅读：[方案 B 详解](方案B详解.md) · [项目总览](../README.md)  
> 作者：Jerry · zjerry-dev · 更新：2026-12-19

这篇是操作手册。目标是：**找一台 Windows 电脑，从零启动本地演示版，亲手验证方案 B 的队列、独立 worker、自动切网模拟、故障恢复、人工审核和 CodeHub 模拟提交。**

核心测试只需要本地审核页 + API + worker + CodeHub 模拟服务，**不需要飞书账号、DSH Agent、真实 XGate、真实内网模型或外部模型 Key**。

> **源码已经在这个仓库里**：测试用源码放在 [`source/`](../source)。按下面步骤克隆或下载仓库即可，不需要另外向交付人要压缩包。

## 1. 开始前：下载文件与约 10 分钟准备

建议把仓库克隆到一个没有空格、没有中文的路径，例如：

```powershell
git clone https://github.com/zjerry-dev/ms-demo.git D:\ms-demo
$ROOT = 'D:\ms-demo\source'
$DEMO = "$ROOT\hotspot-demo"
Set-Location $DEMO
```

如果你已经下载 ZIP，把 `$ROOT` 改成解压后的 `...\ms-demo\source` 即可。**每新开一个 PowerShell 窗口，都要先设置 `$ROOT` / `$DEMO` 并进入对应目录。**

源码目录大致如下：

```text
D:\ms-demo\source\
├─ setup.ps1                     第一次使用：准备示例知识库 Git 仓库
├─ knowledge-base.bundle         示例知识库的 bundle
├─ hotspot-demo\
│  ├─ app\                       主程序
│  ├─ config\                    演示配置
│  ├─ requirements.txt
│  ├─ .env.example
│  └─ .gitignore
└─ hotspot-work\
   └─ codehub-sim\               本地 CodeHub 模拟服务
      ├─ codehub_sim.py
      └─ repos\
```

第一次使用，先在 `source` 目录运行一次准备脚本，把示例知识库从 bundle 检出成 `hotspot-demo\knowledge-base`，并设置好它的本地远端：

```powershell
Set-Location $ROOT
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

脚本还会把这个示例知识库的本地 git 作者设为 `Hotspot Demo <hotspot-demo@localhost>`，这样后面的测试提交不会使用你电脑上的私人 git 身份。

环境要求：

- Windows 10/11（当前 worker 的单实例锁使用 Windows 文件锁，其他系统未按这份指南验证）；
- Python 3.12（本项目当前使用 3.12.14；其他 3.10+ 版本未逐个验证）；
- 能访问公开新闻站点，例如 `qbitai.com`；
- 预留至少 1 GB 磁盘空间给 Python 环境和测试数据。

仓库不包含 `.venv`，第一次先创建：

```powershell
Set-Location $DEMO
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` 只装 `trafilatura` 和 `lark-oapi` 等几个包。

### 1.1 配置 `.env`

把 `.env.example` 复制成 `.env`。本地演示至少设置下面这些；**用模拟模型和模拟远端，不要填任何公司真实密钥**：

```powershell
Set-Location $DEMO
Copy-Item .env.example .env -ErrorAction SilentlyContinue
notepad .env
```

在 `.env` 里确认或改成下面的值。前三项用的是**项目自带的“内网模型（模拟）”**：打开 `.env.example`，找到标着“本地演示”的三行注释，取消每行行首的 `#`，把模拟地址、本地占位 Key 和模型名原样复制到 `.env` 即可（不要换成真实的模型地址或 Key）：

```text
HOTSPOT_LLM_CHAT_URL=<.env.example 里“本地演示”的模拟地址>
HOTSPOT_LLM_API_KEY=<.env.example 里的本地占位 Key>
HOTSPOT_LLM_MODEL=<.env.example 里的模拟模型名>
HOTSPOT_CODEHUB_REMOTE=http://127.0.0.1:3001/industry-knowledge-base.git
HOTSPOT_CODEHUB_BRANCH=main
```

说明：

- 这里的“内网模型”是项目自带的**规则模拟**，不是真的大模型；
- `HOTSPOT_CODEHUB_REMOTE` 指向本机 3001 的**模拟远端**，不是公司 CodeHub；
- 飞书配置可以先留空；本地审核页不依赖飞书；
- `.env` 不要上传 GitHub，不要在群里发。真实测试应用凭据也不要放进这篇指南的测试记录。

### 1.2 设置本地审核人

打开 `config\reviewers.json`，把 `reviewers` 列表改成你自己的测试名字，例如：

```json
{
  "reviewers": ["tester"],
  "feishu_open_ids": []
}
```

仓库默认的审核人已经设为 `tester`；你可以改成自己的测试名字。审核页会按这份白名单决定谁可以点“确认入库”或“拒绝”。**名字不在白名单里，审核操作会被拒绝。**

### 1.3 确认测试环境

`setup.ps1` 恢复的 `knowledge-base` 是示例知识库（包含几个公开文章页面和一条已有历史）。测试会往里新增文章、草稿和 git commit。如果不想改仓库里的示例状态，建议先把整个 `source` 复制到另一个目录，再在那份副本里测试。

不要拿正式知识库、公司内网链接或公司 CodeHub 做这里的手工故障注入测试。

## 2. 启动三个服务

开三个 PowerShell 窗口，都在项目根目录下运行。

**窗口 1：热点 API + 本地审核页**

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.api
```

看到：

```text
热点 API 已启动：http://127.0.0.1:8787
```

**窗口 2：独立 worker**

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.worker
```

看到：

```text
[worker] 已启动，等待 ingest_jobs 任务…
```

**窗口 3：CodeHub 模拟远端**

```powershell
Set-Location "$ROOT\hotspot-work\codehub-sim"
& "$DEMO\.venv\Scripts\python.exe" codehub_sim.py --root repos --port 3001
```

然后打开并记住三个地址：

| 地址 | 用途 |
|---|---|
| <http://127.0.0.1:8787/review> | 提交链接、查看后台任务、审核卡片 |
| <http://127.0.0.1:3001/> | 查看模拟远端的提交记录 |
| <http://127.0.0.1:8787/api/health> | API 健康检查，应返回 `ok` |

不需要启动 `app.feishu_bot`，也不需要打开 DSH（Agent 入口不是本指南的前置条件）。

### 2.1 三分钟基础检查

在任意 PowerShell 窗口里：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8787/api/health'
Invoke-RestMethod 'http://127.0.0.1:8787/api/network'
Invoke-RestMethod 'http://127.0.0.1:8787/api/jobs?limit=3'
```

预期：

- 健康检查返回 `status = ok`；
- 网络 profile 显示 `intranet`；
- 最近任务列表能正常返回（新环境可能是空列表）。

如果 profile 是 `uncertain`，先恢复：

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.network switch intranet
```

如果 profile 是 `public` 而你想从最常见的基准路径开始：

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.network switch intranet
```

这一步只是把本地模拟 profile 写回 `intranet` 并做健康检查，不会动真实网络。

### 2.2 准备新链接

下面这些链接是 2026-12-19 检查时还没有入库的公开文章，可用于测试（测试会消耗它们，不能无限重复用于“新文章”）：

```text
https://www.qbitai.com/2026/12/517984.html
https://www.qbitai.com/2026/12/517972.html
https://www.qbitai.com/2026/12/517873.html
https://www.qbitai.com/2026/12/517876.html
https://www.qbitai.com/2026/12/517864.html
https://www.qbitai.com/2026/12/517852.html
```

如果某条已经提示“已有草稿”，换一条；也可以打开 <https://www.qbitai.com/feed> 选一条未入库的新文章。**每条“新任务”测试都请用一条新链接。**

## 3. 最低限度：先走一次完整成功路径（T01）

1. 确认三个服务正在运行，profile 是 `intranet`，worker 没有带 `--sim-*` 测试参数。
2. 打开 <http://127.0.0.1:8787/review>。
3. 在页面顶部的链接输入框粘贴一条新链接（例如上面的第一条），点 **发送链接**。
4. 页面顶部应出现 **“后台任务 #N”**，然后依次进入候选阶段：

   ```text
   queued → running(claimed)
   → switching_public → fetching_public
   → switching_intranet → cleaning_intranet → done
   ```

   因为正常 worker 大约半秒轮询一次，整个流程几秒就跑完，你可能只能看到 `queued`、`running` 和 `done` 的一部分。想看全阶段，见 T02。
5. 等 `status` 变成 `done`，页面里出现一张新的**待审核草稿**卡片。此时**不要**点确认。

用接口检查这个任务：

```powershell
$j = (Invoke-RestMethod 'http://127.0.0.1:8787/api/jobs/<把N换成任务号>').job
$j.id
$j.status       # done
$j.stage        # done
$j.attempts     # 1
$j.error        # 空
$j.article_id   # 有值
$j.draft_hash   # 有值
```

`GET /api/jobs/<id>` 返回的顶层是 `{ "ok": true, "job": {...} }`；最近任务列表则是 `{ "count": ..., "items": [...] }`。

**T01 通过标准**

- 提交后立即有 job_id，页面不会卡在“等待抓取”；
- 最终 `status=done`、`stage=done`、`attempts=1`；
- 出现了待审核草稿，但**没有自动审核、没有新 commit**；
- 结束时 `<http://127.0.0.1:8787/api/network>` 的 profile 回到 `intranet`；
- worker 控制台的阶段日志与 job 状态吻合。

如果提交后看到 `queued` 一直不动：看 worker 窗口是否在运行、是否被上一个失败测试提前停掉。

## 4. 必做验收清单

建议按顺序做。每完成一项，在测试记录里写下任务号、看到的状态和结论。故障类测试只使用公开文章，不要用内部资料。

### T02 — 观察完整阶段（延迟模式）

正常 worker 太快，可以停下来让它每次阶段后睡 2 秒：

```powershell
# 窗口 2 按 Ctrl+C 停掉普通 worker，然后用同一窗口启动：
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.worker --sim-delay-ms 2000
```

输入一条新链接，持续查看审核页顶部或调用 `GET /api/jobs/<id>`，确认能看到 `switching_public`、`fetching_public`、`switching_intranet`、`cleaning_intranet` 这些阶段。测试完按 Ctrl+C 停掉，恢复不带参数的 worker：

```powershell
.\.venv\Scripts\python.exe -m app.worker
```

**通过标准**：阶段名与上表一致，最终仍为 `done`；没有因为“慢”而丢任务。

### T03 — 关闭审核页，任务继续

用普通 worker 提交新链接，看到“后台任务 #N”后**立刻关闭审核页标签页**（不要停 API、worker）。等几秒后重新打开 <http://127.0.0.1:8787/review>。

**通过标准**：任务仍然是同一个 job，最终在后台变成 `done`，重新打开页面能看到待审核草稿。

### T04 — worker 没启动时，任务留在队列

在 worker 窗口按 Ctrl+C 停止它。到审核页提交一条新链接，等 2–3 秒：

- job 应为 `status=queued, stage=queued`，`attempts=0`；
- 没有文章、没有草稿；
- API 始终可用。

然后重新运行：

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.worker
```

**通过标准**：worker 启动后自动领取刚才的任务，最终 `done`；页面重新打开后状态还在。这验证的是状态保存在 SQLite，而不是页面内存或聊天上下文里。

### T05 — 同一链接的重复提交会复用活动任务

先停掉 worker，让它保持 `queued`，然后在 PowerShell 里连续提交两次同一个新链接：

```powershell
$body = @{
  url = 'https://www.qbitai.com/2026/12/517984.html'
  source = '方案B测试-重复提交'
} | ConvertTo-Json

$r1 = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/jobs/ingest' -ContentType 'application/json' -Body $body
$r2 = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/jobs/ingest' -ContentType 'application/json' -Body $body

$r1.job.id
$r2.job.id       # 应和第一次相同
$r2.job.reused   # 应为 True
```

**通过标准**：`r2.job.id == r1.job.id`，第二次 `reused=true`，任务列表里没有多出第二条同 URL 的 queued/running 任务。随后启动 worker 让它跑完。

> 注意：只有 queued/running 的活动任务会复用。任务已经 done 后再提交同一 URL，会新建一个任务，但 worker 会复用已有文章和草稿，不重复抓取、不重复清洗。

### T06 — 单 worker 锁与串行处理

保留正在运行的 worker，再开一个 PowerShell 窗口运行：

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.worker
```

**通过标准**：第二个 worker 立即退出，并提示“已有另一个 worker 正在运行，本次退出”，不会同时切网。

再验证串行：停掉 worker，先提交两条不同的新链接（都停 `queued`），然后启动一个带 `--sim-delay-ms 2000` 的 worker，观察一段时间：

- 同时只有第一条在 `running`；
- 第二条保持 `queued`；
- 第一条 `done` 后才领取第二条。

### T07 — worker 中途被停，重启后继续

1. 停掉普通 worker，使用 `--sim-delay-ms 2000` 启动。
2. 提交一条新链接，通过 `GET /api/jobs/<id>` 等到 `status=running` 且 `stage` 是 `fetching_public` 或之后的中间阶段。
3. 在 worker 窗口按 Ctrl+C 停掉 worker。
4. 立刻再次运行普通 worker：`.\.venv\Scripts\python.exe -m app.worker`。

**通过标准**

- 新 worker 启动时日志出现“上次中断：1 个 running 任务已重新排队”；
- 同一个 job 被继续处理，`stage` 会先显示 `requeued`（随后进入 `claimed` 等）；
- `attempts` 从 1 变成 2；
- 最终 `status=done`；
- 任务明细里只有同一个 article 和草稿，没有重复的文章。

### T08 — 网络状态为 uncertain 时停止处理，恢复后重试

先停掉普通 worker，用 CLI 让下一次切换健康检查失败：

```powershell
Set-Location $DEMO
.\.venv\Scripts\python.exe -m app.network switch public --fail-health
```

此时 `GET /api/network` 的 profile 应为 `uncertain`。重新运行普通 worker，再提交一条新链接：

**通过标准**

- job 最终 `status=uncertain`，没有生成文章或草稿；
- 没有继续进入抓取、清洗；
- 错误信息能看出是网络状态不确定，被闸门挡下。

恢复 profile（CodeHub 模拟服务要保证还在运行，否则 `intranet` 健康检查也可能失败）：

```powershell
.\.venv\Scripts\python.exe -m app.network switch intranet
```

确认 `GET /api/network` 回到 `intranet` 后，在审核页点 **重试任务**，或者：

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/jobs/<id>/retry' -ContentType 'application/json' -Body '{}'
```

**通过标准**：同一个 job 重新变为 `queued`，worker 再次处理，最终 `done`；`attempts` 会增加；没有另建 job。

### T09 — 四种故障注入（必做四项）

停掉普通 worker，然后分别用以下四条命令启动故障 worker；每次只带一个 `--sim-fail-stage` 参数：

```powershell
.\.venv\Scripts\python.exe -m app.worker --sim-fail-stage switch_public
.\.venv\Scripts\python.exe -m app.worker --sim-fail-stage fetch
.\.venv\Scripts\python.exe -m app.worker --sim-fail-stage switch_intranet
.\.venv\Scripts\python.exe -m app.worker --sim-fail-stage clean
```

每换一种故障前先停掉上一个 worker；每次提交一条**新的**链接，等任务进入终态后看 `GET /api/jobs/<id>` 和 `GET /api/network`。

| 注入阶段 | 应看到的最终状态 | 网络 profile | 留下了什么 |
|---|---|---|---|
| `switch_public` | job `uncertain` | `uncertain` | 没有文章、没有草稿 |
| `fetch` | job `failed` | 回到 `intranet` | 没有文章、没有草稿 |
| `switch_intranet` | job `uncertain` | `uncertain` | 已有文章和正文，没有草稿 |
| `clean` | job `failed` | `intranet` | 已有文章和正文，没有草稿 |

注意事项：

- `switch_public` 和 `switch_intranet` 只有在实际需要那一步切换时才会触发，所以做这两项前先保证 profile 是 `intranet`；
- 注入开关作用于整个 worker 进程。**要验证恢复，先按 Ctrl+C，再用不带 `--sim-fail-stage` 的普通 worker 启动**，然后恢复 profile 并重试同一个 job；
- `switch_public` 和 `switch_intranet` 失败后 profile 已经是 `uncertain`，先执行 `python -m app.network switch intranet`，确认恢复后再重试；
- 失败任务不会自动重试，需要人点“重试任务”或调用重试接口。

### T10 — 重试规则

对一个已经 `done` 的 job 调用：

```powershell
curl.exe -i -X POST -H "Content-Type: application/json" -d "{}" http://127.0.0.1:8787/api/jobs/<done任务号>/retry
```

**通过标准**：HTTP **409**，不会把已完成任务改回 queued。

再对一个 `failed` 或 `uncertain` 的 job 重试：它复用同一 job id，`attempts` 增加 1，之前已经抓到的正文/草稿会复用，不会重新建文章。

### T11 — 人工审核 + Markdown + CodeHub 模拟提交

在 T01 或 T02 完成后，先**不要**点确认，确认下面两个事实：

- 审核页上的草稿是“待审核”；
- <http://127.0.0.1:3001/> 上还没有因为这篇草稿产生的 commit。

然后在审核页点击 **确认入库**。当前审核人必须已经写进 `config/reviewers.json`，且 profile 应为 `intranet`。

**通过标准**

- 审核动作被记录，审核人是白名单中的名字；
- 本地 `knowledge-base` 仓库多一条提交，文件里有文章的 Markdown；
- CodeHub 模拟远端首页能看到新提交和文章标题；
- 可以在终端查看本地提交：

  ```powershell
  Set-Location "$ROOT\hotspot-demo"
  git -C knowledge-base log -1 --oneline
  ```

这一步会产生真实本地文件和 git commit（只是在测试用的本地仓库和模拟远端里）。不要拿正式仓库做测试。

### T12 — 拒绝路径

拿另一张已 `done` 的待审核草稿，在审核页点 **拒绝**（或填写原因后拒绝）。

**通过标准**：状态变为 rejected，记录审核人和原因；不会为它新增 Markdown commit 或推送。**人工可以拒绝，也说明没有人会自动替你点确认。**

## 5. 可选：真实飞书入口

本指南的核心部分（T01–T12）不需要飞书。这个源码包带了 `app.feishu_bot`，但只覆盖“带链接消息”这条入口；没有链接的普通聊天还需要 DSH headless 配置，那份配置不随测试包提供。若你已有自己的飞书测试应用凭据，可以额外做：

1. 在 `.env` 填好你自己的 `HOTSPOT_FEISHU_APP_ID`、`HOTSPOT_FEISHU_APP_SECRET` 等，并启动 `.\.venv\Scripts\python.exe -m app.feishu_bot`；
2. 在机器人所在的测试群 @机器人 + 一条新链接；
3. 预期：机器人先回一条“**已加入后台队列，任务 #N**…”的人工确认消息；
4. 等 worker 完成后，机器人把**审核卡片**发回同一个群/单聊；`failed`/`uncertain` 则发文字说明。

这条真实飞书链接 → 方案 B 队列 → worker → 回发卡片的成功路径已在 2026-12-18 现场测试通过。飞书测试需要公司/个人测试应用凭据，不能把密钥发到聊天或 GitHub；**不要因为飞书暂时不可用，就跳过本地审核页的 T01–T12**。

### 如果你要接着接真实 XGate

本指南的 `public` / `intranet` 只是本地模拟状态。接真实 XGate 前，先做完 T01–T12，再准备你所在网络的 XGate 调用方式、测试账号/权限、健康检查与回滚方法。真实切换可能断开飞书长连接和 DSH 连接，而且这些断连不是本地 SQLite profile 模拟能验证的。真实 XGate 下要重新验证切网失败、恢复、任务重试和通知补发。

## 6. 测试记录与收尾

建议保存这些证据：

- 每条新链接对应的 **job id**、最终 `status` / `stage` / `attempts`；
- 审核页截图：任务状态、待审核卡片；
- CodeHub 模拟远端页面的新 commit；
- 你的操作系统、Python 版本、测试日期；
- 每个故障注入使用的 `--sim-fail-stage` 参数。

收尾：

1. 确认故障 worker 已经停掉，重新启动**不带 `--sim-*`** 的普通 worker；
2. 执行 `.\.venv\Scripts\python.exe -m app.network status`，确认 profile 是 `intranet`；如果是 `uncertain`，执行 `switch intranet`；
3. 三个服务按 Ctrl+C 停止；
4. 如果用的是复制出来的测试副本，可以保留副本作为测试记录，不要把它和正式演示库混在一起。

## 7. API 速查

```text
GET  /api/health                  健康检查
GET  /api/network                 当前 profile 和更新时间
GET  /api/jobs?limit=10           任务列表：{ count, items }
GET  /api/jobs/<id>               单任务：{ ok, job }
POST /api/jobs/ingest             入队，Body: {"url":"...", "source":"方案B测试"}
POST /api/jobs/<id>/retry         重试 failed/uncertain，Body: {}
```

手工切 profile（只改本地模拟状态）：

```powershell
.\.venv\Scripts\python.exe -m app.network status
.\.venv\Scripts\python.exe -m app.network switch public
.\.venv\Scripts\python.exe -m app.network switch intranet
.\.venv\Scripts\python.exe -m app.network switch public --fail-health
```

## 8. 这套本地测试的边界

通过 T01–T12 只能说明**本地方案 B 的编排和持久化逻辑正常**，不能写成“已经通过真实 XGate 验收”。以下仍是本地模拟，或尚未验证：

- xGate 和网络切换：只改 SQLite 的 profile 并做健康检查，不会真的断网；
- 内网模型：本地规则模拟，不是公司内网大模型；
- CodeHub 远端：本机 3001 端口的模拟 Git 服务，不是公司正式仓库；
- 真实断网、切网后 DSH / 飞书长连接的断线和重连；
- 真实 XGate 的权限、超时、回滚和多实例并发切换；
- 定时采集任务和 worker 之间的全局网络互斥；
- 开机启动 / 一键启动。

这些边界不影响本地测试本身，但做验收结论时，请把“已验证”和“待真实环境验证”分开写。
