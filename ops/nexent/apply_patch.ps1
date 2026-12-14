[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SourcePath,
    [string[]]$ContainerName = @('nexent-runtime'),
    [string]$BackupRoot = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run\nexent-patch-backup'),
    [string]$BackupPath,
    [switch]$Revert,
    [switch]$WhatIf
)

$ErrorActionPreference = 'Stop'
$relativeFiles = @('core/agents/core_agent.py', 'core/agents/sandbox.py')

function Invoke-Docker {
    param([string[]]$Arguments)
    $output = & docker @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Docker 操作失败：docker $($Arguments -join ' ')`n$($output -join "`n")"
    }
    return ($output -join "`n").Trim()
}

function Get-SdkRoot {
    param([string]$Name)
    $running = Invoke-Docker @('inspect', '--format', '{{.State.Running}}', $Name)
    if ($running -ne 'true') { throw "目标容器没有运行：$Name" }
    $root = Invoke-Docker @('exec', $Name, 'python', '-c',
        'import nexent, os; print(os.path.dirname(nexent.__file__))')
    if (-not $root.StartsWith('/') -or $root.Contains("`n")) {
        throw "无法确定容器 $Name 的 SDK 安装路径：$root"
    }
    return $root.TrimEnd('/')
}

if ($Revert) {
    if (-not $BackupPath) { throw '还原时请通过 -BackupPath 指定备份目录。' }
    $manifestFile = Join-Path $BackupPath 'manifest.json'
    $manifest = Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $plan = @($manifest.files)
    if ($plan.Count -eq 0) { throw '备份清单为空。' }
    foreach ($entry in $plan) {
        $root = Get-SdkRoot $entry.container
        if ($root -ne $entry.sdkRoot) { throw "SDK 路径已变化，无法按此清单还原：$($entry.container)" }
        $backup = Join-Path $BackupPath $entry.backupRelative
        if ((Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash -ne $entry.originalHash) {
            throw "备份文件校验失败：$backup"
        }
        Write-Output "还原计划：$backup -> $($entry.container):$($entry.destination)"
    }
    $targets = @($plan.container | Select-Object -Unique)
    Write-Output "还原后仅重启：$($targets -join '、')"
    if ($WhatIf) { Write-Output '预演结束：未写入容器、未重启容器。'; return }
    foreach ($entry in $plan) {
        $backup = Join-Path $BackupPath $entry.backupRelative
        $null = Invoke-Docker @('cp', $backup, "$($entry.container):$($entry.destination)")
    }
    foreach ($target in $targets) { $null = Invoke-Docker @('restart', $target) }
    Write-Output "已从以下备份还原：$BackupPath"
    return
}

$SourcePath = (Resolve-Path -LiteralPath $SourcePath).Path
$patchCommit = & git -C $SourcePath rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw '无法读取补丁工作区提交。' }
$null = & git -C $SourcePath diff --exit-code HEAD -- sdk/nexent/core/agents/core_agent.py sdk/nexent/core/agents/sandbox.py
if ($LASTEXITCODE -ne 0) { throw '待替换源码存在未提交改动，请使用已验证的补丁提交。' }
$base = & git -C $SourcePath rev-parse v2.8.5
if ($LASTEXITCODE -ne 0 -or $base -ne '628b53d66c875094eb6fa1ed3b2dff6590bad9e5') {
    throw '补丁工作区的 v2.8.5 基线不符合本次交付。'
}
$changed = @(& git -C $SourcePath diff --name-only v2.8.5 HEAD -- sdk/nexent)
if ($LASTEXITCODE -ne 0 -or ($changed | Sort-Object) -join '|' -ne
    'sdk/nexent/core/agents/core_agent.py|sdk/nexent/core/agents/sandbox.py') {
    throw '补丁提交的 SDK 文件范围不符合本次交付。'
}

if (-not $BackupPath) {
    $BackupPath = Join-Path $BackupRoot (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
}
if (Test-Path -LiteralPath $BackupPath) { throw "备份目录已存在，请使用新的目录：$BackupPath" }
$plan = @()
foreach ($target in ($ContainerName | Select-Object -Unique)) {
    $root = Get-SdkRoot $target
    foreach ($relative in $relativeFiles) {
        $source = Join-Path $SourcePath "sdk/nexent/$relative"
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "源码文件不存在：$source" }
        $destination = "$root/$relative"
        $backupRelative = "$target/$relative"
        $backup = Join-Path $BackupPath $backupRelative
        $plan += [pscustomobject]@{
            container = $target; sdkRoot = $root; source = $source; destination = $destination
            backupRelative = $backupRelative; originalHash = $null
        }
        Write-Output "备份计划：${target}:$destination -> $backup"
        Write-Output "替换计划：$source -> ${target}:$destination"
    }
}
if ($plan.Count -eq 0) { throw '没有可替换的目标。' }
$targets = @($plan.container | Select-Object -Unique)
Write-Output "替换后仅重启：$($targets -join '、')"
Write-Output "备份清单：$(Join-Path $BackupPath 'manifest.json')"
if ($WhatIf) { Write-Output '预演结束：未创建备份、未写入容器、未重启容器。'; return }

# Complete every backup before replacing any container file.
foreach ($entry in $plan) {
    $backup = Join-Path $BackupPath $entry.backupRelative
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $backup)
    $null = Invoke-Docker @('cp', "$($entry.container):$($entry.destination)", $backup)
    $entry.originalHash = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash
}
[pscustomobject]@{ commit = $patchCommit; createdAt = (Get-Date -Format o); files = $plan } |
    ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $BackupPath 'manifest.json') -Encoding UTF8
try {
    foreach ($entry in $plan) {
        $null = Invoke-Docker @('cp', $entry.source, "$($entry.container):$($entry.destination)")
    }
    foreach ($target in $targets) { $null = Invoke-Docker @('restart', $target) }
} catch {
    throw "替换或重启失败。原文件已备份至 $BackupPath，可用 -Revert -BackupPath 还原。原因：$_"
}
Write-Output "替换完成。备份目录：$BackupPath"
