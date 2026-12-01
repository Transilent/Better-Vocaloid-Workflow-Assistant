<#
.SYNOPSIS
Compile the unified zero-dependency VWA Setup & Maintenance Assistant (.NET Framework 4.8 WPF).
Combines Online Installer / Emergency Repair Updater and Offline Cross-Version Data & Model Migrator
into one standalone executable (VWA-Setup.exe). Requires only built-in Windows csc.exe.
#>
param(
    [string]$OutputPath = "",
    [string]$Version = ""
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$SrcDir = Join-Path $RepoRoot 'packaging\online-installer'
$IconPath = Join-Path $RepoRoot 'assets\app.ico'
$ManifestPath = Join-Path $SrcDir 'app.manifest'

if (-not $Version) {
    $verJson = Get-Content -LiteralPath (Join-Path $RepoRoot 'packaging\version.json') -Raw | ConvertFrom-Json
    $Version = [string]$verJson.version
}
if (-not $OutputPath) {
    $outDir = Join-Path $RepoRoot 'dist\setup'
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    $OutputPath = Join-Path $outDir "VWA-Setup-$Version-x64.exe"
} else {
    $parent = Split-Path -Parent $OutputPath
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
}

$FwDir = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319'
$Csc = Join-Path $FwDir 'csc.exe'
if (-not (Test-Path -LiteralPath $Csc)) {
    throw "Built-in .NET Framework 4.x compiler not found at $Csc"
}

$Sources = @(
    (Join-Path $RepoRoot 'packaging\MigrationRules.cs'),
    (Join-Path $SrcDir 'I18n.cs'),
    (Join-Path $SrcDir 'ReleaseCatalog.cs'),
    (Join-Path $SrcDir 'DownloadEngine.cs'),
    (Join-Path $SrcDir 'MigrationEngine.cs'),
    (Join-Path $SrcDir 'WindowsIntegration.cs'),
    (Join-Path $SrcDir 'InstallerWindow.cs'),
    (Join-Path $SrcDir 'InstallerWindow.Migration.cs'),
    (Join-Path $SrcDir 'Program.cs')
)

$Refs = @(
    (Join-Path $FwDir 'WPF\PresentationFramework.dll'),
    (Join-Path $FwDir 'WPF\PresentationCore.dll'),
    (Join-Path $FwDir 'WPF\WindowsBase.dll'),
    (Join-Path $FwDir 'System.Xaml.dll'),
    (Join-Path $FwDir 'System.Net.Http.dll'),
    (Join-Path $FwDir 'System.IO.Compression.dll'),
    (Join-Path $FwDir 'System.IO.Compression.FileSystem.dll'),
    (Join-Path $FwDir 'System.Web.Extensions.dll')
)

$ArgsList = @(
    '/nologo',
    '/target:winexe',
    '/platform:x64',
    '/optimize+',
    '/warn:4',
    ('/resource:{0},VwaMigration.Rules.json' -f (Join-Path $RepoRoot 'packaging\migration-rules.json')),
    "/out:$OutputPath",
    "/win32manifest:$ManifestPath"
)
if (Test-Path -LiteralPath $IconPath) {
    $ArgsList += "/win32icon:$IconPath"
}
foreach ($r in $Refs) {
    $ArgsList += "/reference:$r"
}
$ArgsList += $Sources

& $Csc @ArgsList
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}

$info = Get-Item -LiteralPath $OutputPath
$shaAlgo = [System.Security.Cryptography.SHA256]::Create()
$stream = [System.IO.File]::OpenRead($info.FullName)
try {
    $sha = ([System.BitConverter]::ToString($shaAlgo.ComputeHash($stream))).Replace('-', '').ToLowerInvariant()
} finally {
    $stream.Dispose()
    $shaAlgo.Dispose()
}
Write-Host ("BUILT_VWA_SETUP path={0} bytes={1} sha256={2}" -f $info.FullName, $info.Length, $sha)
