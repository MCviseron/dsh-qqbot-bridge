# Stop python processes running THIS repo's bot/main.py, plus this repo's panel port owner.
$ErrorActionPreference = 'SilentlyContinue'
$repoRoot = Split-Path -Parent $PSScriptRoot
$mainPy = (Join-Path $repoRoot 'bot\main.py').ToLower()
function Test-RepoBot([string]$commandLine) {
  if (-not $commandLine) { return $false }
  # 精确匹配本仓库的 bot\main.py 全路径（容忍正斜杠），不再按 *main.py* 误杀别的项目
  return ($commandLine -replace '/', '\').ToLower().Contains($mainPy)
}
$killed = @()
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { Test-RepoBot $_.CommandLine } | ForEach-Object {
  $killed += $_.ProcessId
  Stop-Process -Id $_.ProcessId -Force
}
# Anything still holding the panel port — only kill it when it is this repo's bot too.
# 注意：循环变量不能叫 $pid，那是 PowerShell 只读自动变量，赋值会静默失败。
$owners = Get-NetTCPConnection -LocalPort 39062 -State Listen | Select-Object -ExpandProperty OwningProcess
foreach ($ownerPid in $owners) {
  if (-not $ownerPid -or ($killed -contains $ownerPid)) { continue }
  $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid"
  if (Test-RepoBot ([string]$proc.CommandLine)) {
    $killed += $ownerPid
    Stop-Process -Id $ownerPid -Force
  }
}
"killed: " + ($killed -join ',')
