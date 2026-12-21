# 一键启动 nsbot（Windows PowerShell）
# 用法：在本目录执行  powershell -ExecutionPolicy Bypass -File scripts\run.ps1
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$env:PYTHONUTF8 = "1"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "未找到 .venv，先运行：uv sync" -ForegroundColor Yellow
    exit 1
}
uv run nsbot run
