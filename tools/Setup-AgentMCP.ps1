param(
    [string]$ApplicationRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$WorkerPython,
    [string]$BootstrapPython,
    [string]$ControlDirectory,
    [string]$RuntimeDirectory,
    [string]$ExchangeRoot,
    [string]$JobsDir,
    [switch]$AutoDetect,
    [ValidateSet('generic', 'claude-desktop', 'claude-code', 'codex', 'cursor', 'antigravity')]
    [string]$Client = 'generic',
    [switch]$Check,
    [switch]$Write
)

$ErrorActionPreference = 'Stop'

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    $parent = Split-Path -Parent $Path
    if ($parent -and !(Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function Find-VwaRoot {
    param([string]$Preferred, [switch]$RequirePython)
    $candidates = @()
    if ($Preferred) { $candidates += $Preferred }
    $candidates += (Split-Path -Parent $PSScriptRoot)
    if ($env:VWA_HOME) { $candidates += $env:VWA_HOME }
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA 'VWA')
        $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\VWA')
    }
    $candidates += @('C:\VWA', 'D:\VWA', 'E:\VWA')
    $expanded = @()
    foreach ($candidate in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if (Test-Path -LiteralPath (Join-Path $candidate 'layout.json')) {
            $expanded += (Join-Path $candidate 'app')
            continue
        }
        $expanded += $candidate
        $expanded += (Join-Path $candidate 'app')
        $expanded += (Join-Path $candidate 'current')
    }
    $fallback = $null
    foreach ($candidate in ($expanded | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath $candidate -PathType Container)) { continue }
        $serverPath = Join-Path $candidate 'src\vwa\mcp\server.py'
        if (!(Test-Path -LiteralPath $serverPath -PathType Leaf)) { continue }
        $resolved = (Resolve-Path -LiteralPath $candidate).Path
        if (!$fallback) { $fallback = $resolved }
        if (!$RequirePython -or (Find-VwaPython -Root $resolved)) {
            return $resolved
        }
    }
    return $fallback
}

function Find-VwaPython {
    param([string]$Root, [string]$Worker, [string]$Bootstrap, [string]$RuntimeDir)
    if ($Worker) { return $Worker }
    if ($Bootstrap) { return $Bootstrap }
    $locations = @()
    if ($RuntimeDir) { $locations += (Join-Path $RuntimeDir 'python.exe') }
    $locations += (Join-Path $Root 'dependencies\vocal2midi\python\python.exe')
    $locations += (Join-Path $Root 'runtime\python\python.exe')
    return ($locations | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1)
}

function Quote-Arg {
    param([string]$Value)
    if ($Value -match '[\s"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}

if ($AutoDetect) {
    $requirePy = [string]::IsNullOrWhiteSpace($WorkerPython) -and [string]::IsNullOrWhiteSpace($BootstrapPython) -and [string]::IsNullOrWhiteSpace($RuntimeDirectory)
    $detected = Find-VwaRoot -Preferred $ApplicationRoot -RequirePython:$requirePy
    if ($detected) { $ApplicationRoot = $detected }
}

if (!(Test-Path -LiteralPath $ApplicationRoot -PathType Container)) {
    throw "找不到 VWA 目录：$ApplicationRoot。请先安装 VWA（https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest）或通过 -ApplicationRoot 指定安装路径。"
}
$ApplicationRoot = (Resolve-Path -LiteralPath $ApplicationRoot).Path
if (Test-Path -LiteralPath (Join-Path $ApplicationRoot 'layout.json')) {
    $ApplicationRoot = Join-Path $ApplicationRoot 'app'
} elseif (!(Test-Path -LiteralPath (Join-Path $ApplicationRoot 'src\vwa\mcp\server.py'))) {
    foreach ($suffix in 'app', 'current') {
        $possible = Join-Path $ApplicationRoot $suffix
        if (Test-Path -LiteralPath (Join-Path $possible 'src\vwa\mcp\server.py')) {
            $ApplicationRoot = $possible
            break
        }
    }
}
$server = Join-Path $ApplicationRoot 'src\vwa\mcp\server.py'
if ((Split-Path -Leaf $ApplicationRoot) -eq 'app') {
    $install = Split-Path -Parent $ApplicationRoot
    $marker = Join-Path $install 'layout.json'
    if (Test-Path -LiteralPath $marker) {
        $layout = Get-Content -Raw -Encoding UTF8 -LiteralPath $marker | ConvertFrom-Json
        if ($layout.schema -is [string] -or $layout.schema -ne 2 -or $layout.product -cne 'Transilent.VWA' -or
            $layout.mode -cnotin 'user', 'portable') { throw 'Invalid layout.json' }
        $fixed = @{app='app'; data='data'; components='components-data'; jobs='jobs'
                   maintenance='.vwa'; launcher='VWA.exe'; setup='VWA-Setup.exe'}
        foreach ($key in $fixed.Keys) {
            if ($layout.$key -cne $fixed[$key]) { throw "Invalid layout.json field $key" }
            $path = Join-Path $install $fixed[$key]
            if ((Test-Path -LiteralPath $path) -and
                ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Invalid layout link $key"
            }
        }
    }
}
if (!(Test-Path -LiteralPath $server -PathType Leaf)) {
    throw "找不到 VWA 的 MCP 服务（$server）。请选择 VWA 4.x 安装目录。"
}

$python = Find-VwaPython -Root $ApplicationRoot -Worker $WorkerPython -Bootstrap $BootstrapPython -RuntimeDir $RuntimeDirectory
if (!$python -or !(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "找不到可用的 Python。请通过 -WorkerPython 指定 VWA 使用的 Python。"
}
$python = (Resolve-Path -LiteralPath $python).Path

$arguments = @('-B', $server)
if ($ExchangeRoot) {
    if (Test-Path -LiteralPath $ExchangeRoot -PathType Leaf) { throw "请选择用于交换文件的目录。" }
    if (!(Test-Path -LiteralPath $ExchangeRoot -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $ExchangeRoot | Out-Null
    }
    $directory = Get-Item -LiteralPath $ExchangeRoot
    $arguments += @('--exchange-root', $directory.FullName)
}

if ($JobsDir) {
    if (Test-Path -LiteralPath $JobsDir -PathType Leaf) { throw "JobsDir must be a directory." }
    if (!(Test-Path -LiteralPath $JobsDir -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $JobsDir | Out-Null
    }
    $jobs = Get-Item -LiteralPath $JobsDir
    $arguments += @('--jobs-dir', $jobs.FullName)
}

if ($Check) {
    $probe = @(
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"vwa-setup-check","version":"1.0"}}}',
        '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
    ) -join "`n"
    $output = $probe | & $python @arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "VWA MCP 自检失败（exit=$LASTEXITCODE）：$($output -join ' ')"
    }
    $lines = @($output | Where-Object { $_ -is [string] -and $_.Trim().StartsWith('{') })
    if ($lines.Count -lt 2) {
        throw "VWA MCP 自检未返回完整的 initialize / tools/list 响应。"
    }
    $initResp = $lines[0] | ConvertFrom-Json
    $toolsResp = $lines[1] | ConvertFrom-Json
    $toolNames = @($toolsResp.result.tools | ForEach-Object { $_.name })
    if ($initResp.id -ne 1 -or !$initResp.result.serverInfo.version -or $toolsResp.id -ne 2 -or
        $toolNames.Count -ne 10 -or $toolNames -notcontains 'song_ops' -or $toolNames -notcontains 'get_diagnostics') {
        throw "Invalid VWA MCP initialize or tools/list response."
    }
    $summary = [ordered]@{
        ok = $true
        applicationRoot = $ApplicationRoot
        python = $python
        server = $server
        serverInfo = $initResp.result.serverInfo
        toolCount = $toolNames.Count
        tools = $toolNames
    }
    $summary | ConvertTo-Json -Depth 6
    return
}

$serverEntry = [ordered]@{
    command = $python
    args = $arguments
}
$configuration = [ordered]@{
    mcpServers = [ordered]@{
        vwa = $serverEntry
    }
} | ConvertTo-Json -Depth 5

if ($ControlDirectory) {
    $directory = Get-Item -LiteralPath $ControlDirectory
    if (!$directory.PSIsContainer) { throw "请选择保存配置的目录。" }
    $destination = Join-Path $directory.FullName 'vwa-mcp.json'
    Write-Utf8NoBom -Path $destination -Text $configuration
}

if ($Client -eq 'claude-code') {
    $joinedArgs = ($arguments | ForEach-Object { Quote-Arg $_ }) -join ' '
    $cmd = "claude mcp add vwa -- $(Quote-Arg $python) $joinedArgs"
    if ($Write) {
        if (!(Get-Command claude -ErrorAction SilentlyContinue)) {
            throw "未在 PATH 中找到 claude CLI，请手动执行：$cmd"
        }
        & claude mcp add vwa -- $python @arguments
        if ($LASTEXITCODE -ne 0) { throw "claude mcp add 执行失败（exit=$LASTEXITCODE）。" }
    }
    Write-Output $cmd
    return
}

if ($Client -eq 'codex') {
    $joinedArgs = ($arguments | ForEach-Object { Quote-Arg $_ }) -join ' '
    $cmd = "codex mcp add vwa -- $(Quote-Arg $python) $joinedArgs"
    if ($Write) {
        if (!(Get-Command codex -ErrorAction SilentlyContinue)) {
            throw "未在 PATH 中找到 codex CLI，请手动执行：$cmd"
        }
        & codex mcp add vwa -- $python @arguments
        if ($LASTEXITCODE -ne 0) { throw "codex mcp add 执行失败（exit=$LASTEXITCODE）。" }
    }
    Write-Output $cmd
    return
}

$targetConfigPath = $null
if ($Client -eq 'claude-desktop' -and $env:APPDATA) {
    $targetConfigPath = Join-Path $env:APPDATA 'Claude\claude_desktop_config.json'
} elseif ($Client -eq 'cursor' -and $env:USERPROFILE) {
    $targetConfigPath = Join-Path $env:USERPROFILE '.cursor\mcp.json'
} elseif ($Client -eq 'antigravity' -and $env:USERPROFILE) {
    $targetConfigPath = Join-Path $env:USERPROFILE '.gemini\antigravity\mcp_config.json'
}

if ($Write) {
    if (!$targetConfigPath) {
        throw "Client=$Client 未指定目标配置文件；请指定 -Client claude-desktop|cursor|antigravity|claude-code|codex 或使用 -ControlDirectory。"
    }
    $existing = [ordered]@{}
    if (Test-Path -LiteralPath $targetConfigPath -PathType Leaf) {
        Copy-Item -LiteralPath $targetConfigPath -Destination ($targetConfigPath + '.bak') -Force
        $parsed = Get-Content -LiteralPath $targetConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($parsed) {
            foreach ($prop in $parsed.PSObject.Properties) {
                $existing[$prop.Name] = $prop.Value
            }
        }
    }
    $servers = [ordered]@{}
    if ($existing.Contains('mcpServers') -and $existing['mcpServers']) {
        foreach ($prop in $existing['mcpServers'].PSObject.Properties) {
            $servers[$prop.Name] = $prop.Value
        }
    }
    $servers['vwa'] = $serverEntry
    $existing['mcpServers'] = $servers
    $merged = $existing | ConvertTo-Json -Depth 10
    Write-Utf8NoBom -Path $targetConfigPath -Text $merged
    Write-Output "已写入 $targetConfigPath（原有配置已备份至 $targetConfigPath.bak）"
}

$configuration
