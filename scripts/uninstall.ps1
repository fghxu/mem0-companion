# uninstall.ps1 — remove exactly what install.ps1 wrote (DESIGN §17).
# Never touches the data dir unless -PurgeData (which still requires confirmation).
[CmdletBinding()]
param(
    [string]$InstallRoot = (Join-Path $PSScriptRoot '..'),
    [string]$DataDir = (Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'),
    [string]$Mem0Install = 'C:\git\ad-hoc\mem0-install',
    [switch]$PurgeData,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
$InstallRoot = (Resolve-Path $InstallRoot).Path
$VenvPy = Join-Path $Mem0Install '.venv\Scripts\python.exe'
$HooksFile = Join-Path $env:USERPROFILE '.copilot\hooks\mem0-adapter.json'
$McpJson = Join-Path $env:APPDATA 'Code\User\mcp.json'

if ($WhatIf) { Write-Host "[WhatIf] would remove hooks file, MCP entry, bridge task"; exit 0 }

# Hooks file (only if it carries our marker) + MCP entry, via the shared Python logic.
& $VenvPy -m mem0_adapter.install uninstall --hooks-file $HooksFile --mcp-json $McpJson --name mem0-companion --data-dir $DataDir --purge-data $([bool]$PurgeData)
if ($LASTEXITCODE -ne 0) { throw "uninstall failed" }

# Bridge scheduled task (if present).
schtasks /Query /TN "mem0-adapter-bridge" 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { schtasks /Delete /TN "mem0-adapter-bridge" /F | Out-Null }

Write-Host "Uninstall complete. Data dir preserved at $DataDir (use -PurgeData to remove)."
