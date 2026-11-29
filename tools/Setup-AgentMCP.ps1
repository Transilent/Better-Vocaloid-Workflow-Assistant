param(
    [string]$ApplicationRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$WorkerPython,
    [string]$BootstrapPython,
    [string]$ControlDirectory,
    [string]$RuntimeDirectory,
    [string]$ExchangeRoot
)

$ErrorActionPreference = 'Stop'
$ApplicationRoot = (Resolve-Path -LiteralPath $ApplicationRoot).Path
$server = Join-Path $ApplicationRoot 'src/vwa/mcp/server.py'
if (!(Test-Path -LiteralPath $server -PathType Leaf)) {
    throw "找不到 VWA 的 MCP 服务。请选择 VWA 4.0 安装目录。"
}
$python = if ($WorkerPython) { $WorkerPython } elseif ($BootstrapPython) { $BootstrapPython } else {
    $locations = @()
    if ($RuntimeDirectory) { $locations += (Join-Path $RuntimeDirectory 'python.exe') }
    $locations += (Join-Path $ApplicationRoot 'dependencies/vocal2midi/python/python.exe')
    $locations += (Join-Path $ApplicationRoot 'runtime/python/python.exe')
    $locations | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (!$python -or !(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "找不到可用的 Python。请通过 WorkerPython 指定 VWA 使用的 Python。"
}

$arguments = @('-B', $server)
if ($ExchangeRoot) {
    $directory = Get-Item -LiteralPath $ExchangeRoot
    if (!$directory.PSIsContainer) { throw "请选择用于交换文件的目录。" }
    $arguments += @('--exchange-root', $directory.FullName)
}
$configuration = [ordered]@{
    mcpServers = [ordered]@{
        vwa = [ordered]@{ command = (Resolve-Path -LiteralPath $python).Path; args = $arguments }
    }
} | ConvertTo-Json -Depth 5

if ($ControlDirectory) {
    $directory = Get-Item -LiteralPath $ControlDirectory
    if (!$directory.PSIsContainer) { throw "请选择保存配置的目录。" }
    $destination = Join-Path $directory.FullName 'vwa-mcp.json'
    $configuration | Set-Content -LiteralPath $destination -Encoding utf8NoBOM
}
$configuration
