# CodeHub 模拟远端（本地测试用）

这个目录用来在没有公司 CodeHub 权限时模拟“远端仓库”的核心 Git 行为，避免直接拿朋友的正式仓库做实验。

## 已模拟的特性

- HTTP 远端 URL，可用 `git clone` / `git fetch` / `git push`（Git Smart HTTP）；
- 裸仓库 `repos/industry-knowledge-base.git`，默认分支 `main`；
- 完整提交历史；
- 主页 `http://127.0.0.1:3001/` 可查看仓库列表、默认分支、主分支保护状态、最近提交，以及每次提交对应的文章标题；
- 主分支保护：裸仓库配置了 `receive.denyNonFastForwards` 和 `receive.denyDeletes`，普通 push 可以，强推和删除会被拒绝；
- 当前知识库仓库 `hotspot-demo/knowledge-base` 的 `origin` 已指向该测试远端。

## 启动

```powershell
cd <仓库目录>\source\hotspot-work\codehub-sim
& '<仓库目录>\source\hotspot-demo\.venv\Scripts\python.exe' codehub_sim.py --root repos --port 3001
```

远端地址：

```text
http://127.0.0.1:3001/industry-knowledge-base.git
```

项目 `.env` 里当前配置为：

```text
HOTSPOT_CODEHUB_REMOTE=http://127.0.0.1:3001/industry-knowledge-base.git
HOTSPOT_CODEHUB_BRANCH=main
```

## 还没有模拟的特性

- CodeHub 的网页界面、账号/SSO、权限角色、MR/PR、Webhook；
- 上传/下载之外的 HTTP 认证（当前是本机 localhost 测试地址，没有登录认证）；
- CodeHub 平台的 CI、通知和审计页面。

这些不影响验证“审核通过 → Markdown → 本地 commit → push 到远端默认分支”的 Git 链路。正式接入时只替换 `.env` 里的远端 URL/分支，并在本机配置好 CodeHub 的 SSH key 或 HTTPS 凭据即可，不要把凭据发到聊天里。
