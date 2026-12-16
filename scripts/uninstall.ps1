# uninstall.ps1 — remove exactly what install.ps1 wrote (DESIGN §10.5, §17).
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
    # Must match the -Harness used at install time. 'all' removes every harness's
    # managed entries (targets come from install.py harness-targets).
    [ValidateSet('vscode','copilot-cli','claude-code','codex','all')][string]$Harness = 'vscode',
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
function Resolve-HarnessTargets($h) {
    $cmdArgs = @('-m','mem0_adapter.install','harness-targets','--harness',$h,
                 '--home',$env:USERPROFILE,'--appdata',$env:APPDATA)
    $out = (& $VenvPy @cmdArgs) | Out-String
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($cmdArgs -join ' ')" }
    return ($out | ConvertFrom-Json)
}

function Resolve-McpConfigs($h) {
    # V-PI-08: uninstall must clean every file the install could have written, not
    # only the harness default. Resolving only harness-targets left
    # ~/.copilot/mcp-config.json modified on a machine where that is the live file.
    $cmdArgs = @('-m','mem0_adapter.install','resolve-mcp','--harness',$h,
                 '--home',$env:USERPROFILE,'--appdata',$env:APPDATA,
                 '--name','mem0-companion')
    $out = (& $VenvPy @cmdArgs) | Out-String
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($cmdArgs -join ' ')" }
    return ($out | ConvertFrom-Json)
}

function Invoke-AdapterJson($cmdArgs) {
    $out = (& $VenvPy @cmdArgs) | Out-String
    if ($LASTEXITCODE -ne 0) { throw "adapter command failed: $($cmdArgs -join ' ')" }
    return ($out | ConvertFrom-Json)
}

if ($WhatIf) { Write-Host "[WhatIf] would remove hooks/MCP entries for: $($Harnesses -join ', '); bridge task"; exit 0 }

$absent = Join-Path $env:TEMP 'mem0-adapter-absent.json'
[System.IO.File]::WriteAllText($absent, '{}')

# Per-harness removal via the shared Python logic: vscode/copilot-cli delete the
# hooks file + MCP entry; claude-code removes only the settings.json managed block
# (+ .claude.json server); codex removes only the marked notify/MCP lines in
# config.toml. Foreign hooks/servers are never touched (§10.5).
$seenMcp = @{}
foreach ($h in $Harnesses) {
    $t = Resolve-HarnessTargets $h
    $dd = Get-HarnessDataDir $h

    # 1. Memory surface: remove our entry and re-enable mem0-local's tools only
    #    when they are exactly the allowlist we wrote (PI-1.5). vscode/copilot-cli
    #    share the candidate set, so clean each file once.
    if ($h -in @('vscode','copilot-cli')) {
        $files = if ($McpJson) { @($McpJson) } else { @((Resolve-McpConfigs $h).effective) }
        foreach ($f in $files) {
            $key = [string]$f
            if ($seenMcp.ContainsKey($key)) { continue }
            $seenMcp[$key] = $true
            $r = Invoke-AdapterJson @('-m','mem0_adapter.install','restore-surface',
                                      '--mcp-json',$key,'--name','mem0-companion')
            Write-Host "MCP surface [$h] ${key}: $($r.status), mem0-local tools restored=$($r.restored_local_tools)"
            # -SingleSurface remove (the default) deleted the mem0-local entry, so
            # name the backup: uninstall never guesses a server entry back (PI-1.5).
            foreach ($bak in @(Get-ChildItem -Path ([string]$f + '.bak-*') -ErrorAction SilentlyContinue)) {
                Write-Host "  mem0-local was removed by install; restore it from: $($bak.FullName)"
            }
        }
    }

    # 2. Hooks, Claude block, Codex notify, and the data-dir bookkeeping. The MCP
    #    entry is already gone from step 1 for JSON hosts, so pass the scratch file.
    $cmdArgs = @('-m','mem0_adapter.install','uninstall','--name','mem0-companion',
                 '--data-dir',$dd,'--purge-data',([string][bool]$PurgeData))
    if ($h -eq 'codex') {
        # HP-6: codex hooks.json uses managed-group removal, not the vscode marker.
        if ($t.hooks) { $cmdArgs += @('--codex-hooks', [string]$t.hooks) }
        $cmdArgs += @('--hooks-file', $absent)
    }
    elseif ($t.hooks) { $cmdArgs += @('--hooks-file', [string]$t.hooks) }
    else              { $cmdArgs += @('--hooks-file', $absent) }
    if ($h -in @('vscode','copilot-cli')) {
        $cmdArgs += @('--mcp-json', $absent)
    } elseif ($t.mcp -and -not $seenMcp.ContainsKey([string]$t.mcp)) {
        $cmdArgs += @('--mcp-json', [string]$t.mcp)
        $seenMcp[[string]$t.mcp] = $true
    } else {
        # Sibling harness already cleaned this MCP file (or none): scratch file = no-op.
        $cmdArgs += @('--mcp-json', $absent)
    }
    if ($t.settings) { $cmdArgs += @('--settings', [string]$t.settings) }
    if ($t.config)   { $cmdArgs += @('--config-toml', [string]$t.config) }
    & $VenvPy @cmdArgs
    if ($LASTEXITCODE -ne 0) { throw "uninstall failed for harness $h" }

    # HP-7: remove only our marker-fenced instruction block from the harness
    # instructions file; everything else in the file is left untouched.
    $instrPath = $null
    if ($h -eq 'claude-code' -and $t.settings) { $instrPath = Join-Path (Split-Path ([string]$t.settings)) 'CLAUDE.md' }
    if ($h -eq 'codex' -and $t.config)         { $instrPath = Join-Path (Split-Path ([string]$t.config)) 'AGENTS.md' }
    if ($instrPath) {
        $instr = Invoke-AdapterJson @('-m','mem0_adapter.install','remove-instruction','--path',$instrPath)
        Write-Host "Instruction block [$h] ${instrPath}: $($instr.status)"
    }
}
Remove-Item $absent -ErrorAction SilentlyContinue

# Bridge scheduled task (if present).
schtasks /Query /TN "mem0-adapter-bridge" 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { schtasks /Delete /TN "mem0-adapter-bridge" /F | Out-Null }

Write-Host "Uninstall complete. Data dirs preserved under $DataDirRoot (use -PurgeData to remove)."
