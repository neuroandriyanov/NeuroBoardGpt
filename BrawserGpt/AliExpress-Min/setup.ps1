[CmdletBinding()]
param([switch]$ConnectCodex)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$runtime = Join-Path $PSScriptRoot 'runtime'
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
$arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
if ($arch -notin @('x64', 'arm64')) { throw 'Use Windows x64 or ARM64.' }

function Expand-VerifiedZip($uri, $checksum) {
    $file = Join-Path $runtime ([IO.Path]::GetFileName($uri))
    try {
        Invoke-WebRequest -Uri $uri -UseBasicParsing -OutFile $file -TimeoutSec 150
        $hash = [Security.Cryptography.SHA256]::Create()
        $stream = [IO.File]::OpenRead($file)
        try { $actual = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose(); $hash.Dispose() }
        if ($actual -ne $checksum) {
            throw "SHA-256 mismatch for $uri"
        }
        & tar.exe -xf $file -C $runtime
        if ($LASTEXITCODE -ne 0) { throw "Could not extract $uri" }
    } finally {
        if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
    }
}

$minVersion = '1.35.8'
$minDir = "Min-v$minVersion"
$minHash = '9964b1832ec4a3cea08cea16073f02a15e4c206f18cdea053bbcfa28d375be22'
$minAsset = "$minDir-windows.zip"
if ($arch -eq 'arm64') {
    $minHash = '2a4baf370ddde32fd2941a77ed50e35a23a37de7cdab90f6296c8537719e131c'
    $minAsset = "$minDir-windows-arm64.zip"
}
$minExe = Join-Path $runtime "$minDir\Min.exe"
if (!(Test-Path -LiteralPath $minExe)) {
    Expand-VerifiedZip "https://github.com/minbrowser/min/releases/download/v$minVersion/$minAsset" $minHash
}
if (!(Test-Path -LiteralPath $minExe)) { throw "Min.exe is missing in $minDir." }

$minApp = Join-Path $runtime "$minDir\resources\app"
$minIndex = Join-Path $minApp 'index.html'
$themeLink = '<link rel="stylesheet" href="css/neuroboard-theme.css" />'
$shellHtml = [IO.File]::ReadAllText($minIndex)
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'neuroboard-theme.css') -Destination (Join-Path $minApp 'css') -Force
if (!$shellHtml.Contains($themeLink)) {
    if (!$shellHtml.Contains('</head>')) { throw 'Min application header could not be found.' }
    $shellHtml = $shellHtml.Replace('</head>', "  $themeLink`r`n  </head>")
    [IO.File]::WriteAllText($minIndex, $shellHtml, [Text.UTF8Encoding]::new($false))
}

$node = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$nodePath = if ($node) { $node.Source }
$bundled = Join-Path $runtime 'node.exe'
if (Test-Path -LiteralPath $bundled) { $nodePath = $bundled }
if (!$nodePath -or [int]((& $nodePath --version) -replace '^v(\d+).*','$1') -lt 22) {
    $manifest = Invoke-WebRequest -Uri 'https://nodejs.org/download/release/latest-v24.x/SHASUMS256.txt' -UseBasicParsing
    $match = [regex]::Match($manifest.Content, "(?m)^([0-9a-f]{64})[ \t]+(node-(v24\.\d+\.\d+)-win-$arch)\.zip\r?$")
    if (!$match.Success) { throw 'Could not find the verified Windows distribution of Node.js 24.' }
    $archive = $match.Groups[2].Value
    Expand-VerifiedZip "https://nodejs.org/download/release/$($match.Groups[3].Value)/$archive.zip" $match.Groups[1].Value
    Copy-Item -LiteralPath (Join-Path $runtime "$archive\node.exe") -Destination $bundled -Force
    $nodePath = $bundled
}

if ($ConnectCodex) {
    $codex = Get-Command codex -ErrorAction Stop | Select-Object -First 1
    & $codex.Source mcp add aliexpress-min -- $nodePath (Join-Path $PSScriptRoot 'server.mjs')
    if ($LASTEXITCODE -ne 0) { throw 'Could not register aliexpress-min in Codex.' }
}

Write-Host 'Ready. Run start-min.cmd to open the separate AliExpress profile.'
