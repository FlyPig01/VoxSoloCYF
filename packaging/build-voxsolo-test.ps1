#Requires -Version 5.1
<#
.SYNOPSIS
Build the separate UI and audio worker into dist/VoxSoloCYF-Test.
.DESCRIPTION
Uses the existing virtual environment, pinned RVC checkout and staged models.
Never downloads or installs dependencies. Worker and Frontend can be built in
separate invocations; each publishes only its own program files. Existing data/
and additional user voice folders are preserved.
.EXAMPLE
.\packaging\build-voxsolo-test.ps1 -Target Worker
.EXAMPLE
.\packaging\build-voxsolo-test.ps1 -Target Frontend
#>
[CmdletBinding()]
param(
    [ValidateSet('All', 'Worker', 'Frontend', 'Assets')]
    [string] $Target = 'All',
    [string] $Python,
    [string] $UpstreamRoot,
    [string] $AssetsRoot,
    [string] $OutputRoot,
    [switch] $SkipAssets
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$upstreamRevision = '8f2fdbf483955f924b4c87ab34919170d0b704ed'

function Resolve-ProjectPath {
    param([string] $Value, [string] $Default)
    if ([string]::IsNullOrWhiteSpace($Value)) { $Value = $Default }
    if (-not [IO.Path]::IsPathRooted($Value)) { $Value = Join-Path $projectRoot $Value }
    return [IO.Path]::GetFullPath($Value)
}

function Assert-BuildFile {
    param([string] $Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Required file is missing: $Path" }
    if ((Get-Item -LiteralPath $Path).Length -eq 0) { throw "Required file is empty: $Path" }
}

function Write-BuildJson {
    param([string] $Path, [object] $Value)
    $jsonText = $Value | ConvertTo-Json -Depth 12
    [IO.File]::WriteAllText($Path, $jsonText, (New-Object Text.UTF8Encoding($false)))
}

function Publish-ProgramDirectory {
    param([string] $Source, [string] $Destination)
    # Only these generated program directories may be replaced. Never delete
    # the application root, models/, data/, or another existing user directory.
    $resolvedOutput = [IO.Path]::GetFullPath($OutputRoot).TrimEnd('\', '/')
    $resolvedDestination = [IO.Path]::GetFullPath($Destination)
    $parentDirectory = [IO.Path]::GetDirectoryName($resolvedDestination).TrimEnd('\', '/')
    $leafName = [IO.Path]::GetFileName($resolvedDestination)
    if ($parentDirectory -ne $resolvedOutput -or $leafName -notin @('worker', 'ui-runtime', 'ui')) {
        throw "Refusing to replace an unexpected program directory: $resolvedDestination"
    }
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) { throw "Build directory missing: $Source" }
    if (Test-Path -LiteralPath $resolvedDestination) {
        if ((Get-Item -LiteralPath $resolvedDestination).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Refusing to replace a linked program directory: $resolvedDestination"
        }
        Remove-Item -LiteralPath $resolvedDestination -Recurse -Force
    }
    Copy-Item -LiteralPath $Source -Destination $resolvedDestination -Recurse
}

function Invoke-FrozenBuild {
    param([string] $Name, [string] $Spec)
    $stageRoot = Join-Path $buildRoot "stage\$Name"
    $workRoot = Join-Path $buildRoot "work\$Name"
    New-Item -ItemType Directory -Force -Path $stageRoot, $workRoot | Out-Null
    Write-Host "Building $Name with $Spec"
    & $Python -m PyInstaller --noconfirm --distpath $stageRoot --workpath $workRoot $Spec | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller $Name build failed with exit code $LASTEXITCODE." }
    return $stageRoot
}

function Publish-Models {
    $files = @(
        @{ Source='hubert_base/config.json'; Destination='base/hubert_base/config.json'; Hash='0346950779dfb7f9316fa74ed846e2b8a22a08eedfdc5387b73f327cb1a4a7cf' },
        @{ Source='hubert_base/preprocessor_config.json'; Destination='base/hubert_base/preprocessor_config.json'; Hash='7c1976a680fb7acc757cd36fb08eef878fa36c70b4c9d2d595df9c608bbbbf0e' },
        @{ Source='hubert_base/pytorch_model.bin'; Destination='base/hubert_base/pytorch_model.bin'; Hash='cc8c20f4b90a520757260197a3ff2505705a7adbd20ad9eeaa4e1a9b38442ef5' },
        @{ Source='rmvpe/rmvpe.pt'; Destination='base/rmvpe/rmvpe.pt'; Hash='6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193' },
        @{ Source='weights/Fp231rmvpe.pth'; Destination='voices/p231/voice.pth'; Hash='12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59' },
        @{ Source='indices/added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index'; Destination='voices/p231/voice.index'; Hash='14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab' }
    )
    # Validate every source before changing the model set.
    foreach ($asset in $files) {
        $sourcePath = Join-Path $AssetsRoot $asset.Source
        Assert-BuildFile $sourcePath
        if ((Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $asset.Hash) {
            throw "Pinned model asset checksum mismatch: $sourcePath"
        }
    }
    $modelRoot = Join-Path $OutputRoot 'models'
    $entries = @()
    foreach ($asset in $files) {
        $sourcePath = Join-Path $AssetsRoot $asset.Source
        $destinationPath = Join-Path $modelRoot $asset.Destination
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
        Copy-Item -LiteralPath $sourcePath -Destination $destinationPath -Force
        $entries += [ordered]@{ path="models/$($asset.Destination)"; bytes=(Get-Item -LiteralPath $destinationPath).Length; sha256=$asset.Hash }
    }
    $voiceManifest = [ordered]@{
        schema_version=1; id='p231'; name='VCTK p231 (test)'; version='v2'; f0=$true; sample_rate=40000
        model='voice.pth'; index='voice.index'; development_fixture=$true
        sha256=[ordered]@{ model=$files[4].Hash; index=$files[5].Hash }
        source=[ordered]@{ repository='Nekochu/RVC-VCTK_Voice-sample'; revision='005c2f948ee9dafd7e3aa7f261b4c3a24beebeef' }
        license='Apache-2.0 as declared by the upstream model card; retain notices and review before public distribution.'
    }
    Write-BuildJson (Join-Path $modelRoot 'voices/p231/manifest.json') $voiceManifest
    Write-BuildJson (Join-Path $modelRoot 'asset-manifest.json') ([ordered]@{ schema_version=1; upstream_revision=$upstreamRevision; assets=$entries })

    $licenseRoot = Join-Path $OutputRoot 'licenses'
    New-Item -ItemType Directory -Force -Path $licenseRoot | Out-Null
    $sourceLicenses = Join-Path $AssetsRoot 'licenses'
    if (Test-Path -LiteralPath $sourceLicenses -PathType Container) {
        Get-ChildItem -LiteralPath $sourceLicenses -File | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $licenseRoot -Force
        }
    }
    $stagingReport = Join-Path $AssetsRoot 'STAGING_REPORT.json'
    if (Test-Path -LiteralPath $stagingReport -PathType Leaf) {
        Copy-Item -LiteralPath $stagingReport -Destination (Join-Path $licenseRoot 'ASSET_STAGING_REPORT.json') -Force
    }
    foreach ($notice in Get-ChildItem -LiteralPath $UpstreamRoot -File | Where-Object { $_.Name -eq 'LICENSE' -or $_.Name -like 'MIT*' }) {
        Copy-Item -LiteralPath $notice.FullName -Destination (Join-Path $licenseRoot "RVC-$($notice.Name)") -Force
    }
}

$Python = Resolve-ProjectPath $Python '.venv\Scripts\python.exe'
$UpstreamRoot = Resolve-ProjectPath $UpstreamRoot '.work\phase1\rvc'
$AssetsRoot = Resolve-ProjectPath $AssetsRoot (Join-Path $UpstreamRoot 'assets')
$OutputRoot = Resolve-ProjectPath $OutputRoot 'dist\VoxSoloCYF-Test'
$allowedOutputParent = [IO.Path]::GetFullPath((Join-Path $projectRoot 'dist')).TrimEnd('\', '/')
if (-not $OutputRoot.StartsWith($allowedOutputParent + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw "OutputRoot must be a subdirectory of $allowedOutputParent to protect source and user folders."
}
$buildRoot = Join-Path $projectRoot 'build\voxsolo-test'
Assert-BuildFile $Python
$buildWorker = $Target -in @('All', 'Worker')
$buildFrontend = $Target -in @('All', 'Frontend')
if ($buildWorker) {
    Assert-BuildFile (Join-Path $projectRoot 'src/voxsolo/backend/main.py')
    Assert-BuildFile (Join-Path $UpstreamRoot 'infer/rtrvc.py')
    $actualRevision = & git -C $UpstreamRoot rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actualRevision -ne $upstreamRevision) { throw "Unexpected upstream revision: $actualRevision" }
}
if ($buildFrontend) {
    Assert-BuildFile (Join-Path $projectRoot 'src/voxsolo/frontend/main.py')
    Assert-BuildFile (Join-Path $projectRoot 'ui/Main.qml')
}
New-Item -ItemType Directory -Force -Path $OutputRoot, $buildRoot | Out-Null
foreach ($folder in @('data/cache', 'data/logs', 'data/reports', 'data/recordings')) {
    New-Item -ItemType Directory -Force -Path (Join-Path $OutputRoot $folder) | Out-Null
}

$oldUpstreamEnvironment = $env:VOXSOLO_UPSTREAM_ROOT
try {
    $env:VOXSOLO_UPSTREAM_ROOT = $UpstreamRoot
    if ($buildWorker) {
        $stage = Invoke-FrozenBuild 'worker' (Join-Path $PSScriptRoot 'voxsolo-worker.spec')
        $workerStage = Join-Path $stage 'worker'
        Assert-BuildFile (Join-Path $workerStage 'VoxSoloWorker.exe')
        Publish-ProgramDirectory $workerStage (Join-Path $OutputRoot 'worker')
    }
    if ($buildFrontend) {
        $stage = Invoke-FrozenBuild 'frontend' (Join-Path $PSScriptRoot 'voxsolo-frontend.spec')
        $frontendStage = Join-Path $stage 'frontend'
        Assert-BuildFile (Join-Path $frontendStage 'VoxSoloCYF.exe')
        Publish-ProgramDirectory (Join-Path $frontendStage 'ui-runtime') (Join-Path $OutputRoot 'ui-runtime')
        Copy-Item -LiteralPath (Join-Path $frontendStage 'VoxSoloCYF.exe') -Destination (Join-Path $OutputRoot 'VoxSoloCYF.exe') -Force
        Publish-ProgramDirectory (Join-Path $projectRoot 'ui') (Join-Path $OutputRoot 'ui')
    }
    if (-not $SkipAssets -and $Target -in @('All', 'Worker', 'Assets')) { Publish-Models }
    Write-BuildJson (Join-Path $OutputRoot 'version.json') ([ordered]@{
        application='VoxSoloCYF'; channel='local-test'; layout_version=1; protocol_version=1
        built_utc=[DateTime]::UtcNow.ToString('o'); upstream_revision=$upstreamRevision
    })
} finally {
    $env:VOXSOLO_UPSTREAM_ROOT = $oldUpstreamEnvironment
}
Write-Host "Published $Target to $OutputRoot"
Write-Host 'Models and user data live at the application root; workers receive the explicit --root path.'
