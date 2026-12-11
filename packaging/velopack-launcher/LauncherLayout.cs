using System.Text.Json;

namespace VwaLauncher;

/// <summary>
/// Mirrors Stage 1 Python resolve_layout_roots() so C# launcher and Python Quick app
/// always agree on APP_ROOT, DATA_ROOT, COMPONENTS_ROOT, and DEFAULT_JOBS_ROOT.
/// </summary>
public sealed record LayoutPaths(
    string Mode,
    string AppRoot,
    string DataRoot,
    string ComponentsRoot,
    string DefaultJobsRoot)
{
    public bool IsVelopack => Mode is "velopack_portable" or "velopack_installed";
    public bool IsPortable => Mode == "velopack_portable";
}

public static class LauncherLayout
{
    private static string? EnvGet(string name)
    {
        var value = Environment.GetEnvironmentVariable(name);
        if (string.IsNullOrWhiteSpace(value) && name.StartsWith("VWA_", StringComparison.Ordinal))
            value = Environment.GetEnvironmentVariable("B" + name);
        return string.IsNullOrWhiteSpace(value) ? null : value.Trim();
    }

    public static LayoutPaths Resolve(string? appRootOverride = null)
    {
        var baseDir = Path.GetFullPath((appRootOverride ?? AppContext.BaseDirectory).TrimEnd('\\', '/'));
        var parentDir = Path.GetDirectoryName(baseDir);

        var explicitData = EnvGet("VWA_DATA_DIR");
        var explicitComp = EnvGet("VWA_COMPONENTS_DIR");
        var explicitJobs = EnvGet("VWA_JOBS_DIR");

        var isVelopack = !string.IsNullOrEmpty(parentDir)
            && string.Equals(Path.GetFileName(baseDir), "current", StringComparison.OrdinalIgnoreCase)
            && File.Exists(Path.Combine(parentDir, "Update.exe"));
        var isPortable = isVelopack && File.Exists(Path.Combine(parentDir!, ".portable"));

        string mode;
        string dataRoot;
        if (explicitData is not null)
        {
            mode = isPortable ? "velopack_portable" : isVelopack ? "velopack_installed" : "split";
            dataRoot = Path.GetFullPath(explicitData);
        }
        else if (isPortable)
        {
            mode = "velopack_portable";
            dataRoot = Path.Combine(parentDir!, "data");
        }
        else if (isVelopack)
        {
            mode = "velopack_installed";
            var localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrWhiteSpace(localApp))
                localApp = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "AppData", "Local");
            dataRoot = Path.Combine(localApp, "VWA-Data");
        }
        else
        {
            mode = "flat";
            dataRoot = baseDir;
        }

        string componentsRoot;
        if (explicitComp is not null)
            componentsRoot = Path.GetFullPath(explicitComp);
        else if (!string.Equals(dataRoot, baseDir, StringComparison.OrdinalIgnoreCase))
            componentsRoot = Path.Combine(dataRoot, "components-data");
        else
            componentsRoot = baseDir;

        string jobsRoot;
        if (explicitJobs is not null)
            jobsRoot = Path.GetFullPath(explicitJobs);
        else if (mode == "velopack_portable")
            jobsRoot = Path.Combine(parentDir!, "jobs");
        else if (mode == "velopack_installed"
            || (mode == "split" && dataRoot.Split(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                .Any(p => string.Equals(p, "appdata", StringComparison.OrdinalIgnoreCase))))
        {
            var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            jobsRoot = Path.Combine(profile, "Documents", "VWA", "jobs");
        }
        else
            jobsRoot = Path.Combine(dataRoot, "jobs");

        return new LayoutPaths(mode, baseDir, dataRoot, componentsRoot, jobsRoot);
    }

    public static (string ProxyMode, string ProxyUrl, string DownloadSource, string UpdateChannel) ReadUserNetworkConfig(LayoutPaths layout)
    {
        var proxyMode = "system";
        var proxyUrl = string.Empty;
        var downloadSource = "auto";
        var updateChannel = ReadBundledChannel(layout.AppRoot);

        var cfgPath = Path.Combine(layout.DataRoot, "config.json");
        if (!File.Exists(cfgPath))
            return (proxyMode, proxyUrl, downloadSource, updateChannel);

        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(cfgPath));
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
                return (proxyMode, proxyUrl, downloadSource, updateChannel);

            if (root.TryGetProperty("network_storage", out var ns) && ns.ValueKind == JsonValueKind.Object)
            {
                if (ns.TryGetProperty("proxy_mode", out var pm) && pm.ValueKind == JsonValueKind.String)
                    proxyMode = pm.GetString() ?? proxyMode;
                if (ns.TryGetProperty("proxy_url", out var pu) && pu.ValueKind == JsonValueKind.String)
                    proxyUrl = pu.GetString() ?? proxyUrl;
                if (ns.TryGetProperty("preferred_mirror", out var src) && src.ValueKind == JsonValueKind.String)
                    downloadSource = src.GetString() ?? downloadSource;
            }
            if (root.TryGetProperty("network_proxy_mode", out var lpm) && lpm.ValueKind == JsonValueKind.String)
                proxyMode = lpm.GetString() ?? proxyMode;
            if (string.IsNullOrWhiteSpace(proxyUrl) && root.TryGetProperty("proxy_url", out var lpu) && lpu.ValueKind == JsonValueKind.String)
                proxyUrl = lpu.GetString() ?? proxyUrl;
            if (root.TryGetProperty("download_source", out var lds) && lds.ValueKind == JsonValueKind.String)
                downloadSource = lds.GetString() ?? downloadSource;
            if (root.TryGetProperty("updates", out var upd) && upd.ValueKind == JsonValueKind.Object
                && upd.TryGetProperty("channel", out var uch) && uch.ValueKind == JsonValueKind.String)
            {
                var ch = uch.GetString()?.Trim().ToLowerInvariant();
                if (ch is "stable" or "beta")
                    updateChannel = ch;
            }
            else if (root.TryGetProperty("update_channel", out var lch) && lch.ValueKind == JsonValueKind.String)
            {
                var ch = lch.GetString()?.Trim().ToLowerInvariant();
                if (ch is "stable" or "beta")
                    updateChannel = ch;
            }
        }
        catch
        {
            // Ignore malformed user config and fall back to safe defaults.
        }

        return (proxyMode.Trim().ToLowerInvariant(), proxyUrl.Trim(), downloadSource.Trim().ToLowerInvariant(), updateChannel);
    }

    public static string ReadBundledVersion(string appRoot)
    {
        foreach (var rel in new[] { "version.json", Path.Combine("packaging", "version.json") })
        {
            var path = Path.Combine(appRoot, rel);
            if (!File.Exists(path)) continue;
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(path));
                if (doc.RootElement.TryGetProperty("version", out var v) && v.ValueKind == JsonValueKind.String)
                    return v.GetString() ?? string.Empty;
            }
            catch { }
        }
        return string.Empty;
    }

    public static string ReadBundledChannel(string appRoot)
    {
        foreach (var rel in new[] { "version.json", Path.Combine("packaging", "version.json") })
        {
            var path = Path.Combine(appRoot, rel);
            if (!File.Exists(path)) continue;
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(path));
                if (doc.RootElement.TryGetProperty("channel", out var ch) && ch.ValueKind == JsonValueKind.String)
                {
                    var val = ch.GetString()?.Trim().ToLowerInvariant();
                    if (val is "stable" or "beta")
                        return val;
                }
                if (doc.RootElement.TryGetProperty("version", out var v) && v.ValueKind == JsonValueKind.String
                    && (v.GetString() ?? string.Empty).Contains('-'))
                    return "beta";
            }
            catch { }
        }
        return "stable";
    }
}
