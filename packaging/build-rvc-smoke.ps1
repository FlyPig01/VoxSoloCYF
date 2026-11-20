#Requires -Version 5.1
<#
.SYNOPSIS
Build the phase-one RVC smoke CLI as a self-contained Windows folder.

.DESCRIPTION
Uses the existing .venv and upstream checkout; never installs dependencies or
downloads models. Run this script from any working directory. Model assets stay
beside the executable, outside PyInstaller's runtime directory.

.EXAMPLE
& 'D:\E\工作区\VoxSoloCYF\packaging\build-rvc-smoke.ps1' `
    -ModelPath 'D:\models\voice.pth' -IndexPath 'D:\models\voice.index'

The output defaults to .work\phase1\frozen\rvc-smoke. It must not exist already: choose another
-OutputRoot or remove/archive the previous generated bundle deliberately.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $ModelPath,
    [string] $IndexPath,
    [string] $Python,
    [string] $UpstreamRoot,
    [string] $AssetsRoot,
    [string] $OutputRoot,
    [string[]] $AttributionPath = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))

function Get-ProjectPath {
    param([string] $Value, [string] $Default)
    if ([string]::IsNullOrWhiteSpace($Value)) { $Value = $Default }
    if (-not [IO.Path]::IsPathRooted($Value)) {
        $Value = Join-Path $projectRoot $Value
    }
    return [IO.Path]::GetFullPath($Value)
}

function Assert-File {
    param([string] $Path, [string] $Description)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Description not found: $Path"
    }
    if ((Get-Item -LiteralPath $Path).Length -eq 0) {
        throw "$Description is empty: $Path"
    }
}

function Copy-AssetNotices {
    param([string] $SourceDirectory, [string] $DestinationDirectory)
    # Asset folders can also contain unrelated weights. Copy only notices here.
    foreach ($notice in Get-ChildItem -LiteralPath $SourceDirectory -File) {
        if ($notice.Name -match '^(LICENSE|LICENCE|COPYING|NOTICE|ATTRIBUTION|README)([._-].*)?$' -or
            $notice.Name -eq 'manifest.json') {
            Copy-Item -LiteralPath $notice.FullName -Destination $DestinationDirectory
        }
    }
}

$Python = Get-ProjectPath $Python '.venv\Scripts\python.exe'
$UpstreamRoot = Get-ProjectPath $UpstreamRoot '.work\phase1\rvc'
$AssetsRoot = Get-ProjectPath $AssetsRoot (Join-Path $UpstreamRoot 'assets')
$OutputRoot = Get-ProjectPath $OutputRoot '.work\phase1\frozen'
$ModelPath = Get-ProjectPath $ModelPath ''
if (-not [string]::IsNullOrWhiteSpace($IndexPath)) {
    $IndexPath = Get-ProjectPath $IndexPath ''
}

$entryPoint = Join-Path $projectRoot 'tools\rvc_smoke.py'
$localeSource = Join-Path $UpstreamRoot 'i18n\locale'
$hubertSource = Join-Path $AssetsRoot 'hubert_base'
$rmvpeSource = Join-Path $AssetsRoot 'rmvpe\rmvpe.pt'
$bundleRoot = Join-Path $OutputRoot 'rvc-smoke'
$buildRoot = Join-Path $projectRoot 'build\rvc-smoke'

Assert-File $Python 'Existing virtual-environment Python'
Assert-File $entryPoint 'Smoke CLI entry point'
Assert-File (Join-Path $projectRoot 'src\voxsolo\backend\engines\rvc.py') 'Shared RVC engine'
Assert-File (Join-Path $UpstreamRoot 'infer\rtrvc.py') 'Upstream RVC source'
Assert-File (Join-Path $UpstreamRoot 'infer\hubert.py') 'Upstream HuBERT source'
Assert-File (Join-Path $localeSource 'en_US.json') 'Upstream localization data'
Assert-File (Join-Path $hubertSource 'config.json') 'Local HuBERT configuration'
Assert-File (Join-Path $hubertSource 'preprocessor_config.json') 'Local HuBERT feature-extractor configuration'
$hubertWeights = @(Get-ChildItem -LiteralPath $hubertSource -File | Where-Object {
    $_.Name -match '^model(\..*)?\.safetensors$|^pytorch_model(\..*)?\.bin$|\.index\.json$'
})
if ($hubertWeights.Count -eq 0) {
    throw "No local Transformers HuBERT weights found in: $hubertSource"
}
Assert-File $rmvpeSource 'RMVPE weight'
Assert-File $ModelPath 'RVC voice model'
if (-not [string]::IsNullOrWhiteSpace($IndexPath)) {
    Assert-File $IndexPath 'Matching FAISS index'
}
if (Test-Path -LiteralPath $bundleRoot) {
    throw "Output already exists: $bundleRoot. Choose a different -OutputRoot or archive the previous generated bundle."
}

$extraNotices = @()
foreach ($noticePath in $AttributionPath) {
    $resolvedNotice = Get-ProjectPath $noticePath ''
    Assert-File $resolvedNotice 'Additional attribution/license file'
    $extraNotices += $resolvedNotice
}

$preflight = @'
import importlib.util
required = (
    "PyInstaller", "torch", "torchaudio", "transformers", "faiss",
    "librosa", "soundfile", "parselmouth", "scipy",
)
missing = [name for name in required if importlib.util.find_spec(name) is None]
if missing:
    raise SystemExit("Missing build/runtime dependencies in the existing environment: " + ", ".join(missing))
'@
& $Python -c $preflight
if ($LASTEXITCODE -ne 0) { throw 'Existing Python environment failed the build preflight.' }

New-Item -ItemType Directory -Path $OutputRoot -Force | Out-Null
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null

$buildArguments = @(
    '-m', 'PyInstaller',
    '--onedir', '--console', '--noconfirm',
    '--name', 'rvc-smoke',
    '--contents-directory', 'runtime',
    '--distpath', $OutputRoot,
    '--workpath', (Join-Path $buildRoot 'work'),
    '--specpath', $buildRoot,
    '--paths', $UpstreamRoot,
    '--paths', (Join-Path $projectRoot 'src'),
    # The realtime modules use explicit imports. Locale JSON lives outside the PYZ.
    '--add-data', "${localeSource};i18n/locale",
    '--collect-all', 'librosa',
    '--collect-all', 'faiss',
    '--collect-all', 'soundfile',
    '--collect-data', 'transformers',
    # AutoFeatureExtractor/HubertModel use Transformers' lazy import tables.
    '--collect-submodules', 'transformers.models.auto',
    '--collect-submodules', 'transformers.models.hubert',
    '--collect-submodules', 'transformers.models.wav2vec2',
    '--collect-submodules', 'transformers.generation',
    '--collect-data', 'huggingface_hub',
    '--collect-data', 'tokenizers',
    '--collect-data', 'safetensors',
    '--hidden-import', 'safetensors.torch',
    '--exclude-module', 'gradio',
    '--exclude-module', 'FreeSimpleGUI'
)
# Transformers validates installed distribution versions at import time.
foreach ($distribution in @(
    'transformers', 'huggingface-hub', 'tokenizers', 'safetensors', 'torch', 'torchaudio',
    'filelock', 'numpy', 'packaging', 'PyYAML', 'regex', 'requests', 'tqdm'
)) {
    $buildArguments += @('--copy-metadata', $distribution)
}
$buildArguments += $entryPoint

Write-Host "Building rvc-smoke with source from $UpstreamRoot"
& $Python @buildArguments
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed; inspect build/rvc-smoke/work for diagnostics.' }
Assert-File (Join-Path $bundleRoot 'rvc-smoke.exe') 'Frozen smoke executable'

$bundleAssets = Join-Path $bundleRoot 'assets'
$bundleRmvpe = Join-Path $bundleAssets 'rmvpe'
$bundleVoice = Join-Path $bundleAssets 'voices\smoke'
$bundleLicenses = Join-Path $bundleRoot 'licenses'
foreach ($directory in @($bundleAssets, $bundleRmvpe, $bundleVoice, $bundleLicenses)) {
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
}
Copy-Item -LiteralPath $hubertSource -Destination (Join-Path $bundleAssets 'hubert_base') -Recurse
Copy-Item -LiteralPath $rmvpeSource -Destination (Join-Path $bundleRmvpe 'rmvpe.pt')
Copy-AssetNotices (Split-Path -Parent $rmvpeSource) $bundleRmvpe
Copy-Item -LiteralPath $ModelPath -Destination (Join-Path $bundleVoice 'voice.pth')
Copy-AssetNotices (Split-Path -Parent $ModelPath) $bundleVoice
if (-not [string]::IsNullOrWhiteSpace($IndexPath)) {
    Copy-Item -LiteralPath $IndexPath -Destination (Join-Path $bundleVoice 'voice.index')
    if ((Split-Path -Parent $IndexPath) -ne (Split-Path -Parent $ModelPath)) {
        Copy-AssetNotices (Split-Path -Parent $IndexPath) $bundleVoice
    }
}
Copy-AssetNotices $AssetsRoot $bundleAssets

foreach ($upstreamNotice in Get-ChildItem -LiteralPath $UpstreamRoot -File | Where-Object {
    $_.Name -eq 'LICENSE' -or $_.Name -like 'MIT*'
}) {
    Copy-Item -LiteralPath $upstreamNotice.FullName -Destination (Join-Path $bundleLicenses "RVC-$($upstreamNotice.Name)")
}
foreach ($noticePath in $extraNotices) {
    $destination = Join-Path $bundleLicenses (Split-Path -Leaf $noticePath)
    if (Test-Path -LiteralPath $destination) {
        throw "Additional attribution filename collision: $destination"
    }
    Copy-Item -LiteralPath $noticePath -Destination $destination
}

$assetEntries = @(Get-ChildItem -LiteralPath $bundleAssets -File -Recurse | ForEach-Object {
    [ordered]@{
        path = $_.FullName.Substring($bundleRoot.Length + 1).Replace('\', '/')
        bytes = $_.Length
        sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    }
})
$bundleInfo = [ordered]@{
    format = 1
    built_utc = [DateTime]::UtcNow.ToString('o')
    purpose = 'Phase-one RVC inference and packaging smoke test; not a realtime voice application.'
    assets_root = 'assets'
    model = 'assets/voices/smoke/voice.pth'
    index = $(if ([string]::IsNullOrWhiteSpace($IndexPath)) { $null } else { 'assets/voices/smoke/voice.index' })
    assets = $assetEntries
}
$bundleInfo | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $bundleRoot 'bundle-manifest.json') -Encoding UTF8

Write-Host "Built: $bundleRoot"
Write-Host 'Next: launch the EXE from an unrelated working directory with absolute --input/--output/--report paths.'
Write-Host 'Use --model <bundle>/assets/voices/smoke/voice.pth and, when supplied, --index <bundle>/assets/voices/smoke/voice.index.'
Write-Host 'The CLI defaults --assets-root to assets beside its EXE. No upstream source checkout should be needed.'
Write-Host 'This build does not prove redistribution permission; review the supplied asset notices before sharing.'
