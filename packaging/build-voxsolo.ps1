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
    [string] $ProductVersion = '0.1.0',
    [switch] $Publish,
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

function Remove-BuildDirectory {
    param([string] $Directory)
    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) { return }
    $folder = Get-Item -LiteralPath $Directory -Force
    $resolved = (Resolve-Path -LiteralPath $folder.FullName).Path
    if (($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        -not $resolved.StartsWith($projectRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected cleanup directory: $resolved"
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

$defaultPython = '.venv\Scripts\python.exe'
if (-not $Python -and (Test-Path -LiteralPath (Join-Path $projectRoot '.venv\Scripts\voxsolo-python.exe') -PathType Leaf)) {
    $defaultPython = '.venv\Scripts\voxsolo-python.exe'
}
$Python = Resolve-BuildPath $Python $defaultPython
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Existing build Python missing: $Python" }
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
$pythonInfo = & $Python -B -c 'import json, sys; print(json.dumps(dict(base=sys.base_prefix)))'
if ($LASTEXITCODE -ne 0) { throw 'Could not read the base Python installation for PyInstaller.' }
$pythonBase = ($pythonInfo | ConvertFrom-Json).base
if (-not $pythonBase -or -not (Test-Path -LiteralPath $pythonBase -PathType Container)) {
    throw 'Could not locate the base Python installation for PyInstaller.'
}
$pythonBase = [IO.Path]::GetFullPath($pythonBase)
$freezePath = @(
    (Split-Path -Parent $Python)
    $pythonBase
    (Join-Path $pythonBase 'DLLs')
    [Environment]::SystemDirectory
    $env:SystemRoot
) -join [IO.Path]::PathSeparator
$freezePathFile = Join-Path $buildRoot 'freeze-path.txt'
$freezeArguments = @()
if (-not (Test-Path -LiteralPath $freezePathFile -PathType Leaf) -or
    [IO.File]::ReadAllText($freezePathFile) -cne $freezePath) {
    $freezeArguments = @('--clean')
}
foreach ($required in @('src/voxsolo/frontend/main.py', 'src/voxsolo/backend/main.py', 'src/voxsolo/backend/secure_pipe.py', 'ui/Main.qml', 'ui/assets/app-icon.svg')) {
    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $required) -PathType Leaf)) { throw "Missing source: $required" }
}
& $Python -B (Join-Path $PSScriptRoot 'build-icon.py')
if ($LASTEXITCODE -ne 0) { throw 'Icon rendering failed.' }
$context = Invoke-ReleaseHelper @('prepare', '--repo', $projectRoot, '--product-version', $ProductVersion)
$stage = $context.stage
$snapshot = $context.snapshot
$buildId = $context.build_id
Write-Host "Staging build $buildId at $stage"
$priorRepo = $env:VOXSOLO_REPO_ROOT
$priorInfo = $env:VOXSOLO_BUILD_INFO_FILE
$priorVersion = $env:VOXSOLO_VERSION_FILE
$priorSource = $env:VOXSOLO_SOURCE_ROOT
try {
    $env:VOXSOLO_REPO_ROOT = $projectRoot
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
        $callerPath = $env:Path
        $callerPyInstallerConfig = $env:PYINSTALLER_CONFIG_DIR
        $callerPythonPath = $env:PYTHONPATH
        try {
            # PyInstaller resolves transitive DLLs via PATH. Ambient tool directories
            # can supply incompatible CRT, ICU or OpenSSL libraries.
            $env:Path = $freezePath
            $env:PYINSTALLER_CONFIG_DIR = $buildRoot
            if ($component -eq 'worker') {
                $env:PYTHONPATH = @(
                    (Join-Path $projectRoot '.work\seed-vc-probe\site-packages')
                    (Join-Path $projectRoot '.work\meanvc2-probe\deps')
                    $callerPythonPath
                ) -join [IO.Path]::PathSeparator
            }
            & $Python -m PyInstaller @freezeArguments --noconfirm --distpath $componentStage --workpath $componentWork (Join-Path $snapshot "packaging/voxsolo-$component.spec")
            if ($LASTEXITCODE -ne 0) { throw "$component build failed; the installed release was not changed." }
        } finally {
            $env:Path = $callerPath
            $env:PYINSTALLER_CONFIG_DIR = $callerPyInstallerConfig
            $env:PYTHONPATH = $callerPythonPath
        }
        $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
        $resolvedComponent = (Resolve-Path -LiteralPath $componentStage).Path
        if (-not $resolvedStage.StartsWith((Join-Path $projectRoot 'dist\.staging\'), [StringComparison]::OrdinalIgnoreCase) -or
            -not $resolvedComponent.StartsWith((Join-Path $buildRoot 'stage\'), [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Unexpected component output or release staging path.'
        }
        if ($component -eq 'worker') {
            [IO.Directory]::Move((Join-Path $resolvedComponent 'worker'), (Join-Path $resolvedStage 'worker'))
        } else {
            $frontend = Join-Path $resolvedComponent 'frontend'
            [IO.File]::Move((Join-Path $frontend 'VoxSoloCYF.exe'), (Join-Path $resolvedStage 'VoxSoloCYF.exe'))
            [IO.Directory]::Move((Join-Path $frontend 'ui-runtime'), (Join-Path $resolvedStage 'ui-runtime'))
        }
        Remove-BuildDirectory $componentStage
    }
    [IO.File]::WriteAllText($freezePathFile, $freezePath)
    Copy-Item -LiteralPath (Join-Path $snapshot 'ui') -Destination (Join-Path $stage 'ui') -Recurse
    $iconPreview = Join-Path $stage 'ui/assets/app-icon-preview.png'
    if (Test-Path -LiteralPath $iconPreview -PathType Leaf) { Remove-Item -LiteralPath $iconPreview }
    foreach ($folder in @('data/cache/gui', 'data/cache/worker', 'data/logs', 'data/reports')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $stage $folder) | Out-Null
    }
    Invoke-ReleaseHelper @('stage-models', '--repo', $projectRoot, '--candidate', $stage, '--asset-lock',
        (Join-Path $snapshot 'locks/voice-models.json')) | Out-Null
    $manifest = Invoke-ReleaseHelper @('finalize', '--repo', $projectRoot, '--candidate', $stage)
    # An internally consistent file list is not enough: validate the actual
    # frozen UI, worker imports, handshake and device enumeration before sharing.
    Invoke-ReleaseHelper @('check', '--repo', $projectRoot, '--candidate', $stage) | ConvertTo-Json | Write-Host
    $securityArguments = @('security', '--repo', $projectRoot, '--candidate', $stage)
    if ($ScanDefender) { $securityArguments += '--scan-defender' }
    Invoke-ReleaseHelper $securityArguments | ConvertTo-Json -Depth 6 | Write-Host
    Write-Host "Verified build $($manifest.build_id)"
    $manifest.sizes | ConvertTo-Json | Write-Host
    if ($Publish) {
        $activation = Invoke-ReleaseHelper @('publish', '--repo', $projectRoot, '--candidate', $stage, '--root', $releaseRoot)
        $activation | ConvertTo-Json | Write-Host
    } else {
        Write-Host "Ready to publish: .\packaging\build-voxsolo.ps1 -Action Publish -Candidate '$stage'"
    }
    $buildSucceeded = $true
} finally {
    $env:VOXSOLO_REPO_ROOT = $priorRepo
    $env:VOXSOLO_BUILD_INFO_FILE = $priorInfo
    $env:VOXSOLO_VERSION_FILE = $priorVersion
    $env:VOXSOLO_SOURCE_ROOT = $priorSource
}
} finally {
    $componentStageRoot = Join-Path $buildRoot 'stage'
    if (Test-Path -LiteralPath $componentStageRoot -PathType Container) {
        Remove-BuildDirectory $componentStageRoot
    }
    if (-not $buildSucceeded -and $stage -and (Test-Path -LiteralPath $stage -PathType Container)) {
        Remove-BuildDirectory $stage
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
