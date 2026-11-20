[CmdletBinding()]
param([switch] $Frozen)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$work = Join-Path $repo '.work/phase1'
$sample = Join-Path $work 'samples/5703-47212-0000.wav'
$results = Join-Path $work 'results'
$voiceHash = '12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59'
$indexHash = '14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab'

if ($Frozen) {
    $bundle = Join-Path $work 'frozen/rvc-smoke'
    $program = Join-Path $bundle 'rvc-smoke.exe'
    $voice = Join-Path $bundle 'assets/voices/smoke/voice.pth'
    $index = Join-Path $bundle 'assets/voices/smoke/voice.index'
    $commandPrefix = @()
    $label = 'exe'
} else {
    $program = Join-Path $repo '.venv/Scripts/python.exe'
    $voice = Join-Path $work 'rvc/assets/weights/Fp231rmvpe.pth'
    $index = Join-Path $work 'rvc/assets/indices/added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index'
    $commandPrefix = @('-B', (Join-Path $PSScriptRoot 'rvc_smoke.py'))
    $label = 'python'
}

New-Item -ItemType Directory -Path $results -Force | Out-Null
$previousEnvironment = @{}
if ($Frozen) {
    $offlineEnvironment = @{
        'HF_HUB_OFFLINE' = '1'
        'TRANSFORMERS_OFFLINE' = '1'
        'HTTP_PROXY' = 'http://127.0.0.1:9'
        'HTTPS_PROXY' = 'http://127.0.0.1:9'
        'ALL_PROXY' = 'http://127.0.0.1:9'
        'NO_PROXY' = $null
        'PYTHONPATH' = $null
    }
    foreach ($name in $offlineEnvironment.Keys) {
        $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $offlineEnvironment[$name], 'Process')
    }
}
Push-Location -LiteralPath $results
try {
    foreach ($mode in @('no-index', 'index')) {
        $runName = "$label-$mode"
        $arguments = $commandPrefix + @('--input', $sample, '--model', $voice,
            '--expected-model-sha256', $voiceHash,
            '--output', (Join-Path $results "$runName.wav"),
            '--report', (Join-Path $results "$runName.json"))
        if ($mode -eq 'index') {
            $arguments += @('--index', $index, '--index-rate', '0.3', '--expected-index-sha256', $indexHash)
        }
        & $program @arguments
        if ($LASTEXITCODE -ne 0) {
            throw "$runName failed. See $results/$runName.json."
        }
    }
} finally {
    Pop-Location
    foreach ($name in $previousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
}
