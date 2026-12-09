# uninstall.ps1 — remove exactly what install.ps1 wrote (DESIGN §17).
# Never touches the data dir unless -PurgeData (which still requires confirmation).
[CmdletBinding()]
param(
    # NB: $PSScriptRoot is EMPTY in param defaults under PS 5.1 + [CmdletBinding()];
    # default to '' and resolve in the body (pwsh 7 is unaffected either way).
    [string]$InstallRoot = '',
    [string]$DataDir = (Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'),
    [string]$Mem0Install = 'C:\git\ad-hoc\mem0-install',
    # Must match the -McpJson used at install time (VS Code vs Copilot CLI).
    [string]$McpJson = '',
    [switch]$PurgeData,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
if (-not $InstallRoot) { $InstallRoot = Join-Path $PSScriptRoot '..' }
$InstallRoot = (Resolve-Path $InstallRoot).Path
$VenvPy = Join-Path $Mem0Install '.venv\Scripts\python.exe'
# The uninstall subcommand runs via `-m mem0_adapter.install` — the stack venv needs
# the adapter root importable (Installation-Findings D1 fix).
$env:PYTHONPATH = Join-Path $InstallRoot 'adapter'
$HooksFile = Join-Path $env:USERPROFILE '.copilot\hooks\mem0-adapter.json'
if (-not $McpJson) { $McpJson = Join-Path $env:APPDATA 'Code\User\mcp.json' }

if ($WhatIf) { Write-Host "[WhatIf] would remove hooks file, MCP entry, bridge task"; exit 0 }

# Hooks file (only if it carries our marker) + MCP entry, via the shared Python logic.
& $VenvPy -m mem0_adapter.install uninstall --hooks-file $HooksFile --mcp-json $McpJson --name mem0-companion --data-dir $DataDir --purge-data $([bool]$PurgeData)
if ($LASTEXITCODE -ne 0) { throw "uninstall failed" }

# Bridge scheduled task (if present).
schtasks /Query /TN "mem0-adapter-bridge" 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { schtasks /Delete /TN "mem0-adapter-bridge" /F | Out-Null }

Write-Host "Uninstall complete. Data dir preserved at $DataDir (use -PurgeData to remove)."
