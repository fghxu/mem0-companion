# install.ps1 — Mem0 VS Code Copilot Adapter installer (DESIGN §17).
# Thin driver: params, pre-flight probes, and task registration live here; every
# correctness-critical decision (hooks render, idempotent MCP edit, config write) is
# delegated to `python -m mem0_adapter.install` so the conformance harness exercises
# the same code. Run with -WhatIf for a dry plan.
[CmdletBinding()]
param(
    [string]$InstallRoot = (Join-Path $PSScriptRoot '..'),
    [string]$DataDir = (Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'),
    [string]$Mem0Install = 'C:\git\ad-hoc\mem0-install',
    [ValidateSet('full','medium','minimum')][string]$HookCoverage = 'medium',
    [bool]$WarmBridge = $false,
    [switch]$RegisterTask,
    [switch]$Force,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
$InstallRoot = (Resolve-Path $InstallRoot).Path
$Adapter = Join-Path $InstallRoot 'adapter'
$Dispatcher = Join-Path $Adapter 'mem0_adapter\dispatcher.py'
$VenvPy = Join-Path $Mem0Install '.venv\Scripts\python.exe'
$HooksDir = Join-Path $env:USERPROFILE '.copilot\hooks'
$HooksFile = Join-Path $HooksDir 'mem0-adapter.json'
$McpJson = Join-Path $env:APPDATA 'Code\User\mcp.json'

function Invoke-Adapter($args) {
    & $VenvPy @args
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($args -join ' ')" }
}

Write-Host "== Mem0 Copilot Adapter install =="

# 3. Vendor check (fail loudly on drift) BEFORE writing anything (TC-INS-02).
Invoke-Adapter @((Join-Path $InstallRoot 'scripts\sync_core.py'), '--check')

# 2. Pre-flight probes.
$qdrant = $false; $llm = $false
try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:6333/healthz' -TimeoutSec 3 | Out-Null; $qdrant = $true } catch {}
try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:3030/v1/models' -TimeoutSec 3 | Out-Null; $llm = $true } catch {}
$venvOk = $false
try { & $VenvPy -c "import mem0_local" 2>$null; $venvOk = ($LASTEXITCODE -eq 0) } catch {}
$hooksDirOk = Test-Path $HooksDir
$pf = Invoke-Adapter @('-m','mem0_adapter.install','pre-flight','--qdrant',$qdrant,'--llm',$llm,'--venv',$venvOk,'--hooks-dir',$hooksDirOk,'--vendor',1)
if (-not $pf.ok) { Write-Error "Pre-flight failed: $($pf.failed -join ', ')"; exit 1 }

if ($WhatIf) { Write-Host "[WhatIf] would write config, hooks, MCP entry, install-state"; exit 0 }

# 4. Write config.json.
$params = @{ mem0_install = $Mem0Install; hook_coverage = $HookCoverage; warm_bridge = $WarmBridge }
Invoke-Adapter @('-m','mem0_adapter.install','write-config','--data-dir',$DataDir,'--params',($params | ConvertTo-Json -Compress))

# 5. Render hooks.json.template -> hooks file (refuse overwrite without -Force).
$render = Invoke-Adapter @('-m','mem0_adapter.install','render-write','--python',$VenvPy,'--dispatcher',$Dispatcher,'--coverage',$HookCoverage,'--target',$HooksFile,'--force',$Force)
if ($render.status -eq 'refused') { Write-Error "Hooks file not overwritten: $($render.reason). Use -Force."; exit 1 }

# 6. Register MCP server (idempotent, with backup).
$serverEntry = @{ command = $VenvPy; args = @('-m','mem0_adapter.conversation_mcp') }
Invoke-Adapter @('-m','mem0_adapter.install','register-mcp','--mcp-json',$McpJson,'--name','mem0-companion','--entry',($serverEntry | ConvertTo-Json -Compress))

# 7. Optional bridge scheduled task (logon, Limited).
if ($RegisterTask) {
    Write-Host "Registering bridge scheduled task (logon, RunLevel=Limited)."
    schtasks /Create /TN "mem0-adapter-bridge" /TR "`"$VenvPy`" `"$Adapter\mem0_adapter\bridge.py`"" /SC ONLOGON /RL LIMITED /F | Out-Null
}

# 8. Smoke gate.
Invoke-Adapter @((Join-Path $InstallRoot 'scripts\run_conformance.py'), '--group','install','--data-dir',$DataDir)

# 9. install-state.json.
Invoke-Adapter @('-m','mem0_adapter.install','write-state','--data-dir',$DataDir,'--version','0.1.0','--params',($params | ConvertTo-Json -Compress))
Write-Host "Install complete. Data dir: $DataDir"
