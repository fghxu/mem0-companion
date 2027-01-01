# install.ps1 — Mem0 Companion harness installer (DESIGN §10, §17).
# Thin driver: params, pre-flight probes, and task registration live here; every
# correctness-critical decision (hooks render, idempotent MCP edit, config write,
# per-harness targets) is delegated to `python -m mem0_adapter.install` so the
# conformance harness exercises the same code. Run with -WhatIf for a dry plan.
[CmdletBinding()]
param(
    # NB: $PSScriptRoot is EMPTY in param defaults under PS 5.1 + [CmdletBinding()];
    # default to '' and resolve in the body (pwsh 7 is unaffected either way).
    [string]$InstallRoot = '',
    # Data dir for the vscode/copilot-cli harness (other harnesses derive their own
    # dir next to it: .mem0\claude-code-plugin, .mem0\codex-plugin).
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
    # Regular-user installs use the vendored core and do not require a Git clone.
    [switch]$SkipVendorCheck,
    [string]$LlmBaseUrl = '',
    [string]$LlmModel = '',
    [switch]$AllowCloudEgress,
    # MCP registration target. Leave empty to resolve per harness (DESIGN §10.2):
    # VS Code %APPDATA%\Code\User\mcp.json, Copilot CLI %USERPROFILE%\.copilot\
    # mcp-config.json, Claude Code %USERPROFILE%\.claude.json. Resolve in the body
    # (D10: $PSScriptRoot/env composition in a default is fragile under 5.1).
    [string]$McpJson = '',
    # Hooks-file override for the vscode/copilot-cli harness (per-harness targets
    # otherwise come from `install.py harness-targets`).
    [string]$HooksFile = '',
    [ValidateSet('vscode','copilot-cli','claude-code','codex','all')][string]$Harness = 'vscode',
    [ValidateSet('full','medium','minimum')][string]$HookCoverage = 'medium',
    # Hook interpreter mode (DESIGN §17 step 1, R-PYW-03). 'auto' picks pythonw.exe
    # next to the stack interpreter on Windows when it exists, else python.exe.
    # The resolved path is printed by render-write and stored in install-state.json.
    [ValidateSet('auto','python','pythonw')][string]$HookPython = 'auto',
    [bool]$WarmBridge = $false,
    # Harness identity stamped on live-captured sessions (F7). Rarely changed; the
    # default matches the adapter's built-in default.
    [string]$SourceAgent = 'vscode-copilot',
    # Phase 5 convenience (DESIGN §3/§10.4): legacy installer-default "repo" scope ->
    # "global", with a timestamped backup. User-marked scopes and user_id are never
    # touched. Without this switch the installer never changes search_scope.
    [switch]$UpgradeScope,
    # Single memory surface policy for the second memory server (PI-1/PI-6.4).
    # 'remove' (default) deletes the mem0-local entry (backed up) - a second writer
    # is the provenance problem. 'allowlist' keeps its read/edit tools but removes
    # create/search; 'keep' leaves it fully enabled. mem0-local is never deleted by
    # 'allowlist' or 'keep'.
    [ValidateSet('allowlist','remove','keep')][string]$SingleSurface = 'remove',
    [switch]$RegisterTask,
    [switch]$Force,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
if ($LlmBaseUrl -or $LlmModel) {
    $llmUri = $null
    if (-not $LlmBaseUrl) {
        throw 'LlmBaseUrl is required when configuring an LLM model.'
    }
    if ($LlmBaseUrl) {
        if (-not [System.Uri]::TryCreate($LlmBaseUrl, [System.UriKind]::Absolute, [ref]$llmUri) -or
            $llmUri.Scheme -notin @('http', 'https')) {
            throw 'LlmBaseUrl must be an absolute HTTP(S) URL.'
        }
        if (-not $AllowCloudEgress -and $llmUri.Host -notin @('127.0.0.1', 'localhost', '::1')) {
            throw 'A non-loopback LLM requires -AllowCloudEgress. Set MEM0_LLM_API_KEY in the user environment; do not put the key in this script.'
        }
        if ($AllowCloudEgress -and $llmUri.Host -in @('127.0.0.1', 'localhost', '::1')) {
            throw '-AllowCloudEgress is only for non-loopback LLM endpoints.'
        }
        if ($AllowCloudEgress -and -not $env:MEM0_LLM_API_KEY) {
            throw 'Set MEM0_LLM_API_KEY in the user environment before using an online LLM.'
        }
    }
}
if ($LlmModel -match '[\r\n]') { throw 'LlmModel must be a single-line value.' }
if ($LlmBaseUrl -and -not $LlmModel) {
    throw 'LlmModel is required when configuring an LLM endpoint.'
}
if ($LlmModel -and -not $LlmBaseUrl) {
    throw 'LlmBaseUrl is required when configuring an LLM model.'
}
if ($AllowCloudEgress -and -not $LlmBaseUrl) {
    throw 'LlmBaseUrl is required when -AllowCloudEgress is supplied.'
}
if ($LlmBaseUrl -match '[\r\n]') {
    throw 'LlmBaseUrl must be a single-line value.'
}
if (-not $InstallRoot) { $InstallRoot = Join-Path $PSScriptRoot '..' }
$InstallRoot = (Resolve-Path $InstallRoot).Path
$Adapter = Join-Path $InstallRoot 'adapter'
$Dispatcher = Join-Path $Adapter 'mem0_adapter\dispatcher.py'
# Every `-m mem0_adapter.*` invocation below needs the adapter root importable — the
# stack venv has no mem0_adapter on its path (Installation-Findings D1 fix).
$env:PYTHONPATH = $Adapter
$VenvPy = Join-Path $Mem0Install '.venv\Scripts\python.exe'
# The smoke gate runs pytest from the REPO venv (the stack venv has no pytest).
$RepoPy = Join-Path $InstallRoot '.venv\Scripts\python.exe'

# Harness list + per-harness data dirs. vscode and copilot-cli share one data dir
# (and the hooks file); claude-code/codex keep their own so identity, evidence and
# archives stay separable per host (DESIGN §10.2).
if ($Harness -eq 'all') { $Harnesses = @('vscode','copilot-cli','claude-code','codex') }
else { $Harnesses = @($Harness) }
$DataDirRoot = Split-Path -Parent $DataDir
function Get-HarnessDataDir($h) {
    switch ($h) {
        'claude-code' { Join-Path $DataDirRoot 'claude-code-plugin' }
        'codex'       { Join-Path $DataDirRoot 'codex-plugin' }
        default       { $DataDir }
    }
}
function Get-HarnessSourceAgent($h) {
    switch ($h) {
        'claude-code' { 'claude-code' }
        'codex'       { 'codex' }
        'copilot-cli' {
            # EC-6: under -Harness all, copilot-cli shares the vscode data dir;
            # keep the vscode identity so the dispatcher classifies correctly.
            if ($Harnesses -contains 'vscode') { $SourceAgent } else { 'copilot-cli' }
        }
        default       { $SourceAgent }
    }
}
function Get-HarnessHost($h) {
    switch ($h) {
        'copilot-cli' {
            if ($Harnesses -contains 'vscode') { 'vscode' } else { 'copilot-cli' }
        }
        default { $h }
    }
}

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

function Test-ExplicitLlm {
    $probeDir = Join-Path $env:TEMP ("mem0-llm-probe-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force $probeDir | Out-Null
    try {
        $probeConfig = @{
            mem0_install = $Mem0Install
            mem0_factory = $Mem0Factory
            llm = @{
                provider = 'openai'
                base_url = $LlmBaseUrl
                model = $LlmModel
                api_key_env = 'MEM0_LLM_API_KEY'
                allow_cloud_egress = [bool]$AllowCloudEgress
            }
        }
        $probeConfigPath = Join-Path $probeDir 'config.json'
        [System.IO.File]::WriteAllText($probeConfigPath, ($probeConfig | ConvertTo-Json -Depth 5 -Compress))
        $probeScript = Join-Path $probeDir 'probe.py'
        $probeSource = @'
import sys

sys.path.insert(0, sys.argv[1])
from mem0_adapter.config import load_config
from mem0_adapter.llm_provider import doctor

cfg = load_config(data_dir=sys.argv[2], env={})
report = doctor(cfg)
print(report.get("result", "error"))
raise SystemExit(0 if report.get("result") == "ok" else 1)
'@
        [System.IO.File]::WriteAllText($probeScript, $probeSource)
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $null = & $VenvPy $probeScript $Adapter $probeDir
            return ($LASTEXITCODE -eq 0)
        }
        finally { $ErrorActionPreference = $previous }
    }
    finally {
        Remove-Item $probeDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Resolve-HarnessTargets($h) {
    # Single source of truth for per-harness paths: install.py harness-targets.
    return Invoke-AdapterJson @('-m','mem0_adapter.install','harness-targets',
        '--harness',$h,'--home',$env:USERPROFILE,'--appdata',$env:APPDATA)
}

function Resolve-McpConfigs($h) {
    # Which MCP file(s) the host actually reads (G-5 / PI-1.6). harness-targets
    # alone can name a file the running host never loads.
    return Invoke-AdapterJson @('-m','mem0_adapter.install','resolve-mcp',
        '--harness',$h,'--home',$env:USERPROFILE,'--appdata',$env:APPDATA,
        '--name','mem0-companion')
}

Write-Host "== Mem0 Companion install (harness=$Harness) =="

# 1b. Fail early with an actionable message if the repo venv (pytest, used by the smoke
#     gate) is missing, rather than dying at step 8 after everything is written.
if (-not (Test-Path $RepoPy)) {
    Write-Error "Repo venv not found: $RepoPy`nCreate it first:  py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest"
    exit 1
}

# Vendor drift requires an upstream clone; regular-user installs use vendored core.
if ($SkipVendorCheck) {
    Write-Host 'Skipping upstream vendor-drift check; using the vendored adapter/core.'
}
else {
    Invoke-Adapter @((Join-Path $InstallRoot 'scripts\sync_core.py'), '--check', '--upstream', $Mem0Upstream)
}

# 2. Pre-flight probes.
$qdrant = $false; $llm = $false
try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:6333/healthz' -TimeoutSec 3 | Out-Null; $qdrant = $true } catch {}
if (-not $LlmBaseUrl) {
    try { Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:3030/v1/models' -TimeoutSec 3 | Out-Null; $llm = $true } catch {}
}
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
if ($LlmBaseUrl) {
    $llm = Test-ExplicitLlm
    if (-not $llm) {
        throw 'Configured LLM verification failed before installation. Check the endpoint, model, and MEM0_LLM_API_KEY.'
    }
}
# Harness preflight (DESIGN §10.4): binary probe + duplicate-engine warning. A
# missing binary skips that harness unless -Force.
$SelectedHarnesses = @()
foreach ($h in $Harnesses) {
    $t = Resolve-HarnessTargets $h
    $detArgs = @('-m','mem0_adapter.install','detect','--harness',$h)
    if ($t.settings) { $detArgs += @('--settings', [string]$t.settings) }
    if ($t.config)   { $detArgs += @('--config', [string]$t.config) }
    $det = Invoke-AdapterJson $detArgs
    if (-not [bool]$det.binary) {
        if ($Force) { Write-Host "WARNING: $h binary not detected; installing anyway (-Force)." }
        else { Write-Host "Skipping ${h}: binary not detected (use -Force to install anyway)."; continue }
    }
    if ([bool]$det.duplicate_engine) {
        Write-Host "WARNING: a foreign mem0 capture engine is registered for $h (DESIGN §9.6). One capture engine per harness is recommended."
    }
    # HP-5: surface competing memory plugins (e.g. claude-mem) detected in the
    # harness settings, without ever failing the install.
    foreach ($w in @($det.conflicts)) {
        if ($w) { Write-Host "WARNING: $w" }
    }
    $SelectedHarnesses += $h
}
if (-not $SelectedHarnesses) { Write-Error "No harness selected for install."; exit 1 }
$Harnesses = $SelectedHarnesses
$hooksDirOk = Test-Path (Join-Path $env:USERPROFILE '.copilot\hooks')
# A down LLM does NOT abort (Installation.md step 2): extraction is unavailable but
# recall/capture degrade gracefully (Installation-Findings D4 fix).
$llmRequired = if ($LlmBaseUrl) { $true } else { $false }
$preFlightArgs = @('-m','mem0_adapter.install','pre-flight','--qdrant',$qdrant,'--llm',$llm,'--venv',$venvOk,'--hooks-dir',$hooksDirOk,'--llm-required',$llmRequired)
if ($SkipVendorCheck) { $preFlightArgs += '--skip-vendor-check' }
else { $preFlightArgs += @('--vendor', 1) }
$pf = Invoke-AdapterJson $preFlightArgs
if (-not $pf.ok) { Write-Error "Pre-flight failed: $($pf.failed -join ', ')"; exit 1 }

# Resolve every harness's targets up front so -WhatIf can print concrete paths.
$Targets = @{}
foreach ($h in $Harnesses) { $Targets[$h] = Resolve-HarnessTargets $h }
if ($HooksFile) {
    foreach ($h in $Harnesses) {
        if ($Targets[$h].PSObject.Properties.Name -contains 'hooks' -and $Targets[$h].hooks) {
            $Targets[$h].hooks = $HooksFile
        }
    }
}
if ($McpJson) {
    foreach ($h in $Harnesses) {
        if ($Targets[$h].PSObject.Properties.Name -contains 'mcp' -and $Targets[$h].mcp) {
            $Targets[$h].mcp = $McpJson
        }
    }
}

# Effective MCP file(s) per harness (PI-1.6). vscode/copilot-cli resolve every
# candidate the host might read and we write each one; other harnesses keep their
# single target (.claude.json / config.toml).
$McpFiles = @{}
foreach ($h in $Harnesses) {
    if ($h -in @('vscode','copilot-cli')) {
        if ($McpJson) { $McpFiles[$h] = @($McpJson) }
        else {
            $r = Resolve-McpConfigs $h
            Write-Host "[$h] MCP config reason=$($r.reason): $($r.effective -join ', ')"
            $McpFiles[$h] = @($r.effective)
        }
    } elseif ($Targets[$h].PSObject.Properties.Name -contains 'mcp' -and $Targets[$h].mcp) {
        $McpFiles[$h] = @([string]$Targets[$h].mcp)
    } else {
        $McpFiles[$h] = @()
    }
}

if ($WhatIf) {
    # Print the concrete targets, not just the step names, so the dry run doubles as a
    # check that -DataDir/-McpJson point where the operator thinks they do (TC-INS-09).
    foreach ($h in $Harnesses) {
        $dd = Get-HarnessDataDir $h
        $t = $Targets[$h]
        Write-Host "[WhatIf] [$h] would write config  -> $(Join-Path $dd 'config.json')"
        if ($t.hooks)    { Write-Host "[WhatIf] [$h] would render hooks      -> $([string]$t.hooks) (coverage=$HookCoverage, hook-python=$HookPython)" }
        if ($t.settings) { Write-Host "[WhatIf] [$h] would merge hooks block -> $([string]$t.settings)" }
        if ($t.config)   { Write-Host "[WhatIf] [$h] would set notify + MCP  -> $([string]$t.config)" }
        if ($McpFiles[$h]) { Write-Host "[WhatIf] [$h] would register MCP      -> $($McpFiles[$h] -join ', ') (server mem0-companion, -SingleSurface $SingleSurface)" }
    }
    if ($UpgradeScope) { Write-Host "[WhatIf] would apply -UpgradeScope (legacy repo -> global, backup first)" }
    if ($RegisterTask) { Write-Host "[WhatIf] would register task      -> mem0-adapter-bridge (logon, Limited)" }
    Write-Host "[WhatIf] nothing was written"
    exit 0
}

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

# Direct-path entry: the host launches this with NO PYTHONPATH, so the server must
# self-bootstrap (bootstrap added at the top of conversation_mcp.py — D5/D6 fix).
$McpEntry = Join-Path $Adapter 'mem0_adapter\conversation_mcp.py'

foreach ($h in $Harnesses) {
    $dd = Get-HarnessDataDir $h
    $t = $Targets[$h]
    $ResolvedPy = ''
    Write-Host "-- Installing harness $h (data dir: $dd)"

    # Per-harness MCP server entry: --data-dir pins the companion to this
    # harness's data dir so the CLI flag wins over ambient env (T-MCP-DIR-02).
    $serverEntry = @{ command = $VenvPy; args = @($McpEntry, '--data-dir', $dd) }
    $entryFile = Write-JsonFile $serverEntry "mcp-entry-$h"

    # 4. Write config.json (per-harness data dir; identity-neutral, §10.4).
    $params = @{ mem0_install = $Mem0Install; hook_coverage = $HookCoverage; hook_python = $HookPython; warm_bridge = $WarmBridge; mem0_factory = $Mem0Factory; source_agent = (Get-HarnessSourceAgent $h); host = (Get-HarnessHost $h) }
    if ($LlmBaseUrl) {
        $params['llm'] = @{ provider = 'openai'; base_url = $LlmBaseUrl; model = $LlmModel; api_key_env = 'MEM0_LLM_API_KEY'; allow_cloud_egress = [bool]$AllowCloudEgress }
    }
    $paramsFile = Write-JsonFile $params "params-$h"
    # EC-6: a sibling data dir inherits shared stack_topology/llm/user_id from the
    # primary $DataDir config so a fresh claude-code/codex dir is fully configured.
    $wcArgs = @('-m','mem0_adapter.install','write-config','--data-dir',$dd,'--params-file',$paramsFile)
    if ($dd -ne $DataDir) { $wcArgs += @('--base-data-dir', $DataDir) }
    Invoke-AdapterJson $wcArgs
    $configCheck = & $VenvPy -c "import sys; sys.path.insert(0, r'$InstallRoot\adapter'); from mem0_adapter.config import load_config; cfg=load_config(data_dir=r'$dd'); print(cfg.llm.get('base_url') or 'stack')"
    if ($LASTEXITCODE -ne 0) { throw "Companion configuration validation failed for $dd" }

    # 5. Hooks, per harness shape (DESIGN §10.2/§10.3). render-write resolves the
    #    hook interpreter and reports it.
    if ($t.hooks) {
        $render = Invoke-AdapterJson @('-m','mem0_adapter.install','render-write','--python',$VenvPy,'--dispatcher',$Dispatcher,'--coverage',$HookCoverage,'--hook-python',$HookPython,'--harness',$h,'--data-dir',$dd,'--target',[string]$t.hooks,'--force',$Force)
        if ($render.status -eq 'refused') { Write-Error "Hooks file not overwritten: $($render.reason). Use -Force."; exit 1 }
        $ResolvedPy = [string]$render.hook_python_resolved
    }
    if ($t.settings) {
        $render = Invoke-AdapterJson @('-m','mem0_adapter.install','render-write','--python',$VenvPy,'--dispatcher',$Dispatcher,'--coverage',$HookCoverage,'--hook-python',$HookPython,'--harness','claude-code','--data-dir',$dd,'--target',[string]$t.settings,'--force',$Force)
        if ($render.status -eq 'refused') { Write-Error "Claude settings refused: $($render.reason)"; exit 1 }
        $ResolvedPy = [string]$render.hook_python_resolved
    }
    if ($t.config) {
        $notify = Invoke-AdapterJson @('-m','mem0_adapter.install','set-notify','--config',[string]$t.config,'--python',$VenvPy,'--dispatcher',$Dispatcher,'--hook-python',$HookPython,'--data-dir',$dd)
        if ($notify.status -eq 'refused') { Write-Error "Codex notify refused: $($notify.reason)"; exit 1 }
        Write-Host "Codex notify set: $($notify.notify -join ' ')"
        # HP-6: hooks.json needs the [features] codex_hooks flag to be honoured.
        Invoke-AdapterJson @('-m','mem0_adapter.install','set-codex-features','--config',[string]$t.config) | Out-Null
        Invoke-AdapterJson @('-m','mem0_adapter.install','set-mcp-toml','--config',[string]$t.config,'--name','mem0-companion','--entry-file',$entryFile) | Out-Null
    }
    # HP-7: marker-fenced memory instruction block in the harness instructions
    # file (CLAUDE.md for claude-code, AGENTS.md for codex). Idempotent; user
    # content outside the markers is preserved byte-for-byte.
    $instrPath = $null
    if ($h -eq 'claude-code' -and $t.settings) { $instrPath = Join-Path (Split-Path ([string]$t.settings)) 'CLAUDE.md' }
    if ($h -eq 'codex' -and $t.config)         { $instrPath = Join-Path (Split-Path ([string]$t.config)) 'AGENTS.md' }
    if ($instrPath) {
        $instr = Invoke-AdapterJson @('-m','mem0_adapter.install','upsert-instruction','--path',$instrPath)
        Write-Host "Instruction block [$h] ${instrPath}: $($instr.status)"
    }
    if ($ResolvedPy) { Write-Host "Hook interpreter: $ResolvedPy" }

    # 6. Register the companion as the ONLY memory surface (PI-1.2–1.5) in every
    #    effective MCP file. JSON hosts only; codex uses the [mcp_servers] table
    #    written above. apply-surface is idempotent and neutralises mem0-local.
    foreach ($mcpFile in $McpFiles[$h]) {
        $surface = Invoke-AdapterJson @('-m','mem0_adapter.install','apply-surface','--mcp-json',[string]$mcpFile,'--name','mem0-companion','--disable-local',$SingleSurface,'--entry-file',$entryFile)
        Write-Host "MCP surface [$h] ${mcpFile}: $($surface.status), mem0-local=$($surface.disabled_local)"
        if ($surface.disabled_local -eq 'removed') {
            Write-Host "  mem0-local removed; backup: $($surface.backups -join ', ')"
            Write-Host "  WARNING: memory_list/update/delete now come from mem0-companion only."
        }
    }

    # 6b. Optional scope upgrade (DESIGN §3 policy; never touches user_id).
    if ($UpgradeScope) {
        $up = Invoke-AdapterJson @('-m','mem0_adapter.install','upgrade-scope','--config',(Join-Path $dd 'config.json'))
        Write-Host "UpgradeScope [$h]: $($up.status)"
    }

    # 9. install-state.json (DESIGN §17 step 10: version, timestamp, params, resolved
    #    interpreter). The resolved path is only known after render, so record it here.
    $stateParams = @{} + $params
    if ($ResolvedPy) { $stateParams['hook_python_resolved'] = $ResolvedPy }
    $stateFile = Write-JsonFile $stateParams "state-$h"
    Invoke-AdapterJson @('-m','mem0_adapter.install','write-state','--data-dir',$dd,'--version','0.1.0','--params-file',$stateFile) | Out-Null
    if ($LlmBaseUrl) {
        $doctor = & $VenvPy -c "import json, sys; sys.path.insert(0, r'$InstallRoot\adapter'); from mem0_adapter.config import load_config; from mem0_adapter.llm_provider import doctor; cfg=load_config(data_dir=r'$dd', env={}); report=doctor(cfg); print(json.dumps(report)); raise SystemExit(0 if report.get('result') == 'ok' else 1)"
        if ($LASTEXITCODE -ne 0) { throw "Configured LLM verification failed for ${h}: $doctor" }
        Write-Host "LLM verification completed for ${h}; API key was not written to configuration."
    }
}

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
$conformanceArgs = @('--group', 'install', '--data-dir', $DataDir)
if ($SkipVendorCheck) { $conformanceArgs += '--skip-vendor-check' }
else { $conformanceArgs += @('--upstream', $Mem0Upstream) }
& $RepoPy (Join-Path $InstallRoot 'scripts\run_conformance.py') @conformanceArgs
if ($LASTEXITCODE -ne 0) { throw "smoke gate failed (run_conformance --group install)" }

Write-Host "Install complete. Harnesses: $($Harnesses -join ', '). Data dirs under $DataDirRoot"
