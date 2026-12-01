$PcbRoot = Split-Path -Parent $PSScriptRoot
$PcbRuntime = Join-Path $PcbRoot '.runtime'

function Get-PcbArchitecture {
    $architecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
    switch ($architecture) {
        'AMD64' { return @{ Python = 'x86_64'; Node = 'x64' } }
        'ARM64' { return @{ Python = 'aarch64'; Node = 'arm64' } }
    }
    throw "Portable runtimes are available for Windows x64 and ARM64. Architecture: $architecture."
}

function Test-PcbPython($Executable, $Options = @()) {
    $probe = 'import json, sys, sqlite3, tkinter; assert sys.version_info >= (3, 11); tkinter.Tcl(); print(json.dumps(sys.executable))'
    try {
        $result = & $Executable @Options -c $probe 2>$null
        if ($LASTEXITCODE -eq 0 -and $result) {
            return (ConvertFrom-Json -InputObject $result)
        }
    } catch {
        return
    }
}

function Find-PcbPython([switch]$LocalOnly) {
    $architecture = Get-PcbArchitecture
    $local = Join-Path $PcbRuntime "python\$($architecture.Python)\python\python.exe"
    if (Test-Path -LiteralPath $local -PathType Leaf) {
        $resolved = Test-PcbPython $local
        if ($resolved) { return $resolved }
    }
    if ($LocalOnly) { return }

    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($launcher) {
        $installed = & $launcher.Source -0p 2>$null
        if ($LASTEXITCODE -eq 0 -and $installed -match '3\.(1[1-9]|[2-9][0-9])') {
            $resolved = Test-PcbPython $launcher.Source @('-3')
            if ($resolved) { return $resolved }
        }
    }
    foreach ($command in Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue) {
        if ($command.Source -notlike '*\Microsoft\WindowsApps\python.exe') {
            $resolved = Test-PcbPython $command.Source
            if ($resolved) { return $resolved }
        }
    }
}

function Find-PcbNode([switch]$LocalOnly) {
    $architecture = Get-PcbArchitecture
    $nodeRoot = Join-Path $PcbRuntime 'node'
    $paths = @(Get-ChildItem -LiteralPath $nodeRoot -Directory -Filter "node-v*-win-$($architecture.Node)" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'node.exe' })
    if (-not $LocalOnly) {
        $paths += @(Get-Command node.exe -CommandType Application -All -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty Source)
    }
    foreach ($node in $paths) {
        $npm = Join-Path (Split-Path -Parent $node) 'npm.cmd'
        if ((Test-Path -LiteralPath $node -PathType Leaf) -and (Test-Path -LiteralPath $npm -PathType Leaf)) {
            $version = & $node --version 2>$null
            if ($LASTEXITCODE -eq 0 -and $version -match '^v(\d+)\.' -and [int]$Matches[1] -ge 22) {
                return $node
            }
        }
    }
}

function Expand-PcbRelease($Url, $Sha256, $Destination, $Extension) {
    $tar = Get-Command tar.exe -CommandType Application -ErrorAction Stop
    $archive = Join-Path ([System.IO.Path]::GetTempPath()) ("pcb-library-" + [guid]::NewGuid().ToString('N') + $Extension)
    try {
        Invoke-WebRequest -Uri $Url -UseBasicParsing -OutFile $archive -TimeoutSec 180
        $stream = [IO.File]::OpenRead($archive)
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try {
            $actual = [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
            $algorithm.Dispose()
        }
        if ($actual -ne $Sha256) {
            throw "SHA256 verification failed for $Url."
        }
        New-Item -ItemType Directory -Force -Path $Destination | Out-Null
        & $tar.Source -xf $archive -C $Destination
        if ($LASTEXITCODE -ne 0) { throw "Could not extract $Url." }
    } finally {
        if (Test-Path -LiteralPath $archive -PathType Leaf) { Remove-Item -LiteralPath $archive }
    }
}

function Install-PcbPython {
    $architecture = Get-PcbArchitecture
    $headers = @{ 'User-Agent' = 'pcb-library-setup'; Accept = 'application/vnd.github+json' }
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest' -Headers $headers -TimeoutSec 45
    $pattern = '^cpython-3\.13\.\d+\+\d+-' + $architecture.Python + '-pc-windows-msvc-install_only\.tar\.gz$'
    $asset = $release.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
    if (-not $asset -or $asset.digest -notmatch '^sha256:([a-f0-9]{64})$') {
        throw 'A checksummed Python 3.13 archive was not found. Install Python 3.11+ with Tcl/Tk or retry setup later.'
    }
    $hash = $Matches[1]
    if ($asset.browser_download_url -notlike 'https://github.com/astral-sh/python-build-standalone/releases/download/*') {
        throw 'Unexpected Python archive location.'
    }
    Write-Host "Downloading portable Python ($($asset.name))..."
    Expand-PcbRelease $asset.browser_download_url $hash (Join-Path $PcbRuntime "python\$($architecture.Python)") '.tar.gz'
}

function Install-PcbNode {
    $architecture = Get-PcbArchitecture
    $base = 'https://nodejs.org/download/release'
    $manifest = Invoke-WebRequest -Uri "$base/latest-v24.x/SHASUMS256.txt" -UseBasicParsing -TimeoutSec 45
    $pattern = '(?m)^([a-f0-9]{64})[ \t]+(node-(v24\.\d+\.\d+)-win-' + $architecture.Node + '\.zip)\r?$'
    $asset = [regex]::Match($manifest.Content, $pattern)
    if (-not $asset.Success) { throw 'A checksummed Node.js 24 archive was not found.' }
    $filename = $asset.Groups[2].Value
    $version = $asset.Groups[3].Value
    Write-Host "Downloading portable Node.js ($filename)..."
    Expand-PcbRelease "$base/$version/$filename" $asset.Groups[1].Value (Join-Path $PcbRuntime 'node') '.zip'
}
