param([switch]$Test)
$ErrorActionPreference = 'Stop'
$env:DOTNET_CLI_HOME = Join-Path $PSScriptRoot '.dotnet-home'
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
# Собираем в одном процессе MSBuild для запуска из изолированной среды Codex.
dotnet build (Join-Path $PSScriptRoot 'RoutePcb.slnx') -c Release --nologo -m:1 -p:UseSharedCompilation=false
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
if ($Test) {
    dotnet run --project (Join-Path $PSScriptRoot 'tests\RoutePcb.Tests') -c Release --no-build -- $PSScriptRoot
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed' }
    dotnet run --project (Join-Path $PSScriptRoot 'tests\RoutePcb.Rendering.Tests') -c Release --no-build -- $PSScriptRoot
    if ($LASTEXITCODE -ne 0) { throw 'Rendering tests failed' }
}
$output = Join-Path $PSScriptRoot 'artifacts\app'
dotnet publish (Join-Path $PSScriptRoot 'src\RoutePcb.Desktop') -c Release --no-restore --no-build -o $output --nologo -m:1
if ($LASTEXITCODE -ne 0) { throw 'Desktop publish failed' }
dotnet publish (Join-Path $PSScriptRoot 'src\RoutePcb.Mcp') -c Release --no-restore --no-build -o $output --nologo -m:1
if ($LASTEXITCODE -ne 0) { throw 'MCP publish failed' }
Write-Output "Application: $output\RoutePcb.exe"
Write-Output "MCP: $output\RoutePcb.Mcp.exe"
