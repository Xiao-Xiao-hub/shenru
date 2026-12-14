[CmdletBinding()]
param(
    [string]$Workspace = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [string]$RunDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run'),
    [string]$Materials = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run\jobs')
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $Workspace '.venv\Scripts\python.exe'
$statePath = Join-Path $RunDir 'shenru-process.json'
$db = (Get-Content -LiteralPath (Join-Path $RunDir 'current.txt') -Raw -Encoding UTF8).Trim()
if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $db)) { throw '缺少工作区 Python 或 current.txt 指定的数据库。' }
if (Test-Path -LiteralPath $statePath) {
    $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $proc = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
    if ($proc -and $proc.Path -eq $python -and $proc.StartTime.ToUniversalTime().Ticks -eq $state.start_ticks) {
        if ($state.db -ne $db -or $state.materials -ne $Materials) { throw '服务仍使用旧库或旧材料目录；先执行 shenru-down.ps1，再启动新库。' }
        Write-Host "慎入 MCP 已运行，PID=$($proc.Id)，数据库=$db"
        return
    }
}
foreach ($port in 8901..8903) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) { throw "端口 $port 已占用，未操作占用进程。" }
}
$logs = Join-Path $RunDir 'logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$oldEncoding = $env:PYTHONIOENCODING
$env:PYTHONIOENCODING = 'utf-8'
if (-not $env:SHENRU_EMBED_CACHE) { $env:SHENRU_EMBED_CACHE = Join-Path $Workspace 'models\embed' }   # 向量模型缓存；没有时服务自动退回关键词检索
$env:SHENRU_EMBED_OFFLINE = '1'
$env:HF_HUB_OFFLINE = '1'
try {
    $proc = Start-Process -FilePath $python -ArgumentList @('-m','shenru.mcp.server','--db',('"'+$db+'"'),'--host','0.0.0.0','--base-port','8901','--materials',('"'+$Materials+'"'),'--finish-hint','nexent') -WorkingDirectory $Workspace -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "shenru-$stamp.stdout.log") -RedirectStandardError (Join-Path $logs "shenru-$stamp.stderr.log")
} finally { $env:PYTHONIOENCODING = $oldEncoding }
@{pid=$proc.Id; executable=$python; start_ticks=$proc.StartTime.ToUniversalTime().Ticks; db=$db; workspace=$Workspace; materials=$Materials} | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
for ($attempt=0; $attempt -lt 30; $attempt++) {
    $ready = $true
    foreach ($port in 8901..8903) {
        $socket = New-Object System.Net.Sockets.TcpClient
        try { $socket.Connect('127.0.0.1', $port) } catch { $ready = $false } finally { $socket.Dispose() }
    }
    if ($ready) { Write-Host "慎入 MCP 三端口就绪，启动器 PID=$($proc.Id)"; return }
    if ($proc.HasExited) { throw '慎入 MCP 启动失败，详见 run\logs。' }
    Start-Sleep -Seconds 1
}
throw '慎入 MCP 启动等待超时，保留进程与日志。'
