param([string]$Mode)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'runtime.ps1')
try {
    $python = Find-PcbPython
    if (-not $python) { throw 'Python 3.11+ with Tcl/Tk was not found. Run setup-library.cmd first.' }
    $entry = Join-Path $PcbRoot 'run-library.py'

    if ($Mode -eq 'demo') {
        $entry = Join-Path $PcbRoot 'projects\radio-receiver\open-demo.py'
    }

    if ($Mode -eq 'gui') {
        $pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
        if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'pythonw.exe was not found. Run setup-library.cmd -Portable.' }
        $quoted = foreach ($argument in @($entry) + $args) {
            '"' + (($argument -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
        }
        Start-Process -FilePath $pythonw -ArgumentList ($quoted -join ' ')
    } else {
        & $python $entry @args
        exit $LASTEXITCODE
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
