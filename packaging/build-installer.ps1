#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $Bundle,
    [string] $OutputRoot = 'dist\Installer',
    [string] $Python = '.venv\Scripts\python.exe',
    [string] $Compiler,
    [string] $LanguageFile
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$source = (Resolve-Path -LiteralPath $Bundle).Path
if (-not [IO.Path]::IsPathRooted($OutputRoot)) { $OutputRoot = Join-Path $projectRoot $OutputRoot }
if (-not [IO.Path]::IsPathRooted($Python)) { $Python = Join-Path $projectRoot $Python }
$output = [IO.Path]::GetFullPath($OutputRoot)
$pythonPath = [IO.Path]::GetFullPath($Python)

if (-not $Compiler) {
    $iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($iscc) { $Compiler = $iscc.Source }
}
if (-not $Compiler) {
    foreach ($directory in @("${env:ProgramFiles(x86)}\Inno Setup 6", "$env:LOCALAPPDATA\Programs\Inno Setup 6")) {
        $candidate = Join-Path $directory 'ISCC.exe'
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $Compiler = $candidate
            break
        }
    }
}
if (-not $Compiler) { throw 'Inno Setup compiler (ISCC.exe) was not found.' }
if ($output.Equals($source, [StringComparison]::OrdinalIgnoreCase) -or
    $output.StartsWith($source.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Place the installer outside the application bundle.'
}
if ((Test-Path -LiteralPath $output) -and @(Get-ChildItem -LiteralPath $output -Force).Count) {
    throw 'Choose an empty installer output directory.'
}

$null = & $pythonPath -B (Join-Path $PSScriptRoot 'release_bundle.py') validate --candidate $source
if ($LASTEXITCODE -ne 0) { throw 'Bundle validation failed.' }
$manifest = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $source 'manifest.json') | ConvertFrom-Json
if (-not $manifest.validation.release_check.passed) { throw 'The bundle must pass its startup check before packaging.' }
if ($manifest.files | Where-Object scope -eq 'user_model') {
    throw 'Build the installer from a clean candidate before carrying over locally imported voices.'
}
$voices = @(Get-ChildItem -LiteralPath (Join-Path $source 'models\voices') -Force)
if ($voices.Count -ne 1 -or $voices[0].Name -ne 'p231') {
    throw 'Only the bundled p231 voice belongs in this installer.'
}
$bundledVoiceFiles = @($manifest.files | Where-Object { $_.path.StartsWith('models/voices/p231/') })
$actualVoiceFiles = @(Get-ChildItem -LiteralPath $voices[0].FullName -File -Recurse -Force)
if ($actualVoiceFiles.Count -ne $bundledVoiceFiles.Count) { throw 'Unexpected files in the bundled voice folder.' }
foreach ($entry in $bundledVoiceFiles) {
    $file = Join-Path $source $entry.path
    if (!(Test-Path -LiteralPath $file -PathType Leaf) -or (Get-FileHash -LiteralPath $file).Hash -ne $entry.sha256) {
        throw 'Bundled voice files do not match the installer manifest.'
    }
}

New-Item -ItemType Directory -Force -Path $output | Out-Null
$arguments = @("/DSourceRoot=$source", "/DOutputRoot=$output", "/DProductVersion=$($manifest.product_version)")
if ($LanguageFile) { $arguments += '/DLanguageFile=' + (Resolve-Path -LiteralPath $LanguageFile).Path }
& $Compiler @arguments (Join-Path $PSScriptRoot 'voxsolo.iss')
if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
