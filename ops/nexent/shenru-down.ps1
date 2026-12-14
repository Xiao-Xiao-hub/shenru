[CmdletBinding()]
param([string]$RunDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run'))
$ErrorActionPreference = 'Stop'
$statePath = Join-Path $RunDir 'shenru-process.json'
if (-not (Test-Path -LiteralPath $statePath)) { Write-Host '未登记慎入 MCP 进程。'; return }
$state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
$proc = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
if (-not $proc) { Write-Host '慎入 MCP 已停止。'; return }
if ($proc.Path -ne $state.executable -or $proc.StartTime.ToUniversalTime().Ticks -ne $state.start_ticks) { throw 'PID 已被其他进程使用，未停止。' }
# Windows venv 启动器可能派生真实 Python，只处理身份核对过的本服务子进程。
$children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($proc.Id)" | Where-Object { $_.CommandLine -match '-m shenru\.mcp\.server' })
foreach ($child in $children) { Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue }
Stop-Process -Id $proc.Id -ErrorAction SilentlyContinue
Write-Host "慎入 MCP 已停止，PID=$($proc.Id)；数据库及日志保留。"
