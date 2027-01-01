# Install a regular-user Mem0/Qdrant stack without cloning mem0-oss.
[CmdletBinding()]
param(
    [string]$InstallRoot = '',
    [string]$Python = '',
    [string]$QdrantVersion = '1.20.3',
    [string]$QdrantSha256 = '209ccb4f18e78d3b04f8b180658a6b9977261f4745a0f2bafc1425fe400c99b5',
    [string]$LlmBaseUrl = 'http://127.0.0.1:3030/v1',
    [string]$LlmModel = 'deepseek-v4-flash',
    [switch]$AllowCloudEgress,
    [switch]$SkipQdrantDownload,
    [switch]$NoStart,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'

if (-not $env:USERPROFILE) {
    $env:USERPROFILE = [Environment]::GetFolderPath('UserProfile')
}
if (-not $InstallRoot) {
    $InstallRoot = Join-Path $env:USERPROFILE '.mem0\mem0-oss'
}
$InstallRoot = [System.IO.Path]::GetFullPath($InstallRoot)
$VenvDir = Join-Path $InstallRoot '.venv'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$BinDir = Join-Path $InstallRoot 'bin'
$QdrantExe = Join-Path $BinDir 'qdrant.exe'
$QdrantConfig = Join-Path $InstallRoot 'qdrant-config.yaml'
$QdrantData = Join-Path $InstallRoot 'data\qdrant-server'
$Mem0Config = Join-Path $InstallRoot 'config.json'
$EnvFile = Join-Path $InstallRoot '.env'
$FactoryFile = Join-Path $InstallRoot 'mem0_local.py'
$ModelCache = Join-Path $InstallRoot 'models\fastembed'
$RequirementsFile = Join-Path $PSScriptRoot 'mem0-stack-requirements.txt'

if ($QdrantSha256 -notmatch '^[0-9a-fA-F]{64}$') {
    throw 'QdrantSha256 must be a 64-character hexadecimal SHA-256 value.'
}
if ($LlmBaseUrl -match '[\r\n]' -or $LlmModel -match '[\r\n]') {
    throw 'LLM endpoint and model must be single-line values.'
}
$llmUri = $null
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
if (-not (Test-Path $RequirementsFile)) {
    throw "Locked dependency file not found: $RequirementsFile"
}

if ($WhatIf) {
    Write-Host "[WhatIf] Stack root: $InstallRoot"
    Write-Host "[WhatIf] Python environment: $VenvPy"
    Write-Host "[WhatIf] Qdrant executable: $QdrantExe"
    Write-Host "[WhatIf] Qdrant config: $QdrantConfig"
    Write-Host "[WhatIf] Qdrant data: $QdrantData"
    Write-Host "[WhatIf] Mem0 config: $Mem0Config"
    Write-Host "[WhatIf] Locked requirements: $RequirementsFile"
    Write-Host "[WhatIf] Embedding model cache: $ModelCache"
    Write-Host "[WhatIf] Cloud LLM egress allowed: $AllowCloudEgress"
    Write-Host '[WhatIf] No files, packages, downloads, or processes were changed.'
    exit 0
}

if ($env:OS -ne 'Windows_NT') {
    throw 'This installer is Windows-only.'
}
if (-not [Environment]::Is64BitOperatingSystem) {
    throw 'The Qdrant Windows archive requires a 64-bit operating system.'
}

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

function Test-Python311Executable {
    param([string]$Candidate)
    if (-not $Candidate -or -not (Test-Path $Candidate)) { return $false }
    $result = Invoke-PythonProbe $Candidate "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.maxsize > 2**32)"
    $probe = $result.Output
    $ok = $result.ExitCode -eq 0 -and $probe.Count -ge 2 -and ([string]$probe[0]).Trim() -eq '3.11' -and ([string]$probe[1]).Trim() -eq 'True'
    return $ok
}

function Find-Python311 {
    $previousLauncherAllowInstall = $env:PYLAUNCHER_ALLOW_INSTALL
    Remove-Item Env:PYLAUNCHER_ALLOW_INSTALL -ErrorAction SilentlyContinue
    try {
        return Find-Python311Core
    }
    finally {
        if ($null -eq $previousLauncherAllowInstall) {
            Remove-Item Env:PYLAUNCHER_ALLOW_INSTALL -ErrorAction SilentlyContinue
        }
        else {
            $env:PYLAUNCHER_ALLOW_INSTALL = $previousLauncherAllowInstall
        }
    }
}

function Find-Python311Core {
    if ($Python) {
        if (-not (Test-Path $Python)) {
            throw "Python executable not found: $Python"
        }
        $candidate = (Resolve-Path $Python).Path
        if (-not (Test-Python311Executable $candidate)) {
            throw "Python 3.11 x64 is required; $candidate does not satisfy that requirement."
        }
        return $candidate
    }

    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $launcherPath = $launcher.Source
        if (-not $launcherPath) { $launcherPath = $launcher.Path }
        $result = Invoke-NativeProbe { & $launcherPath -3.11 -c "import sys; print(sys.executable)" }
        $probe = $result.Output
        if ($result.ExitCode -eq 0 -and $probe.Count -gt 0) {
            $candidate = ([string]$probe[-1]).Trim()
            if (Test-Python311Executable $candidate) { return $candidate }
        }
        $result = Invoke-NativeProbe { & $launcherPath -0p }
        $installed = $result.Output
        foreach ($line in $installed) {
            if ($line -notmatch '3\.11') { continue }
            $candidate = ($line -split '\s+')[-1].Trim()
            if (Test-Python311Executable $candidate) { return $candidate }
        }
    }

    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $pythonPath = $pythonCommand.Source
        if (-not $pythonPath) { $pythonPath = $pythonCommand.Path }
        $result = Invoke-NativeProbe { & $pythonPath -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" }
        $probe = $result.Output
        if ($result.ExitCode -eq 0 -and $probe.Count -ge 2) {
            $candidate = ([string]$probe[1]).Trim()
            if (Test-Python311Executable $candidate) { return $candidate }
        }
    }

    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        $uvPath = $uv.Source
        if (-not $uvPath) { $uvPath = $uv.Path }
        $result = Invoke-NativeProbe { & $uvPath python find 3.11 --no-project --no-python-downloads --system }
        $probe = $result.Output
        if ($result.ExitCode -eq 0 -and $probe.Count -gt 0) {
            $candidate = ([string]$probe[-1]).Trim()
            if (Test-Python311Executable $candidate) { return $candidate }
        }
    }

    throw 'Python 3.11 x64 is required by the locked Mem0 dependencies. Python 3.13 is not supported by these pins. Install Python 3.11 before running this installer; no stack files were changed.'
}

function Test-StackRuntime {
    $env:MEM0_TELEMETRY = 'False'
    $env:FASTEMBED_CACHE_PATH = $ModelCache
    $probe = @'
import importlib.metadata as m

expected = {
    "mem0ai": "2.2.1",
    "qdrant-client": "1.20.0",
    "fastembed": "0.9.1",
    "onnxruntime": "1.31.0",
    "numpy": "2.4.6",
    "openai": "3.63.0",
    "keyring": "25.7.0",
    "mcp": "1.26.0",
    "python-dotenv": "1.2.4",
}
assert all(m.version(name) == version for name, version in expected.items())
import mem0, qdrant_client, fastembed, openai, keyring, mcp
'@
    $result = Invoke-PythonProbe $VenvPy $probe
    return ($result.ExitCode -eq 0)
}

function Test-EmbeddingModels {
    $env:MEM0_TELEMETRY = 'False'
    $env:FASTEMBED_CACHE_PATH = $ModelCache
    $probe = @'
from fastembed import SparseTextEmbedding, TextEmbedding

dense = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
vector = list(dense.embed(["installer verification"]))[0]
assert len(vector) == 384, f"expected 384 dimensions, got {len(vector)}"
sparse = SparseTextEmbedding(model_name="Qdrant/bm25")
embedded = list(sparse.embed(["installer verification"]))[0]
assert len(embedded.indices) > 0, "BM25 model returned no terms"
print("dense and BM25 embedding models verified")
'@
    $result = Invoke-PythonProbe $VenvPy $probe
    if ($result.ExitCode -ne 0) {
        Write-Error "Embedding model verification failed: $($result.Output -join ' ')"
    }
    return ($result.ExitCode -eq 0)
}

function Install-Qdrant {
    if (Test-Path $QdrantExe) {
        $result = Invoke-NativeProbe { & $QdrantExe --version 2>$null }
        $existing = $result.Output
        $existingText = ([string]($existing -join ' ')).Trim()
        if ($existingText -match [regex]::Escape($QdrantVersion)) {
            Write-Host "Qdrant $QdrantVersion is already installed."
            return
        }
        throw "Existing Qdrant executable has a different version: $QdrantExe. Move it aside before reinstalling."
    }
    if ($SkipQdrantDownload) {
        throw "Qdrant is missing and -SkipQdrantDownload was supplied: $QdrantExe"
    }

    $archiveName = 'qdrant-x86_64-pc-windows-msvc.zip'
    $zipUrl = "https://github.com/qdrant/qdrant/releases/download/v$QdrantVersion/$archiveName"
    $tempRoot = Join-Path $env:TEMP ("mem0-qdrant-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force $tempRoot | Out-Null
    $zipPath = Join-Path $tempRoot 'qdrant.zip'
    $extractPath = Join-Path $tempRoot 'extract'
    try {
        Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath -UseBasicParsing -TimeoutSec 300
        $actualHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $QdrantSha256.ToLowerInvariant()) {
            throw "Qdrant SHA-256 mismatch. Expected $QdrantSha256, got $actualHash."
        }
        Write-Host 'Qdrant archive SHA-256 verified.'
        Expand-Archive -Path $zipPath -DestinationPath $extractPath -Force
        $exeFiles = @(Get-ChildItem $extractPath -Recurse -File -Filter 'qdrant.exe')
        if ($exeFiles.Count -ne 1) {
            throw "Expected one qdrant.exe in the archive, found $($exeFiles.Count)."
        }
        $exeDir = $exeFiles[0].DirectoryName
        $tempExe = Join-Path $exeDir 'qdrant.exe'
        $result = Invoke-NativeProbe { & $tempExe --version 2>$null }
        $installed = $result.Output
        $installedText = ([string]($installed -join ' ')).Trim()
        if ($installedText -notmatch [regex]::Escape($QdrantVersion)) {
            throw "Qdrant version check failed: $installedText"
        }
        New-Item -ItemType Directory -Force $BinDir | Out-Null
        Get-ChildItem $exeDir -File | Copy-Item -Destination $BinDir -Force
        Write-Host "Qdrant $QdrantVersion installed in $BinDir."
    }
    finally {
        Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Write-StackFiles {
    New-Item -ItemType Directory -Force $InstallRoot | Out-Null
    if (-not (Test-Path $EnvFile)) {
        $envText = @'
MEM0_TELEMETRY=False
FASTEMBED_CACHE_PATH={0}
MEM0_LLM_BASE_URL={1}
MEM0_LLM_MODEL={2}
'@ -f $ModelCache, $LlmBaseUrl, $LlmModel
        [System.IO.File]::WriteAllText($EnvFile, $envText)
        Write-Host "Created $EnvFile (no API key written)."
    }
    else {
        Write-Host "Preserved existing $EnvFile."
    }

    if (-not (Test-Path $Mem0Config)) {
        $config = [ordered]@{
            version = 'v3'
            llm = [ordered]@{
                provider = 'openai'
                config = [ordered]@{
                    model = '${MEM0_LLM_MODEL}'
                    openai_base_url = '${MEM0_LLM_BASE_URL}'
                    api_key = '${MEM0_LLM_API_KEY}'
                    temperature = 0.1
                    max_tokens = 2000
                }
            }
            embedder = [ordered]@{
                provider = 'fastembed'
                config = [ordered]@{
                    model = 'BAAI/bge-small-en-v1.5'
                    embedding_dims = 384
                }
            }
            vector_store = [ordered]@{
                provider = 'qdrant'
                config = [ordered]@{
                    collection_name = 'mem0'
                    embedding_model_dims = 384
                    on_disk = $true
                    host = '127.0.0.1'
                    port = 6333
                }
            }
            history_db_path = 'data/history.db'
        }
        $json = $config | ConvertTo-Json -Depth 10
        [System.IO.File]::WriteAllText($Mem0Config, $json + "`r`n")
        Write-Host "Created $Mem0Config."
    }
    else {
        Write-Host "Preserved existing $Mem0Config."
    }

    if (-not (Test-Path $FactoryFile)) {
        $factory = @'
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("MEM0_TELEMETRY", "False")

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"


def _load_dotenv() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _expand(value):
    if isinstance(value, dict):
        return {key: _expand(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand(item) for item in value]
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        return os.environ.get(value[2:-1], "")
    return value


def _api_key() -> str:
    configured = os.environ.get("MEM0_LLM_API_KEY", "").strip()
    if configured:
        return configured
    try:
        import keyring
        stored = keyring.get_password("mem0", "llm-api-key")
        if stored:
            return stored
    except Exception:
        pass
    return "sk-local"


def load_config() -> dict:
    _load_dotenv()
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(ROOT / "models" / "fastembed"))
    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    cfg = _expand(raw)
    cfg["llm"]["config"]["api_key"] = _api_key()
    vector = cfg["vector_store"]["config"]
    if vector.get("path") and not Path(vector["path"]).is_absolute():
        vector["path"] = str(ROOT / vector["path"])
    if cfg.get("history_db_path") and not Path(cfg["history_db_path"]).is_absolute():
        cfg["history_db_path"] = str(ROOT / cfg["history_db_path"])
    if vector.get("path"):
        Path(vector["path"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["history_db_path"]).parent.mkdir(parents=True, exist_ok=True)
    return cfg


def get_memory():
    from mem0 import Memory

    return Memory.from_config(load_config())
'@
        [System.IO.File]::WriteAllText($FactoryFile, $factory + "`r`n")
        Write-Host "Created $FactoryFile."
    }
    else {
        Write-Host "Preserved existing $FactoryFile."
    }
}

function Write-QdrantConfig {
    New-Item -ItemType Directory -Force $QdrantData | Out-Null
    if (Test-Path $QdrantConfig) {
        Write-Host "Preserved existing $QdrantConfig."
        return
    }
    $yamlRoot = $InstallRoot.Replace('\', '/').Replace("'", "''")
    $yaml = @'
service:
  host: 127.0.0.1
  http_port: 6333
  grpc_port: 6334
storage:
  storage_path: '{0}/data/qdrant-server'
  snapshots_path: '{0}/data/qdrant-server/snapshots'
telemetry_disabled: true
'@ -f $yamlRoot
    [System.IO.File]::WriteAllText($QdrantConfig, $yaml)
    Write-Host "Created $QdrantConfig."
}

function Test-QdrantHealth {
    try {
        Invoke-WebRequest -Uri 'http://127.0.0.1:6333/healthz' -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Test-QdrantOwnedByThisInstall {
    $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'qdrant.exe'" -ErrorAction SilentlyContinue)
    foreach ($process in $processes) {
        $commandLine = [string]$process.CommandLine
        if ($commandLine -match [regex]::Escape($QdrantConfig)) { return $true }
    }
    return $false
}

$PythonPath = Find-Python311
$versionResult = Invoke-PythonProbe $PythonPath "import sys; print('%d.%d' % sys.version_info[:2])"
$versionProbe = $versionResult.Output
$versionText = ([string]($versionProbe -join ' ')).Trim()
if ($versionResult.ExitCode -ne 0 -or $versionText -ne '3.11') {
    throw "Python 3.11 is required; $PythonPath reports '$versionText'."
}

New-Item -ItemType Directory -Force $InstallRoot | Out-Null
New-Item -ItemType Directory -Force $ModelCache | Out-Null
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    & $PythonPath -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment at $VenvDir." }
}
if (-not (Test-Path $VenvPy)) {
    throw "The stack virtual environment was not created: $VenvPy"
}

if (-not (Test-StackRuntime)) {
    & $VenvPy -m pip install --disable-pip-version-check --require-hashes -r $RequirementsFile
    if ($LASTEXITCODE -ne 0) { throw 'Mem0 Python dependency installation failed.' }
}
if (-not (Test-StackRuntime)) {
    throw 'The stack virtual environment does not have the pinned Mem0 runtime dependencies.'
}

Install-Qdrant
Write-StackFiles
Write-QdrantConfig

if (-not (Test-EmbeddingModels)) {
    throw 'Dense or BM25 embedding model initialization failed. Check network access to Hugging Face.'
}

Push-Location $InstallRoot
try {
    $env:MEM0_TELEMETRY = 'False'
    $env:FASTEMBED_CACHE_PATH = $ModelCache
    $configProbe = @'
import mem0_local

cfg = mem0_local.load_config()
assert cfg["vector_store"]["config"]["host"] == "127.0.0.1"
print(cfg["vector_store"]["config"]["host"])
'@
    $configResult = Invoke-PythonProbe $VenvPy $configProbe $InstallRoot
    if ($configResult.ExitCode -ne 0) { throw 'The generated Mem0 factory/configuration could not be loaded.' }
} finally {
    Pop-Location
}

if (-not $NoStart) {
    if (Test-QdrantHealth) {
        if (-not (Test-QdrantOwnedByThisInstall)) {
            throw 'Qdrant is already healthy on 127.0.0.1:6333, but it is not using this installation config. Stop that instance before continuing; this installer uses 127.0.0.1:6333.'
        }
        Write-Host 'Qdrant for this installation is already healthy on 127.0.0.1:6333.'
    }
    else {
        $process = Start-Process -FilePath $QdrantExe -ArgumentList "--config-path `"$QdrantConfig`"" -WorkingDirectory $InstallRoot -PassThru
        $healthy = $false
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            Start-Sleep -Seconds 1
            if ($process.HasExited) {
                throw "Qdrant exited with code $($process.ExitCode) before becoming healthy."
            }
            if (Test-QdrantHealth) { $healthy = $true; break }
        }
        if (-not $healthy) {
            if (-not $process.HasExited) { Stop-Process -Id $process.Id -ErrorAction SilentlyContinue }
            throw 'Qdrant did not become healthy on 127.0.0.1:6333 within 15 seconds.'
        }
        Write-Host 'Qdrant started and is healthy on 127.0.0.1:6333.'
    }
    $env:MEM0_TELEMETRY = 'False'
    $env:FASTEMBED_CACHE_PATH = $ModelCache
    $runtimeProbe = @'
import mem0_local
memory = mem0_local.get_memory()
assert memory.vector_store.client.get_collections().collections is not None
print("Mem0 initialized with local Qdrant and embedding models")
'@
    $runtimeResult = Invoke-PythonProbe $VenvPy $runtimeProbe $InstallRoot
    if ($runtimeResult.ExitCode -ne 0) { throw 'Mem0 could not initialize with the installed Qdrant and embedding models.' }
}
else {
    Write-Host "Qdrant was not started. Start it with: & '$QdrantExe' --config-path '$QdrantConfig'"
    Write-Host 'Run the stack installer again without -NoStart to verify Mem0 initialization.'
}

Write-Host "Mem0 stack installed at $InstallRoot"
Write-Host "Next: .\scripts\install-mem0-companion.ps1 -Mem0Install '$InstallRoot'"
