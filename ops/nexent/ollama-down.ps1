[CmdletBinding()]
param([string]$RunDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run'))
$ErrorActionPreference = 'Stop'
$statePath = Join-Path $RunDir 'nexent-ollama-process.json'
if (-not (Test-Path -LiteralPath $statePath)) { Write-Host '没有本任务启动记录，未停止其他 Ollama。'; return }
$state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
$proc = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
if (-not $proc) { Write-Host '本任务 Ollama 已停止。'; return }
if ($proc.Path -ne $state.executable -or $proc.StartTime.ToUniversalTime().Ticks -ne $state.start_ticks) { throw '原进程身份已变化，未操作其他服务。' }
$loaded = Invoke-RestMethod 'http://127.0.0.1:11434/api/ps' -TimeoutSec 10
foreach ($model in $loaded.models) {
    $body = [Text.Encoding]::UTF8.GetBytes((@{model=$model.name;keep_alive=0} | ConvertTo-Json -Compress))
    $null = Invoke-RestMethod 'http://127.0.0.1:11434/api/generate' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 120
}
Stop-Process -Id $proc.Id
Write-Host '已卸载模型并停止本任务启动的 Ollama，模型文件保留。'
