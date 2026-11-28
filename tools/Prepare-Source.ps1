param([string]$AppRoot = (Split-Path -Parent $PSScriptRoot))
$ErrorActionPreference = 'Stop'
$app = (Resolve-Path -LiteralPath $AppRoot).Path
foreach ($required in @('src/launch.py', 'src/vwa/__init__.py', 'src/quick_ui/Main.qml')) {
    if (!(Test-Path -LiteralPath (Join-Path $app $required) -PathType Leaf)) {
        throw "Canonical source is missing: $required"
    }
}
$catalog = Join-Path $app 'packaging/source-files.json'
$mapping = Get-Content -LiteralPath $catalog -Raw -Encoding UTF8 | ConvertFrom-Json
$allowedMetadata = @('publish-selectors.json', 'source-files.json', 'portable-files.json',
    'config.example.json', 'version.json', 'requirements-runtime.lock.txt')
foreach ($name in $mapping.retired_generated) {
    if ($allowedMetadata -notcontains $name -and $name -notmatch '^[A-Za-z0-9_]+\.py$' -and
        $name -notmatch '^quick_ui/[A-Za-z0-9_]+\.(qml|js)$') {
        throw "Invalid retired checkout path: $name"
    }
    $old = Join-Path $app $name
    if (!(Test-Path -LiteralPath $old -PathType Leaf)) { continue }
    $item = Get-Item -LiteralPath $old -Force
    $parent = Get-Item -LiteralPath (Split-Path -Parent $old)
    if (($item.Attributes -bor $parent.Attributes) -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing to remove a linked generated file: $name"
    }
    Remove-Item -LiteralPath $old
}
$config = Join-Path $app 'config.json'
if (!(Test-Path -LiteralPath $config)) {
    Copy-Item -LiteralPath (Join-Path $app 'packaging/config.example.json') -Destination $config
}
Write-Host 'Source checkout ready. Python and QML load directly from src/.'
