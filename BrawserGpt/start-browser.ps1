$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\scripts\runtime.ps1')

$node = Find-PcbNode
if (-not $node) { throw 'Node.js 22+ with npm was not found. Run setup.cmd first.' }
$browser = Join-Path $PSScriptRoot 'Desktop\bin\Release\net10.0-windows\BrawserGpt.exe'
if (-not (Test-Path -LiteralPath $browser -PathType Leaf)) {
    & (Join-Path $PSScriptRoot 'build.ps1')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
& $node (Join-Path $PSScriptRoot 'browser-mcp.mjs') --start
exit $LASTEXITCODE
