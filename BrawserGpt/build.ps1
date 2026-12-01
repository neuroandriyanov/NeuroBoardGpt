param([string]$WebView2SdkDir)

$ErrorActionPreference = 'Stop'
$project = Join-Path $PSScriptRoot 'Desktop\BrawserGpt.csproj'
$buildArgs = @('build', $project, '-c', 'Release', '--nologo')

if (-not $WebView2SdkDir -and [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -eq 'X64') {
    $vswhere = Join-Path ([Environment]::GetEnvironmentVariable('ProgramFiles(x86)')) 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path -LiteralPath $vswhere) {
        foreach ($visualStudio in (& $vswhere -products '*' -property installationPath)) {
            $candidate = Join-Path $visualStudio 'Common7\IDE\PrivateAssemblies'
            $required = 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.Wpf.dll', 'WebView2Loader.dll'
            $missing = $required | Where-Object { -not (Test-Path -LiteralPath (Join-Path $candidate $_)) }
            if (-not $missing) { $WebView2SdkDir = $candidate; break }
        }
    }
}
if ($WebView2SdkDir) { $buildArgs += "-p:WebView2SdkDir=$WebView2SdkDir" }
& dotnet @buildArgs
exit $LASTEXITCODE
