# 准备本地演示的知识库 Git 仓库。可重复运行。
# 用法：在 source 目录下执行
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1

$ErrorActionPreference = 'Stop'
$SourceRoot = $PSScriptRoot
$Demo = Join-Path $SourceRoot 'hotspot-demo'
$KnowledgeBase = Join-Path $Demo 'knowledge-base'
$Bundle = Join-Path $SourceRoot 'knowledge-base.bundle'
$Remote = 'http://127.0.0.1:3001/industry-knowledge-base.git'

if (-not (Test-Path -LiteralPath $Bundle)) {
    throw "找不到示例知识库 bundle：$Bundle"
}
if (-not (Test-Path -LiteralPath $Demo)) {
    throw "找不到 hotspot-demo：$Demo"
}

if (Test-Path -LiteralPath $KnowledgeBase) {
    if (-not (Test-Path -LiteralPath (Join-Path $KnowledgeBase '.git'))) {
        throw "已存在 knowledge-base 目录，但不是 Git 仓库。请确认没有手工改过它，再删除该目录后重新运行本脚本。"
    }
    Write-Host "knowledge-base 已经存在：$KnowledgeBase"
} else {
    & git clone --no-hardlinks $Bundle $KnowledgeBase
    if ($LASTEXITCODE -ne 0) {
        throw "从 bundle 恢复 knowledge-base 失败（git exit $LASTEXITCODE）"
    }
    & git -C $KnowledgeBase config user.name "Hotspot Demo"
    & git -C $KnowledgeBase config user.email "hotspot-demo@localhost"
    & git -C $KnowledgeBase remote set-url origin $Remote
    if ($LASTEXITCODE -ne 0) {
        throw "设置 knowledge-base 的 origin 失败（git exit $LASTEXITCODE）"
    }
    Write-Host "已恢复示例 knowledge-base：$KnowledgeBase"
}

$Bare = Join-Path $SourceRoot 'hotspot-work\codehub-sim\repos\industry-knowledge-base.git'
if (-not (Test-Path -LiteralPath (Join-Path $Bare 'HEAD'))) {
    throw "找不到 CodeHub 模拟远端的裸仓库：$Bare"
}

Write-Host "准备完成。下一步按 docs/方案B完整测试指南.md 配置 .venv 和 .env，然后启动三个服务。"
