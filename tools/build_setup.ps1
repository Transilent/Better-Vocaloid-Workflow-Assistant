<#
.SYNOPSIS
Compile the unified VWA Setup v2 & Maintenance Assistant (.NET Framework 4.8).
Builds the dual-layer architecture:
  1. Optional thin VwaSetupWebViewHost.dll (official Microsoft.Web.WebView2 SDK, SHA-256 locked)
  2. Standalone VWA-Setup-<ver>-x64.exe (zero static WebView2 refs; headless/CLI/WPF fallback always work)
Requires only built-in Windows .NET Framework 4.8 csc.exe (C# 5.0 syntax).
#>
param(
    [string]$OutputPath = "",
    [string]$Version = "",
    [switch]$NoWebView2,
    [string]$WebView2CacheDir = ""
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$SrcDir = Join-Path $RepoRoot 'packaging\online-installer'
$SetupV2Dir = Join-Path $RepoRoot 'packaging\setup-v2'
$WebDir = Join-Path $SetupV2Dir 'web'
$IconPath = Join-Path $RepoRoot 'assets\app.ico'
$PngIconPath = Join-Path $RepoRoot 'assets\app.png'
$ManifestPath = Join-Path $SrcDir 'app.manifest'
$LockPath = Join-Path $RepoRoot 'packaging\webview2-sdk.lock.json'
$PackPolicyPath = Join-Path $RepoRoot 'packaging\pack-policy.json'
$SigningKeysPath = Join-Path $RepoRoot 'packaging\release-signing-keys.json'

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

function Get-FileSha256Lower([string]$Path) {
    $algo = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($Path)
    try {
        return ([System.BitConverter]::ToString($algo.ComputeHash($fs))).Replace('-', '').ToLowerInvariant()
    } finally {
        $fs.Dispose()
        $algo.Dispose()
    }
}

$EmbeddedWv2Resources = @()
$TempBuildDir = $null

if (-not $NoWebView2) {
    if (-not (Test-Path -LiteralPath $LockPath)) {
        throw "Missing WebView2 SDK lock file: $LockPath"
    }
    $lock = Get-Content -LiteralPath $LockPath -Raw | ConvertFrom-Json
    if ([int]$lock.schema -ne 1) {
        throw "Unsupported webview2-sdk.lock.json schema: $($lock.schema)"
    }
    $wv2Ver = [string]$lock.version
    if (-not $WebView2CacheDir) {
        if ($env:VWA_WV2_CACHE_DIR) {
            $WebView2CacheDir = $env:VWA_WV2_CACHE_DIR
        } else {
            $WebView2CacheDir = Join-Path $RepoRoot 'work\webview2-sdk'
        }
    }
    New-Item -ItemType Directory -Force -Path $WebView2CacheDir | Out-Null
    $nupkgPath = Join-Path $WebView2CacheDir ("microsoft.web.webview2.{0}.nupkg" -f $wv2Ver)
    $extractDir = Join-Path $WebView2CacheDir $wv2Ver

    $needExtract = $false
    foreach ($f in $lock.files) {
        $fp = Join-Path $extractDir ($f.archive_path -replace '/', '\')
        if (-not (Test-Path -LiteralPath $fp)) { $needExtract = $true; break }
        $actual = Get-FileSha256Lower $fp
        if ($actual -ne ([string]$f.sha256).ToLowerInvariant()) { $needExtract = $true; break }
    }

    if ($needExtract) {
        if (-not (Test-Path -LiteralPath $nupkgPath)) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri ([string]$lock.nupkg_url) -OutFile $nupkgPath -UseBasicParsing -TimeoutSec 90
        }
        $nupkgSha = Get-FileSha256Lower $nupkgPath
        if ($nupkgSha -ne ([string]$lock.nupkg_sha256).ToLowerInvariant()) {
            throw "WebView2 NuGet SHA-256 mismatch: expected $($lock.nupkg_sha256), got $nupkgSha"
        }
        if (Test-Path -LiteralPath $extractDir) {
            Remove-Item -Recurse -Force -LiteralPath $extractDir
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($nupkgPath, $extractDir)
    }

    $wv2Files = @{}
    foreach ($f in $lock.files) {
        $fp = Join-Path $extractDir ($f.archive_path -replace '/', '\')
        if (-not (Test-Path -LiteralPath $fp)) {
            throw "Extracted WebView2 SDK file missing: $fp"
        }
        $actual = Get-FileSha256Lower $fp
        if ($actual -ne ([string]$f.sha256).ToLowerInvariant()) {
            throw "WebView2 SDK file SHA-256 mismatch for $($f.name): expected $($f.sha256), got $actual"
        }
        $wv2Files[[string]$f.name] = $fp
        $EmbeddedWv2Resources += ("/resource:{0},{1}" -f $fp, [string]$f.resource_name)
    }

    # Compile thin WebView2 host adapter DLL (keeps main VWA-Setup.exe 100% free of static WebView2 refs)
    $TempBuildDir = Join-Path ([System.IO.Path]::GetTempPath()) ("vwa-wv2-host-" + [System.Guid]::NewGuid().ToString('N').Substring(0, 10))
    New-Item -ItemType Directory -Force -Path $TempBuildDir | Out-Null
    $hostDll = Join-Path $TempBuildDir 'VwaSetupWebViewHost.dll'
    $hostArgs = @(
        '/nologo',
        '/target:library',
        '/platform:x64',
        '/langversion:5',
        '/optimize+',
        '/warn:4',
        "/out:$hostDll",
        ("/reference:" + (Join-Path $FwDir 'System.dll')),
        ("/reference:" + (Join-Path $FwDir 'System.Core.dll')),
        ("/reference:" + (Join-Path $FwDir 'System.Drawing.dll')),
        ("/reference:" + (Join-Path $FwDir 'System.Windows.Forms.dll')),
        ("/reference:" + $wv2Files['Microsoft.Web.WebView2.Core.dll']),
        ("/reference:" + $wv2Files['Microsoft.Web.WebView2.WinForms.dll']),
        (Join-Path $SetupV2Dir 'WebViewHost.cs')
    )
    & $Csc @hostArgs
    if ($LASTEXITCODE -ne 0) {
        throw "csc.exe failed compiling VwaSetupWebViewHost.dll with exit code $LASTEXITCODE"
    }
    $EmbeddedWv2Resources += ("/resource:{0},VwaSetup.Wv2.VwaSetupWebViewHost.dll" -f $hostDll)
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
    (Join-Path $SrcDir 'Program.cs'),
    (Join-Path $SetupV2Dir 'SetupLog.cs'),
    (Join-Path $SetupV2Dir 'DiskPlanner.cs'),
    (Join-Path $SetupV2Dir 'RestartManager.cs'),
    (Join-Path $SetupV2Dir 'InstallLayout.cs'),
    (Join-Path $SetupV2Dir 'TransactionJournal.cs'),
    (Join-Path $SetupV2Dir 'ManifestVerifier.cs'),
    (Join-Path $SetupV2Dir 'UpdateEngine.cs'),
    (Join-Path $SetupV2Dir 'UninstallEngine.cs'),
    (Join-Path $SetupV2Dir 'SetupIpc.cs'),
    (Join-Path $SetupV2Dir 'WebViewBootstrap.cs')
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
    '/langversion:5',
    '/optimize+',
    '/warn:4',
    ('/resource:{0},VwaMigration.Rules.json' -f (Join-Path $RepoRoot 'packaging\migration-rules.json')),
    ('/resource:{0},VwaSetup.PackPolicy.json' -f $PackPolicyPath),
    ('/resource:{0},VwaSetup.ReleaseSigningKeys.json' -f $SigningKeysPath),
    ('/resource:{0},VwaSetup.WebView2Lock.json' -f $LockPath),
    ('/resource:{0},VwaSetup.AppIcon.png' -f $PngIconPath),
    ('/resource:{0},VwaSetup.Web.index.html' -f (Join-Path $WebDir 'index.html')),
    ('/resource:{0},VwaSetup.Web.setup.css' -f (Join-Path $WebDir 'setup.css')),
    ('/resource:{0},VwaSetup.Web.setup.js' -f (Join-Path $WebDir 'setup.js')),
    "/out:$OutputPath",
    "/win32manifest:$ManifestPath"
)
$ArgsList += $EmbeddedWv2Resources
if (Test-Path -LiteralPath $IconPath) {
    $ArgsList += "/win32icon:$IconPath"
}
foreach ($r in $Refs) {
    $ArgsList += "/reference:$r"
}
$ArgsList += $Sources

try {
    & $Csc @ArgsList
    if ($LASTEXITCODE -ne 0) {
        throw "csc.exe failed with exit code $LASTEXITCODE"
    }
} finally {
    if ($TempBuildDir -and (Test-Path -LiteralPath $TempBuildDir)) {
        Remove-Item -Recurse -Force -LiteralPath $TempBuildDir -ErrorAction SilentlyContinue
    }
}

$info = Get-Item -LiteralPath $OutputPath
$sha = Get-FileSha256Lower $info.FullName
Write-Host ("BUILT_VWA_SETUP path={0} bytes={1} sha256={2} webview2={3}" -f $info.FullName, $info.Length, $sha, (-not $NoWebView2))
