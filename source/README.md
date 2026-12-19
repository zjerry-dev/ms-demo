# 方案 B 本地演示源码包

这是 [方案 B 完整测试指南](../docs/方案B完整测试指南.md) 配套的本地演示源码，用来在 Windows 上完成 T01–T12 测试。

## 包含什么

```text
source\
├─ setup.ps1                         第一次使用：恢复示例 knowledge-base Git 仓库
├─ knowledge-base.bundle             示例知识库的 git 历史（用 setup.ps1 检出）
├─ hotspot-demo\
│  ├─ app\                           本地 API、worker、审核页、模拟网络、模拟模型
│  ├─ config\                        演示用订阅源、维度、测试审核人
│  ├─ requirements.txt
│  ├─ .env.example
│  └─ .gitignore
└─ hotspot-work\
   └─ codehub-sim\                   本地 CodeHub 模拟服务
      ├─ codehub_sim.py
      ├─ README.md
      └─ repos\industry-knowledge-base.git
```

## 开始使用

1. 打开 PowerShell，进入 `source` 目录（本目录）。
2. 先运行一次：

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup.ps1
   ```

   它会把 `knowledge-base.bundle` 检出为 `hotspot-demo\knowledge-base`，并把该仓库的 `origin` 指向本地 CodeHub 模拟远端 `http://127.0.0.1:3001/industry-knowledge-base.git`。这个步骤可以重复运行。
3. 之后按 [方案 B 完整测试指南](../docs/方案B完整测试指南.md) 的第 1 节创建 `.venv`、填写 `.env`，再启动 API、worker 和 CodeHub 模拟服务。

## 这个包故意不带什么

- 不带 `.env`、真实飞书 App Secret、API Key、SSH key 或任何账号凭据；
- 不带 `.venv`，由你自己的 Python 环境安装依赖；
- 不带 `data/`、已有数据库、会话文件或运行日志；
- 不带旧的长篇教程草稿、博客和其他与本次测试无关的文件；
- 不包含真实 XGate、真实内网模型或公司正式 CodeHub，这些仍然是模拟。

`.env` 的模拟模型地址、占位 Key 和模型名都在 `.env.example` 的“本地演示”注释里；按测试指南复制即可，不要换成真实密钥。

为了让公开源码包脱敏，示例里的模拟模型/路由标识改成了 `hotspot-*`，审核人默认是 `tester`，行业关注词里的公司名换成了“示例公司”。这些改动不影响方案 B 的队列、worker、网络状态机和人工审核流程。
