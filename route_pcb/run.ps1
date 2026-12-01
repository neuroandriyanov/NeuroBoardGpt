param([string]$Dsn, [string]$Do, [string]$Pipe)
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'artifacts\app\RoutePcb.exe'
if (-not (Test-Path -LiteralPath $exe)) { & (Join-Path $PSScriptRoot 'build.ps1') }

$arguments = @()
if ($Pipe) { $arguments += '--pipe', $Pipe }
if ($Dsn) {
    $dsnPath = (Resolve-Path -LiteralPath $Dsn).ProviderPath
    $arguments += '--dsn', $dsnPath
    $sidecar = [IO.Path]::ChangeExtension($dsnPath, '.do')
    if (-not $Do -and (Test-Path -LiteralPath $sidecar -PathType Leaf)) { $Do = $sidecar }
    if ($Do) { $arguments += '--do', (Resolve-Path -LiteralPath $Do).ProviderPath }
} elseif ($Do) {
    throw 'Pass -Dsn when opening a DO rules file.'
}
$launch = @{ FilePath = $exe }
if ($arguments) {
    $quoted = foreach ($argument in $arguments) {
        '"' + (($argument -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
    }
    $launch.ArgumentList = $quoted -join ' '
}
Start-Process @launch
