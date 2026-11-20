param(
    [string] $PythonIndex = 'https://pypi.org/simple',
    [string] $TorchIndex = 'https://download-r2.pytorch.org/whl/cu118',
    [switch] $Desktop
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$work = Join-Path $repo '.work/phase1'
$upstream = Join-Path $work 'rvc'
$venv = Join-Path $repo '.venv'
$python = Join-Path $venv 'Scripts/python.exe'
$commit = '8f2fdbf483955f924b4c87ab34919170d0b704ed'
$previousCache = $env:UV_CACHE_DIR
$previousPythonDir = $env:UV_PYTHON_INSTALL_DIR

function Invoke-Checked {
    param([string] $Program, [string[]] $Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program exited with code $LASTEXITCODE."
    }
}

New-Item -ItemType Directory -Force -Path $work | Out-Null
try {
    $env:UV_CACHE_DIR = Join-Path $work 'uv-cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $work 'python'
    if (-not (Test-Path -LiteralPath (Join-Path $upstream '.git'))) {
        Invoke-Checked git @('clone', '--depth', '1', '--branch', '2.3.260718',
            'https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI.git', $upstream)
    }
    $actual = & git -C $upstream rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -ne $commit) {
        throw "Expected RVC commit $commit at $upstream, found $actual."
    }
    if (-not (Test-Path -LiteralPath $python)) {
        Invoke-Checked uv @('venv', '--python', '3.12', $venv)
    }
    Invoke-Checked $python @('-c', 'import struct, sys; assert sys.version_info[:2] == (3, 12) and struct.calcsize("P") == 8, sys.version')
    $requirements = Join-Path $repo 'locks/phase1-win-x64-py312.txt'
    if (-not (Test-Path -LiteralPath $requirements)) {
        $requirements = Join-Path $repo 'locks/phase1.in'
    }
    $wheelSources = @{
        'torch' = '80855ec840b7b06372ff43535d01393a8ec101842618d1f9ed629572b52aed71'
        'torchaudio' = 'e214b04cd40be5e733f5915879f8cbe2de889661ca179fd86998bbadf3740f44'
    }
    $wheelArguments = foreach ($package in @('torch', 'torchaudio')) {
        $filename = "${package}-2.7.1+cu118-cp312-cp312-win_amd64.whl"
        $localWheel = Join-Path $work "wheels/$filename"
        $expectedHash = $wheelSources[$package]
        if (Test-Path -LiteralPath $localWheel) {
            if ((Get-FileHash -Algorithm SHA256 -LiteralPath $localWheel).Hash -ne $expectedHash) {
                throw "CUDA wheel checksum mismatch at $localWheel."
            }
            $localWheel
        } else {
            $encodedFilename = $filename.Replace('+', '%2B')
            "${package} @ $($TorchIndex.TrimEnd('/'))/$encodedFilename#sha256=$expectedHash"
        }
    }
    # Direct wheel references keep Python dependencies on the chosen Python index.
    $installArguments = @('pip', 'install', '--python', $python, '--only-binary', ':all:',
        '--default-index', $PythonIndex, '-r', $requirements)
    if ($Desktop) { $installArguments += @('-r', (Join-Path $repo 'locks/desktop-win-x64-py312.txt')) }
    Invoke-Checked uv ($installArguments + $wheelArguments)
    Invoke-Checked uv @('pip', 'check', '--python', $python)
} finally {
    $env:UV_CACHE_DIR = $previousCache
    $env:UV_PYTHON_INSTALL_DIR = $previousPythonDir
}
