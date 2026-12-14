[CmdletBinding()]
param(
    [string]$Executable = 'ollama',
    [string]$ModelDir = $(if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $HOME '.ollama\models' }),
    [string]$RunDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path 'run')
)
$ErrorActionPreference = 'Stop'
$statePath = Join-Path $RunDir 'nexent-ollama-process.json'
try {
    $null = Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 3
    Write-Host '复用已有 Ollama；此启动操作未新建进程。'
    return
} catch {}
$settings = @{
    OLLAMA_HOST='0.0.0.0:11434'; OLLAMA_MODELS=$ModelDir;
    OLLAMA_NUM_PARALLEL='1'; OLLAMA_MAX_LOADED_MODELS='1';
    OLLAMA_CONTEXT_LENGTH='4096'; OLLAMA_KEEP_ALIVE='3m';
    OLLAMA_FLASH_ATTENTION='1'; OLLAMA_KV_CACHE_TYPE='q8_0';
    OLLAMA_NO_CLOUD='1'; OLLAMA_NOPRUNE='1'; OLLAMA_VULKAN='0';
    OMP_NUM_THREADS='4'
}
$old = @{}
foreach ($key in $settings.Keys) {
    $old[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
}
$logs = Join-Path $RunDir 'logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$stamp = Get-Date -Format yyyyMMdd-HHmmss
try {
    $proc = Start-Process -FilePath $Executable -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "nexent-ollama-$stamp.stdout.log") -RedirectStandardError (Join-Path $logs "nexent-ollama-$stamp.stderr.log")
    $proc.PriorityClass = 'BelowNormal'
    @{pid=$proc.Id; executable=$Executable; start_ticks=$proc.StartTime.ToUniversalTime().Ticks; settings=$settings} | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
} finally {
    foreach ($key in $old.Keys) { [Environment]::SetEnvironmentVariable($key, $old[$key], 'Process') }
}
for ($i=0; $i -lt 30; $i++) {
    try { $null = Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 2; Write-Host 'Ollama 已就绪，仅允许一个驻留模型和一个并行请求。'; return } catch { Start-Sleep -Seconds 1 }
}
throw 'Ollama 等待就绪超时，日志保留。'
