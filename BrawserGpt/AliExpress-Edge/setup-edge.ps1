[CmdletBinding()]
param([switch]$ConnectCodex)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$shared = Join-Path $project 'AliExpress-Min'
$source = Join-Path $PSScriptRoot 'extension'
$build = Join-Path $PSScriptRoot 'build'
$localData = Join-Path $PSScriptRoot 'data'
New-Item -ItemType Directory -Path $build, $localData -Force | Out-Null
$settings = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'bridge-settings.json') -Raw | ConvertFrom-Json
if ($settings.port -isnot [ValueType] -or $settings.port -lt 1024 -or $settings.port -gt 65535 -or $settings.port % 1 -ne 0) {
    throw 'Invalid port in bridge-settings.json.'
}

$keyFile = Join-Path $localData 'bridge-key.txt'
if (!(Test-Path -LiteralPath $keyFile)) {
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $bytes = New-Object byte[] 32
        $generator.GetBytes($bytes)
        $newKey = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        [IO.File]::WriteAllText($keyFile, $newKey, [Text.Encoding]::ASCII)
    } finally { $generator.Dispose() }
}
$key = [IO.File]::ReadAllText($keyFile).Trim()
if ($key -cnotmatch '^[A-Za-z0-9_-]{43}$') { throw 'The local Edge pairing key is invalid.' }

Get-ChildItem -LiteralPath $source -File | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $build -Force }
Copy-Item -LiteralPath (Join-Path $shared 'page-dom.mjs') -Destination $build -Force
$configuration = "export const bridgeUrl = 'http://127.0.0.1:$($settings.port)';`nexport const pairingToken = '$key';`n"
[IO.File]::WriteAllText((Join-Path $build 'bridge-config.mjs'), $configuration, [Text.Encoding]::ASCII)

if ($ConnectCodex) {
    $bundledNode = Join-Path $shared 'runtime\node.exe'
    $node = if (Test-Path -LiteralPath $bundledNode) { $bundledNode } else {
        (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    }
    $version = & $node --version
    if ($version -notmatch '^v(\d+)' -or [int]$Matches[1] -lt 22) { throw 'Node.js 22 or newer is required for the MCP server.' }
    $codex = Get-Command codex -ErrorAction Stop | Select-Object -First 1
    & $codex.Source mcp add aliexpress-edge -- $node (Join-Path $shared 'server.mjs') --edge
    if ($LASTEXITCODE -ne 0) { throw 'Could not register aliexpress-edge in Codex.' }
}

Write-Host "Load this folder in edge://extensions: $build"
