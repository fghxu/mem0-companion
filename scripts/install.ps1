# install.ps1 — Mem0 VS Code Copilot Adapter installer (DESIGN §17).
# Thin driver: params, pre-flight probes, and task registration live here; every
# correctness-critical decision (hooks render, idempotent MCP edit, config write) is
# delegated to `python -m mem0_adapter.install` so the conformance harness exercises
# the same code. Run with -WhatIf for a dry plan.
[CmdletBinding()]
param(
    # NB: $PSScriptRoot is EMPTY in param defaults under PS 5.1 + [CmdletBinding()];
    # default to '' and resolve in the body (pwsh 7 is unaffected either way).
    [string]$InstallRoot = '',
    [string]$DataDir = (Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'),
    [string]$Mem0Install = 'C:\git\ad-hoc\mem0-install',
    # Dotted "module:function" that returns a configured mem0 Memory. Leave empty to
    # auto-detect from the stack folder -- that bootstrap file is NOT part of mem0,
    # so its name differs per install (mem0_local:get_memory, mem0_mcp:build_memory, ...).
    [string]$Mem0Factory = '',
    # The upstream fork clone is only needed by the vendor-drift gate (step 1). The
    # default is this project's dev path; point it elsewhere on a machine that keeps
    # the clone somewhere else.
    [string]$Mem0Upstream = 'C:\git\github\mem0-oss',
    # MCP registration target. VS Code's user file is %APPDATA%\Code\User\mcp.json;
    # the Copilot CLI uses %USERPROFILE%\.copilot\mcp-config.json. Resolve in the body
    # (D10: $PSScriptRoot/env composition in a default is fragile under 5.1).
    [string]$McpJson = '',
    [ValidateSet('full','medium','minimum')][string]$HookCoverage = 'medium',
    # Hook interpreter mode (DESIGN §17 step 1, R-PYW-03). 'auto' picks pythonw.exe
    # next to the stack interpreter on Windows when it exists, else python.exe.
    # The resolved path is printed by render-write and stored in install-state.json.
    [ValidateSet('auto','python','pythonw')][string]$HookPython = 'auto',
    [bool]$WarmBridge = $false,
    # Harness identity stamped on live-captured sessions (F7). Rarely changed; the
    # default matches the adapter's built-in default.
    [string]$SourceAgent = 'vscode-copilot',
    [switch]$RegisterTask,
    [switch]$Force,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
if (-not $InstallRoot) { $InstallRoot = Join-Path $PSScriptRoot '..' }
$InstallRoot = (Resolve-Path $InstallRoot).Path
$Adapter = Join-Path $InstallRoot 'adapter'
$Dispatcher = Join-Path $Adapter 'mem0_adapter\dispatcher.py'
# Every `-m mem0_adapter.*` invocation below needs the adapter root importable — the
# stack venv has no mem0_adapter on its path (Installation-Findings D1 fix).
$env:PYTHONPATH = $Adapter
$VenvPy = Join-Path $Mem0Install '.venv\Scripts\python.exe'
$HooksDir = Join-Path $env:USERPROFILE '.copilot\hooks'
$HooksFile = Join-Path $HooksDir 'mem0-adapter.json'
if (-not $McpJson) { $McpJson = Join-Path $env:APPDATA 'Code\User\mcp.json' }
# The smoke gate runs pytest from the REPO venv (the stack venv has no pytest).
$RepoPy = Join-Path $InstallRoot '.venv\Scripts\python.exe'

# NB: the parameter is NOT named $args — that is a PowerShell automatic variable and
# cannot be used as a parameter name, so every call silently bound nothing and
# `& $VenvPy @args` launched a bare Python REPL (Installation-Findings D11).
function Invoke-Adapter($cmdArgs) {
    & $VenvPy @cmdArgs
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($cmdArgs -join ' ')" }
}

function Invoke-AdapterJson($cmdArgs) {
    # install.py subcommands print one JSON object — capture and parse it so property
    # access like $pf.ok works (Installation-Findings D3 fix).
    $out = (& $VenvPy @cmdArgs) | Out-String
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($cmdArgs -join ' ')" }
    return ($out | ConvertFrom-Json)
}

Write-Host "== Mem0 Copilot Adapter install =="

# 1b. Fail early with an actionable message if the repo venv (pytest, used by the smoke
#     gate) is missing, rather than dying at step 8 after everything is written.
if (-not (Test-Path $RepoPy)) {
    Write-Error "Repo venv not found: $RepoPy`nCreate it first:  py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest"
    exit 1
}

# 3. Vendor check (fail loudly on drift) BEFORE writing anything (TC-INS-02).
Invoke-Adapter @((Join-Path $InstallRoot 'scripts\sync_core.py'), '--check', '--upstream', $Mem0Upstream)

# 2. Pre-flight probes.
$qdrant = $false; $llm = $false
try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:6333/healthz' -TimeoutSec 3 | Out-Null; $qdrant = $true } catch {}
try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:3030/v1/models' -TimeoutSec 3 | Out-Null; $llm = $true } catch {}
$venvOk = $false
# The stack bootstrap lives at the stack ROOT, not in site-packages — probe with cwd
# there (Installation-Findings D2 fix). The factory name is auto-detected because that
# file is not part of mem0 itself: each local stack names it differently.
Push-Location $Mem0Install
try {
    # NB: never pass an empty string as a native-command argument -- PS 5.1 drops it
    # and argparse then errors on the missing value. Use the no-argument scan form.
    if (-not $Mem0Factory) {
        $scan = & $VenvPy -m mem0_adapter.install scan-stack --mem0-install $Mem0Install | Out-String
        # @() must wrap the *property*, not the object: `@($o).candidates` member-
        # enumerates outside the array, so a single hit unwraps to a bare string.
        $cands = @(($scan | ConvertFrom-Json).candidates)
        if ($cands.Count -gt 1) {
            Write-Host "Multiple mem0 factory candidates found: $($cands -join ', ')"
            Write-Host "Re-run with -Mem0Factory <module:function> to pick one."
            exit 1
        }
        if ($cands.Count -eq 1) { $Mem0Factory = $cands[0]; Write-Host "Detected mem0 factory: $Mem0Factory" }
    }
    if (-not $Mem0Factory) { $Mem0Factory = 'mem0_local:get_memory' }
    $probe = & $VenvPy -m mem0_adapter.install probe-stack --mem0-install $Mem0Install --factory $Mem0Factory | Out-String
    $probeObj = $probe | ConvertFrom-Json
    $venvOk = [bool]$probeObj.ok
    if (-not $venvOk) {
        Write-Host "WARNING: $Mem0Factory is not importable in the stack venv ($($probeObj.error))."
        if ($probeObj.candidates) { Write-Host "  Stack offers: $($probeObj.candidates -join ', ')" }
    }
} catch { $venvOk = $false }
finally { Pop-Location }
$hooksDirOk = Test-Path $HooksDir
# A down LLM does NOT abort (Installation.md step 2): extraction is unavailable but
# recall/capture degrade gracefully (Installation-Findings D4 fix).
$pf = Invoke-AdapterJson @('-m','mem0_adapter.install','pre-flight','--qdrant',$qdrant,'--llm',$llm,'--venv',$venvOk,'--hooks-dir',$hooksDirOk,'--vendor',1,'--llm-required',$false)
if (-not $pf.ok) { Write-Error "Pre-flight failed: $($pf.failed -join ', ')"; exit 1 }

if ($WhatIf) {
    # Print the concrete targets, not just the step names, so the dry run doubles as a
    # check that -DataDir/-McpJson point where the operator thinks they do (TC-INS-09).
    Write-Host "[WhatIf] would write config       -> $(Join-Path $DataDir 'config.json')"
    Write-Host "[WhatIf] would render hooks       -> $HooksFile (coverage=$HookCoverage, hook-python=$HookPython)"
    Write-Host "[WhatIf] would register MCP entry -> $McpJson (server mem0-companion)"
    if ($RegisterTask) { Write-Host "[WhatIf] would register task      -> mem0-adapter-bridge (logon, Limited)" }
    Write-Host "[WhatIf] would write install-state -> $(Join-Path $DataDir 'install-state.json')"
    Write-Host "[WhatIf] nothing was written"
    exit 0
}

# 4. Write config.json.
# JSON payloads go through temp files, never the command line: PS 5.1 strips the
# double quotes out of a native-command argument while pwsh 7 needs the opposite
# escaping, so no inline spelling is portable (Installation-Findings D12).
function Write-JsonFile($obj, $name) {
    $p = Join-Path $env:TEMP "mem0-adapter-$name.json"
    # .NET WriteAllText emits UTF-8 WITHOUT a BOM; PS 5.1's -Encoding utf8 would add
    # one and break json.loads on the Python side.
    [System.IO.File]::WriteAllText($p, ($obj | ConvertTo-Json -Compress))
    return $p
}

$params = @{ mem0_install = $Mem0Install; hook_coverage = $HookCoverage; hook_python = $HookPython; warm_bridge = $WarmBridge; mem0_factory = $Mem0Factory; source_agent = $SourceAgent }
$paramsFile = Write-JsonFile $params 'params'
Invoke-AdapterJson @('-m','mem0_adapter.install','write-config','--data-dir',$DataDir,'--params-file',$paramsFile)

# 5. Render hooks.json.template -> hooks file (refuse overwrite without -Force).
#    render-write resolves the hook interpreter (DESIGN §17 step 5) and reports it.
$render = Invoke-AdapterJson @('-m','mem0_adapter.install','render-write','--python',$VenvPy,'--dispatcher',$Dispatcher,'--coverage',$HookCoverage,'--hook-python',$HookPython,'--target',$HooksFile,'--force',$Force)
if ($render.status -eq 'refused') { Write-Error "Hooks file not overwritten: $($render.reason). Use -Force."; exit 1 }
Write-Host "Hook interpreter: $($render.hook_python_resolved)"

# 6. Register MCP server (idempotent, with backup).
# Direct-path entry: VS Code launches this with NO PYTHONPATH, so the server must
# self-bootstrap (bootstrap added at the top of conversation_mcp.py — D5/D6 fix).
$McpEntry = Join-Path $Adapter 'mem0_adapter\conversation_mcp.py'
$serverEntry = @{ command = $VenvPy; args = @($McpEntry) }
$entryFile = Write-JsonFile $serverEntry 'mcp-entry'
Invoke-AdapterJson @('-m','mem0_adapter.install','register-mcp','--mcp-json',$McpJson,'--name','mem0-companion','--entry-file',$entryFile)

# 7. Optional bridge scheduled task (logon, Limited).
if ($RegisterTask) {
    Write-Host "Registering bridge scheduled task (logon, RunLevel=Limited)."
    schtasks /Create /TN "mem0-adapter-bridge" /TR "`"$VenvPy`" `"$Adapter\mem0_adapter\bridge.py`"" /SC ONLOGON /RL LIMITED /F | Out-Null
}

# 7b. Driver-level verification: the REGISTERED entry points must actually start with
# the stack venv and NO PYTHONPATH — exactly how VS Code launches them (hooks command
# and MCP entry). The conformance suite (repo venv) cannot see this class of defect
# (Installation-Findings D8), and the script-local PYTHONPATH would mask it, so the
# probes run with PYTHONPATH explicitly cleared.
$savePp = $env:PYTHONPATH
Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
try {
    '{"session_id":"install-probe"}' | & $VenvPy $Dispatcher session-start
    if ($LASTEXITCODE -ne 0) { throw "dispatcher probe failed (hooks command broken)" }
    $handshake = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0"}}}' | & $VenvPy $McpEntry) | Out-String
    if ($handshake -notmatch 'mem0-companion') { throw "conversation_mcp handshake failed (MCP entry broken)" }
}
finally {
    if ($savePp) { $env:PYTHONPATH = $savePp }
}

# 8. Smoke gate (runs pytest from the repo venv; the stack venv has none).
& $RepoPy (Join-Path $InstallRoot 'scripts\run_conformance.py') '--group' 'install' '--data-dir' $DataDir '--upstream' $Mem0Upstream
if ($LASTEXITCODE -ne 0) { throw "smoke gate failed (run_conformance --group install)" }

# 9. install-state.json (DESIGN §17 step 10: version, timestamp, params, resolved
#    interpreter). The resolved path is only known after render, so record it here.
$stateParams = @{} + $params
$stateParams['hook_python_resolved'] = [string]$render.hook_python_resolved
$stateFile = Write-JsonFile $stateParams 'state-params'
Invoke-AdapterJson @('-m','mem0_adapter.install','write-state','--data-dir',$DataDir,'--version','0.1.0','--params-file',$stateFile)
Write-Host "Install complete. Data dir: $DataDir"
