#Requires -Version 5.1
<#
.SYNOPSIS
Build and validate a complete VoxSoloCYF release, then optionally activate it.
.DESCRIPTION
One build ID covers both independently frozen programs. A fresh complete
candidate is assembled under dist/.staging before publication. No downloads
or dependency installation occur here. User data and edited/imported voices
are preserved by the publisher. Previous program files are deleted on update.
.EXAMPLE
.\packaging\build-voxsolo.ps1
.EXAMPLE
.\packaging\build-voxsolo.ps1 -Publish
.EXAMPLE
.\packaging\build-voxsolo.ps1 -Action Update -Candidate 'D:\release\VoxSoloCYF'
#>
[CmdletBinding()]
param(
    [ValidateSet('Build', 'Validate', 'Publish', 'Update')]
    [string] $Action = 'Build',
    [string] $Candidate,
    [string] $Python,
    [string] $UpstreamRoot,
    [string] $AssetsRoot,
    [string] $CalibrationAssets,
    [string] $ProductVersion = '0.1.0',
    [switch] $Publish,
    [switch] $Archive,
    [switch] $ScanDefender
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$buildRoot = Join-Path $projectRoot 'build\voxsolo-release'
$releaseRoot = Join-Path $projectRoot 'dist\VoxSoloCYF'
$helper = Join-Path $PSScriptRoot 'release_bundle.py'

function Resolve-BuildPath {
    param([string] $Value, [string] $Default)
    if ([string]::IsNullOrWhiteSpace($Value)) { $Value = $Default }
    if (-not [IO.Path]::IsPathRooted($Value)) { $Value = Join-Path $projectRoot $Value }
    return [IO.Path]::GetFullPath($Value)
}

function Invoke-ReleaseHelper {
    param([string[]] $Arguments)
    $result = & $Python -B $helper @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Release operation failed: $($Arguments[0])" }
    return ($result | ConvertFrom-Json)
}

$Python = Resolve-BuildPath $Python '.venv\Scripts\python.exe'
$UpstreamRoot = Resolve-BuildPath $UpstreamRoot '.work\phase1\rvc'
$AssetsRoot = Resolve-BuildPath $AssetsRoot (Join-Path $UpstreamRoot 'assets')
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Existing build Python missing: $Python" }
if ($CalibrationAssets) {
    $CalibrationAssets = Resolve-BuildPath $CalibrationAssets ''
    foreach ($file in @('model.int8.onnx', 'tokens.txt')) {
        if (-not (Test-Path -LiteralPath (Join-Path $CalibrationAssets $file) -PathType Leaf)) {
            throw "Missing calibration asset: $file"
        }
    }
    & $Python -B -c 'import sherpa_onnx'
    if ($LASTEXITCODE -ne 0) { throw 'Install the calibration recognition dependencies before bundling its model.' }
}
if ($Candidate) { $Candidate = Resolve-BuildPath $Candidate '' }

if ($Action -ne 'Build') {
    $arguments = @($Action.ToLowerInvariant(), '--repo', $projectRoot, '--root', $releaseRoot)
    if ($Candidate) { $arguments += @('--candidate', $Candidate) }
    if ($Action -in @('Publish', 'Update') -and -not $Candidate) { throw '-Candidate is required for Publish/Update.' }
    $result = Invoke-ReleaseHelper $arguments
    $result | ConvertTo-Json -Depth 6 | Write-Host
    exit 0
}

New-Item -ItemType Directory -Force -Path $buildRoot | Out-Null
try {
    $buildLock = [IO.File]::Open((Join-Path $buildRoot 'build.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
} catch {
    throw 'Another release build is using the fixed source snapshot. Wait for it to finish before rebuilding.'
}
$stage = $null
$buildSucceeded = $false
try {
foreach ($required in @('src/voxsolo/frontend/main.py', 'src/voxsolo/backend/main.py', 'src/voxsolo/backend/secure_pipe.py', 'ui/Main.qml', 'ui/assets/app-icon.svg')) {
    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $required) -PathType Leaf)) { throw "Missing source: $required" }
}
$actualRevision = & git -C $UpstreamRoot rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $actualRevision -ne '8f2fdbf483955f924b4c87ab34919170d0b704ed') {
    throw "Unexpected upstream revision: $actualRevision"
}
& $Python -B (Join-Path $PSScriptRoot 'build-icon.py')
if ($LASTEXITCODE -ne 0) { throw 'Icon rendering failed.' }
$context = Invoke-ReleaseHelper @('prepare', '--repo', $projectRoot, '--product-version', $ProductVersion)
$stage = $context.stage
$snapshot = $context.snapshot
$buildId = $context.build_id
Write-Host "Staging build $buildId at $stage"
$priorUpstream = $env:VOXSOLO_UPSTREAM_ROOT
$priorInfo = $env:VOXSOLO_BUILD_INFO_FILE
$priorVersion = $env:VOXSOLO_VERSION_FILE
$priorSource = $env:VOXSOLO_SOURCE_ROOT
try {
    $env:VOXSOLO_UPSTREAM_ROOT = $UpstreamRoot
    $env:VOXSOLO_SOURCE_ROOT = $snapshot
    # Independent work directories preserve legitimate PyInstaller incremental
    # caches. Both components are always staged before either is published.
    foreach ($component in @('worker', 'frontend')) {
        $componentContext = Join-Path $context.context $component
        $env:VOXSOLO_BUILD_INFO_FILE = Join-Path $componentContext 'build-info.json'
        $env:VOXSOLO_VERSION_FILE = Join-Path $componentContext 'windows-version.txt'
        $componentStage = Join-Path $buildRoot "stage\$component"
        $componentWork = Join-Path $buildRoot "work\$component"
        New-Item -ItemType Directory -Force -Path $componentStage, $componentWork | Out-Null
        Write-Host "Building $component"
        & $Python -m PyInstaller --noconfirm --distpath $componentStage --workpath $componentWork (Join-Path $snapshot "packaging/voxsolo-$component.spec")
        if ($LASTEXITCODE -ne 0) { throw "$component build failed; the installed release was not changed." }
        if ($component -eq 'worker') {
            Copy-Item -LiteralPath (Join-Path $componentStage 'worker') -Destination (Join-Path $stage 'worker') -Recurse
        } else {
            $frontend = Join-Path $componentStage 'frontend'
            Copy-Item -LiteralPath (Join-Path $frontend 'VoxSoloCYF.exe') -Destination $stage
            Copy-Item -LiteralPath (Join-Path $frontend 'ui-runtime') -Destination (Join-Path $stage 'ui-runtime') -Recurse
        }
        [IO.Directory]::Delete($componentStage, $true)
    }
    Copy-Item -LiteralPath (Join-Path $snapshot 'ui') -Destination (Join-Path $stage 'ui') -Recurse
    $iconPreview = Join-Path $stage 'ui/assets/app-icon-preview.png'
    if (Test-Path -LiteralPath $iconPreview -PathType Leaf) { Remove-Item -LiteralPath $iconPreview }
    foreach ($folder in @('data/cache/gui', 'data/cache/worker', 'data/logs', 'data/reports')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $stage $folder) | Out-Null
    }
    Invoke-ReleaseHelper @('stage-models', '--repo', $projectRoot, '--candidate', $stage, '--assets', $AssetsRoot, '--upstream', $UpstreamRoot) | Out-Null
    if ($CalibrationAssets) {
        $calibrationTarget = Join-Path $stage 'models/calibration/paraformer'
        New-Item -ItemType Directory -Force -Path $calibrationTarget | Out-Null
        foreach ($file in @('model.int8.onnx', 'tokens.txt')) {
            Copy-Item -LiteralPath (Join-Path $CalibrationAssets $file) -Destination $calibrationTarget
        }
    }
    $manifest = Invoke-ReleaseHelper @('finalize', '--repo', $projectRoot, '--candidate', $stage)
    # An internally consistent file list is not enough: validate the actual
    # frozen UI, worker imports, handshake and device enumeration before sharing.
    Invoke-ReleaseHelper @('check', '--repo', $projectRoot, '--candidate', $stage) | ConvertTo-Json | Write-Host
    $securityArguments = @('security', '--repo', $projectRoot, '--candidate', $stage)
    if ($ScanDefender) { $securityArguments += '--scan-defender' }
    Invoke-ReleaseHelper $securityArguments | ConvertTo-Json -Depth 6 | Write-Host
    Write-Host "Verified build $($manifest.build_id)"
    $manifest.sizes | ConvertTo-Json | Write-Host
    if ($Archive) {
        $archivePath = Join-Path $projectRoot "dist\VoxSoloCYF-$buildId.zip"
        $archiveInfo = Invoke-ReleaseHelper @('archive', '--repo', $projectRoot, '--candidate', $stage, '--output', $archivePath)
        $archiveInfo | ConvertTo-Json | Write-Host
        $archiveInfo | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $buildRoot "archive-$buildId.json") -Encoding UTF8
    }
    if ($Publish) {
        $activation = Invoke-ReleaseHelper @('publish', '--repo', $projectRoot, '--candidate', $stage, '--root', $releaseRoot)
        $activation | ConvertTo-Json | Write-Host
    } else {
        Write-Host "Ready to publish: .\packaging\build-voxsolo.ps1 -Action Publish -Candidate '$stage'"
    }
    $buildSucceeded = $true
} finally {
    $env:VOXSOLO_UPSTREAM_ROOT = $priorUpstream
    $env:VOXSOLO_BUILD_INFO_FILE = $priorInfo
    $env:VOXSOLO_VERSION_FILE = $priorVersion
    $env:VOXSOLO_SOURCE_ROOT = $priorSource
}
} finally {
    $componentStageRoot = Join-Path $buildRoot 'stage'
    if (Test-Path -LiteralPath $componentStageRoot -PathType Container) {
        [IO.Directory]::Delete($componentStageRoot, $true)
    }
    if (-not $buildSucceeded -and $stage -and (Test-Path -LiteralPath $stage -PathType Container)) {
        [IO.Directory]::Delete($stage, $true)
    }
    if ($stage) {
        $stageParent = Split-Path -Parent $stage
        if ((Test-Path -LiteralPath $stageParent -PathType Container) -and
            (Get-ChildItem -LiteralPath $stageParent -Force | Measure-Object).Count -eq 0) {
            [IO.Directory]::Delete($stageParent)
        }
        $stagingRoot = Split-Path -Parent $stageParent
        if ((Test-Path -LiteralPath $stagingRoot -PathType Container) -and
            (Get-ChildItem -LiteralPath $stagingRoot -Force | Measure-Object).Count -eq 0) {
            [IO.Directory]::Delete($stagingRoot)
        }
    }
    $buildLock.Dispose()
}
