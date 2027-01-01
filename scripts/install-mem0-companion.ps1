# Regular-user wrapper for the mem0-companion installer.
[CmdletBinding()]
param(
    [string]$InstallRoot = '',
    [string]$Mem0Install = '',
    [string]$Mem0Factory = 'mem0_local:get_memory',
    [string]$DataDir = '',
    [ValidateSet('vscode', 'copilot-cli', 'claude-code', 'codex', 'all')]
    [string]$Harness = 'vscode',
    [ValidateSet('minimum', 'medium', 'full')]
    [string]$HookCoverage = 'medium',
    [string]$LlmBaseUrl = '',
    [string]$LlmModel = '',
    [switch]$AllowCloudEgress,
    [switch]$InstallVsCode,
    [switch]$NoInstallVsCode,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'

function Invoke-NativeProbe {
    param([scriptblock]$Command)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = @(& $Command)
        $exitCode = $LASTEXITCODE
        return [pscustomobject]@{ ExitCode = $exitCode; Output = $output }
    }
    finally { $ErrorActionPreference = $previous }
}

function Invoke-PythonProbe {
    param([string]$Executable, [string]$Source, [string]$WorkingDirectory = '')
    $probeDir = Join-Path $env:TEMP ("mem0-python-probe-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force $probeDir | Out-Null
    try {
        $probeFile = Join-Path $probeDir 'probe.py'
        [System.IO.File]::WriteAllText($probeFile, $Source)
        if ($WorkingDirectory) {
            $previousPythonPath = $env:PYTHONPATH
            $env:PYTHONPATH = if ($previousPythonPath) { "$WorkingDirectory;$previousPythonPath" } else { $WorkingDirectory }
            try { return Invoke-NativeProbe { & $Executable $probeFile } }
            finally {
                if ($null -eq $previousPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
                else { $env:PYTHONPATH = $previousPythonPath }
            }
        }
        return Invoke-NativeProbe { & $Executable $probeFile }
    }
    finally {
        Remove-Item $probeDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if (-not $env:USERPROFILE) {
    $env:USERPROFILE = [Environment]::GetFolderPath('UserProfile')
}
if (-not $InstallRoot) {
    $InstallRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
}
if (-not $Mem0Install) {
    $Mem0Install = Join-Path $env:USERPROFILE '.mem0\mem0-oss'
}
$Mem0Install = [System.IO.Path]::GetFullPath($Mem0Install)
if (-not $DataDir) {
    $DataDir = Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'
}

$Driver = Join-Path $InstallRoot 'scripts\install.ps1'
$RepoVenv = Join-Path $InstallRoot '.venv'
$RepoPython = Join-Path $RepoVenv 'Scripts\python.exe'
$StackPython = Join-Path $Mem0Install '.venv\Scripts\python.exe'
$llmUri = $null
if ($LlmBaseUrl -or $LlmModel) {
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
if ($LlmModel -match '[\r\n]') {
    throw 'LlmModel must be a single-line value.'
}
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
if (-not (Test-Path $Driver)) {
    throw "Companion installer not found: $Driver"
}
if (-not (Test-Path $StackPython)) {
    if ($WhatIf) {
        Write-Host "[WhatIf] Would require Mem0 stack environment: $StackPython"
    }
    else {
        throw "Mem0 stack environment not found: $StackPython. Run install-mem0-stack.ps1 first."
    }
}
else {
    $importResult = Invoke-PythonProbe $StackPython "import mem0, qdrant_client, fastembed, openai, keyring, mcp" $Mem0Install
    if ($importResult.ExitCode -ne 0) {
        if ($WhatIf) { Write-Host "[WhatIf] Would verify Mem0 stack imports: $StackPython" }
        else { throw "Mem0 stack dependencies are not importable: $StackPython. Run install-mem0-stack.ps1 first." }
    }
}

if ($InstallVsCode -and $NoInstallVsCode) {
    throw 'Use either -InstallVsCode or -NoInstallVsCode, not both.'
}
if ($InstallVsCode -and $Harness -notin @('vscode', 'all')) {
    throw '-InstallVsCode requires -Harness vscode or -Harness all.'
}
if ($InstallVsCode -and $Harness -in @('vscode', 'all')) {
    $code = Get-Command code -ErrorAction SilentlyContinue
    if (-not $code) {
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if (-not $winget) {
            throw 'VS Code is required for -Harness vscode. Install winget or VS Code, or select another harness.'
        }
        if ($WhatIf) {
            Write-Host '[WhatIf] Would install VS Code with: winget install --id Microsoft.VisualStudioCode -e --scope user --accept-package-agreements --accept-source-agreements'
        }
        else {
            & $winget.Source install --id Microsoft.VisualStudioCode -e --scope user --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -ne 0) { throw 'VS Code installation failed.' }
            $codePath = Join-Path $env:LOCALAPPDATA 'Programs\Microsoft VS Code\bin\code.cmd'
            if (Test-Path $codePath) { $env:Path = (Split-Path -Parent $codePath) + ';' + $env:Path }
            if (-not (Get-Command code -ErrorAction SilentlyContinue)) {
                throw 'VS Code installation finished but code is not available on PATH. Restart PowerShell or add the VS Code bin directory to PATH.'
            }
        }
    }
}

if (-not $WhatIf -and $Harness -eq 'vscode' -and -not (Get-Command code -ErrorAction SilentlyContinue)) {
    throw 'VS Code is not available on PATH. Install VS Code, use -InstallVsCode, or select another harness.'
}

if (-not $WhatIf) {
    if (-not (Test-Path $RepoPython)) {
        & $StackPython -m venv $RepoVenv
        if ($LASTEXITCODE -ne 0) { throw "Could not create repository test environment: $RepoVenv" }
    }
    if (-not (Test-Path $RepoPython)) {
        throw "Repository test environment was not created: $RepoVenv"
    }
    $pytestResult = Invoke-PythonProbe $RepoPython "import pytest"
    if ($pytestResult.ExitCode -ne 0) {
        & $RepoPython -m pip install --disable-pip-version-check pytest
        if ($LASTEXITCODE -ne 0) { throw 'Could not install pytest in the repository test environment.' }
    }
    $pytestResult = Invoke-PythonProbe $RepoPython "import pytest"
    if ($pytestResult.ExitCode -ne 0) { throw 'The repository test environment still cannot import pytest.' }
}

$HooksDir = Join-Path $env:USERPROFILE '.copilot\hooks'
if (-not $WhatIf -and -not (Test-Path $HooksDir)) {
    New-Item -ItemType Directory -Force $HooksDir | Out-Null
}

$arguments = @(
    '-NoProfile',
    '-NonInteractive',
    '-ExecutionPolicy', 'Bypass',
    '-File', $Driver,
    '-InstallRoot', $InstallRoot,
    '-Mem0Install', $Mem0Install,
    '-Mem0Factory', $Mem0Factory,
    '-DataDir', $DataDir,
    '-Harness', $Harness,
    '-HookCoverage', $HookCoverage,
    '-SkipVendorCheck'
)
if ($LlmBaseUrl) {
    $arguments += @('-LlmBaseUrl', $LlmBaseUrl, '-LlmModel', $LlmModel)
    if ($AllowCloudEgress) { $arguments += '-AllowCloudEgress' }
}
if ($WhatIf) {
    Write-Host "[WhatIf] Companion stack: $Mem0Install"
    Write-Host "[WhatIf] Companion data: $DataDir"
    Write-Host "[WhatIf] LLM endpoint: $(if ($LlmBaseUrl) { $LlmBaseUrl } else { 'stack default' })"
    Write-Host "[WhatIf] Would invoke: $Driver -Mem0Install '$Mem0Install' -Mem0Factory '$Mem0Factory' -SkipVendorCheck -WhatIf"
    Write-Host '[WhatIf] No files, packages, or processes were changed.'
    exit 0
}

Write-Host "Installing mem0-companion with stack: $Mem0Install"
Write-Host 'The upstream mem0-oss Git clone is not required; the vendored adapter/core is used.'
$PowerShellExe = if ($PSVersionTable.PSEdition -eq 'Core') {
    Join-Path $PSHOME 'pwsh.exe'
} else {
    Join-Path $PSHOME 'powershell.exe'
}
& $PowerShellExe @arguments
exit $LASTEXITCODE
