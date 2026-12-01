[CmdletBinding()]
param(
    [switch]$Portable,
    [switch]$SkipStep,
    [switch]$ConnectCodex,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\runtime.ps1')

try {
    if ($CheckOnly -and $ConnectCodex) { throw 'Use -ConnectCodex without -CheckOnly.' }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $python = Find-PcbPython -LocalOnly:$Portable
    if (-not $python -and -not $CheckOnly) {
        Install-PcbPython
        $python = Find-PcbPython -LocalOnly
    }
    if (-not $python) { throw 'Python 3.11+ with Tcl/Tk was not found. Run setup-library.cmd to prepare it.' }
    Write-Host "Python: $python"

    $pcbGeometryProbe = 'from PcbGpt.pcb_board.geometry_runtime import geometry; print(geometry().__version__)'
    $pcbPackageKeyProbe = "import sys,sysconfig; print('cp{}{}-{}'.format(*sys.version_info[:2], sysconfig.get_platform()))"
    Push-Location $PcbRoot
    try {
        try {
            $pcbGeometryVersion = & $python -c $pcbGeometryProbe 2>$null
        } catch {
            $pcbGeometryVersion = $null
        }
        if ($LASTEXITCODE -ne 0 -or $pcbGeometryVersion -ne '2.1.2') {
            if ($CheckOnly) { throw 'PCB polygon geometry is missing. Run setup-library.cmd to install it.' }
            $pcbGeometryKey = & $python -c $pcbPackageKeyProbe
            if ($LASTEXITCODE -ne 0) { throw 'Could not identify the Python platform for PCB geometry.' }
            $pcbGeometryDir = Join-Path $PcbRuntime "geometry\$pcbGeometryKey"
            & $python -m pip install --retries 2 --only-binary=:all: --no-cache-dir --target $pcbGeometryDir --upgrade -r (Join-Path $PcbRoot 'PcbGpt\pcb_board\requirements.txt')
            if ($LASTEXITCODE -ne 0) { throw 'PCB geometry dependency installation failed.' }
            $pcbGeometryVersion = & $python -c $pcbGeometryProbe
            if ($LASTEXITCODE -ne 0) { throw 'PCB geometry dependency did not load.' }
        }
        Write-Host "PCB geometry: Shapely $pcbGeometryVersion"

        $pcbImageProbe = 'from SchemGpt.pcb_schematic.ink_image import pillow; pkg, image = pillow(); from PIL import ImageTk, ImageGrab; print(pkg.__version__)'
        $pcbImageRequirements = Join-Path $PcbRoot 'SchemGpt\pcb_schematic\requirements.txt'
        $pcbExpectedImageVersion = (Get-Content -LiteralPath $pcbImageRequirements -Raw).Trim().Split('=')[-1]
        try {
            $pcbImageVersion = & $python -c $pcbImageProbe 2>$null
        } catch {
            $pcbImageVersion = $null
        }
        if ($LASTEXITCODE -ne 0 -or $pcbImageVersion -ne $pcbExpectedImageVersion) {
            if ($CheckOnly) { throw 'PCB image support is missing. Run setup-library.cmd to install it.' }
            $pcbImageKey = & $python -c $pcbPackageKeyProbe
            if ($LASTEXITCODE -ne 0) { throw 'Could not identify the Python platform for PCB image support.' }
            $pcbImageDir = Join-Path $PcbRuntime "images\$pcbImageKey"
            & $python -m pip install --retries 2 --only-binary=:all: --no-cache-dir --target $pcbImageDir --upgrade -r $pcbImageRequirements
            if ($LASTEXITCODE -ne 0) { throw 'PCB image dependency installation failed.' }
            $pcbImageVersion = & $python -c $pcbImageProbe
            if ($LASTEXITCODE -ne 0 -or $pcbImageVersion -ne $pcbExpectedImageVersion) {
                throw 'PCB image dependency did not load.'
            }
        }
        Write-Host "PCB images: Pillow $pcbImageVersion"
    } finally {
        Pop-Location
    }

    if (-not $SkipStep) {
        $node = Find-PcbNode -LocalOnly:$Portable
        if (-not $node -and -not $CheckOnly) {
            Install-PcbNode
            $node = Find-PcbNode -LocalOnly
        }
        if (-not $node) { throw 'Node.js 22+ with npm was not found. Run setup or use -SkipStep.' }
        $npm = Join-Path (Split-Path -Parent $node) 'npm.cmd'
        $step = Join-Path $PcbRoot 'LibGpt\pcb_library\step'
        $package = Join-Path $step 'node_modules\occt-import-js'
        $manifest = Join-Path $package 'package.json'
        $version = (Get-Content -LiteralPath (Join-Path $step 'package.json') -Raw | ConvertFrom-Json).dependencies.'occt-import-js'
        $ready = (Test-Path -LiteralPath $manifest -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $package 'dist\occt-import-js.js') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $package 'dist\occt-import-js.wasm') -PathType Leaf) -and
            ((Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json).version -eq $version)

        if (-not $ready -and -not $CheckOnly) {
            # npm ci replaces node_modules. Keep that operation in this project's STEP folder.
            foreach ($relative in @('LibGpt', 'LibGpt\pcb_library', 'LibGpt\pcb_library\step', 'LibGpt\pcb_library\step\node_modules')) {
                $directory = Get-Item -LiteralPath (Join-Path $PcbRoot $relative) -ErrorAction SilentlyContinue
                if ($directory -and ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    throw "Use a regular directory for $relative before installing STEP support."
                }
            }
            & $npm ci --prefix $step --ignore-scripts --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw 'STEP dependency installation failed. Retry setup or use -SkipStep.' }
        } elseif (-not $ready) {
            throw 'STEP files are missing. Run setup-library.cmd to install the locked package.'
        }
        Write-Host "STEP: Node.js $(& $node --version), Open Cascade $version"
    }

    if ($ConnectCodex) {
        $codex = Get-Command codex -ErrorAction SilentlyContinue
        if (-not $codex) { throw 'The Codex CLI is unavailable. The library and library-tool.cmd are ready.' }
        $entry = Join-Path $PcbRoot 'run-library.py'
        & $codex.Name mcp add pcb-library -- $python $entry --mcp
        if ($LASTEXITCODE -ne 0) { throw 'Codex MCP registration failed.' }
        & $codex.Name mcp add pcb-schematic -- $python $entry --schematic --mcp
        if ($LASTEXITCODE -ne 0) { throw 'Schematic MCP registration failed.' }
        & $codex.Name mcp add pcb-board -- $python $entry --board --mcp
        if ($LASTEXITCODE -ne 0) { throw 'Board MCP registration failed.' }
    }

    Write-Host 'Ready. Open LibGpt\start-library.cmd, SchemGpt\start-schematic.cmd or PcbGpt\start-board.cmd.'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
