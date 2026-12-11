param([string]$AppRoot = (Split-Path -Parent $PSScriptRoot))
$ErrorActionPreference = 'Stop'
$app = (Resolve-Path -LiteralPath $AppRoot).Path
foreach ($required in @('src/launch.py', 'src/vwa/__init__.py', 'src/quick_ui/Main.qml')) {
    if (!(Test-Path -LiteralPath (Join-Path $app $required) -PathType Leaf)) {
        throw "Canonical source is missing: $required"
    }
}

function Remove-SafeGeneratedFile([string]$PathToRemove, [string]$Label) {
    if (!(Test-Path -LiteralPath $PathToRemove -PathType Leaf)) { return }
    $item = Get-Item -LiteralPath $PathToRemove -Force
    $parent = Get-Item -LiteralPath (Split-Path -Parent $PathToRemove)
    if (($item.Attributes -bor $parent.Attributes) -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing to remove a linked generated file: $Label"
    }
    Remove-Item -LiteralPath $PathToRemove
}

# Remove any legacy flat-root generated Python mirrors (*.py at repo root).
foreach ($py in @(Get-ChildItem -LiteralPath $app -Filter '*.py' -File -ErrorAction SilentlyContinue)) {
    if ($py.Name -match '^[A-Za-z0-9_]+\.py$') {
        Remove-SafeGeneratedFile $py.FullName $py.Name
    }
}

# Remove any legacy root quick_ui/*.qml / *.js mirrors (canonical QML lives in src/quick_ui/).
$legacyQuick = Join-Path $app 'quick_ui'
if (Test-Path -LiteralPath $legacyQuick -PathType Container) {
    $legacyQuickItem = Get-Item -LiteralPath $legacyQuick -Force
    if ($legacyQuickItem.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Refusing to scan a linked legacy quick_ui directory.'
    }
    foreach ($file in @(Get-ChildItem -LiteralPath $legacyQuick -Recurse -File -ErrorAction SilentlyContinue)) {
        if ($file.Extension -in @('.qml', '.js') -or $file.Name -eq 'qmldir') {
            Remove-SafeGeneratedFile $file.FullName $file.FullName
        }
    }
}

# Remove any legacy root metadata mirrors (canonical metadata lives in packaging/).
foreach ($meta in @('publish-selectors.json', 'source-files.json', 'portable-files.json',
                    'config.example.json', 'version.json', 'requirements-runtime.lock.txt')) {
    Remove-SafeGeneratedFile (Join-Path $app $meta) $meta
}

$config = Join-Path $app 'config.json'
if (!(Test-Path -LiteralPath $config)) {
    Copy-Item -LiteralPath (Join-Path $app 'packaging/config.example.json') -Destination $config
}
Write-Host 'Source checkout ready. Python and QML load directly from src/.'
