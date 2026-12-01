param([Parameter(Mandatory = $true)][string]$Workbook)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.IO.Compression.FileSystem
$file = Get-Item -LiteralPath $Workbook
if ($file.Extension -ne '.xlsx' -or $file.Length -gt 10MB) { throw 'Expected a PCB order workbook (.xlsx, up to 10 MB).' }
$zip = [IO.Compression.ZipFile]::OpenRead($file.FullName)
function Read-XmlPart([string]$Name) {
    $entry = $zip.GetEntry($Name)
    if (!$entry) { return $null }
    if ($entry.Length -gt 10MB) { throw "Workbook part too large: $Name" }
    $stream = $entry.Open()
    $settings = New-Object System.Xml.XmlReaderSettings
    $settings.DtdProcessing = [Xml.DtdProcessing]::Prohibit
    $settings.XmlResolver = $null
    $reader = [Xml.XmlReader]::Create($stream, $settings)
    try {
        $document = New-Object System.Xml.XmlDocument
        $document.XmlResolver = $null
        $document.Load($reader)
        return ,$document
    } finally {
        $reader.Dispose()
        $stream.Dispose()
    }
}

try {
    $sheet = Read-XmlPart 'xl/worksheets/sheet1.xml'
    if (!$sheet) { throw 'The first worksheet is missing.' }
    $strings = Read-XmlPart 'xl/sharedStrings.xml'
    $shared = @()
    if ($strings) {
        $shared = @($strings.SelectNodes("//*[local-name()='si']") | ForEach-Object {
            (($_.SelectNodes(".//*[local-name()='t']") | ForEach-Object InnerText) -join '')
        })
    }
    $parts = @(foreach ($row in $sheet.SelectNodes("//*[local-name()='sheetData']/*[local-name()='row']")) {
        $cells = @{}
        foreach ($cell in $row.SelectNodes("./*[local-name()='c']")) {
            $column = $cell.GetAttribute('r') -replace '\d+', ''
            $value = $cell.SelectSingleNode("./*[local-name()='v']")
            $cells[$column] = switch ($cell.GetAttribute('t')) {
                'inlineStr' { ($cell.SelectNodes(".//*[local-name()='t']") | ForEach-Object InnerText) -join '' }
                's' { $shared[[int]$value.InnerText] }
                default { if ($value) { $value.InnerText } else { '' } }
            }
        }
        if ($row.GetAttribute('r') -eq '3') {
            if ($cells.B -ne [string]::Concat([char]1040,[char]1088,[char]1090,[char]1080,[char]1082,[char]1091,[char]1083) -or $cells.I -eq '') {
                throw 'The worksheet does not match the PCB order report. Export it from the schematic editor.'
            }
        } elseif ($cells.A -match '^\d+$' -and $cells.B -and $cells.G -match '^[1-9]\d*$') {
            [PSCustomObject]@{
                id = [string]$cells.A; mpn = [string]$cells.B; manufacturer = [string]$cells.C
                value = [string]$cells.D; package = [string]$cells.E; mount = [string]$cells.F
                pieces = [int]$cells.G
            }
        }
    })
    if ($parts.Count -eq 0) { throw 'No part rows in the order report.' }
    ConvertTo-Json -InputObject $parts -Compress
} finally {
    $zip.Dispose()
}
